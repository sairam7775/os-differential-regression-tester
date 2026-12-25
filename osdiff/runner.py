"""Execute explicit scenario steps and capture readiness-checked checkpoints.

A scenario owns its Appium session and always attempts quit after execution.
Checkpoint artifacts and the execution summary feed osdiff.compare.
"""

from __future__ import annotations

import os
import re
import time
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from osdiff import viewport
from osdiff.scenario_file import read_scenario, validate_artifact_paths
from osdiff.system_ui import SystemUI, SystemUIBlocked, is_system_step, validate_scenario

from osdiff.fsutil import mask_image_regions, private_dir, private_file, redact_data, redact_values, redact_xml, write_json, write_text

from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.options.ios import XCUITestOptions
from appium.webdriver.common.appiumby import AppiumBy
from osdiff.evidence import FailureKind
from selenium.webdriver.support.ui import WebDriverWait


def infrastructure_failure(exc):
    from selenium.common.exceptions import InvalidSessionIdException, WebDriverException, TimeoutException, NoSuchElementException
    return (isinstance(exc, (OSError, InvalidSessionIdException)) or
            isinstance(exc, WebDriverException) and not isinstance(exc, (TimeoutException, NoSuchElementException)) or
            any(token in str(exc).lower() for token in ("socket hang up", "transport", "disconnected",
                "connection refused", "invalid session", "session deleted", "connection reset", "read timed out")))


class CheckpointCaptureError(RuntimeError):
    """A missing or unusable checkpoint artifact."""


def _loc(platform, spec):
    """Translate a platform-specific or shared scenario locator into Selenium/Appium strategy/value."""
    if platform in spec:
        spec = spec[platform]
    strategy = spec["strategy"]
    value = spec["value"]
    mapping = {
        "accessibility_id": AppiumBy.ACCESSIBILITY_ID,
        "id": AppiumBy.ID,
        "xpath": AppiumBy.XPATH,
        "class_name": AppiumBy.CLASS_NAME,
        "android_uiautomator": AppiumBy.ANDROID_UIAUTOMATOR,
        "ios_predicate": AppiumBy.IOS_PREDICATE,
        "ios_class_chain": AppiumBy.IOS_CLASS_CHAIN,
    }
    if strategy not in mapping:
        raise ValueError(f"Unsupported locator strategy: {strategy}")
    return mapping[strategy], value


def _find(driver, platform, locator, timeout=10):
    """Wait for locator presence, not automatically for visibility or clickability."""
    by, value = _loc(platform, locator)
    return WebDriverWait(driver, timeout).until(lambda d: d.find_element(by, value))


def _assertion(driver, platform, assertion):
    """Evaluate an assertion. Its message is redacted when evidence is saved."""
    result = {"type": assertion.get("type"), "passed": False, "message": ""}
    try:
        typ = assertion["type"]
        element = _find(
            driver,
            platform,
            assertion["locator"],
            assertion.get("timeout", 5),
        )
        if typ == "element_present":
            result.update(passed=True, message="Element present")
        elif typ == "text_equals":
            from osdiff.scenario_file import expanded_text
            expected = expanded_text(assertion.get("value"))
            actual = element.text or ""
            result.update(
                passed=(actual == expected),
                message=f"expected={expected!r}; actual={actual!r}",
            )
        elif typ == "enabled":
            expected = bool(assertion.get("value", True))
            actual = bool(element.is_enabled())
            result.update(
                passed=(actual == expected),
                message=f"expected={expected}; actual={actual}",
            )
        elif typ == "displayed":
            expected = bool(assertion.get("value", True))
            actual = bool(element.is_displayed())
            result.update(
                passed=(actual == expected),
                message=f"expected={expected}; actual={actual}",
            )
        else:
            result["message"] = f"Unsupported assertion: {typ}"
    except Exception as exc:
        if infrastructure_failure(exc):
            raise
        result["message"] = f"{type(exc).__name__}: {exc}"
    return result


