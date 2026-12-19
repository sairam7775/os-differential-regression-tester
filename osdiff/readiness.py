"""Read-only setup probes and launch checks for dashboard comparisons."""

from __future__ import annotations

import json
import platform
import re
import shlex
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from osdiff import devices, market

APP_ID = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+")
PREFIX = "Readiness: "


class Blocked(RuntimeError):
    """A setup failure with a message safe to show in the dashboard."""

    def __init__(self, check, message):
        super().__init__(message)
        self.check = check


def emit(status, check, message):
    print(PREFIX + json.dumps({"status": status, "check": check, "message": message}), flush=True)


def _command(arguments, timeout=20):
    try:
        result = subprocess.run(arguments, text=True, capture_output=True, timeout=timeout)
        return result.returncode == 0, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return False, "", "timed out"
    except OSError:
        return False, "", "tool unavailable"


def _server_ready(server):
    try:
        from urllib.parse import urlsplit
        url = urlsplit(server)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment:
            return False
        with urlopen(server.rstrip("/") + "/status", timeout=4) as response:
            if response.status != 200:
                return False
            return json.load(response).get("value", {}).get("ready") is True
    except (AttributeError, OSError, ValueError):
        return False


def _ios_error(detail, *, automation=False):
    error = detail.lower()
    if any(word in error for word in ("device is locked", "device was locked", "passcode", "unlock")):
        return "Unlock the iPhone, keep it connected, and retry."
    if "developer mode" in error:
        return "Enable Developer Mode on the authorized iPhone and retry."
    if any(word in error for word in ("disconnected", "connection lost", "no device", "device not found", "offline")):
        return "The iPhone disconnected. Reconnect it, unlock it and check Xcode."
    if "untrusted" in error or "trust this computer" in error:
        return "Check device trust in Xcode and on the iPhone."
    if "timed out" in error or "timeout" in error:
        return "The iPhone did not respond in time. Keep it unlocked and connected, then retry."
    if automation and any(word in error for word in (
        "development team", "signing", "provisioning", "code signature", "certificate",
    )):
        return "Appium could not start WebDriverAgent. Check its signing team and provisioning on this iPhone."
    if automation and ("xcodebuild" in error or "webdriveragent" in error):
        return ("WebDriverAgent build or launch failed. Check the Xcode build log for the "
                "specific cause, including runtime availability and signing settings.")
    if any(word in error for word in (
        "invalid code signature", "inadequate entitlements", "explicitly trusted", "untrusted",
    )):
        return "iOS rejected the app launch. Check the app’s signing, entitlements, or profile trust on the iPhone."
    if automation:
        return "Appium could not verify the iOS session. Check the XCUITest driver, device trust, and WebDriverAgent."
    return "Xcode could not complete the iOS operation. Check that the device is available, unlocked, and trusted."


def _xcode(device_id, arguments, *, positional=()):
    with TemporaryDirectory(prefix="osdiff-readiness-xcode-") as directory:
        output = Path(directory) / "result.json"
        ok, stdout, stderr = _command([
            "xcrun", "devicectl", "device", *arguments, "--device", device_id,
            "--quiet", "--timeout", "15", "--json-output", str(output), *positional,
        ])
        try:
            response = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            response = {}
        return ok, response.get("result", {}), " ".join([stdout, stderr, json.dumps(response.get("error", {}))])


def _simulators():
    ok, output, _ = _command(["xcrun", "simctl", "list", "devices", "-j"])
    if ok:
        try:
            data = json.loads(output)
            return {device["udid"]: device.get("state")
                    for group in data["devices"].values() for device in group}
        except (TypeError, KeyError, ValueError):
            pass
    raise Blocked("Device access", "Xcode could not read the simulator inventory. Check simctl and retry.")


def _ios_apps(label, device_id, app_ids, simulator, market_mode):
    if simulator is not None:
        if market_mode:
            raise Blocked(label, "Select a physical iPhone for the store-build comparison.")
        if simulator != "Booted":
            raise Blocked(label, "Boot the selected iOS Simulator and retry.")
        emit("PASS", label, "The selected iOS Simulator is booted.")
        for app in app_ids:
            ok, _, _ = _command(["xcrun", "simctl", "get_app_container", device_id, app, "app"])
            if not ok:
                raise Blocked(f"{label} · Installation", f"{app} is missing. Install the Simulator build on this device.")
            emit("PASS", f"{label} · Installation", f"{app} is installed.")
            ok, _, detail = _command(["xcrun", "simctl", "launch", device_id, app])
            if not ok:
                raise Blocked(f"{label} · App launch", _ios_error(detail))
            emit("PASS", f"{label} · App launch", f"{app} opened on the Simulator.")
        return

    for app in app_ids:
        ok, data, detail = _xcode(device_id, ["info", "apps", "--include-default-apps", "--bundle-id", app])
        if not ok:
            raise Blocked(label, _ios_error(detail))
        emit("PASS", label, "Xcode can access the selected iPhone.")
        if not any(row.get("bundleIdentifier") == app for row in data.get("apps", [])):
            raise Blocked(f"{label} · Installation", f"{app} is missing. Install the intended App Store or approved test build.")
        emit("PASS", f"{label} · Installation", f"{app} is installed.")
        # devicectl passes everything after the bundle ID to the app.
        ok, _, detail = _xcode(device_id, ["process", "launch"], positional=(app,))
        if not ok:
            raise Blocked(f"{label} · App launch", _ios_error(detail))
        emit("PASS", f"{label} · App launch", f"{app} opened on the iPhone.")


