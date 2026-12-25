"""Loopback-only dashboard for launching and following existing comparison commands."""

from __future__ import annotations

from contextlib import ExitStack, nullcontext
import copy
import json
import mimetypes
import os
import platform
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from osdiff import app_catalog, devices, file_picker
from osdiff.evidence import is_android_emulator
from osdiff.fsutil import redact_values, write_json
from osdiff.readiness import APP_ID as _APP_ID, PREFIX as _READINESS_PREFIX
from osdiff.screen_map import INPUT_PREFIX, scenario_digest, validate_review
from osdiff.mapped_workbook import export_workbook
from osdiff.scenario_file import SCENARIO_EXTENSIONS, read_scenario, validate_artifact_paths

_EVIDENCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_RUN_ID = re.compile(r"\d{8}-\d{6}-\d{6}-[0-9a-f]{8}(?:-[a-z-]+)?")
_MODES = {"compare-installed", "run", "market-run"}
_EXIT_STATUS = {0: "COMPLETE", 1: "ERROR", 2: "FAIL", 3: "INVALID", 130: "CANCELLED"}
_ASSETS = {"/": "dashboard.html", "/dashboard.html": "dashboard.html",
           "/dashboard/dashboard.css": "dashboard/dashboard.css",
           "/dashboard/mark.svg": "dashboard/mark.svg",
           "/dashboard/icons.svg": "dashboard/icons.svg",
           "/dashboard/dashboard.js": "dashboard/dashboard.js",
           "/docs/UI-Review-Guide.pdf": "docs/UI-Review-Guide.pdf",
           "/templates/figma-manifest.json": "docs/examples/figma-manifest.json",
           "/templates/ui_review_scenario.xlsx": "docs/templates/ui_review_scenario.xlsx",
           "/templates/mini_link_settings.xlsx": "scenarios/examples/mini_link_settings.xlsx"}


def _optional_command(arguments, timeout=7):
    try:
        return devices._run(arguments, timeout=timeout)
    except (RuntimeError, OSError):
        return ""


def _read_json(value, fallback):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return fallback


def _android_devices(connection_issues=None):
    adb = devices.adb_path()
    if not adb:
        if connection_issues is not None:
            connection_issues["diagnostic"] = "ADB is missing. Check the Android SDK location."
        return []
    found = []
    listing = _optional_command([adb, "devices"])
    if "List of devices attached" not in listing and connection_issues is not None:
        connection_issues["diagnostic"] = "ADB inventory failed or timed out. Check the SDK and refresh."
    for line in listing.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[1] != "device":
            if connection_issues is not None and parts[1] in {"offline", "unauthorized"}:
                connection_issues[parts[1]] += 1
            continue
        serial = parts[0]
        props = _optional_command([adb, "-s", serial, "shell", "getprop"])
        values = dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]$", props, re.MULTILINE))
        if not values:
            if connection_issues is not None:
                connection_issues["diagnostic"] = "ADB could not read device properties. Check authorization and retry."
            continue
        try:
            virtual = is_android_emulator(serial, values)
        except ValueError as exc:
            if connection_issues is not None:
                connection_issues["diagnostic"] = str(exc)
            continue
        found.append({
            "id": serial,
            "name": values.get("ro.product.model", "Android device"),
            "version": values.get("ro.build.version.release"),
            "api": values.get("ro.build.version.sdk"),
            "patch": values.get("ro.build.version.security_patch"),
            "virtual": virtual,
        })
    return found


def _ios_inventory():
    if platform.system() != "Darwin":
        return {"supported": False, "devices": [], "versions": [], "profiles": []}

    diagnostics = []
    simulator = _read_json(_optional_command(["xcrun", "simctl", "list", "-j"]), None)
    def valid_rows(rows, *required):
        return isinstance(rows, list) and all(
            isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key] for key in required)
            for row in rows
        )

    if (not isinstance(simulator, dict) or not isinstance(simulator.get("devices"), dict)
            or not valid_rows(simulator.get("runtimes", []), "identifier", "version")
            or not valid_rows(simulator.get("devicetypes", []), "name")
            or not all(valid_rows(group, "udid", "name") for group in simulator["devices"].values())):
        diagnostics.append("Simulator inventory failed. Check Xcode and the installed runtimes.")
        simulator = {}
    runtimes = {
        row["identifier"]: row["version"] for row in simulator.get("runtimes", [])
        if row.get("isAvailable") and ".iOS-" in row.get("identifier", "")
    }
    versions = sorted(set(runtimes.values()), key=_version_key)
    profile_versions = {
        row["name"]: [
            version for version in versions
            if _version_key(row.get("minRuntimeVersionString", "0")) <= _version_key(version)
            <= _version_key(row.get("maxRuntimeVersionString", "65535"))
        ]
        for row in simulator.get("devicetypes", [])
        if row.get("productFamily") in {"iPhone", "iPad"}
    }
    targets = [
        {"id": row["udid"], "name": row["name"], "version": runtimes[runtime], "virtual": True}
        for runtime, group in simulator.get("devices", {}).items() if runtime in runtimes
        for row in group if row.get("isAvailable") and row.get("state") == "Booted"
    ]
    physical = _read_json(_optional_command(["xcrun", "xcdevice", "list", "--timeout", "3"]), None)
    if not isinstance(physical, list) or any(not isinstance(row, dict) for row in physical):
        diagnostics.append("Physical iPhone inventory failed or timed out. Check Xcode and device trust.")
        physical = []
    targets.extend(
        {"id": row["identifier"], "name": row.get("modelName") or "iPhone",
         "version": row.get("operatingSystemVersion"), "virtual": False}
        for row in physical
        if row.get("available") and not row.get("simulator") and row.get("identifier")
        and row.get("platform") == "com.apple.platform.iphoneos"
    )
    return {"supported": True, "versions": versions, "devices": targets, "diagnostics": diagnostics,
            "source": "xcdevice/simctl", "deviceCount": len(targets), "status": "incomplete" if diagnostics else "ok",
            "profiles": list(profile_versions), "profileVersions": profile_versions}


def _version_key(value):
    parts = tuple(int(part) for part in str(value).split(".") if part.isdigit())
    return (parts + (0, 0, 0))[:3]


def inventory(root):
    images = devices.android_system_images()
    connection_issues = {"offline": 0, "unauthorized": 0}
    android_targets = _android_devices(connection_issues)
    return {
        "mappedWorkbook": True,
        "keepOpenMapping": True,
        "android": {
            "supported": True,
            "devices": android_targets, "source": "adb", "deviceCount": len(android_targets),
            "status": "incomplete" if any(connection_issues.values()) else "ok",
            "diagnostics": [connection_issues["diagnostic"]] if "diagnostic" in connection_issues else [],
            "connectionIssues": connection_issues,
            "images": sorted(images, key=lambda image: _version_key(image["version"])),
            "virtualTools": bool(devices.sdk_tool("avdmanager") and devices.emulator_path() and devices.adb_path()),
        },
        "ios": _ios_inventory(),
        "scenarios": sorted(path.relative_to(root).as_posix() for path in (root / "scenarios").rglob("*")
                            if path.is_file() and not path.name.startswith("~$")
                            and path.suffix.lower() in SCENARIO_EXTENSIONS),
    }