def _options(runtime, platform):
    """Build target-specific Appium options; preinstalled mode omits the app binary.
    
    Explicit udid prevents implicit device selection. The caller supplies reset
    semantics; market helpers set preinstalled=True and noReset=True. Never add
    install/replacement capabilities to the normal market runtime."""
    preinstalled = bool(runtime.get("preinstalled", False))
    app_path = runtime.get("appPath")
    app = str(Path(app_path).resolve()) if app_path else None

    if platform == "android":
        opt = UiAutomator2Options()
        opt.platform_name = "Android"
        opt.automation_name = "UiAutomator2"
        opt.device_name = runtime.get("deviceName", "Android")
        opt.udid = runtime["udid"]
        if not preinstalled and app:
            opt.app = app
        if runtime.get("appPackage"):
            opt.app_package = runtime["appPackage"]
        if runtime.get("appActivity") and (not preinstalled or runtime.get("appPackage")):
            opt.app_activity = runtime["appActivity"]
        opt.auto_grant_permissions = bool(runtime.get("autoGrantPermissions", False))
        opt.no_reset = bool(runtime.get("noReset", preinstalled))
        if runtime.get("skipUnlock"):
            opt.skip_unlock = True
        if runtime.get("waitForMappingInput"):
            opt.set_capability("appium:newCommandTimeout", 0)
        if runtime.get("keepAppOpen"):
            opt.set_capability("appium:autoLaunch", False)
            opt.set_capability("appium:forceAppLaunch", False)
            opt.set_capability("appium:shouldTerminateApp", False)
        return opt

    opt = XCUITestOptions()
    opt.platform_name = "iOS"
    opt.automation_name = "XCUITest"
    opt.device_name = runtime.get("deviceName", "iPhone")
    opt.udid = runtime["udid"]
    if not preinstalled and app:
        opt.app = app
    if runtime.get("bundleId"):
        opt.bundle_id = runtime["bundleId"]
    opt.no_reset = bool(runtime.get("noReset", preinstalled))
    if runtime.get("waitForMappingInput"):
        opt.set_capability("appium:newCommandTimeout", 0)
    if runtime.get("keepAppOpen"):
        opt.set_capability("appium:autoLaunch", False)
        opt.set_capability("appium:forceAppLaunch", False)
        opt.set_capability("appium:shouldTerminateApp", False)
    return opt


def _execute(driver, platform, step):
    """Execute one explicit scenario action; safe-mode crawler deny rules do not apply to scenarios.
    
    Operators must review scenario side effects. type_text expands environment
    variables, while its secure marker is not an enforced privacy mechanism."""
    typ = step["type"]
    if typ == "tap":
        _find(driver, platform, step["locator"], step.get("timeout", 10)).click()
    elif typ == "type_text":
        from osdiff.scenario_file import expanded_text
        text = expanded_text(step.get("text"))
        element = _find(driver, platform, step["locator"], step.get("timeout", 10))
        if step.get("clear", True):
            element.clear()
        element.send_keys(text)
    elif typ == "wait_for":
        _find(driver, platform, step["locator"], step.get("timeout", 10))
    elif typ == "sleep":
        time.sleep(float(step.get("seconds", 1)))
    elif typ == "back":
        driver.back()
    elif typ == "swipe":
        size = driver.get_window_size()
        driver.swipe(
            int(size["width"] * float(step.get("startX", 0.5))),
            int(size["height"] * float(step.get("startY", 0.8))),
            int(size["width"] * float(step.get("endX", 0.5))),
            int(size["height"] * float(step.get("endY", 0.2))),
            int(step.get("durationMs", 500)),
        )
    elif typ == "terminate_app":
        if driver.terminate_app(step["appId"]) is False:
            raise RuntimeError("Application termination failed")
    elif typ == "activate_app":
        driver.activate_app(step["appId"])
    else:
        raise ValueError(f"Unsupported step type: {typ}")


def _require_foreground(driver, app_id):
    """Appium state 4 means the specified app is running in the foreground."""
    if driver.query_app_state(app_id) != 4:
        raise RuntimeError(f"Expected {app_id} in the foreground")


def _launch_installed(driver, platform, app_id, *, activity=None, wait_for_foreground=True):
    if platform == "ios":
        # XCUITest's activateApp requires a running process.
        driver.execute_script("mobile: launchApp", {"bundleId": app_id})
    elif activity:
        package, separator, name = activity.partition("/")
        if not separator:
            package, name = app_id, activity
        if (package != app_id or not re.fullmatch(r"[A-Za-z0-9_.]+", package)
                or not re.fullmatch(r"[A-Za-z0-9_.$]+", name)):
            raise ValueError("Android launch activity must belong to the selected app")
        result = driver.execute_script("mobile: startActivity", {
            "component": f"{package}/{name}", "wait": True,
            "action": "android.intent.action.MAIN", "categories": ["android.intent.category.LAUNCHER"],
        })
        if not isinstance(result, str) or not re.search(r"^Status: ok\s*$", result, re.MULTILINE):
            raise RuntimeError("Android did not confirm the requested activity launch")
    else:
        driver.activate_app(app_id)
    if wait_for_foreground:
        WebDriverWait(driver, 10).until(lambda session: session.query_app_state(app_id) == 4)


