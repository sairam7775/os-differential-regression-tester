"""Read launcher app identities and display names without installing or launching anything."""

from __future__ import annotations

import plistlib
import re
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from osdiff import devices
from osdiff.readiness import APP_ID, _xcode

_MAX_RESOURCE_BYTES = 16 * 1024 * 1024


def _inspect(args, *, input_data=None, timeout=10, check=True):
    try:
        result = subprocess.run(args, input=input_data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if check:
            raise ValueError("The device’s app list could not be read. Refresh devices and try again.") from exc
        return b""
    if result.returncode:
        if check:
            raise ValueError("The device’s app list could not be read. Unlock the device and check its connection.")
        return b""
    return result.stdout


def _command_text(args):
    return _inspect(args).decode("utf-8", errors="replace")


def _android_packages(adb):
    """Return launchable third-party packages and their base archive paths."""
    listing = _command_text([*adb, "shell", "pm", "list", "packages", "-3", "-f", "--user", "current"])
    launchers = _command_text([
        *adb, "shell", "cmd", "package", "query-activities", "--components",
        "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "--user", "current",
    ])
    launcher_ids = {line.strip().partition("/")[0] for line in launchers.splitlines() if "/" in line}
    paths = {}
    for line in listing.splitlines():
        source, separator, package = line.removeprefix("package:").rpartition("=")
        if separator and package in launcher_ids and APP_ID.fullmatch(package):
            paths[package] = source
    return paths


def _resource_entry(adb, apk_path, entry):
    # ADB executes this string on the device. Quote the package-manager path
    # and cap the stream, including when a resource table is unusually large.
    size = _MAX_RESOURCE_BYTES + 1
    command = f"unzip -p {shlex.quote(apk_path)} {shlex.quote(entry)} | head -c {size}"
    contents = _inspect([*adb, "exec-out", command], timeout=8, check=False)
    return contents if len(contents) < size else b""


def _android_label(adb, aapt2, apk_path):
    if not aapt2:
        return None
    manifest = _resource_entry(adb, apk_path, "AndroidManifest.xml")
    if not manifest:
        return None
    resources = _resource_entry(adb, apk_path, "resources.arsc")
    # AAPT2 can resolve labels from these two entries alone. Keep executable
    # contents, images, and all other data out of the temporary archive.
    with TemporaryDirectory(prefix="osdiff-app-label-") as directory:
        path = Path(directory) / "manifest.zip"
        with ZipFile(path, "w") as data:
            data.writestr("AndroidManifest.xml", manifest)
            if resources:
                data.writestr("resources.arsc", resources)
        badging = _inspect([aapt2, "dump", "badging", str(path)], timeout=6, check=False)
    match = re.search(r"^application-label:'(.+)'$", badging.decode("utf-8", errors="replace"), re.M)
    return match.group(1) if match else None


def _android_apps(device_id):
    executable = devices.adb_path()
    if not executable:
        raise ValueError("ADB is required to read installed Android apps.")
    adb = [executable, "-s", device_id]
    packages = _android_packages(adb)
    aapt2 = devices.android_build_tool("aapt2")

    def identify(entry):
        package, source = entry
        return {"id": package, "name": _android_label(adb, aapt2, source) or package}

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(identify, packages.items()))


def _ios_apps(device_id, virtual):
    if virtual:
        output = _inspect(["xcrun", "simctl", "listapps", device_id])
        xml = _inspect(["plutil", "-convert", "xml1", "-o", "-", "-"], input_data=output)
        try:
            records = plistlib.loads(xml)
        except (ValueError, plistlib.InvalidFileException) as exc:
            raise ValueError("Xcode did not return a readable Simulator app list.") from exc
        return [
            {"id": key, "name": row.get("CFBundleDisplayName") or row.get("CFBundleName") or key}
            for key, row in records.items() if row.get("ApplicationType") == "User" and APP_ID.fullmatch(key)
        ]

    ok, result, _ = _xcode(device_id, ["info", "apps", "--include-default-apps", "--include-removable-apps"])
    if not ok:
        raise ValueError("Xcode could not list the apps. Unlock the iPhone, check device trust, and try again.")
    return [
        {"id": bundle, "name": row.get("name") or bundle}
        for row in result.get("apps", [])
        if (bundle := row.get("bundleIdentifier")) and APP_ID.fullmatch(bundle)
    ]


def installed_apps(platform, target):
    """Sort by the device-provided label while retaining exact app IDs for duplicates."""
    rows = (_android_apps(target["id"]) if platform == "android"
            else _ios_apps(target["id"], target["virtual"]))
    distinct = {row["id"]: row for row in rows}
    return sorted(distinct.values(), key=lambda row: (row["name"].casefold(), row["id"]))