def _android_apps(label, device_id, app_ids):
    adb = devices.adb_path()
    if not adb:
        raise Blocked(label, "Install Android platform-tools so ADB can reach the device.")
    command = [adb, "-s", device_id]
    ok, output, _ = _command([*command, "get-state"])
    if not ok or output.strip() != "device":
        raise Blocked(label, "Reconnect the device and authorize USB debugging, or boot the emulator.")
    emit("PASS", label, "ADB can access the selected Android device.")
    for app in app_ids:
        ok, output, _ = _command([*command, "shell", "pm", "path", app])
        if not ok or not any(line.startswith("package:") for line in output.splitlines()):
            raise Blocked(f"{label} · Installation",
                          f"{app} is missing. Open Google Play, sign in if prompted, and install it on this device.")
        emit("PASS", f"{label} · Installation", f"{app} is installed.")
        ok, resolved, _ = _command([
            *command, "shell", "cmd", "package", "resolve-activity", "--brief",
            "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", app,
        ])
        component = resolved.splitlines()[-1].strip() if ok and resolved.strip() else ""
        if not re.fullmatch(re.escape(app) + r"/[A-Za-z0-9_.$]+", component):
            raise Blocked(f"{label} · App launch", f"Android could not resolve the launcher for {app}. Open it manually to check the installation.")
        ok, output, _ = _command([
            *command, "shell", "am", "start", "-W", "-n", shlex.quote(component),
        ])
        if not ok or "Status: ok" not in output:
            raise Blocked(f"{label} · App launch", f"Android could not open {app}. Unlock the device and try opening the app manually.")
        emit("PASS", f"{label} · App launch", f"{app} opened on Android.")


def _appium_probe(server, system, label, device_id, app_ids, store_facts):
    from appium import webdriver
    from osdiff.runner import _launch_installed, _options

    opts = _options({"udid": device_id, "preinstalled": True, "noReset": True,
                     "autoGrantPermissions": False}, system)
    driver = None
    check = f"{label} · Appium session"
    try:
        driver = webdriver.Remote(server, options=opts)
        for app in app_ids:
            if not driver.is_app_installed(app):
                raise Blocked(check, f"Appium could not see {app} on the selected device. Refresh devices and retry.")
            if driver.query_app_state(app) != 4:
                _launch_installed(driver, system, app)
            if driver.query_app_state(app) != 4:
                raise Blocked(check, f"Appium could not verify {app} in the foreground. Unlock the device and retry.")
        emit("PASS", check, "Appium verified the app in the foreground.")
        if store_facts:
            check = f"{label} · Store build"
            return market.ios_market_facts(driver, device_id, app_ids[0], True)
    except Blocked:
        raise
    except Exception as exc:
        if system == "ios":
            raise Blocked(check, _ios_error(str(exc), automation=check.endswith("Appium session"))) from exc
        raise Blocked(check, "Appium could not verify the Android session. Check UiAutomator2 and USB debugging.") from exc
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def _installed_targets(args):
    app_ids = args.app_id or []
    if not app_ids or any(not APP_ID.fullmatch(app) for app in app_ids):
        raise Blocked("App selection", "Enter a valid package or bundle ID for each app.")
    if args.mode in {"compare-installed", "compare-design"}:
        if args.mode == "compare-design" and len(app_ids) != 1:
            raise Blocked("App selection", "Choose one installed app for the design comparison.")
        if not args.device:
            raise Blocked("Device selection", "Choose a device with the app installed.")
        return [("Selected device", args.device, tuple(dict.fromkeys(app_ids)))]
    if (len(app_ids) != 1 or not args.baseline_device or not args.candidate_device
            or args.baseline_device == args.candidate_device):
        raise Blocked("Device selection", "Select two distinct physical devices and one store app.")
    if args.platform == "ios" and not args.ios_app_store_confirmed:
        raise Blocked("Store origin", "Confirm that both devices use the App Store build.")
    return [("Baseline device", args.baseline_device, app_ids), ("Candidate device", args.candidate_device, app_ids)]