def _stop_installed(driver, app_id):
    if driver.query_app_state(app_id) == 1:
        return
    stopped = driver.terminate_app(app_id)
    if driver.query_app_state(app_id) == 1:
        return
    if not stopped:
        raise RuntimeError(f"Could not stop {app_id}")
    WebDriverWait(driver, 10).until(
        lambda session: session.query_app_state(app_id) == 1,
        message=f"Could not verify that {app_id} stopped",
    )


def _save_verified_screenshot(driver, screenshot, regions, *, confirm=None, strict=False):
    folder = private_dir(screenshot.parent)
    with TemporaryDirectory(prefix=".capture-", dir=folder) as directory:
        staged = Path(directory) / "screen.png"
        saved = driver.save_screenshot(str(staged))
        if saved is False or (strict and not saved) or not staged.is_file():
            raise RuntimeError("Appium did not save the screenshot")
        with Image.open(staged) as image:
            image.load()
        mask_image_regions(staged, regions)
        if confirm:
            confirm()
        private_file(staged)
        staged.replace(screenshot)


def _checkpoint(driver, platform, scenario_name, step, actions, out_root, settle_seconds,
                sensitive_env_names=None, sensitive_regions=None, *, installed_app_id=None, device_id=None,
                strict_evidence=False, confirm_screen=None, system_checkpoint=False):
    """Evaluate readiness assertions, settle, and persist screenshot/source/state artifacts.
    
    Assertions returning false do not stop capture. recentActions covers steps since
    the prior checkpoint, so actions after the final checkpoint need summary checks."""
    strict_evidence = strict_evidence or bool(installed_app_id)
    folder = private_dir(out_root / scenario_name / step["id"])
    if installed_app_id:
        _require_foreground(driver, installed_app_id)
    if system_checkpoint:
        confirm_screen()

    # Assertions act as readiness checks. Capture only after they have completed,
    # otherwise the screenshot/source can represent a transitional screen.
    assertions = [
        _assertion(driver, platform, assertion)
        for assertion in step.get("assertions", [])
    ]
    time.sleep(max(0.0, float(step.get("settleSeconds", settle_seconds))))

    screenshot = folder / "screen.png"
    if installed_app_id:
        _require_foreground(driver, installed_app_id)
    try:
        confirm = confirm_screen
        if confirm is None and installed_app_id:
            confirm = lambda: _require_foreground(driver, installed_app_id)
        _save_verified_screenshot(
            driver, screenshot, (sensitive_regions or {}).get(platform, []), strict=strict_evidence,
            confirm=confirm,
        )
    except Exception as exc:
        raise CheckpointCaptureError(f"Checkpoint screenshot unavailable ({type(exc).__name__})") from exc

    try:
        source = (f'<system-ui kind="{step["system"]["kind"]}"/>' if system_checkpoint else driver.page_source or "")
    except Exception as exc:
        raise CheckpointCaptureError(f"Checkpoint hierarchy unavailable ({type(exc).__name__})") from exc
    if installed_app_id:
        _require_foreground(driver, installed_app_id)
    if system_checkpoint:
        confirm_screen()
    secrets = [os.getenv(name) for name in (sensitive_env_names or []) if os.getenv(name)]
    try:
        secrets.append(device_id)
        source = redact_xml(source, secrets)
        write_text(folder / "source.xml", source)
        state = {
            "scenario": scenario_name,
            "checkpoint": step["id"],
            "platform": platform,
            "assertions": assertions,
            "recentActions": actions,
            "windowSize": driver.get_window_size(),
            "capturedEpoch": time.time(),
        }
        state["systemInsets"] = viewport.capture(driver, platform, device_id, screenshot)
        if system_checkpoint:
            state["verifiedSystemKind"] = step["system"]["kind"]
        write_json(folder / "state.json", redact_data(state, secrets))
    except Exception as exc:
        raise CheckpointCaptureError(f"Checkpoint evidence unavailable ({type(exc).__name__})") from exc
    return assertions


