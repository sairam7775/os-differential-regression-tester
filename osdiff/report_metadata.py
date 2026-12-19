"""Collect optional, read-only app and target facts for test reports."""

from __future__ import annotations

import plistlib
import re
from pathlib import Path
from urllib.parse import urlparse

from osdiff import devices


def android_sdk_details(package_dump):
    fields = {"compileSdk": "compileSdkVersion", "targetSdk": "targetSdk", "minimumSdk": "minSdk"}
    return {
        name: match.group(1)
        for name, field in fields.items()
        if (match := re.search(rf"\b{field}=(\d+)", package_dump))
    }


def bundle_details(info):
    return {
        name: info[key]
        for name, key in {
            "appId": "CFBundleIdentifier",
            "appVersion": "CFBundleShortVersionString",
            "appBuild": "CFBundleVersion",
            "compileSdk": "DTSDKName",
            "minimumSdk": "MinimumOSVersion",
        }.items()
        if info.get(key)
    }


def _run_optional(command):
    try:
        return devices._run(command, timeout=8)
    except (OSError, RuntimeError):
        return ""


def _bundle_on_disk(directory):
    try:
        with (Path(directory) / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    if not isinstance(info, dict):
        return {}
    details = bundle_details(info)
    binary = Path(directory) / Path(str(info.get("CFBundleExecutable", ""))).name
    if not details.get("compileSdk") and binary.is_file():
        build = _run_optional(["xcrun", "vtool", "-show-build", str(binary)])
        sdk = re.search(r"^\s*sdk\s+(\d+(?:\.\d+)+)\s*$", build, re.MULTILINE)
        if sdk:
            details["compileSdk"] = sdk.group(1)
    return details


def binary_details(platform, app_path):
    """Read the supplied virtual test artifact when the appropriate SDK tools are installed."""
    if platform == "ios":
        return _bundle_on_disk(app_path)
    aapt = devices.android_build_tool("aapt") or devices.android_build_tool("aapt2")
    if not aapt:
        return {}
    output = _run_optional([aapt, "dump", "badging", str(app_path)])
    fields = {
        "appId": r"^package: name='([^']+)'",
        "appVersion": r"\bversionName='([^']+)'",
        "appBuild": r"\bversionCode='([^']+)'",
        "compileSdk": r"\bcompileSdkVersion='([^']+)'",
        "targetSdk": r"^targetSdkVersion:'([^']+)'",
        "minimumSdk": r"^sdkVersion:'([^']+)'",
    }
    return {
        key: match.group(1) for key, pattern in fields.items()
        if (match := re.search(pattern, output, re.MULTILINE))
    }


def virtual_device_details(platform, info, model):
    details = {"model": model}
    if platform == "ios":
        details["osVersion"] = info.get("runtimeVersion")
    else:
        details["apiLevel"] = info.get("actualApiLevel")
        details["osVersion"] = info.get("osVersion")
    for field in ("securityPatch", "buildFingerprint"):
        if info.get(field):
            details[field] = info[field]
    return details


def installed_details(driver, server, platform, device_id, app_ids):
    """Read only selected app facts and public model/OS fields when the device exposes them."""
    from osdiff import market

    local = urlparse(server).hostname in {"localhost", "127.0.0.1", "::1"}
    if platform == "android":
        adb = devices.adb_path() if local else None
        if not adb:
            return {}, {}
        command = [adb, "-s", device_id, "shell"]
        device = {
            key: value for key, prop in {
                "model": "ro.product.model", "apiLevel": "ro.build.version.sdk",
                "securityPatch": "ro.build.version.security_patch",
            }.items() if (value := _run_optional([*command, "getprop", prop]))
        }
        apps = {}
        for app_id in app_ids:
            dump = _run_optional([*command, "dumpsys", "package", app_id])
            version, build = market._extract_android_version(dump)
            apps[app_id] = {"appVersion": version, "appBuild": build, **android_sdk_details(dump)}
        return device, apps

    device = {}
    try:
        info = driver.execute_script("mobile: deviceInfo", {}) or {}
        info = market.ios_info(info)
        model = info.get("productType") or info.get("ProductType") or info.get("model")
        for key, value in (("buildFingerprint", info.get("BuildVersion") or info.get("buildVersion")),
                           ("osVersion", info.get("ProductVersion") or info.get("productVersion")),
                           ("locale", info.get("locale"))):
            if value:
                device[key] = value
        if model:
            device["model"] = model
    except Exception:
        pass

    apps = {}
    if local and devices.which("xcrun"):
        for app_id in app_ids:
            container = _run_optional(["xcrun", "simctl", "get_app_container", device_id, app_id, "app"])
            if container and (facts := _bundle_on_disk(container)):
                apps[app_id] = facts
    if len(apps) < len(app_ids):
        try:
            raw = driver.execute_script("mobile: listApps", {
                "applicationType": "User",
                "returnAttributes": ["CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion",
                                     "DTSDKName", "MinimumOSVersion"],
            })
            for app in market._normalize_ios_apps(raw):
                app_id = app.get("CFBundleIdentifier")
                if app_id in app_ids and app_id not in apps:
                    apps[app_id] = bundle_details(app)
        except Exception:
            pass
    return device, apps