def _virtual_inputs(args, cfg, resolve_path):
    block = cfg.get(args.platform, {})
    if not block.get("appPath"):
        raise Blocked("App artifact", "Select a local APK or Simulator .app.")
    binary = Path(resolve_path(cfg, block["appPath"]))
    if args.platform == "android":
        if binary.suffix.lower() != ".apk" or not binary.is_file():
            raise Blocked("App artifact", "Select an existing local APK.")
        if not all((devices.adb_path(), devices.emulator_path(), devices.sdk_tool("avdmanager"))):
            raise Blocked("Virtual device tools", "Install local ADB, the Android emulator, and Android SDK command-line tools.")
        available = {image["version"] for image in devices.android_system_images()
                     if image["tag"] == block.get("imageTag", "google_apis") and image["abi"] == block.get("abi", "x86_64")}
        key = "apiLevel"
    else:
        if platform.system() != "Darwin" or not binary.is_dir() or binary.suffix.lower() != ".app":
            raise Blocked("App artifact", "Use a local iOS Simulator .app on a Mac with Xcode.")
        available = {str(runtime.get("version")) for runtime in devices.ios_runtimes()
                     if ".iOS-" in runtime.get("identifier", "")}
        key = "runtimeVersion"
    selected = {str(block.get(role, {}).get(key)) for role in ("baseline", "candidate")}
    if len(selected) != 2 or not selected <= available:
        raise Blocked("OS selection", "Select two distinct, locally installed OS versions for this virtual device.")
    emit("PASS", "App artifact and OS selection", "The local app artifact and both virtual OS versions are available.")


def _market_pair(cfg, facts):
    policy = cfg.get("marketMode", {})
    result = market.validate_market_pair(
        *facts, require_same_model=bool(policy.get("requireSameHardwareModel", False)),
        require_matching_environment=bool(policy.get("requireMatchingEnvironment", True)),
    )
    if not result["valid"]:
        errors = result["errors"]
        if any(code.startswith(("app_version_", "app_build_")) for code in errors):
            message = "Both phones need a verified, identical app version and build."
        elif "os_identity_must_differ" in errors:
            message = "The selected phones need a verified OS release, API, build, or patch difference."
        elif any(code.endswith("market_origin_not_verified") for code in errors):
            message = "Verify the store installation on both phones before starting the comparison."
        else:
            message = "The selected devices do not satisfy the configured market comparison policy."
        raise Blocked("App build and OS difference", message)
    emit("PASS", "App build and OS difference", "The app version and build match. A difference in OS identity was verified.")


def check(args, cfg, *, resolve_path, start_appium, stop_appium, driver_check):
    """Emit readiness evidence and return a setup exit code without creating a run report."""
    system = args.platform
    try:
        facts = []
        targets = []
        if args.mode == "run":
            _virtual_inputs(args, cfg, resolve_path)
        else:
            targets = _installed_targets(args)
            if system == "ios" and platform.system() != "Darwin":
                raise Blocked("Device access", "iOS readiness requires macOS with Xcode.")
            simulators = _simulators() if system == "ios" else {}
            for label, device_id, app_ids in targets:
                if system == "ios":
                    _ios_apps(label, device_id, app_ids, simulators.get(device_id), args.mode == "market-run")
                else:
                    _android_apps(label, device_id, app_ids)
                    if args.mode == "market-run":
                        try:
                            facts.append(market.probe_android_market_device(
                                device_id, app_ids[0],
                                allowed_installers=cfg.get("marketMode", {}).get("androidAllowedInstallers"),
                            ))
                        except (OSError, RuntimeError) as exc:
                            raise Blocked(f"{label} · Store build", "Android could not verify the physical device and store app.") from exc
            if facts:
                _market_pair(cfg, facts)

        with TemporaryDirectory(prefix="osdiff-readiness-appium-") as directory:
            server = cfg.get("appium", {}).get("serverUrl", "http://127.0.0.1:4723")
            try:
                handle = start_appium(cfg, Path(directory))
            except (OSError, RuntimeError) as exc:
                raise Blocked("Appium server", "Appium could not start. Check the local setup and Appium port.") from exc
            try:
                if not _server_ready(server):
                    raise Blocked("Appium server", "The configured server did not report Appium ready. Check the server URL and service.")
                emit("PASS", "Appium server", "The configured Appium server reported ready.")
                if args.mode == "run":
                    if not handle.get("external") and not driver_check(system):
                        raise Blocked("Appium driver", "Install the platform’s local Appium driver and retry.")
                    emit("DEFERRED", "Virtual device session", "App launch and automation will be verified after the test provisions its virtual devices.")
                else:
                    verify_store = system == "ios" and args.mode == "market-run"
                    for label, device_id, app_ids in targets:
                        result = _appium_probe(server, system, label, device_id, app_ids, verify_store)
                        if verify_store:
                            facts.append(result)
                    if verify_store:
                        _market_pair(cfg, facts)
            finally:
                stop_appium(handle, cfg)
        if args.mode == "compare-installed" and len(set(args.app_id)) == 1:
            emit("DEFERRED", "Comparison scope", "This check covered one app. Enter two distinct app IDs and a scenario to start a comparison.")
    except Blocked as exc:
        emit("BLOCKED", exc.check, str(exc))
        return 1
    except (OSError, RuntimeError, ValueError):
        emit("BLOCKED", "Setup", "The local readiness check could not complete. Verify the platform tools, device connection, and settings.")
        return 1
    return 0
