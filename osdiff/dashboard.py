"""Loopback-only dashboard for launching and following existing comparison commands."""

from __future__ import annotations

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
from osdiff.fsutil import redact_values, write_json
from osdiff.readiness import APP_ID as _APP_ID, PREFIX as _READINESS_PREFIX
from osdiff.screen_map import INPUT_PREFIX, scenario_digest, validate_review
from osdiff.mapped_workbook import export_workbook
from osdiff.scenario_file import SCENARIO_EXTENSIONS, read_scenario

_EVIDENCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_RUN_ID = re.compile(r"\d{8}-\d{6}-\d{6}-[0-9a-f]{8}(?:-[a-z-]+)?")
_MODES = {"compare-installed", "run", "market-run"}
_EXIT_STATUS = {0: "COMPLETE", 1: "ERROR", 2: "FAIL", 3: "INVALID", 130: "CANCELLED"}
_ASSETS = {"/": "dashboard.html", "/dashboard.html": "dashboard.html",
           "/dashboard/dashboard.css": "dashboard/dashboard.css",
           "/dashboard/dashboard.js": "dashboard/dashboard.js",
           "/templates/figma-manifest.json": "docs/examples/figma-manifest.json",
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
        return []
    found = []
    for line in _optional_command([adb, "devices"]).splitlines()[1:]:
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
            continue
        found.append({
            "id": serial,
            "name": values.get("ro.product.model", "Android device"),
            "version": values.get("ro.build.version.release"),
            "api": values.get("ro.build.version.sdk"),
            "patch": values.get("ro.build.version.security_patch"),
            "virtual": serial.startswith("emulator-") or "1" in (values.get("ro.kernel.qemu"), values.get("ro.boot.qemu")),
        })
    return found


def _ios_inventory():
    if platform.system() != "Darwin":
        return {"supported": False, "devices": [], "versions": [], "profiles": []}

    simulator = _read_json(_optional_command(["xcrun", "simctl", "list", "-j"]), {})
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
    physical = _read_json(_optional_command(["xcrun", "xcdevice", "list", "--timeout", "3"]), [])
    targets.extend(
        {"id": row["identifier"], "name": row.get("modelName") or "iPhone",
         "version": row.get("operatingSystemVersion"), "virtual": False}
        for row in physical
        if row.get("available") and not row.get("simulator") and row.get("identifier")
        and row.get("platform") == "com.apple.platform.iphoneos"
    )
    return {"supported": True, "versions": versions, "devices": targets,
            "profiles": list(profile_versions), "profileVersions": profile_versions}


def _version_key(value):
    parts = tuple(int(part) for part in value.split(".") if part.isdigit())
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
            "devices": android_targets,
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
    scenarios = spec.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("Choose at least one JSON or Excel scenario file.")
    names = {"run-summary.json"}
    for scenario in scenarios:
        if not isinstance(scenario, str) or not scenario.strip():
            raise ValueError("Choose valid JSON or Excel scenario files.")
        if reviewed and scenario == str(reviewed[0]):
            path, data = scenario, reviewed[1]
        else:
            suffix = Path(scenario).suffix.lower()
            if suffix not in SCENARIO_EXTENSIONS:
                raise ValueError("Choose a .json or .xlsx scenario file.")
            path = _path(root, scenario, suffix)
            data = read_scenario(path)
        label = Path(path).name
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            raise ValueError(f"{label} requires a scenario name and a step list.")
        validate_review(data)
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
    from osdiff import design, installed

    system = spec["platform"]
    device = _target(spec, "device", devices_available)
    app = _app_id(spec, "baselineAppId", "the app under test")
    navigation = spec.get("designNavigation", "procedure")
    viewport = spec.get("designViewport", "native")
    if not isinstance(viewport, str):
        raise ValueError("Choose the device viewport or Match Figma.")
    density = design.viewport_density(viewport, spec.get("designDensity"), system,
                                     cfg.get("appium", {}).get("serverUrl", "http://127.0.0.1:4723"),
                                     current=navigation == "current")
    if navigation == "procedure":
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
            design.folder_references(folder, paths, scenarios, system, manifest=manifest, revision=revision)
            args.extend(["--design-folder", str(folder)])
        else:
            design.procedure_references(paths, scenarios, system, manifest=manifest, revision=revision)
        for path in paths:
            args.extend(["--scenario", path])
        args.extend(["--device", device, "--app-id", app])
        if manifest:
            args.extend(["--design-manifest", manifest])
        elif revision:
            args.extend(["--design-revision", revision])
    elif navigation in ("screen", "current"):
        revision = _required(spec, "designRevision", "a design revision")
        name = _required(spec, "designScreenName", "a screen name")
        png = _path(root, _required(spec, "designPng", "a reference PNG"), ".png")
        budget = spec.get("designBudget", .005)
        top, bottom = spec.get("designIgnoreTop", 0), spec.get("designIgnoreBottom", 0)
        map_path = design.approved_map_path(root, spec.get("designMap")) if navigation == "screen" else None
        design.direct_reference(Path(png), revision, name, system, app, screen_map=map_path, budget=budget,
                                ignore_top=top, ignore_bottom=bottom)
        args.extend(["--device", device, "--app-id", app, "--reference-png", png, "--design-revision", revision,
                     "--screen-name", name, "--max-changed-ratio", str(budget)])
        args.extend(["--approved-map", str(map_path)] if map_path else ["--current-screen"])
        if top or bottom:
            args.extend(["--ignore-top", str(top), "--ignore-bottom", str(bottom)])
    else:
        raise ValueError("Choose a way to reach the design screen.")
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


class Dashboard:
    def __init__(self, root, config):
        self.root = root.resolve()
        config = (self.root / config).resolve()
        self.config = json.loads(config.read_text(encoding="utf-8"))
        url = urlsplit(self.config.get("appium", {}).get("serverUrl", "http://127.0.0.1:4723"))
        if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("The local dashboard requires a loopback Appium server URL.")
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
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
        if self.job and self.job["status"] == "RUNNING":
            raise ValueError("Wait for the active job to finish.")

    def _begin(self, spec, phase, message, target, arguments):
        self.job = {"id": secrets.token_urlsafe(12), "status": "RUNNING", "mode": spec["mode"], "platform": spec["platform"],
                    "phase": phase, "exitCode": None, "report": None, "checks": [],
                    "log": deque([message], maxlen=250)}
        self.worker = threading.Thread(target=target, args=arguments, daemon=True)
        self.worker.start()

    def start(self, spec, *, readiness_only=False):
        with self.lock:
            self._require_idle()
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

    def respond_to_mapping(self, spec):
        with self.lock:
            prompt = self.job.get("mappingInput") if self.job else None
            decision = spec.get("decision")
            if (not prompt or not self._mapping_input or spec.get("promptId") != prompt["id"]
                    or decision not in ("continue", "skip", "stop")):
                raise ValueError("There is no matching mapping prompt to respond to.")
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
                if code == 0 and self.job["report"]:
                    summary = self.root / "runs" / self.job["report"] / "report" / "summary.json"
                    try:
                        status = _read_json(summary.read_text(encoding="utf-8"), {}).get("overallStatus", status)
                    except OSError:
                        pass
                self.job["status"] = status

    def open_google_play(self, spec):
        with self.lock:
            if self.job and self.job["status"] == "RUNNING":
                raise ValueError("Open the store after the active comparison finishes.")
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
                         "object-src 'none'; frame-ancestors 'self'; base-uri 'none'")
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
            if self.path == "/api/choose-input":
                self._json(200, {"paths": file_picker.choose_paths(spec.get("kind"), self.dashboard.root)})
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
        except (ValueError, OSError) as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(202, {"ok": True})


def serve(root, config, port, open_browser):
    if not 0 <= port <= 65535:
        raise ValueError("Dashboard port must be between 0 and 65535.")
    dashboard = Dashboard(root, config)
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.dashboard = dashboard
        url = f"http://127.0.0.1:{server.server_address[1]}"
        print(f"Local: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        server.serve_forever()
    return 0