def _required(spec, key, label):
    value = spec.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError(f"Enter {label}.")
    return value.strip()


def _app_id(spec, key, label):
    value = _required(spec, key, label)
    if not _APP_ID.fullmatch(value):
        raise ValueError(f"Enter a valid package or bundle ID for {label}.")
    return value


def _path(root, value, suffix, *, directory=False):
    path = Path(value).expanduser()
    resolved = (root / path).resolve()
    exists = resolved.is_dir() if directory else resolved.is_file()
    if resolved.suffix.lower() != suffix or not exists:
        raise ValueError(f"Select a local {'folder' if directory else 'file'} ending in {suffix}.")
    return str(resolved)


def _target(spec, key, candidates, *, physical=False):
    selected = _required(spec, key, "a connected device")
    if not any(row["id"] == selected and (not physical or not row["virtual"]) for row in candidates):
        raise ValueError("The selected device is unavailable. Refresh the device list.")
    return selected


def _configure_virtual(spec, platform_name, choices, cfg, root, *, baseline_only=False):
    platform_cfg = cfg[platform_name]
    app_path = _required(spec, "appPath", "the local app path")
    platform_cfg["appPath"] = _path(root, app_path, ".apk" if platform_name == "android" else ".app",
                                  directory=platform_name == "ios")
    app_id = spec.get("appId")
    if app_id and (not isinstance(app_id, str) or not _APP_ID.fullmatch(app_id)):
        raise ValueError("Enter a valid package or bundle ID, or leave the field blank.")
    old = _required(spec, "baselineOS", "a baseline OS version")
    new = None if baseline_only else _required(spec, "candidateOS", "a candidate OS version")
    versions = (old,) if baseline_only else (old, new)
    if new == old:
        raise ValueError("Select two different OS versions.")
    platform_cfg["enabled"] = True
    platform_cfg["recreateDeviceEachRun"] = True
    platform_cfg["strictScenarioEvidence"] = True
    if platform_name == "android":
        if not choices["virtualTools"]:
            raise ValueError("Android virtual tests require local ADB, emulator, and Android command-line tools.")
        if new and old.split(".")[0] == new.split(".")[0]:
            raise ValueError("Select images with distinct Android API levels.")
        tag = _required(spec, "imageTag", "an installed image variant")
        abi = _required(spec, "abi", "an installed image architecture")
        for version in versions:
            if {"version": version, "tag": tag, "abi": abi} not in choices["images"]:
                raise ValueError("Select locally installed Android OS images of the chosen variant.")
        platform_cfg.update(imageTag=tag, abi=abi, localOnly=True, appPackage=app_id or None, appActivity=None)
        version_field, device_field = "apiLevel", "avdName"
    else:
        if not set(versions) <= set(choices["versions"]):
            raise ValueError("The selected iOS Simulator runtimes must be installed locally.")
        model = _required(spec, "simulatorModel", "a Simulator model")
        if model not in choices["profiles"]:
            raise ValueError("Select an available Simulator model.")
        compatible = choices.get("profileVersions", {}).get(model, choices["versions"])
        if not set(versions) <= set(compatible):
            raise ValueError("Select installed OS versions supported by this Simulator model.")
        platform_cfg.update(deviceType=model, bundleId=app_id or None)
        version_field, device_field = "runtimeVersion", "simulatorName"
    for role, version in zip(("baseline", "candidate"), versions):
        platform_cfg[role][version_field] = version
        platform_cfg[role][device_field] = f"OSDIFF_DASH_{platform_name.upper()}_{role.upper()}"


def _scenario_inputs(spec, root, reviewed=None):
    mode, platform_name = spec["mode"], spec["platform"]
    scenarios = spec.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("Choose at least one JSON or Excel scenario file.")
    rows = []
    names = {"run-summary.json"}
    for scenario in scenarios:
        if not isinstance(scenario, str) or not scenario.strip():
            raise ValueError("Choose valid JSON or Excel scenario files.")
        if reviewed is not None and scenario == str(reviewed[0]):
            path, data = scenario, reviewed[1]
        else:
            suffix = Path(scenario).suffix.lower()
            if suffix not in SCENARIO_EXTENSIONS:
                raise ValueError("Choose a .json or .xlsx scenario file.")
            try:
                path = _path(root, scenario, suffix)
                data = read_scenario(path)
            except ValueError as exc:
                raise ValueError(f"{Path(scenario).name} — {exc}") from exc
        label = Path(path).name
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            raise ValueError(f"{label} requires a scenario name and a step list.")
        validate_review(data, platform=platform_name,
                        app_id=spec.get("appId" if mode == "market-run" else "baselineAppId"))
        validate_artifact_paths([data])
        name = data.get("name")
        if (not isinstance(name, str) or not _EVIDENCE_ID.fullmatch(name)
                or name.endswith(".") or name.casefold() in names):
            raise ValueError(f"{label} needs a unique scenario name containing letters, numbers, dots, underscores, or dashes.")
        names.add(name.casefold())
        platform_scope = data.get("platforms", [platform_name])
        if not isinstance(platform_scope, list) or platform_name not in platform_scope:
            raise ValueError(f"{label} does not apply to {platform_name}.")
        checkpoints = set()
        for step in data["steps"]:
            if not isinstance(step, dict):
                raise ValueError(f"{label} contains an invalid step.")
            step_scope = step.get("platforms", [platform_name])
            if not isinstance(step_scope, list):
                raise ValueError(f"{label} has a step with an invalid platform list.")
            if step.get("type") == "checkpoint" and (not step_scope or platform_name in step_scope):
                checkpoint = step.get("id")
                if (not isinstance(checkpoint, str) or not _EVIDENCE_ID.fullmatch(checkpoint) or checkpoint.endswith(".")
                        or checkpoint.casefold() in checkpoints):
                    raise ValueError(f"{label} needs unique, simple checkpoint IDs.")
                checkpoints.add(checkpoint.casefold())
        if not checkpoints:
            raise ValueError(f"{label} needs a checkpoint for {platform_name}.")
        rows.append((path, data))

    return rows


def _design_inputs(spec, root):
    from osdiff import design, installed

    system = spec["platform"]
    folder, issues = None, []
    files = spec.get("scenarios")
    if not isinstance(files, list) or not files:
        raise ValueError("Choose at least one JSON or Excel scenario file.")
    paths = []
    for value in files:
        if not isinstance(value, str) or Path(value).suffix.lower() not in SCENARIO_EXTENSIONS:
            raise ValueError("Choose a .json or .xlsx scenario file.")
        paths.append(_path(root, value, Path(value).suffix.lower()))
    manifest = (_path(root, _required(spec, "designManifest", "a design manifest"), ".json")
                if spec.get("designManifest") else None)
    revision = _required(spec, "designRevision", "the design revision") if spec.get("designRevision") else None
    scenarios = installed.load_scenarios(paths, system)
    if spec.get("designFolder"):
        folder = (root / Path(_required(spec, "designFolder", "a Figma PNG folder")).expanduser()).resolve()
        _, frames, issues = design.folder_references(folder, paths, scenarios, system, manifest=manifest, revision=revision)
    else:
        _, frames = design.procedure_references(paths, scenarios, system, manifest=manifest, revision=revision)
    return paths, scenarios, manifest, revision, folder, frames, issues


