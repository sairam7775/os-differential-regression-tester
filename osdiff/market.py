"""Probe preinstalled physical-device apps and gate market-build comparisons.

Android origin uses package-manager metadata; iOS origin is operator attestation.
Exact marketing version and build must match before and after capture. Market runtimes
omit the Appium app capability so the normal path preserves the installed binary.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import subprocess
from pathlib import Path

from osdiff import devices as device_tools
from osdiff.fsutil import private_dir, write_json
from osdiff.report_metadata import android_sdk_details, bundle_details


def _run(cmd, timeout=30, check=True):
    """Run a bounded physical-device probe; checked errors include command/output detail."""
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Command timed out after {timeout}s: {' '.join(cmd)}") from exc
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


def _adb(serial, *args, timeout=30, check=True):
    """Target exactly one serial using the shared local ADB lookup."""
    adb = device_tools.adb_path() or "adb"
    return _run([adb, "-s", serial, *args], timeout=timeout, check=check)


def list_android_devices():
    """Parse authorized adb devices -l entries; callers still need to reject emulators."""
    adb = device_tools.adb_path() or "adb"
    out = _run([adb, "devices", "-l"], check=False)
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        meta = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                meta[k] = v
        devices.append({"serial": parts[0], **meta})
    return devices


def _android_is_emulator(serial):
    """Check emulator serial prefix and ro.kernel.qemu before physical-device market testing."""
    return serial.startswith("emulator-") or _adb(serial, "shell", "getprop", "ro.kernel.qemu", check=False).strip() == "1"


def _android_package_installed(serial, package_id):
    """Check pm path without installing, upgrading, or downgrading the target package."""
    return bool(_adb(serial, "shell", "pm", "path", package_id, check=False).strip())


def _android_pkg_dump(serial, package_id):
    """Read package-manager metadata for version/build extraction without modifying the app."""
    return _adb(serial, "shell", "dumpsys", "package", package_id, timeout=45, check=False)


def _extract_android_version(dump):
    """Return marketing versionName and numeric versionCode strings, or None when unavailable."""
    version_name = None
    version_code = None
    m = re.search(r"\bversionName=([^\s]+)", dump)
    if m:
        version_name = m.group(1)
    m = re.search(r"\bversionCode=(\d+)", dump)
    if m:
        version_code = m.group(1)
    return version_name, version_code


def _android_installer(serial, package_id):
    """Prefer installer-source metadata and fall back to pm list packages -i.
    
    This is metadata-based provenance, not cryptographic verification of a store
    receipt. The first available source label is used by the current parser."""
    raw = _adb(serial, "shell", "cmd", "package", "get-install-source", package_id, check=False)
    candidates = []
    for label in (
        "Installer package name", "Installing package name",
        "Initiating package name", "Originating package name",
    ):
        m = re.search(rf"{re.escape(label)}:\s*([^\s]+)", raw, re.I)
        if m and m.group(1).lower() != "null":
            candidates.append(m.group(1))
    if not candidates:
        fallback = _adb(serial, "shell", "pm", "list", "packages", "-i", package_id, check=False)
        m = re.search(r"installer=([^\s]+)", fallback)
        if m and m.group(1).lower() != "null":
            candidates.append(m.group(1))
    return candidates[0] if candidates else None, raw


def _android_launch_activity(serial, package_id):
    """Resolve a package launch component without launching or replacing its installed binary."""
    raw = _adb(serial, "shell", "cmd", "package", "resolve-activity", "--brief", package_id, check=False)
    for line in reversed([x.strip() for x in raw.splitlines() if x.strip()]):
        if "/" in line and package_id in line:
            return line.split("/", 1)[1]
    return None


def _android_orientation(serial):
    """Extract SurfaceOrientation when input-service diagnostics expose it."""
    raw = _adb(serial, "shell", "dumpsys", "input", check=False)
    m = re.search(r"SurfaceOrientation:\s*(\d+)", raw)
    return m.group(1) if m else None


def _android_environment(serial):
    """Collect comparable locale/timezone/font/display facts, preserving unavailable values."""
    locale = _adb(serial, "shell", "getprop", "persist.sys.locale", check=False).strip()
    if not locale:
        locale = _adb(serial, "shell", "getprop", "ro.product.locale", check=False).strip()
    return {
        "locale": locale or None,
        "timezone": _adb(serial, "shell", "getprop", "persist.sys.timezone", check=False).strip() or None,
        "fontScale": _adb(serial, "shell", "settings", "get", "system", "font_scale", check=False).strip() or None,
        "orientation": _android_orientation(serial),
        "uiMode": _adb(serial, "shell", "cmd", "uimode", "night", check=False).strip() or None,
        "screenSize": _adb(serial, "shell", "wm", "size", check=False).strip() or None,
        "screenDensity": _adb(serial, "shell", "wm", "density", check=False).strip() or None,
    }


def probe_android_market_device(serial, package_id, allowed_installers=None, app_activity=None):
    """Verify authorization/physical target and return installed app, OS, origin, and environment facts.
    
    All operations inspect the specified serial. Missing version/build fails pair
    validation; OS identity missingness still needs stricter checks."""
    allowed_installers = list(allowed_installers or ["com.android.vending"])
    connected = {d["serial"]: d for d in list_android_devices()}
    if serial not in connected:
        raise RuntimeError(f"Android device {serial!r} is not connected/authorized in adb.")
    if _android_is_emulator(serial):
        raise RuntimeError(f"{serial} is an emulator. market-run requires a physical Android device.")
    if not _android_package_installed(serial, package_id):
        raise RuntimeError(f"{package_id} is not installed on Android device {serial}.")

    dump = _android_pkg_dump(serial, package_id)
    version_name, version_code = _extract_android_version(dump)
    installer, installer_raw = _android_installer(serial, package_id)
    resolved_activity = app_activity or _android_launch_activity(serial, package_id)
    if not resolved_activity:
        raise RuntimeError("Unable to resolve Android launch activity. Supply --app-activity explicitly.")

    manufacturer = _adb(serial, "shell", "getprop", "ro.product.manufacturer", check=False)
    model = _adb(serial, "shell", "getprop", "ro.product.model", check=False)
    device = _adb(serial, "shell", "getprop", "ro.product.device", check=False)
    os_release = _adb(serial, "shell", "getprop", "ro.build.version.release", check=False)
    api_level = _adb(serial, "shell", "getprop", "ro.build.version.sdk", check=False)
    build_fp = _adb(serial, "shell", "getprop", "ro.build.fingerprint", check=False)
    security_patch = _adb(serial, "shell", "getprop", "ro.build.version.security_patch", check=False)
    environment = _android_environment(serial)

    return {
        "platform": "android", "physicalDevice": True, "deviceId": serial,
        "manufacturer": manufacturer, "model": model, "modelVerified": bool(model),
        "deviceName": device or model or "Android",
        "osVersion": os_release, "apiLevel": api_level,
        "securityPatch": security_patch or None, "buildFingerprint": build_fp or None,
        "screenSize": environment.get("screenSize"), "environment": environment,
        "appId": package_id, "appVersion": version_name, "appBuild": version_code,
        **android_sdk_details(dump),
        "appActivity": resolved_activity, "installerPackage": installer,
        "allowedInstallers": allowed_installers,
        "marketOriginVerified": installer in allowed_installers,
        "marketOriginMethod": "Android package-manager installer metadata",
        "marketOriginRaw": installer_raw, "toolInstalledApp": False,
    }


def _normalize_ios_apps(raw):
    """Normalize supported listApps response shapes to a list of bundle attribute dictionaries."""
    if isinstance(raw, dict):
        if "applications" in raw and isinstance(raw["applications"], list):
            return raw["applications"]
        if raw and all(isinstance(v, dict) for v in raw.values()):
            out = []
            for bundle, attrs in raw.items():
                item = dict(attrs)
                item.setdefault("CFBundleIdentifier", bundle)
                out.append(item)
            return out
    if isinstance(raw, list):
        return raw
    return []


def probe_ios_market_device(server_url, udid, bundle_id, app_store_confirmed=False):
    """Use a temporary XCUITest session to inspect one preinstalled physical-device app.
    
    The session is always quit after successful creation. Store origin uses operator attestation."""
    if platform.system() != "Darwin":
        raise RuntimeError("iOS real-device market testing requires macOS with Xcode.")
    from appium import webdriver
    from osdiff.runner import _options

    runtime = {"udid": udid, "deviceName": "iPhone", "preinstalled": True, "noReset": True}
    driver = webdriver.Remote(server_url, options=_options(runtime, "ios"))
    try:
        return ios_market_facts(driver, udid, bundle_id, app_store_confirmed)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def ios_market_facts(driver, udid, bundle_id, app_store_confirmed):
    """Read market evidence from an existing caller-owned XCUITest session."""
    caps = dict(driver.capabilities or {})
    try:
        info = driver.execute_script("mobile: deviceInfo", {}) or {}
    except Exception:
        info = {}
    indicators = [caps.get("isSimulator"), caps.get("appium:isSimulator"),
                  info.get("simulator"), info.get("isSimulator")]
    if any(str(flag).lower() == "true" for flag in indicators):
        raise RuntimeError("The selected target is an iOS Simulator. Market mode requires a physical device.")
    physical = any(str(flag).lower() == "false" for flag in indicators)
    if not physical:
        try:
            inventory = json.loads(device_tools._run(["xcrun", "xcdevice", "list", "--timeout", "3"], timeout=7))
        except (RuntimeError, OSError, ValueError):
            inventory = []
        physical = isinstance(inventory, list) and any(
            isinstance(row, dict) and row.get("identifier") == udid
            and row.get("available") is True and row.get("simulator") is False
            and row.get("platform") == "com.apple.platform.iphoneos"
            for row in inventory
        )

    raw_apps = driver.execute_script(
        "mobile: listApps",
        {
            "applicationType": "User",
            "returnAttributes": [
                "CFBundleIdentifier", "CFBundleName", "CFBundleDisplayName",
                "CFBundleVersion", "CFBundleShortVersionString", "DTSDKName", "MinimumOSVersion",
            ],
        },
    )
    apps = _normalize_ios_apps(raw_apps)
    app = next((x for x in apps if x.get("CFBundleIdentifier") == bundle_id), None)
    if not app:
        raise RuntimeError(f"{bundle_id} is not installed on iOS device {udid}.")

    product_type = info.get("productType") or info.get("ProductType")
    documented_model = info.get("model") or info.get("Model")
    model = product_type or documented_model or caps.get("deviceName") or "iPhone"
    generic_model = str(model).strip().lower() in {"iphone", "ipad", "ios device", "unknown", ""}
    name = info.get("name") or info.get("deviceName") or info.get("DeviceName") or caps.get("deviceName") or model
    try:
        size = driver.get_window_size()
        screen_size = f"{size.get('width')}x{size.get('height')}"
    except Exception:
        screen_size = None
    environment = {
        "locale": info.get("locale") or caps.get("locale"),
        "timezone": info.get("timeZone") or info.get("timezone"),
        "appearance": info.get("appearance") or info.get("userInterfaceStyle"),
        "screenSize": screen_size,
    }
    return {
        "platform": "ios", "physicalDevice": True if physical else None, "deviceId": udid,
        "manufacturer": "Apple", "model": model, "modelVerified": not generic_model,
        "deviceName": name,
        "osVersion": str(caps.get("platformVersion") or info.get("productVersion") or info.get("ProductVersion") or "unknown"),
        "apiLevel": None,
        "securityPatch": None,
        "buildFingerprint": info.get("buildVersion") or info.get("BuildVersion"),
        "screenSize": screen_size, "environment": environment,
        "appId": bundle_id,
        "appVersion": app.get("CFBundleShortVersionString"),
        "appBuild": app.get("CFBundleVersion"),
        **bundle_details(app),
        "installerPackage": None,
        "marketOriginVerified": bool(app_store_confirmed),
        "marketOriginMethod": (
            "Operator App Store installation attestation; bundle/version/build verified "
            "from the preinstalled app via XCUITest"
        ),
        "marketOriginRaw": None, "toolInstalledApp": False,
    }


def _os_identity(device):
    """Form a version/API/patch/build tuple with a consistent marker for unknowns."""
    fields = ("osVersion", "apiLevel", "securityPatch", "buildFingerprint")
    values = [str(device.get(key) or "").strip() for key in fields]
    if device.get("platform") == "android":
        # Android fingerprints include brand/product/device before the OS build.
        # A different phone with the same release, build ID and increment is not a new OS.
        build = re.fullmatch(r"[^:/]+/[^:/]+/[^:/]+:([^:/]+/[^:/]+/[^:/]+):[^:/]+/[^:/]+", values[-1])
        values[-1] = build.group(1) if build else ""
    unknown = {"", "unknown", "unavailable", "n/a", "none", "null"}
    return tuple("" if value.lower() in unknown else value for value in values)


def _environment_differences(baseline, candidate):
    """Compare only environment fields exposed on both devices; unknown fields are skipped."""
    b = baseline.get("environment") or {}
    c = candidate.get("environment") or {}
    differences = []
    for key in sorted(set(b) | set(c)):
        bv, cv = b.get(key), c.get(key)
        if bv in (None, "") or cv in (None, ""):
            continue
        if str(bv) != str(cv):
            differences.append({"key": key, "baseline": bv, "candidate": cv})
    return differences


def validate_market_pair(baseline, candidate, require_same_model=False, require_matching_environment=True):
    """Return gate validity, error labels, warnings, and app/model/environment comparison evidence.
    
    Version and build matching is mandatory. Model/environment policies can be
    configured. Require a verified difference in a field known on both targets."""
    errors, warnings = [], []
    if baseline.get("deviceId") == candidate.get("deviceId"):
        errors.append("baseline_and_candidate_device_ids_must_differ")
    if baseline.get("platform") != candidate.get("platform"):
        errors.append("platform_mismatch")
    if baseline.get("appId") != candidate.get("appId"):
        errors.append("app_id_mismatch")
    for role, device in (("baseline", baseline), ("candidate", candidate)):
        if device.get("physicalDevice") is not True:
            errors.append(f"{role}_physical_device_unverified")

    bver, cver = baseline.get("appVersion"), candidate.get("appVersion")
    bbuild, cbuild = baseline.get("appBuild"), candidate.get("appBuild")
    if not bver or not cver:
        errors.append("app_version_unavailable")
    elif bver != cver:
        errors.append("app_version_mismatch")
    if not bbuild or not cbuild:
        errors.append("app_build_unavailable")
    elif str(bbuild) != str(cbuild):
        errors.append("app_build_mismatch")

    baseline_os = _os_identity(baseline)
    candidate_os = _os_identity(candidate)
    if not any(old and new and old != new for old, new in zip(baseline_os, candidate_os)):
        errors.append("os_identity_must_differ")
    if not baseline.get("marketOriginVerified"):
        errors.append("baseline_market_origin_not_verified")
    if not candidate.get("marketOriginVerified"):
        errors.append("candidate_market_origin_not_verified")

    same_model = (
        str(baseline.get("manufacturer", "")).lower() == str(candidate.get("manufacturer", "")).lower()
        and str(baseline.get("model", "")).lower() == str(candidate.get("model", "")).lower()
    )
    models_verified = bool(baseline.get("modelVerified", True) and candidate.get("modelVerified", True))
    if not models_verified:
        if require_same_model:
            errors.append("hardware_model_unverified")
        else:
            warnings.append("Hardware model could not be verified precisely on one or both devices.")
    elif not same_model:
        if require_same_model:
            errors.append("hardware_model_mismatch")
        else:
            warnings.append("Hardware models differ; UI/performance differences may be caused by hardware as well as OS.")

    environment_differences = _environment_differences(baseline, candidate)
    if environment_differences:
        if require_matching_environment:
            errors.extend(f"environment_mismatch:{item['key']}" for item in environment_differences)
        else:
            warnings.append("Device environment differs: " + ", ".join(item["key"] for item in environment_differences))

    same_app = bool(bver and cver and bbuild and cbuild and bver == cver and str(bbuild) == str(cbuild))
    return {
        "valid": not errors, "errors": errors, "warnings": warnings,
        "sameHardwareModel": same_model and models_verified,
        "sameAppVersionAndBuild": same_app,
        "environmentDifferences": environment_differences,
        "baselineOsIdentity": baseline_os,
        "candidateOsIdentity": candidate_os,
    }


def market_capture_identity(before, after):
    """Verify that a captured target retained its approved installed build and OS."""
    verified = (
        after.get("physicalDevice") is True and after.get("marketOriginVerified") is True
        and all(before.get(key) and str(before[key]) == str(after.get(key))
                for key in ("deviceId", "appId", "appVersion", "appBuild"))
        and _os_identity(before) == _os_identity(after)
    )
    return {"verified": bool(verified), "appVersion": after.get("appVersion"), "appBuild": after.get("appBuild")}


def market_runtime(device, platform_name, *, reset_strategy=None, reset_command=None):
    """Build a preinstalled target runtime without an app binary and choose its reset strategy.
    
    Android defaults to data clear; real iOS defaults to non-deterministic relaunch.
    An operator reset command overrides the chosen strategy."""
    runtime = {
        "udid": device["deviceId"],
        "deviceName": device.get("deviceName") or device.get("model") or platform_name,
        "appPath": None, "preinstalled": True, "noReset": True,
        "checkpointSettleSeconds": 0.25,
    }
    if platform_name == "android":
        runtime.update(
            appPackage=device["appId"], appActivity=device.get("appActivity"),
            autoGrantPermissions=False,
            adbPath=device_tools.adb_path(),
            resetStrategy=reset_strategy or "android_clear_data",
        )
    else:
        runtime.update(
            bundleId=device["appId"],
            resetStrategy=reset_strategy or "relaunch",
        )
    if reset_command:
        runtime["resetStrategy"] = "reset_command"
        runtime["resetCommand"] = list(reset_command)
    return runtime


def _sanitized_device(device):
    """Mask/hash the primary device ID and drop raw installer output for persisted provenance.
    
    This does not sanitize exceptions, traces, or arbitrary metadata elsewhere."""
    item = dict(device)
    device_id = str(item.pop("deviceId", "") or "")
    if device_id:
        item["deviceIdMasked"] = (device_id[:4] + "…" + device_id[-4:]) if len(device_id) > 10 else "<redacted>"
        item["deviceIdSha256"] = hashlib.sha256(device_id.encode("utf-8")).hexdigest()
    item.pop("marketOriginRaw", None)
    return item


def write_provenance(path, baseline, candidate, validation):
    """Persist sanitized baseline/candidate facts and validation under the real-device market mode."""
    data = {
        "mode": "real-device-market-build", "toolInstalledApp": False,
        "baseline": _sanitized_device(baseline),
        "candidate": _sanitized_device(candidate),
        "validation": validation,
    }
    target = Path(path)
    private_dir(target.parent)
    write_json(target, data)
    return data
