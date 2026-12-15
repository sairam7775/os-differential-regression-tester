"""Execute equivalent scenarios against two installed apps in one Appium session."""

from __future__ import annotations

import re
from copy import copy, deepcopy

from osdiff.compare import DEFAULT_HIERARCHY_ATTRIBUTES
from osdiff.fsutil import write_json
from osdiff.report_metadata import installed_details
from osdiff.runner import _options, run_scenario, webdriver
from osdiff.screen_map import validate_review
from osdiff.scenario_file import read_scenario

_APP_ID_TOKEN = "${APP_ID}"
_PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _bind_locator(locator, app_id):
    """Expand the target app ID in shared and platform-specific locator values."""
    if "value" in locator:
        locator["value"] = locator["value"].replace(_APP_ID_TOKEN, app_id)
    else:
        for platform_locator in locator.values():
            _bind_locator(platform_locator, app_id)


def _bind_app(scenario, app_id):
    bound = deepcopy(scenario)
    for step in bound["steps"]:
        if "locator" in step:
            _bind_locator(step["locator"], app_id)
        if "marker" in step.get("system", {}):
            _bind_locator(step["system"]["marker"], app_id)
        for assertion in step.get("assertions", []):
            _bind_locator(assertion["locator"], app_id)
        if step["type"] in {"activate_app", "terminate_app"}:
            step["appId"] = app_id
    for assertions in getattr(bound, "workbook_assertions", {}).values():
        for assertion in assertions:
            _bind_locator(assertion["locator"], app_id)
    return bound


def load_scenarios(paths, platform):
    """Load one shared scenario set and validate report paths before contacting Appium."""
    scenarios = []
    names = {"run-summary.json"}
    asset_names = set()
    for path in paths:
        scenario = read_scenario(path)
        validate_review(scenario)
        name = scenario["name"]
        if not _PATH_COMPONENT.fullmatch(name) or name.endswith(".") or name.casefold() in names:
            raise ValueError(f"Invalid or duplicate scenario name: {name!r}")
        names.add(name.casefold())
        if platform not in scenario.get("platforms", [platform]):
            raise ValueError(f"Scenario {name!r} does not apply to {platform}")

        steps = [
            step for step in scenario["steps"]
            if not step.get("platforms") or platform in step["platforms"]
        ]
        has_checkpoint = False
        for step in steps:
            if step["type"] == "checkpoint":
                checkpoint = step["id"]
                asset_name = f"{name}__{checkpoint}".casefold()
                if (not _PATH_COMPONENT.fullmatch(checkpoint) or checkpoint.endswith(".")
                        or asset_name in asset_names):
                    raise ValueError(f"Invalid or duplicate checkpoint in {name!r}: {checkpoint!r}")
                has_checkpoint = True
                asset_names.add(asset_name)
            if step["type"] in {"activate_app", "terminate_app"} and step.get("appId") != _APP_ID_TOKEN:
                raise ValueError(f"Use ${{APP_ID}} for appId in scenario {name!r}")
        if not has_checkpoint:
            raise ValueError(f"Scenario {name!r} needs a checkpoint for {platform}")

        if "screenMap" not in scenario:
            scenario = copy(scenario)
            scenario["steps"] = steps
        scenarios.append(scenario)
    return scenarios


def _run_target(driver, server, runtime, platform, app_id, scenarios, output):
    summary = [
        run_scenario(
            server, runtime, platform, _bind_app(scenario, app_id), output,
            session=driver, installed_app_id=app_id,
        )
        for scenario in scenarios
    ]
    write_json(output / "run-summary.json", summary)


def _close_session(driver):
    """Return a redacted cleanup error without overriding execution evidence."""
    try:
        driver.quit()
    except Exception as exc:
        return f"appium_session_cleanup_failed: {type(exc).__name__}"
    return None


def run_preinstalled_target(server, runtime, platform, app_id, scenarios, output, *, inspect_session=None):
    """Run preinstalled scenarios and return any session cleanup error."""
    driver = webdriver.Remote(server, options=_options(runtime, platform))
    try:
        if inspect_session:
            inspect_session(driver)
        _run_target(driver, server, runtime, platform, app_id, scenarios, output)
    finally:
        cleanup_error = _close_session(driver)
    return cleanup_error


def run_pair(server_url, runtime, platform, app_ids, scenarios, output):
    """Verify both installs, compare them sequentially, and retain one summary per phase."""
    baseline_id, candidate_id = app_ids
    driver = webdriver.Remote(server_url, options=_options(runtime, platform))
    try:
        for role, app_id in zip(("baseline", "candidate"), app_ids):
            if not driver.is_app_installed(app_id):
                raise RuntimeError(f"The {role} app {app_id!r} is not installed on the selected device")
        capabilities = driver.capabilities
        device_details, app_details = installed_details(driver, server_url, platform, runtime["udid"], app_ids)
        comparison = {
            "mode": "same-device-installed-apps",
            "platform": platform,
            "osVersion": capabilities.get("platformVersion") or capabilities.get("appium:platformVersion"),
            "baselineAppId": baseline_id,
            "candidateAppId": candidate_id,
            "statePreparation": "relaunch-preserves-app-data",
            "deviceDetails": device_details,
            "appDetails": {
                role: app_details.get(app_id, {}) for role, app_id in zip(("baseline", "candidate"), app_ids)
            },
        }
        for role, app_id in zip(("baseline", "candidate"), app_ids):
            print(f"[installed] Running {role} scenarios on {app_id} ...")
            _run_target(driver, server_url, runtime, platform, app_id, scenarios, output / role)
    finally:
        cleanup_error = _close_session(driver)
    if cleanup_error:
        comparison["sessionCleanupError"] = cleanup_error
    return comparison


def comparison_config(config, platform, app_ids):
    """Compare native text and ignore the expected Android resource namespace prefix."""
    cfg = dict(config)
    attributes = cfg.get("hierarchyAttributes", DEFAULT_HIERARCHY_ATTRIBUTES)
    cfg["hierarchyAttributes"] = list(dict.fromkeys([*attributes, "text", "value"]))
    if platform == "android":
        packages = "|".join(map(re.escape, dict.fromkeys(app_ids)))
        pattern = rf"^(?:{packages})(?=:id/)"
        cfg["resourceIdNamespacePattern"] = pattern
    return cfg