def input_preview(spec, root):
    """Check the same local inputs as a run without opening a device or returning action values."""
    system = spec.get("platform")
    if system not in ("android", "ios") or spec.get("mode") not in (*_MODES, "compare-design"):
        raise ValueError("Choose a comparison and platform.")
    frames, issues = {}, []
    if spec["mode"] == "compare-design":
        paths, scenarios, _, _, _, frames, issues = _design_inputs(spec, root)
        rows = zip(paths, scenarios, strict=True)
    else:
        rows = _scenario_inputs(spec, root)
    files = []
    for path, data in rows:
        steps = [step for step in data["steps"] if system in (step.get("platforms") or [system])]
        checks = []
        for step in steps:
            if step["type"] == "checkpoint":
                frame = frames.get((data["name"], step["id"]))
                checks.append({"id": step["id"], "png": Path(frame["png"]).name if frame else None})
        files.append({"name": Path(path).name, "steps": len(steps), "checks": checks})
    return {"files": files, "issues": issues}


def choose_inputs(kind, root):
    paths = file_picker.choose_paths(kind, root)
    if kind != "scenario-folder" or not paths:
        return {"paths": paths}
    # Only enumerate the directory explicitly picked in the native dialog.
    folder = root / paths[0]
    entries = [item for item in folder.iterdir() if item.suffix.lower() in (*SCENARIO_EXTENSIONS, ".png")
               and not item.name.startswith((".", "~$"))
               and not item.is_symlink() and item.is_file() and not any(c in item.name for c in "\r\n")]
    scenarios = sorted((item.name for item in entries if item.suffix.lower() in SCENARIO_EXTENSIONS),
                       key=lambda name: (name.casefold(), name))
    if not scenarios:
        raise ValueError("No .xlsx or .json files here. Choose the folder that directly contains your procedures.")
    return {"folder": paths[0], "paths": [str(Path(paths[0]) / name) for name in scenarios],
            "pngs": sum(item.suffix.lower() == ".png" for item in entries)}


def build_job(spec, available, base, root, *, reviewed=None):
    """Validate dashboard choices and produce an allowlisted CLI invocation."""
    mode = _required(spec, "mode", "a test workflow")
    platform_name = _required(spec, "platform", "a platform")
    if mode not in _MODES | {"compare-design"} or platform_name not in {"android", "ios"} or not available[platform_name]["supported"]:
        raise ValueError("That workflow or platform is unavailable.")
    choices = available[platform_name]
    args = [mode, "--platform", platform_name]
    cfg = copy.deepcopy(base)
    if mode == "compare-design":
        return _build_design_job(spec, choices["devices"], cfg, root, args)
    for path, _ in _scenario_inputs(spec, root, reviewed):
        args.extend(["--scenario", path])

    identifiers = []
    if mode == "run":
        _configure_virtual(spec, platform_name, choices, cfg, root)
    elif mode == "compare-installed":
        device = _target(spec, "device", choices["devices"])
        baseline = _app_id(spec, "baselineAppId", "the baseline app")
        candidate = _app_id(spec, "candidateAppId", "the candidate app")
        if baseline.casefold() == candidate.casefold():
            raise ValueError("The apps must have different package or bundle IDs.")
        args.extend(["--device", device, "--baseline-app-id", baseline, "--candidate-app-id", candidate])
        identifiers = [device]
    else:
        baseline = _target(spec, "baselineDevice", choices["devices"], physical=True)
        candidate = _target(spec, "candidateDevice", choices["devices"], physical=True)
        if baseline == candidate:
            raise ValueError("Select two distinct physical devices.")
        args.extend(["--baseline-device", baseline, "--candidate-device", candidate,
                     "--app-id", _app_id(spec, "appId", "the store app")])
        identifiers = [baseline, candidate]
        if platform_name == "ios":
            if spec.get("appStoreConfirmed") is not True:
                raise ValueError("Confirm the app came from the App Store on both phones.")
            args.append("--ios-app-store-confirmed")

    return cfg, args, identifiers


def _build_design_job(spec, devices_available, cfg, root, args):
    from osdiff import design

    system = spec["platform"]
    app = _app_id(spec, "baselineAppId", "the app under test")
    navigation = spec.get("designNavigation", "procedure")
    # Manual batches were bound to this device when the operator took each capture.
    device = (_required(spec, "device", "the capture device") if navigation == "manual"
              else _target(spec, "device", devices_available))
    viewport = spec.get("designViewport", "native")
    review_layout = spec.get("reviewLayout") is True
    if review_layout:
        if viewport == "match":
            raise ValueError("Choose native layout review or Match Figma.")
        args.append("--review-layout")
    if not isinstance(viewport, str):
        raise ValueError("Choose the device viewport or Match Figma.")
    density = design.viewport_density(viewport, spec.get("designDensity"), system,
                                     cfg.get("appium", {}).get("serverUrl", "http://127.0.0.1:4723"),
                                     current=navigation in ("current", "manual"))
    if navigation == "procedure":
        paths, _, manifest, revision, folder, frames, _ = _design_inputs(spec, root)
        if folder:
            args.extend(["--design-folder", str(folder)])
        for path in paths:
            args.extend(["--scenario", path])
        args.extend(["--device", device, "--app-id", app])
        if manifest:
            args.extend(["--design-manifest", manifest])
        elif revision:
            args.extend(["--design-revision", revision])
    elif navigation == "manual":
        revision = _required(spec, "designRevision", "a design revision")
        budget = spec.get("designBudget", .005)
        top, bottom = spec.get("designIgnoreTop", 0), spec.get("designIgnoreBottom", 0)
        _, frames = design.manual_references(cfg.get("_manualCaptures"), revision, system, app, budget=budget,
                                 ignore_top=top, ignore_bottom=bottom, review_layout=review_layout)
        args.extend(["--device", device, "--app-id", app, "--manual-batch", "--design-revision", revision,
                     "--max-changed-ratio", str(budget), "--ignore-top", str(top), "--ignore-bottom", str(bottom)])
    elif navigation in ("screen", "current"):
        revision = _required(spec, "designRevision", "a design revision")
        name = _required(spec, "designScreenName", "a screen name")
        png = _path(root, _required(spec, "designPng", "a reference PNG"), ".png")
        budget = spec.get("designBudget", .005)
        top, bottom = spec.get("designIgnoreTop", 0), spec.get("designIgnoreBottom", 0)
        map_path = design.approved_map_path(root, spec.get("designMap")) if navigation == "screen" else None
        _, frames, _ = design.direct_reference(Path(png), revision, name, system, app, screen_map=map_path, budget=budget,
                                ignore_top=top, ignore_bottom=bottom)
        args.extend(["--device", device, "--app-id", app, "--reference-png", png, "--design-revision", revision,
                     "--screen-name", name, "--max-changed-ratio", str(budget)])
        args.extend(["--approved-map", str(map_path)] if map_path else ["--current-screen"])
        if top or bottom:
            args.extend(["--ignore-top", str(top), "--ignore-bottom", str(bottom)])
    else:
        raise ValueError("Choose a way to reach the design screen.")
    comparison = cfg.setdefault("comparison", {})
    for option in ("systemBars", "dynamicRegions", "knownDifferences"):
        if option in spec:
            comparison[option] = spec[option]
    design.apply_comparison_options(frames, comparison)
    if viewport == "match":
        args.extend(["--viewport", viewport])
    if density is not None:
        args.extend(["--density", str(density)])
    return cfg, args, [device]