def run_scenario(server_url, runtime, platform, scenario, out_root, *, session=None, installed_app_id=None):
    """Run an explicit scenario and retain failures through its final verdict."""
    from osdiff import screen_map

    screen_map.validate_review(scenario)
    validate_scenario(scenario)
    workbook_assertions = getattr(scenario, "workbook_assertions", {})
    active_steps = [step for step in scenario["steps"] if not step.get("platforms") or platform in step["platforms"]]
    if checkpoint := runtime.get("approvedDesignCheckpoint"):
        if "screenMap" not in scenario:
            raise ValueError("A named design route requires an approved screen map.")
        end = next((index for index, step in enumerate(active_steps)
                    if step["type"] == "checkpoint" and step["id"] == checkpoint
                    and step.get("mappedScreen") == checkpoint), None)
        if end is None:
            raise ValueError("The named screen has no approved checkpoint.")
        start = max(index for index in range(end) if active_steps[index]["type"] == "mapped_relaunch")
        active_steps = active_steps[start:end + 1]
    tests_system_ui = any(is_system_step(step) for step in active_steps)
    driver = session
    launch_activity = runtime.get("appActivity") if installed_app_id else None
    env_names = runtime.get("sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"])
    mapped = "screenMap" in scenario
    strict_evidence = tests_system_ui or mapped or bool(installed_app_id) or runtime.get("strictScenarioEvidence", False)
    device_id = runtime.get("udid")
    secrets = [os.getenv(name) for name in env_names] + [device_id]
    run = {
        "scenario": scenario["name"],
        "status": "running",
        "error": None,
        "actions": [],
        "checkpointsCaptured": [],
        "checkpointsExpected": [step["id"] for step in active_steps if step["type"] == "checkpoint"],
        "completedSteps": 0,
    }
    recent = []
    failed_assertions = []
    try:
        if session is None:
            options_runtime = {**runtime, "autoGrantPermissions": False} if tests_system_ui else runtime
            try:
                driver = webdriver.Remote(server_url, options=_options(options_runtime, platform))
            except Exception:
                run["setupFailed"] = True
                run["failureKind"] = FailureKind.SESSION.value
                raise
        playback = screen_map.Playback(driver, platform, runtime, installed_app_id, scenario) if mapped else None
        test_app = installed_app_id or runtime.get("appPackage" if platform == "android" else "bundleId")
        system_ui = SystemUI(driver, platform, test_app, _loc) if tests_system_ui else None
        system_pending = False
        if installed_app_id and not playback:
            _stop_installed(driver, installed_app_id)
            if active_steps and is_system_step(active_steps[0]):
                _launch_installed(driver, platform, installed_app_id, activity=launch_activity, wait_for_foreground=False)
            else:
                _launch_installed(driver, platform, installed_app_id, activity=launch_activity)
        path_failed = False
        path_error = None
        if playback:
            run["mappedPathFailures"] = {}
        for step in active_steps:
            system_step = is_system_step(step)
            if system_pending and not system_step:
                raise SystemUIBlocked("Verify return to the app before continuing with regular scenario steps.")
            if playback and step["type"] == "mapped_relaunch":
                path_failed = False
                path_error = None
                recent = []
            if step["type"] == "checkpoint":
                if playback and path_failed:
                    run["mappedPathFailures"][step["id"]] = path_error
                    continue
                try:
                    confirm_screen = None
                    if system_step:
                        system_ui.wait_for_screen(step)
                        confirm_screen = lambda: system_ui.confirm(step)
                        system_pending = True
                    elif playback:
                        confirm_screen = lambda: playback.require_screen(step["mappedScreen"])
                        playback.require_screen(step["mappedScreen"], wait_for_transition=True)
                    checkpoint = step
                    if extras := workbook_assertions.get(step["id"]):
                        checkpoint = {**step, "assertions": [*step.get("assertions", []), *extras]}
                    assertions = _checkpoint(
                        driver,
                        platform,
                        scenario["name"],
                        checkpoint,
                        recent,
                        out_root,
                        runtime.get("checkpointSettleSeconds", 0.25),
                        env_names,
                        runtime.get("sensitiveRegions", {}),
                        installed_app_id=None if system_step else playback.app_id if playback else installed_app_id,
                        device_id=device_id,
                        strict_evidence=strict_evidence,
                        confirm_screen=confirm_screen,
                        **({"system_checkpoint": True} if system_step else {}),
                    )
                except Exception as exc:
                    if infrastructure_failure(exc):
                        run["failureKind"] = FailureKind.TRANSPORT.value
                    if isinstance(exc, CheckpointCaptureError):
                        run["failureKind"] = FailureKind.EVIDENCE.value
                    if playback:
                        message = str(exc) if isinstance(exc, (CheckpointCaptureError, screen_map.MappingBlocked)) else type(exc).__name__
                        run["mappedPathFailures"][step["id"]] = redact_values(message, secrets)
                        continue
                    if not isinstance(exc, CheckpointCaptureError):
                        raise
                    run["captureFailedCheckpoint"] = step["id"]
                    raise
                run["checkpointsCaptured"].append(step["id"])
                run["completedSteps"] += 1
                recent = []
                if any(not assertion["passed"] for assertion in assertions):
                    failed_assertions.append(step["id"])
                    if strict_evidence:
                        raise RuntimeError(f"Checkpoint assertions failed: {step['id']}")
                continue

            if playback and path_failed:
                continue

            rec = {"type": step["type"], "status": "running", "error": None}
            start = time.monotonic()
            try:
                if playback and step["type"] == "mapped_relaunch":
                    playback.relaunch()
                elif playback and step["type"] == "mapped_action":
                    playback.action(step)
                elif system_step:
                    system_ui.execute(step)
                    system_pending = step["type"] != "return_to_app"
                elif installed_app_id and step["type"] == "activate_app":
                    _launch_installed(driver, platform, installed_app_id, activity=launch_activity)
                else:
                    if installed_app_id and step["type"] != "sleep":
                        _require_foreground(driver, installed_app_id)
                    if strict_evidence and step["type"] == "terminate_app":
                        _stop_installed(driver, step["appId"])
                    else:
                        _execute(driver, platform, step)
                rec["status"] = "passed"
            except Exception as exc:
                if infrastructure_failure(exc):
                    run["failureKind"] = FailureKind.TRANSPORT.value
                elif step["type"] in ("terminate_app", "activate_app"):
                    run["failureKind"] = FailureKind.ENVIRONMENT.value
                rec["status"] = "failed"
                rec["error"] = redact_values(f"{type(exc).__name__}: {exc}", secrets)
                if playback:
                    path_failed = True
                    path_error = redact_values(
                        str(exc) if isinstance(exc, screen_map.MappingBlocked) else type(exc).__name__, secrets)
                elif not step.get("continueOnFailure", False):
                    raise
            finally:
                rec["durationSeconds"] = round(time.monotonic() - start, 3)
                run["actions"].append(rec)
                recent.append(rec)
                run["completedSteps"] += 1
        if system_pending:
            raise SystemUIBlocked("The scenario ended before returning to the test app.")
        if playback and run["mappedPathFailures"]:
            raise RuntimeError(f"{len(run['mappedPathFailures'])} reviewed path(s) could not be verified")
        if failed_assertions:
            raise RuntimeError("Checkpoint assertions failed: " + ", ".join(failed_assertions))
        if any(action["status"] != "passed" for action in run["actions"]):
            raise RuntimeError("One or more scenario actions failed")
        run["status"] = "passed"
    except Exception as exc:
        run["status"] = "failed"
        if infrastructure_failure(exc):
            run["failureKind"] = FailureKind.TRANSPORT.value
        if isinstance(exc, SystemUIBlocked):
            run["blockedSystemUI"] = True
        run["error"] = f"{type(exc).__name__}: {exc}"
        if not strict_evidence:
            run["traceback"] = traceback.format_exc()
    finally:
        if installed_app_id and driver is not None:
            try:
                _stop_installed(driver, installed_app_id)
            except Exception:
                run["status"] = "failed"
                run["failureKind"] = FailureKind.CLEANUP.value
                if not run["error"]:
                    run["error"] = f"Could not stop {installed_app_id} after the scenario"
        if driver is not None and session is None:
            try:
                driver.quit()
            except Exception:
                run.update(status="failed", failureKind=FailureKind.CLEANUP.value, error="Session cleanup failed")
    for key in ("error", "traceback"):
        if run.get(key):
            run[key] = redact_values(run[key], secrets)
    return run


def run_target(server_url, runtime, platform, scenarios, output):
    """Run validated scenario documents or files and write the execution summary."""
    from osdiff.screen_map import validate_review

    documents = [scenario if isinstance(scenario, dict) else read_scenario(scenario) for scenario in scenarios]
    validate_artifact_paths(documents)
    out = private_dir(output)
    summary = []
    for scenario in documents:
        if platform not in scenario.get("platforms", [platform]):
            continue
        validate_review(scenario, platform=platform, app_id=runtime.get("appPackage" if platform == "android" else "bundleId"))
        summary.append(run_scenario(server_url, runtime, platform, scenario, out))
    write_json(out / "run-summary.json", summary)
    return summary