def build_mapping_job(spec, available, base, root):
    """Select exactly one baseline independently of the comparison's candidate."""
    mode = _required(spec, "mode", "a test workflow")
    system = _required(spec, "platform", "a platform")
    if mode not in _MODES or system not in {"android", "ios"} or not available[system]["supported"]:
        raise ValueError("That workflow or platform is unavailable.")
    cfg = copy.deepcopy(base)
    choices = available[system]
    args = ["map-screens", "--platform", system]
    if spec.get("keepOpen") is True:
        if mode == "run":
            raise ValueError("Keep-open mapping needs an installed baseline app on a connected device.")
        args.append("--keep-open")
        cfg.setdefault("crawler", {})["assistMapping"] = spec.get("assistMapping") is True
    elif spec.get("assistMapping") is True:
        raise ValueError("Assisted mapping requires Keep the baseline app open.")
    binding = {"mode": mode, "platform": system}
    if mode == "run":
        _configure_virtual(spec, system, choices, cfg, root, baseline_only=True)
        args.append("--virtual-baseline")
        app_id = cfg[system].get("appPackage" if system == "android" else "bundleId")
        if app_id:
            args.extend(["--app-id", app_id])
        keys = ("appPath", "imageTag", "abi", "deviceType", "baseline")
        return cfg, args, [], {**binding, "appId": app_id, **{key: cfg[system].get(key) for key in keys}}

    physical = mode == "market-run"
    device = _target(spec, "baselineDevice" if physical else "device", choices["devices"], physical=physical)
    app_id = _app_id(spec, "appId" if physical else "baselineAppId", "the baseline app")
    args.extend(["--device", device, "--app-id", app_id])
    return cfg, args, [device], {**binding, "appId": app_id, "device": device}


def _job_env():
    env = devices.android_tool_env()
    env["OSDIFF_DASHBOARD"] = "1"
    return env


def build_readiness_job(spec, available, cfg, root, *, virtual_configured=False):
    """Prepare a check with no scenario requirement and no run artifact target."""
    mode = _required(spec, "mode", "a test workflow")
    system = _required(spec, "platform", "a platform")
    if mode not in _MODES | {"compare-design"} or system not in {"android", "ios"} or not available[system]["supported"]:
        raise ValueError("That workflow or platform is unavailable.")
    choices = available[system]
    args = ["check-readiness", "--mode", mode, "--platform", system]
    if mode == "run":
        if not virtual_configured:
            _configure_virtual(spec, system, choices, cfg, root)
        return args, []
    if mode == "compare-design":
        device = _target(spec, "device", choices["devices"])
        args.extend(["--device", device, "--app-id", _app_id(spec, "baselineAppId", "the app under test")])
        return args, [device]
    if mode == "compare-installed":
        device = _target(spec, "device", choices["devices"])
        app_ids = [
            _app_id(spec, key, label)
            for key, label in (("baselineAppId", "the baseline app"), ("candidateAppId", "the candidate app"))
            if spec.get(key)
        ]
        if not app_ids:
            raise ValueError("Enter at least one app ID to check.")
        args.extend(["--device", device])
        for app_id in dict.fromkeys(app_ids):
            args.extend(["--app-id", app_id])
        return args, [device]
    baseline = _target(spec, "baselineDevice", choices["devices"], physical=True)
    candidate = _target(spec, "candidateDevice", choices["devices"], physical=True)
    if baseline == candidate:
        raise ValueError("Select two distinct physical devices.")
    args.extend(["--baseline-device", baseline, "--candidate-device", candidate,
                 "--app-id", _app_id(spec, "appId", "the store app")])
    if system == "ios":
        if spec.get("appStoreConfirmed") is not True:
            raise ValueError("Confirm the app came from the App Store on both phones.")
        args.append("--ios-app-store-confirmed")
    return args, [baseline, candidate]


def _report_id(root, text):
    prefix, _, value = text.partition(": ")
    if prefix not in {"Report", "PDF"}:
        return None
    report = Path(value.strip()).resolve().parent
    run = report.parent
    if (report.name == "report" and run.parent == (root / "runs").resolve()
            and _RUN_ID.fullmatch(run.name) and (report / "summary.json").is_file()):
        return run.name
    return None


def _history(root):
    reports = []
    for path in sorted((root / "runs").glob("*/report/summary.json"), reverse=True):
        run_id = path.parent.parent.name
        if not _RUN_ID.fullmatch(run_id) or not path.resolve().is_relative_to(root / "runs"):
            continue
        try:
            data = _read_json(path.read_text(encoding="utf-8"), {})
        except OSError:
            continue
        if not isinstance(data, dict) or not data.get("overallStatus"):
            continue
        installed = data.get("installedApps") or {}
        details = data.get("runDetails") or {}
        reports.append({
            "id": run_id, "status": data["overallStatus"],
            "checkpoints": data.get("checkpoints", 0),
            "mode": details.get("mode") or installed.get("mode") or "comparison",
            "platform": installed.get("platform") or details.get("platform"),
            "pdf": (path.parent / "test-details.pdf").is_file(),
        })
    return reports


class ExpiredPreparation(ValueError):
    """The caller's manual preparation has already ended."""


class Dashboard:
    def __init__(self, root, config, *, capture=None, device_lock=nullcontext):
        self.capture = capture
        self.device_lock = device_lock
        self.prepared = None
        self.captures = {}
        self.capturing = False
        self.root = root.resolve()
        config = (self.root / config).resolve()
        self.config = json.loads(config.read_text(encoding="utf-8"))
        url = urlsplit(self.config.get("appium", {}).get("serverUrl", "http://127.0.0.1:4723"))
        if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("The local dashboard requires a loopback Appium server URL.")
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.job = None
        self.worker = None
        self._review = None
        self._mapping_input = None

    def snapshot(self):
        with self.lock:
            if self.job is None:
                return None
            return {**self.job, "log": list(self.job["log"]), "checks": list(self.job["checks"])}

    def map_status(self):
        with self.lock:
            if not self._review:
                return None
            return {key: self._review[key] for key in ("id", "digest", "canApprove", "approved")}

    def map_document(self, run_id):
        with self.lock:
            if self._review and self._review["id"] == run_id:
                return self._review["document"]

    def _require_idle(self):
        if self.prepared:
            raise ValueError("Finish the prepared capture or restore the device first.")
        if self.capturing:
            raise ValueError("Wait for the screen capture to finish.")
        if self.job and self.job["status"] == "RUNNING":
            raise ValueError("Wait for the active job to finish.")

    def _begin(self, spec, phase, message, target, arguments):
        if spec.get("attachOriginalInputs") is False:
            arguments[0].setdefault("artifactPrivacy", {})["attachOriginalInputs"] = False
        self.job = {"id": secrets.token_urlsafe(12), "status": "RUNNING", "mode": spec["mode"], "platform": spec["platform"],
                    "phase": phase, "exitCode": None, "report": None, "checks": [],
                    "log": deque([message], maxlen=250)}
        self.worker = threading.Thread(target=target, args=arguments, daemon=True)
        self.worker.start()

    def _finish_preparation(self):
        from osdiff import design
        plan = self.prepared
        if not plan:
            return
        plan["timer"].cancel()
        evidence = plan["evidence"]
        try:
            if plan["viewport"]:
                viewport = plan["viewport"]
                plan["viewport"] = None
                viewport.__exit__(None, None, None)
            elif evidence.get("restored") is False:
                design.restore_display(plan["binding"][1], evidence)
        except RuntimeError as exc:
            plan["failed"] = True
            retry = threading.Timer(30, self._expire, args=(plan["id"],))
            plan["timer"] = retry
            retry.daemon = True
            retry.start()
            raise ValueError(f"{exc}. Reconnect the phone and retry Restore device.") from exc
        self.prepared = None
        plan["lock"].close()

    def restore_screen(self, key):
        with self.lock:
            if not self.prepared or self.prepared["id"] != key:
                raise ExpiredPreparation("This preparation is no longer active.")
            if self.capturing:
                raise ValueError("A capture is in progress. Wait for it to restore the device.")
            self._finish_preparation()

    def _expire(self, key):
        try:
            self.restore_screen(key)
        except ValueError:
            # _finish_preparation already scheduled another restoration attempt.
            pass

    def prepare_screen(self, spec):
        from osdiff import design
        system = spec.get("platform")
        if not self.capture or system not in ("android", "ios") or spec.get("mode") != "compare-design":
            raise ValueError("Choose an installed app for Figma comparison.")
        device = _required(spec, "device", "the selected device")
        app = _app_id(spec, "baselineAppId", "the app under test")
        path = _path(self.root, _required(spec, "manualPng", "a Figma PNG"), ".png")
        image = design.manual_images(path)[0]
        if spec.get("referenceDigest", image["referenceDigest"]) != image["referenceDigest"]:
            raise ValueError("PNG changed since selection. Reload the designs and review them.")
        scope = spec.get("referenceScope", [image["referenceDigest"]])
        if (not isinstance(scope, list) or len(scope) > 50 or image["referenceDigest"] not in scope
                or any(not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) for key in scope)):
            raise ValueError("Reload the original PNG selection.")
        # Older clients supplied content digests only. Keep a separate identity
        # for each export so different files with identical pixels count separately.
        ids = spec.get("referenceIds")
        if ids is not None:
            if (not isinstance(ids, list) or len(ids) != len(scope)
                    or any(not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) for key in ids)
                    or len(set(ids)) != len(ids)
                    or (image["referenceId"], image["referenceDigest"]) not in zip(ids, scope)):
                raise ValueError("Reload the original PNG selection.")
        image["referenceScope"] = ids or [image["referenceId"]]
        image["loadedCount"] = len(scope)
        with self.lock:
            self._require_idle()
            _target(spec, "device", _android_devices() if system == "android" else _ios_inventory()["devices"])
            key = secrets.token_urlsafe(24)
            timer = threading.Timer(300, self._expire, args=(key,))
            timer.daemon = True
            stack = ExitStack()
            evidence = {}
            self.prepared = {"id": key, "binding": (system, device, app), "timer": timer, "lock": stack,
                             "image": image, "viewport": None, "evidence": evidence, "failed": False,
                             "reviewLayout": spec.get("reviewLayout") is True}
            try:
                stack.enter_context(self.device_lock())
                if system == "android" and not self.prepared["reviewLayout"]:
                    override = design.viewport_density("match", spec.get("manualDensity"), system,
                        self.config["appium"].get("serverUrl", "http://127.0.0.1:4723"))
                    design.recover_display(device)
                    density, evidence["source"] = design.manual_density(device, image, override)
                    viewport = design.android_viewport(device, image["size"], density, evidence)
                    viewport.__enter__()
                    self.prepared["viewport"] = viewport
                timer.start()
                return {"id": key, **image, "display": evidence}
            except Exception as exc:
                self._finish_preparation()
                raise ValueError(redact_values(str(exc), [device])) from exc

    def capture_screen(self, spec):
        from osdiff import design
        name = design._text(spec.get("name"), "screen name")
        binding = (spec.get("platform"), spec.get("device"), spec.get("baselineAppId"))
        with self.lock:
            plan = self.prepared
            if (not plan or plan["failed"] or plan["id"] != spec.get("preparation")
                    or plan["binding"] != binding or self.capturing or spec.get("mode") != "compare-design"):
                raise ValueError("Prepare the selected device and reference before capturing.")
            self.capturing = True
            plan["timer"].cancel()
        try:
            try:
                evidence = plan["evidence"]
                if evidence and design.current_display(binding[1]) != evidence["applied"]:
                    raise ValueError("The viewport changed. Prepare the device again.")
                record = self.capture(copy.deepcopy(self.config), *binding, name)
                if record["size"] != plan["image"]["size"] and not plan["reviewLayout"]:
                    width, height = record["size"]
                    expected_width, expected_height = plan["image"]["size"]
                    raise ValueError(f"Capture size {width} × {height} differs from the reference "
                                     f"{expected_width} × {expected_height}. Check rotation and PNG export size.")
            finally:
                with self.lock:
                    self.capturing = False
                    self._finish_preparation()
            key = secrets.token_urlsafe(24)
            record.update(png=plan["image"]["png"], viewport=evidence,
                          referenceDigest=plan["image"]["referenceDigest"], referenceScope=plan["image"]["referenceScope"],
                          loadedCount=plan["image"]["loadedCount"])
            with self.lock:
                self.captures[key] = (binding, record)
            return self._capture_info(key, record)
        except (ValueError, RuntimeError) as exc:
            if binding[0] == "ios" and isinstance(exc, RuntimeError):
                from osdiff.readiness import _ios_error
                raise ValueError(_ios_error(str(exc), automation=True)) from exc
            names = self.config.get("appium", {}).get("sensitiveEnvNames", [])
            values = [binding[1], *(os.getenv(key) for key in names), *self.config.get("crawler", {}).get("sensitiveValues", [])]
            raise ValueError(redact_values(str(exc), values)[:400]) from exc
        except Exception as exc:
            if binding[0] == "ios":
                from osdiff.readiness import _ios_error
                raise ValueError(_ios_error(str(exc), automation=True)) from exc
            raise ValueError(f"Capture failed ({type(exc).__name__}). Check Appium and keep the selected app open.") from exc

    @staticmethod
    def _capture_info(key, record):
        return {"id": key, "referenceDigest": record["referenceDigest"], "png": record["png"], "name": record["name"], "size": record["size"], "capturedAt": record["capturedAt"]}

    def saved_captures(self, spec):
        binding = (spec.get("platform"), spec.get("device"), spec.get("baselineAppId"))
        with self.lock:
            return [self._capture_info(key, record) for key, (target, record) in reversed(self.captures.items())
                    if target == binding and Path(record["capture"]).is_file()]

    def _manual_rows(self, spec):
        import unicodedata

        def normalized(name):
            return unicodedata.normalize("NFC", name).casefold()

        selected = spec.get("manualScreens")
        if not isinstance(selected, list) or not 1 <= len(selected) <= 50:
            raise ValueError("Capture between 1 and 50 screens.")
        binding = (spec.get("platform"), spec.get("device"), spec.get("baselineAppId"))
        files = {}
        if spec.get("manualFolder"):
            folder = (self.root / Path(_required(spec, "manualFolder", "a reference folder")).expanduser()).resolve()
            if not folder.is_dir():
                raise ValueError("Select a local folder with Figma PNGs.")
            for path in folder.iterdir():
                if path.suffix.lower() == ".png" and not path.is_symlink() and path.is_file():
                    files.setdefault(normalized(path.stem), []).append(path)
        rows = []
        for item in selected:
            if not isinstance(item, dict):
                raise ValueError("Check the selected screen list.")
            record = self.captures.get(_required(item, "id", "a saved capture"))
            if not record or record[0] != binding:
                raise ValueError("Capture this screen again using the selected device and app.")
            name = record[1]["name"]
            if item.get("png"):
                png = _path(self.root, _required(item, "png", "a reference PNG"), ".png")
            else:
                matches = files.get(normalized(name), [])
                if len(matches) != 1:
                    raise ValueError(f"Choose a PNG for {name}. Expected one matching filename in the folder.")
                png = str(matches[0])
            digest = record[1]["referenceDigest"] if str(png) == record[1]["png"] else item.get("referenceDigest")
            if not digest:
                raise ValueError("Review the new PNG before reassigning this screen.")
            rows.append({**record[1], "png": png, "referenceDigest": digest})
        return rows

    def start(self, spec, *, readiness_only=False):
        with self.lock:
            self._require_idle()
            manual = spec.get("mode") == "compare-design" and spec.get("designNavigation") == "manual"
            if manual:
                if readiness_only:
                    raise ValueError("Manual screens are verified when captured.")
                rows = self._manual_rows(spec)
                from osdiff.design import reference_id
                scope = {key for row in rows for key in row["referenceScope"]}
                scope.update(reference_id(row["png"]) for row in rows)
                count = len(self.saved_captures(spec))
                cfg = {**copy.deepcopy(self.config), "_manualCaptures": rows, "_manualScope": {
                    "loaded": max(len(scope), max(row["loadedCount"] for row in rows)),
                    "selected": len(rows), "captured": count, "excluded": count - len(rows)}}
                cfg, args, identifiers = _build_design_job(spec, [], cfg, self.root,
                                                         ["compare-design", "--platform", spec["platform"]])
                self._begin(spec, "comparison", "Comparing saved screens…", self._execute,
                            (cfg, args, None, identifiers))
                return
            available = inventory(self.root)
            current_design = spec.get("mode") == "compare-design" and spec.get("designNavigation") == "current"
            if readiness_only:
                if current_design:
                    raise ValueError("The current-screen check verifies the open app when capture starts.")
                cfg, args = copy.deepcopy(self.config), None
            else:
                cfg, args, identifiers = build_job(spec, available, self.config, self.root)
            if current_design:
                self._begin(spec, "comparison", "Checking the open app…", self._execute,
                            (cfg, args, None, identifiers))
                return
            readiness_args, identifiers = build_readiness_job(
                spec, available, cfg, self.root, virtual_configured=not readiness_only,
            )
            self._begin(spec, "readiness", "Checking readiness…", self._execute,
                        (cfg, args, readiness_args, identifiers))

    def start_mapping(self, spec):
        with self.lock:
            self._require_idle()
            cfg, args, identifiers, binding = build_mapping_job(spec, inventory(self.root), self.config, self.root)
            self._review = None
            self._begin(spec, "mapping", "Mapping screens on the baseline…", self._execute_mapping,
                        (cfg, args, identifiers, binding))

    def approve_mapping(self, spec):
        with self.lock:
            self._require_idle()
            review = self._review
            if (not review or not review["canApprove"] or spec.get("mapId") != review["id"]
                    or spec.get("mapDigest") != review["digest"]):
                raise ValueError("Open the current screen map before approving its scenario.")

            available = inventory(self.root)
            _, _, _, binding = build_mapping_job(spec, available, self.config, self.root)
            if binding != review["binding"]:
                raise ValueError("The baseline selection changed. Restore it or map the new baseline first.")
            path = self.root / "runs" / review["id"] / "mapping" / "approved-scenario.json"
            if not path.parent.is_dir() or not path.resolve().is_relative_to(self.root / "runs"):
                raise ValueError("The screen map folder is unavailable. Map the app again.")
            document = {**review["document"], "review": {"status": "approved", "digest": review["digest"]}}
            approval_only = spec.get("approveOnly") is True
            if not approval_only:
                approved = {**spec, "scenarios": [str(path)]}
                cfg, args, _ = build_job(approved, available, self.config, self.root, reviewed=(path, document))
                readiness_args, identifiers = build_readiness_job(
                    approved, available, cfg, self.root, virtual_configured=True,
                )
            with TemporaryDirectory(prefix=".approval-", dir=path.parent) as directory:
                write_json(Path(directory) / path.name, document).replace(path)
            review["approved"] = True
            if not approval_only:
                self._begin(approved, "readiness", "Scenario approved. Checking readiness…", self._execute,
                            (cfg, args, readiness_args, identifiers))

    def _command(self, args, config, values):
        mapping = args[0] == "map-screens"
        env = _job_env()
        if mapping:
            env["OSDIFF_MAPPING_INPUT"] = "1"
        with subprocess.Popen(
            [sys.executable, "-u", str(self.root / "osdiff.py"), "--config", str(config), *args],
            cwd=self.root, env=env, stdin=subprocess.PIPE if mapping else subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        ) as process:
            for line in process.stdout:
                if mapping and line.startswith(INPUT_PREFIX):
                    event = _read_json(line.removeprefix(INPUT_PREFIX), {})
                    with self.lock:
                        prompt = {"id": secrets.token_urlsafe(16),
                                  "message": redact_values(event["message"], values)[:500],
                                  "route": redact_values(event["route"], values)[:400],
                                  "canSkip": event["canSkip"]}
                        self._mapping_input = process.stdin
                        self.job["mappingInput"] = prompt
                        timer = threading.Timer(600, self._expire_prompt, args=(prompt["id"],))
                        timer.daemon = True
                        timer.start()
                        self.job["log"].append("Mapping is waiting for input on the baseline device.")
                    continue
                if args[0] == "map-screens" and line.startswith("Screen map ID: "):
                    run_id = line.removeprefix("Screen map ID: ").strip()
                    if _RUN_ID.fullmatch(run_id) and run_id.endswith("-screen-map"):
                        with self.lock:
                            self.job["mapId"] = run_id
                        continue
                safe = redact_values(line.rstrip(), values)
                if args[0] == "check-readiness" and safe.startswith(_READINESS_PREFIX):
                    event = _read_json(safe.removeprefix(_READINESS_PREFIX), None)
                    if isinstance(event, dict) and event.get("status") in {"PASS", "BLOCKED", "DEFERRED"}:
                        with self.lock:
                            self.job["checks"].append(event)
                        continue
                with self.lock:
                    if run := _report_id(self.root, line):
                        self.job["report"] = run
                        safe = "HTML report saved." if line.startswith("Report:") else "PDF report saved."
                    self.job["log"].append(safe[:1200])
            return process.wait()

    def _expire_prompt(self, key):
        try:
            self.respond_to_mapping({"promptId": key, "decision": "stop"})
        except ValueError:
            pass  # Already answered or closed.

    def respond_to_mapping(self, spec):
        with self.lock:
            prompt = self.job.get("mappingInput") if self.job else None
            decision = spec.get("decision")
            if (not prompt or not self._mapping_input or spec.get("promptId") != prompt["id"]
                    or decision not in ("continue", "skip", "stop")):
                raise ValueError("There is no matching mapping prompt to respond to.")
            if decision == "skip" and not prompt.get("canSkip"):
                raise ValueError("This step cannot be skipped.")
            try:
                self._mapping_input.write(decision + "\n")
                self._mapping_input.flush()
                if decision == "stop":
                    self.job["stopRequested"] = True
            except (OSError, ValueError) as exc:
                raise ValueError("The mapping session ended before the response arrived. Check the saved map and start a new run.") from exc
            finally:
                self._mapping_input = None
                self.job.pop("mappingInput", None)

    def _execute_mapping(self, cfg, args, identifiers, binding):
        code = 1
        review = None
        values = identifiers + [os.getenv(name) for name in cfg.get("appium", {}).get("sensitiveEnvNames", [])]
        try:
            with TemporaryDirectory(prefix="osdiff-dashboard-") as directory:
                config = write_json(Path(directory) / "config.json", cfg)
                code = self._command(args, config, values)
            with self.lock:
                run_id = self.job.get("mapId")
            if run_id:
                path = self.root / "runs" / run_id / "mapping" / "scenario.json"
                if not path.resolve().is_relative_to(self.root / "runs"):
                    raise ValueError("The screen map is outside the runs folder.")
                document = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(document, dict) or not isinstance(document.get("screenMap"), dict):
                    raise ValueError("Screen mapping returned an unreadable draft.")
                mapping = document.get("screenMap", {})
                if (mapping.get("version") != 1 or binding["platform"] != mapping.get("platform")
                        or (binding["appId"] and binding["appId"] != mapping.get("appId"))):
                    raise ValueError("Screen map does not match the selected baseline.")
                if code == 0 and (mapping.get("stopReason") or mapping.get("error")):
                    code = 3
                can_approve = (code == 0 and bool(mapping.get("screens")) and not mapping.get("error")
                               and mapping.get("replayVerified") is not False)
                review = {"id": run_id, "document": document, "digest": scenario_digest(document),
                          "binding": binding, "canApprove": can_approve, "approved": False}
            if code == 0 and not (review and review["document"]["screenMap"].get("screens")):
                raise ValueError("No reviewable screen map was produced.")
        except (OSError, RuntimeError, ValueError) as exc:
            code = 1
            with self.lock:
                self.job["log"].append(redact_values(str(exc), values))
        finally:
            with self.lock:
                self._mapping_input = None
                self.job.pop("mappingInput", None)
                self._review = review
                self.job["exitCode"] = code
                if self.job.get("stopRequested") and code == 3:
                    self.job["status"] = "CANCELLED"
                elif code:
                    result = review["document"]["screenMap"] if review else {}
                    self.job["mappingError"] = result.get("error") or result.get("stopReason") or (
                        "Check the device connection and the mapping log, then start mapping again."
                    )
                    self.job["status"] = "BLOCKED" if code == 3 else _EXIT_STATUS.get(code, "ERROR")
                else:
                    self.job["status"] = "AWAITING_REVIEW"

    def _execute(self, cfg, args, readiness_args, identifiers):
        code = 1
        values = identifiers + [
            os.getenv(name) for name in cfg.get("appium", {}).get("sensitiveEnvNames", [])
        ]
        try:
            with TemporaryDirectory(prefix="osdiff-dashboard-") as directory:
                config = Path(directory) / "config.json"
                write_json(config, cfg)
                code = 0
                if readiness_args:
                    code = self._command(readiness_args, config, values)
                    with self.lock:
                        if code == 0 and (not self.job["checks"]
                                          or any(check["status"] == "BLOCKED" for check in self.job["checks"])):
                            code = 1
                            self.job["log"].append("The readiness check returned no usable result.")
                if code == 0 and args is not None:
                    with self.lock:
                        self.job["phase"] = "comparison"
                        if readiness_args:
                            self.job["log"].append("Readiness checks passed. Starting comparison…")
                    code = self._command(args, config, values)
                    with self.lock:
                        if code == 0 and not self.job["report"]:
                            code = 1
                            self.job["log"].append("The comparison finished without a report.")
        except (OSError, RuntimeError, ValueError) as exc:
            code = 1
            with self.lock:
                self.job["log"].append(redact_values(str(exc), values))
        finally:
            with self.lock:
                self.job["exitCode"] = code
                status = _EXIT_STATUS.get(code, "ERROR")
                if self.job["phase"] == "readiness" and code != 130:
                    if code:
                        status = "BLOCKED"
                    else:
                        status = "CHECKED" if any(check["status"] == "DEFERRED" for check in self.job["checks"]) else "READY"
                if code in (0, 2) and self.job["report"]:
                    summary = self.root / "runs" / self.job["report"] / "report" / "summary.json"
                    try:
                        overall = _read_json(summary.read_text(encoding="utf-8"), {}).get("overallStatus", status)
                        if code == 0 or overall == "REVIEW":
                            status = overall
                    except OSError:
                        pass
                self.job["status"] = status

    def open_google_play(self, spec):
        with self.lock:
            self._require_idle()
            device = _target(spec, "device", _android_devices())
            app = _app_id(spec, "appId", "the Google Play app")
            adb = devices.adb_path()
            result = _optional_command([
                adb, "-s", device, "shell", "am", "start", "-a", "android.intent.action.VIEW",
                "-d", f"market://details?id={app}", "-p", "com.android.vending",
            ])
            if not result.startswith("Starting:") or "Error" in result:
                raise ValueError("Google Play could not open on that device. Use the web listing or check the device.")

    def list_apps(self, spec):
        system = _required(spec, "platform", "a platform")
        if system == "android":
            candidates = _android_devices()
        elif system == "ios":
            candidates = _ios_inventory()["devices"]
        else:
            raise ValueError("Select Android or iOS.")
        selected = _target(spec, "device", candidates)
        target = next(row for row in candidates if row["id"] == selected)
        return app_catalog.installed_apps(system, target)


class Handler(BaseHTTPRequestHandler):
    server_version = "OSDiffDashboard"
    sys_version = ""

    @property
    def dashboard(self):
        return self.server.dashboard

    def log_message(self, *_args):
        pass

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _json(self, code, value):
        data = json.dumps(value).encode("utf-8")
        self._send(code, "application/json", data)

    def _send(self, code, content_type, data):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' blob:; object-src 'none'; frame-ancestors 'self'; base-uri 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _file(self, path):
        if not path.is_file():
            self._json(404, {"error": "File not found."})
            return
        self._send(200, mimetypes.guess_type(path.name)[0] or "application/octet-stream", path.read_bytes())

    def do_GET(self):
        if not self._host_ok():
            self._json(403, {"error": "This dashboard is available only on loopback."})
            return
        path = unquote(urlsplit(self.path).path)
        if path in _ASSETS:
            self._file(self.dashboard.root / _ASSETS[path])
        elif path == "/api/inventory":
            self._json(200, {"inventory": inventory(self.dashboard.root),
                             "token": self.dashboard.token})
        elif path == "/api/state":
            self._json(200, {"job": self.dashboard.snapshot(), "mapping": self.dashboard.map_status()})
        elif path == "/api/history":
            self._json(200, {"runs": _history(self.dashboard.root)})
        elif path.startswith("/manual/"):
            with self.dashboard.lock:
                saved = self.dashboard.captures.get(path.removeprefix("/manual/"))
            if saved and not Path(saved[1]["capture"]).is_symlink():
                self._file(Path(saved[1]["capture"]))
            else:
                self._json(404, {"error": "Screen capture unavailable."})
        elif path.startswith("/maps/"):
            parts = path.split("/", 3)
            if len(parts) == 4 and _RUN_ID.fullmatch(parts[2]) and parts[2].endswith("-screen-map"):
                root = self.dashboard.root / "runs" / parts[2] / "mapping"
                target = (root / parts[3]).resolve()
                if (root.resolve().is_relative_to(self.dashboard.root / "runs")
                        and target.is_relative_to(root.resolve())
                        and (parts[3] in {"scenario.json", "approved-scenario.json", "scenario.xlsx"}
                             or re.fullmatch(r"screens/screen_\d+\.png", parts[3]))):
                    if parts[3] == "scenario.xlsx":
                        approved = root / "approved-scenario.json"
                        source = approved if approved.is_file() else root / "scenario.json"
                        if source.resolve().is_relative_to(root.resolve()) and source.is_file():
                            try:
                                payload = export_workbook(read_scenario(source))
                            except (ValueError, KeyError, TypeError, OSError, ModuleNotFoundError):
                                self._json(400, {"error": "The screen map could not be exported to Excel."})
                            else:
                                self._send(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", payload)
                            return
                    elif parts[3] == "scenario.json" and (draft := self.dashboard.map_document(parts[2])):
                        self._json(200, draft)
                        return
                    else:
                        self._file(target)
                        return
            self._json(404, {"error": "Screen map file not found."})
        elif path.startswith("/reports/"):
            parts = path.split("/", 3)
            if len(parts) == 4 and _RUN_ID.fullmatch(parts[2]):
                root = self.dashboard.root / "runs" / parts[2] / "report"
                target = (root / parts[3]).resolve()
                if (root.resolve().is_relative_to(self.dashboard.root / "runs")
                        and target.is_relative_to(root.resolve())
                        and (target.suffix in {".html", ".json", ".png", ".pdf"}
                             or (target.suffix == ".xlsx" and re.fullmatch(r"input-files/input-\d+\.xlsx", parts[3])))):
                    self._file(target)
                    return
            self._json(404, {"error": "Report file not found."})
        else:
            self._json(404, {"error": "Page not found."})

    do_HEAD = do_GET

    def do_POST(self):
        origin = f"http://{self.headers.get('Host')}"
        if (not self._host_ok() or self.headers.get("Origin") != origin
                or not secrets.compare_digest(self.headers.get("X-OSDiff-Token", ""), self.dashboard.token)):
            self._json(403, {"error": "Reload the dashboard and try again."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 64 * 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError("Invalid dashboard request.")
            spec = _read_json(self.rfile.read(length), None)
            if not isinstance(spec, dict):
                raise ValueError("Invalid dashboard request.")
            if self.path == "/api/manual-preview":
                from osdiff import design
                path = _path(self.dashboard.root, _required(spec, "png", "a Figma PNG"), ".png")
                digest = _required(spec, "referenceDigest", "the selected reference")
                self._send(200, "image/png", design.manual_preview(path, digest))
                return
            if self.path == "/api/manual-images":
                from osdiff import design
                source = Path(_required(spec, "source", "a Figma folder or PNG")).expanduser()
                self._json(200, {"images": design.manual_images(self.dashboard.root / source)})
                return
            if self.path == "/api/prepare-screen":
                self._json(200, self.dashboard.prepare_screen(spec))
                return
            if self.path == "/api/restore-screen":
                self.dashboard.restore_screen(spec.get("preparation"))
                self._json(200, {"ok": True})
                return
            if self.path == "/api/capture-screen":
                self._json(200, self.dashboard.capture_screen(spec))
                return
            if self.path == "/api/saved-captures":
                self._json(200, {"screens": self.dashboard.saved_captures(spec)})
                return
            if self.path == "/api/choose-input":
                self._json(200, choose_inputs(spec.get("kind"), self.dashboard.root))
                return
            if self.path == "/api/input-preview":
                try:
                    preview = input_preview(spec, self.dashboard.root)
                except (ValueError, OSError) as exc:
                    values = self.dashboard.config.get("crawler", {}).get("sensitiveValues", [])
                    names = self.dashboard.config.get("appium", {}).get("sensitiveEnvNames", [])
                    raise ValueError(redact_values(str(exc), [*values, *(os.getenv(name) for name in names)])[:500]) from exc
                self._json(200, preview)
                return
            if self.path == "/api/start":
                self.dashboard.start(spec)
            elif self.path == "/api/readiness":
                self.dashboard.start(spec, readiness_only=True)
            elif self.path == "/api/map-screens":
                self.dashboard.start_mapping(spec)
            elif self.path == "/api/mapping-input":
                self.dashboard.respond_to_mapping(spec)
            elif self.path == "/api/approve-map":
                self.dashboard.approve_mapping(spec)
            elif self.path == "/api/apps":
                self._json(200, {"apps": self.dashboard.list_apps(spec)})
                return
            elif self.path == "/api/design-screens":
                from osdiff import design

                system = _required(spec, "platform", "a platform")
                if system not in {"android", "ios"}:
                    raise ValueError("Choose Android or iOS.")
                app = _app_id(spec, "appId", "the app under test")
                self._json(200, {"screens": design.approved_screens(self.dashboard.root, system, app)})
                return
            elif self.path == "/api/store":
                self.dashboard.open_google_play(spec)
            else:
                self._json(404, {"error": "Page not found."})
                return
        except ExpiredPreparation as exc:
            self._json(409, {"error": str(exc), "code": "PREPARATION_EXPIRED"})
            return
        except (ValueError, OSError, SyntaxError) as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(202, {"ok": True})


def serve(root, config, port, open_browser, *, capture=None, device_lock=nullcontext):
    if not 0 <= port <= 65535:
        raise ValueError("Dashboard port must be between 0 and 65535.")
    dashboard = Dashboard(root, config, capture=capture, device_lock=device_lock)
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.daemon_threads = False  # Let an in-flight capture restore the device on exit.
        server.dashboard = dashboard
        url = f"http://127.0.0.1:{server.server_address[1]}"
        print(f"Local: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        import signal
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            with dashboard.lock:
                if not dashboard.capturing:
                    dashboard._finish_preparation()
    return 0
