#!/usr/bin/env python3
"""Command-line orchestration for OS differential comparisons.

Market mode inspects two preinstalled physical-device builds. Virtual modes
provision emulators/simulators and use an operator-supplied binary.
Installed-app mode compares two apps on a shared device. This module
owns Appium process handles, run directories, report generation, and exit codes.
See docs/UI-Review-Guide.pdf for usage and docs/BASELINE_ASSESSMENT.md
for unresolved validity, locking, and privacy issues in the imported baseline.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL_ROOT = HERE
sys.path.insert(0, str(TOOL_ROOT))

from osdiff import DISPLAY_NAME, devices, report_metadata
from osdiff.evidence import known, os_identity, require_target
from osdiff.scenario_file import read_scenario, validate_artifact_paths
from osdiff.compare import compare_platform, prepare_report_dir, write_report
from osdiff.fsutil import private_dir, redact_values, write_json, write_text
from osdiff.report_inputs import snapshot_inputs


class VirtualOSIdentityError(RuntimeError):
    """The booted targets lack a verified OS difference."""


def load_config(path):
    """Read JSON and attach the absolute config path/directory for relative resolution."""
    p = Path(path).resolve()
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg["_configPath"] = str(p)
    cfg["_configDir"] = str(p.parent)
    return cfg


def resolve_path(cfg, value):
    """Expand user/environment references; resolve relative paths beside the config file."""
    p = Path(os.path.expandvars(str(value))).expanduser()
    if p.is_absolute():
        return str(p.resolve())
    base = Path(cfg.get("_configDir", TOOL_ROOT))
    return str((base / p).resolve())


def command_exists(cmd):
    """Check PATH availability only; this does not prove the command can execute."""
    return shutil.which(cmd) is not None


def appium_bin():
    """Prefer the tool-local Appium launcher, then fall back to PATH."""
    local = (
        TOOL_ROOT
        / ".node"
        / "node_modules"
        / ".bin"
        / ("appium.cmd" if platform.system() == "Windows" else "appium")
    )
    if local.exists():
        return str(local)
    return shutil.which("appium")


def appium_env():
    """Resolve the Android SDK, Java, and tool-local Appium driver home."""
    env = devices.android_tool_env()
    local_home = TOOL_ROOT / ".appium"
    if local_home.exists():
        env["APPIUM_HOME"] = str(local_home)
    return env


def appium_ready(url):
    from osdiff.readiness import _server_ready
    return _server_ready(url)


def _redact_file(path, env_names, secrets=()):
    """Remove configured values from the retained server log."""
    path = Path(path)
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        values = [*secrets, *(os.getenv(name) for name in env_names)]
        clean = redact_values(text, values)
        path.write_text(clean, encoding="utf-8")
        if path.read_text(encoding="utf-8") != clean:
            raise OSError("Log verification failed")
    except Exception:
        path.unlink(missing_ok=True)


def start_appium(cfg, run_root=None):
    """Reuse a responding server or start a local server and return its ownership handle.

    Only plain HTTP loopback endpoints can be started locally."""
    appium_cfg = cfg.get("appium", {})
    url = appium_cfg.get("serverUrl", "http://127.0.0.1:4723")
    if appium_ready(url):
        return {"process": None, "external": True, "log": None}

    exe = appium_bin()
    if not exe:
        raise RuntimeError(
            "Appium is not installed. Run scripts/setup-local.sh or scripts/setup-local.ps1."
        )

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RuntimeError("Unsupported Appium server URL")
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if parsed.scheme != "http" or parsed.query or parsed.fragment or parsed.username:
        raise RuntimeError("Local Appium startup requires an HTTP URL without credentials, query or fragment.")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError(
            "Configured Appium server is not reachable. The tool only auto-starts a local server."
        )

    log_base = Path(run_root) if run_root else (TOOL_ROOT / "runs")
    private_dir(log_base)
    log = log_base / "appium.log"
    try:
        with log.open("w", encoding="utf-8") as log_handle:
            try:
                if os.name != "nt":
                    os.chmod(log, 0o600)
            except Exception:
                pass

            log_level = str(appium_cfg.get("logLevel", "error"))
            proc = subprocess.Popen(
                [
                    exe,
                    "--address",
                    "::1" if host == "::1" else "127.0.0.1",
                    "--base-path", parsed.path.rstrip("/") or "/",
                    "--port",
                    str(port),
                    "--log-level",
                    log_level,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                env=appium_env(),
            )
    except BaseException:
        stop_appium({"log": str(log)}, cfg)
        raise

    handle = {"process": proc, "external": False, "log": str(log)}
    try:
        deadline = time.monotonic() + int(appium_cfg.get("startupTimeoutSeconds", 30))
        while time.monotonic() < deadline and proc.poll() is None:
            if appium_ready(url) and proc.poll() is None:
                return handle
            time.sleep(0.5)
        raise RuntimeError("Appium did not start. Check its port and local driver setup.")
    except BaseException:
        stop_appium(handle, cfg)
        raise


def stop_appium(handle, cfg):
    """Stop only an owned Appium process, redact its log, and remove the log unless retained."""
    if not handle:
        return
    proc = handle.get("process")
    if proc is not None:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=8)
            except Exception:
                pass

    log = handle.get("log")
    if log:
        appium_cfg = cfg.get("appium", {})
        _redact_file(log, appium_cfg.get("sensitiveEnvNames", []), [
            *cfg.get("_privateIdentifiers", []), *cfg.get("crawler", {}).get("sensitiveValues", [])])
        if not bool(appium_cfg.get("saveServerLog", False)):
            try:
                Path(log).unlink()
            except Exception:
                pass


def _cleanup_old_runs(cfg, protected_paths=()):
    """Best-effort removal of old run directories when retentionDays is positive.
    
    Approved maps and current comparison inputs remain available for reuse."""
    days = int((cfg or {}).get("artifactPrivacy", {}).get("retentionDays", 0) or 0)
    if days <= 0:
        return
    runs = TOOL_ROOT / "runs"
    if not runs.exists():
        return
    cutoff = time.time() - (days * 86400)
    protected = [Path(path).resolve() for path in protected_paths]
    for child in runs.iterdir():
        try:
            if (child.name != ".display-recovery" and child.is_dir() and not child.is_symlink() and child.stat().st_mtime < cutoff
                    and not (child / "mapping" / "approved-scenario.json").is_file()
                    and not any(path.is_relative_to(child.resolve()) for path in protected)):
                shutil.rmtree(child)
        except Exception:
            # Retention is best effort and must never break a test run.
            pass


def _new_run_root(suffix="", cfg=None, *, protected_paths=()):
    """Create a private run directory named by local time, microseconds, token, and mode suffix."""
    _cleanup_old_runs(cfg, protected_paths)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    token = uuid.uuid4().hex[:8]
    name = f"{stamp}-{token}{suffix}"
    return private_dir((TOOL_ROOT / "runs" / name).resolve())


def _print_run_summary(summary):
    """Keep CLI JSON output and use concise progress logs in the dashboard."""
    if not os.getenv("OSDIFF_DASHBOARD"):
        print(json.dumps(summary, indent=2))


def _publish_dashboard(report_root):
    """Point the static report shortcut at the latest published run report."""
    report = report_root / "index.html"
    if not report.is_file() or not (report_root / "summary.json").is_file():
        return
    relative = report.resolve().relative_to(TOOL_ROOT.resolve()).as_posix()
    url = urllib.parse.quote(relative)
    write_text(
        TOOL_ROOT / "latest-report.html",
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Latest UI regression dashboard</title>
  <meta http-equiv="refresh" content="0; url={url}">
</head>
<body>
  <p><a href="{url}">Open the latest UI regression dashboard</a></p>
</body>
</html>
""",
    )


def _invalid_run_result(platform_name, reason, checkpoint="__execution__"):
    return {
        "platform": platform_name,
        "scenario": "__run__",
        "checkpoint": checkpoint,
        "comparisonStatus": "INVALID",
        "riskScore": 100,
        "severity": "Invalid",
        "reasons": [reason],
        "behaviorRegressions": [],
    }


@contextmanager
def _test_run(cfg, suffix, details, *, input_paths=(), sensitive_values=(), needs_appium=True):
    """Own the Appium lifecycle and preserve a report for interrupted test runs."""
    cfg = {**cfg, "_privateIdentifiers": list(sensitive_values)}
    protected = [*input_paths, *(row["capture"] for row in cfg.get("_manualCaptures", []))]
    run_root = _new_run_root(suffix, cfg, protected_paths=protected)
    report_root = prepare_report_dir(run_root / "report")
    appium_handle = None
    input_bundle = None
    input_archive = run_root / ".test-inputs.zip"
    try:
        if input_paths and cfg.get("artifactPrivacy", {}).get("attachOriginalInputs", True):
            names = cfg.get("appium", {}).get("sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"])
            secrets = [*sensitive_values, *cfg.get("crawler", {}).get("sensitiveValues", []),
                       *(os.getenv(name) for name in names)]
            input_bundle = snapshot_inputs(input_paths, input_archive, sensitive_values=secrets)
        if needs_appium:
            appium_handle = start_appium(cfg, run_root)
        yield run_root, report_root, input_bundle
    except (Exception, KeyboardInterrupt) as exc:
        if not (report_root / "summary.json").is_file():
            reason = "run_cancelled" if isinstance(exc, KeyboardInterrupt) else f"run_error: {type(exc).__name__}"
            if isinstance(exc, VirtualOSIdentityError):
                reason = "virtual_os_difference_unverified"
            failed = _invalid_run_result(details.get("platform", "run"), reason)
            try:
                summary = write_report(
                    report_root, [failed], cfg.get("projectName", "Mobile App"), run_details=details,
                    input_bundle=input_bundle,
                )
                print(f"PDF: {summary['pdfReport']}")
            except Exception as report_error:
                print(f"Unable to save the interrupted run report: {type(report_error).__name__}", file=sys.stderr)
        raise
    finally:
        input_archive.unlink(missing_ok=True)
        stop_appium(appium_handle, cfg)
        try:
            _publish_dashboard(report_root)
        except OSError as exc:
            print(f"Unable to update latest-report.html: {exc}", file=sys.stderr)


def _acquire_run_lock():
    """Hold an OS file lock until close, including after an unexpected process exit."""
    path = TOOL_ROOT / ".osdiff-run.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        raise RuntimeError(f"Unable to lock {path}; another osdiff run may be active: {exc}") from exc
    return fd


def _release_run_lock(lock):
    """Release by closing the descriptor. Keep the shared lock file in place."""
    if lock is not None:
        os.close(lock)


def scenario_files(args):
    """Resolve explicit scenario arguments from cwd, or enumerate tool-local JSON examples."""
    if args.scenario:
        return [str(Path(s).resolve()) for s in args.scenario]
    return [str(p.resolve()) for p in sorted((TOOL_ROOT / "scenarios").glob("*.json"))]


def runtime_for(cfg, platform_name, target, info):
    """Build virtual-target Appium/reset settings with config-relative app paths and privacy inputs."""
    platform_cfg = cfg[platform_name]
    out = {
        "udid": info["udid"],
        "appPath": resolve_path(cfg, platform_cfg["appPath"]),
        "deviceName": (
            platform_cfg.get("deviceType", "iPhone")
            if platform_name == "ios"
            else target
        ),
        "checkpointSettleSeconds": cfg.get("comparison", {}).get(
            "checkpointSettleSeconds", 0.25
        ),
        "noReset": bool(platform_cfg.get("noReset", False)),
        "strictScenarioEvidence": bool(platform_cfg.get("strictScenarioEvidence", False)),
        "sensitiveEnvNames": cfg.get("appium", {}).get(
            "sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"]
        ),
        "sensitiveRegions": cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {}),
        "screenMapPolicy": cfg.get("crawler", {}),
        "resetStrategy": platform_cfg.get(
            "autoResetStrategy",
            "android_clear_data" if platform_name == "android" else "ios_simulator_reinstall",
        ),
    }
    if platform_name == "android":
        out.update(
            adbPath=info.get("adb") or devices.adb_path(),
            appPackage=platform_cfg.get("appPackage"),
            appActivity=platform_cfg.get("appActivity"),
            autoGrantPermissions=bool(platform_cfg.get("autoGrantPermissions", False)),
        )
    else:
        out.update(bundleId=platform_cfg.get("bundleId"))
    return out


def _artifact_digest(path):
    import hashlib
    root = Path(path)
    digest = hashlib.sha256()
    for item in sorted(root.rglob("*")) if root.is_dir() else [root]:
        if item.is_symlink() and not item.resolve().is_relative_to(root.resolve()):
            raise ValueError("External symlink in the supplied application bundle.")
        if item.is_file():
            digest.update(item.relative_to(root).as_posix().encode() + b"\0")
            with item.open("rb") as handle:
                content = hashlib.sha256()
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    content.update(chunk)
                digest.update(content.digest())
    return digest.hexdigest()


def _artifact_details(platform, path, config):
    digest = _artifact_digest(path)
    facts = report_metadata.binary_details(platform, path)
    requested = config.get("appPackage" if platform == "android" else "bundleId")
    if requested and requested != facts.get("appId"):
        raise ValueError("Configured application ID does not match the verified binary ID.")
    if not all(known(facts.get(key)) for key in ("appId", "appVersion", "appBuild")):
        raise ValueError("Cannot verify the app ID, version and build. Check aapt or Info.plist.")
    return {**facts, "artifactSha256": digest}


def _verify_artifact(path, facts):
    if _artifact_digest(path) != facts["artifactSha256"]:
        raise ValueError("Application artifact changed during the comparison.")


def _virtual_runtime(cfg, platform_name, role, info, report_targets, app_details):
    runtime = runtime_for(cfg, platform_name, role, info)
    _verify_artifact(runtime["appPath"], app_details)
    target_key = "appPackage" if platform_name == "android" else "bundleId"
    if not runtime.get(target_key) and app_details.get("appId"):
        runtime[target_key] = app_details["appId"]
    if report_targets is not None:
        platform_cfg = cfg[platform_name]
        model = platform_cfg.get("deviceType" if platform_name == "ios" else "deviceProfile")
        report_targets.append({
            "platform": platform_name, "role": role,
            "appId": runtime.get("appPackage") or runtime.get("bundleId"),
            "appArtifact": Path(runtime["appPath"]).name,
            **app_details,
            **report_metadata.virtual_device_details(platform_name, info, model),
        })
    return runtime


def _verify_virtual_os_difference(platform_name, baseline, candidate):
    """Require two known, different OS identities from the booted virtual devices."""
    if platform_name == "android":
        old, new = (str(info.get("actualApiLevel") or "") for info in (baseline, candidate))
        different = old.isdecimal() and new.isdecimal() and int(old) != int(new)
    else:
        old, new = (str(info.get("runtimeVersion") or "") for info in (baseline, candidate))
        old_version, new_version = (
            _version_tuple(version) if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version) else None
            for version in (old, new)
        )
        different = bool(old_version and new_version and old_version != new_version)
    old_facts, new_facts = (os_identity({**target, "platform": platform_name}) for target in (baseline, candidate))
    if any(left and right and left != right for left, right in zip(old_facts[2:], new_facts[2:])):
        return
    if not different:
        raise VirtualOSIdentityError(
            f"Distinct booted {platform_name} OS versions or builds are required "
            f"(baseline {old or 'unknown'}, candidate {new or 'unknown'})."
        )


def ensure_app(path, platform_name):
    """Check binary existence and expected extension; app version/signature is not inspected."""
    app = Path(path)
    if not app.exists():
        raise RuntimeError(f"{platform_name} app not found: {app}")
    if platform_name == "ios" and app.suffix != ".app":
        raise RuntimeError(
            "This tool uses iOS Simulator and expects a simulator .app bundle, not an .ipa."
        )
    if platform_name == "android" and app.suffix.lower() != ".apk":
        raise RuntimeError("This tool expects an Android .apk.")


def _summaries_have_failures(summary):
    """Identify non-passed scenario statuses; nested assertions/actions need separate validation."""
    return any(entry.get("status") != "passed" for entry in summary)


def run_one_platform(cfg, platform_name, run_root, scenarios, *, report_targets=None):
    """Run baseline then candidate virtual targets, always attempting to stop each owned device."""
    from osdiff.runner import run_target
    server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
    platform_cfg = cfg[platform_name]
    app_path = resolve_path(cfg, platform_cfg["appPath"])
    ensure_app(app_path, platform_name)
    app_details = _artifact_details(platform_name, app_path, platform_cfg)
    from osdiff.screen_map import validate_review
    for scenario in scenarios:
        if isinstance(scenario, dict) and platform_name in scenario.get("platforms", [platform_name]):
            validate_review(scenario, platform=platform_name, app_id=app_details["appId"])
    execution = {"baseline": [], "candidate": []}

    if platform_name == "android":
        baseline = platform_cfg["baseline"]
        candidate = platform_cfg["candidate"]
        for target in (baseline, candidate):
            if "REPLACE_WITH_" in str(target.get("apiLevel", "")):
                raise RuntimeError(
                    "Edit Android baseline/candidate apiLevel values in config/local-config.json."
                )

        baseline_info = None
        try:
            print(f"[android] Starting baseline API {baseline['apiLevel']} ...")
            baseline_info = devices.prepare_android(
                baseline["apiLevel"],
                baseline["avdName"],
                platform_cfg.get("imageTag", "google_apis"),
                platform_cfg.get("abi", "x86_64"),
                platform_cfg.get("deviceProfile", "pixel"),
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
                local_only=bool(platform_cfg.get("localOnly", False)),
            )
            execution["baseline"] = run_target(
                server,
                _virtual_runtime(cfg, "android", "baseline", baseline_info, report_targets, app_details),
                "android",
                scenarios,
                run_root / "android" / "baseline",
            )
            if _summaries_have_failures(execution["baseline"]):
                print("[android] Baseline failed; final comparison will be marked INVALID.")
        finally:
            devices.stop_android(baseline_info)

        candidate_info = None
        try:
            print(f"[android] Starting candidate API {candidate['apiLevel']} ...")
            candidate_info = devices.prepare_android(
                candidate["apiLevel"],
                candidate["avdName"],
                platform_cfg.get("imageTag", "google_apis"),
                platform_cfg.get("abi", "x86_64"),
                platform_cfg.get("deviceProfile", "pixel"),
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
                local_only=bool(platform_cfg.get("localOnly", False)),
            )
            runtime = _virtual_runtime(cfg, "android", "candidate", candidate_info, report_targets, app_details)
            _verify_virtual_os_difference("android", baseline_info, candidate_info)
            execution["candidate"] = run_target(
                server, runtime,
                "android",
                scenarios,
                run_root / "android" / "candidate",
            )
            if _summaries_have_failures(execution["candidate"]):
                print("[android] Candidate failed; final comparison will record the failure.")
        finally:
            devices.stop_android(candidate_info)
        _verify_artifact(app_path, app_details)

    else:
        if platform.system() != "Darwin":
            raise RuntimeError("iOS local regression testing requires macOS with Xcode.")
        baseline = platform_cfg["baseline"]
        candidate = platform_cfg["candidate"]
        for target in (baseline, candidate):
            if "REPLACE_WITH_" in str(target.get("runtimeVersion", "")):
                raise RuntimeError(
                    "Edit iOS baseline/candidate runtimeVersion values in config/local-config.json."
                )

        baseline_info = None
        try:
            print(f"[ios] Starting baseline iOS {baseline['runtimeVersion']} ...")
            baseline_info = devices.prepare_ios(
                baseline["runtimeVersion"],
                platform_cfg["deviceType"],
                baseline["simulatorName"],
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
            )
            execution["baseline"] = run_target(
                server,
                _virtual_runtime(cfg, "ios", "baseline", baseline_info, report_targets, app_details),
                "ios",
                scenarios,
                run_root / "ios" / "baseline",
            )
            if _summaries_have_failures(execution["baseline"]):
                print("[ios] Baseline failed; final comparison will be marked INVALID.")
        finally:
            devices.stop_ios(baseline_info)

        candidate_info = None
        try:
            print(f"[ios] Starting candidate iOS {candidate['runtimeVersion']} ...")
            candidate_info = devices.prepare_ios(
                candidate["runtimeVersion"],
                platform_cfg["deviceType"],
                candidate["simulatorName"],
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
            )
            runtime = _virtual_runtime(cfg, "ios", "candidate", candidate_info, report_targets, app_details)
            _verify_virtual_os_difference("ios", baseline_info, candidate_info)
            execution["candidate"] = run_target(
                server, runtime,
                "ios",
                scenarios,
                run_root / "ios" / "candidate",
            )
            if _summaries_have_failures(execution["candidate"]):
                print("[ios] Candidate failed; final comparison will record the failure.")
        finally:
            devices.stop_ios(candidate_info)
        _verify_artifact(app_path, app_details)

    return execution


def _apply_auto_overrides(cfg, args, platform_name):
    """Apply explicit binary/OS/device overrides in-place; --app clears inferred app identity."""
    platform_cfg = cfg[platform_name]
    if getattr(args, "app", None):
        platform_cfg["appPath"] = str(Path(args.app).expanduser().resolve())
        # When a binary is supplied directly, allow Appium to infer identity unless
        # the operator explicitly provides it.
        if platform_name == "android":
            platform_cfg["appPackage"] = getattr(args, "app_package", None)
            platform_cfg["appActivity"] = getattr(args, "app_activity", None)
        else:
            platform_cfg["bundleId"] = getattr(args, "bundle_id", None)

    if getattr(args, "baseline_os", None):
        if platform_name == "android":
            platform_cfg["baseline"]["apiLevel"] = str(args.baseline_os)
        else:
            platform_cfg["baseline"]["runtimeVersion"] = str(args.baseline_os)
    if getattr(args, "candidate_os", None):
        if platform_name == "android":
            platform_cfg["candidate"]["apiLevel"] = str(args.candidate_os)
        else:
            platform_cfg["candidate"]["runtimeVersion"] = str(args.candidate_os)

    if platform_name == "ios" and getattr(args, "device_type", None):
        platform_cfg["deviceType"] = args.device_type

    if getattr(args, "unsafe_full_crawl", False):
        cfg.setdefault("crawler", {})["safeMode"] = False


def auto_crawl_one_platform(cfg, platform_name, run_root, *, report_targets=None):
    """Provision two virtual targets, discover baseline paths, replay candidate, and summarize coverage."""
    from osdiff.crawler import crawl_baseline, replay_candidate_graph, coverage_summary

    server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
    platform_cfg = cfg[platform_name]
    crawler_cfg = dict(cfg.get("crawler", {}))
    crawler_cfg["sensitiveValues"] = [*crawler_cfg.get("sensitiveValues", []), *(
        os.getenv(name) for name in cfg.get("appium", {}).get("sensitiveEnvNames", [])
        if os.getenv(name)
    )]
    crawler_cfg["sensitiveRegions"] = cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {})
    app_path = resolve_path(cfg, platform_cfg["appPath"])
    ensure_app(app_path, platform_name)
    app_details = _artifact_details(platform_name, app_path, platform_cfg)

    if platform_name == "android":
        baseline = platform_cfg["baseline"]
        candidate = platform_cfg["candidate"]
        for target in (baseline, candidate):
            if "REPLACE_WITH_" in str(target.get("apiLevel", "")):
                raise RuntimeError(
                    "Provide Android baseline/candidate API levels with --baseline-os/--candidate-os "
                    "or edit config/local-config.json."
                )

        baseline_info = None
        try:
            print(f"[android:auto] Discovering screens on baseline API {baseline['apiLevel']} ...")
            baseline_info = devices.prepare_android(
                baseline["apiLevel"],
                baseline["avdName"],
                platform_cfg.get("imageTag", "google_apis"),
                platform_cfg.get("abi", "x86_64"),
                platform_cfg.get("deviceProfile", "pixel"),
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
                local_only=bool(platform_cfg.get("localOnly", False)),
            )
            baseline_graph = crawl_baseline(
                server,
                _virtual_runtime(cfg, "android", "baseline", baseline_info, report_targets, app_details),
                "android",
                run_root / "android" / "baseline",
                crawler_cfg,
            )
        finally:
            devices.stop_android(baseline_info)

        candidate_info = None
        try:
            print(
                f"[android:auto] Replaying {baseline_graph.get('discoveredScreens',0)} "
                f"discovered screens on candidate API {candidate['apiLevel']} ..."
            )
            candidate_info = devices.prepare_android(
                candidate["apiLevel"],
                candidate["avdName"],
                platform_cfg.get("imageTag", "google_apis"),
                platform_cfg.get("abi", "x86_64"),
                platform_cfg.get("deviceProfile", "pixel"),
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
                local_only=bool(platform_cfg.get("localOnly", False)),
            )
            runtime = _virtual_runtime(cfg, "android", "candidate", candidate_info, report_targets, app_details)
            _verify_virtual_os_difference("android", baseline_info, candidate_info)
            candidate_replay = replay_candidate_graph(
                server, runtime,
                "android",
                baseline_graph,
                run_root / "android" / "candidate",
                crawler_cfg,
            )
        finally:
            devices.stop_android(candidate_info)
        _verify_artifact(app_path, app_details)

    else:
        if platform.system() != "Darwin":
            raise RuntimeError("iOS automatic crawling requires macOS with Xcode.")
        baseline = platform_cfg["baseline"]
        candidate = platform_cfg["candidate"]
        for target in (baseline, candidate):
            if "REPLACE_WITH_" in str(target.get("runtimeVersion", "")):
                raise RuntimeError(
                    "Provide iOS baseline/candidate runtime versions with --baseline-os/--candidate-os "
                    "or edit config/local-config.json."
                )

        baseline_info = None
        try:
            print(f"[ios:auto] Discovering screens on baseline iOS {baseline['runtimeVersion']} ...")
            baseline_info = devices.prepare_ios(
                baseline["runtimeVersion"],
                platform_cfg["deviceType"],
                baseline["simulatorName"],
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
            )
            baseline_graph = crawl_baseline(
                server,
                _virtual_runtime(cfg, "ios", "baseline", baseline_info, report_targets, app_details),
                "ios",
                run_root / "ios" / "baseline",
                crawler_cfg,
            )
        finally:
            devices.stop_ios(baseline_info)

        candidate_info = None
        try:
            print(
                f"[ios:auto] Replaying {baseline_graph.get('discoveredScreens',0)} "
                f"discovered screens on candidate iOS {candidate['runtimeVersion']} ..."
            )
            candidate_info = devices.prepare_ios(
                candidate["runtimeVersion"],
                platform_cfg["deviceType"],
                candidate["simulatorName"],
                recreate=bool(platform_cfg.get("recreateDeviceEachRun", True)),
            )
            runtime = _virtual_runtime(cfg, "ios", "candidate", candidate_info, report_targets, app_details)
            _verify_virtual_os_difference("ios", baseline_info, candidate_info)
            candidate_replay = replay_candidate_graph(
                server, runtime,
                "ios",
                baseline_graph,
                run_root / "ios" / "candidate",
                crawler_cfg,
            )
        finally:
            devices.stop_ios(candidate_info)
        _verify_artifact(app_path, app_details)

    return coverage_summary(baseline_graph, candidate_replay)


def _available_virtual_platforms(cfg, platforms, details):
    """Record the requested platforms that cannot participate in this run."""
    enabled, skipped = [], {}
    for system in platforms:
        if not cfg.get(system, {}).get("enabled", True):
            skipped[system] = "Disabled in configuration."
        elif system == "ios" and platform.system() != "Darwin":
            skipped[system] = "iOS Simulator requires macOS."
        else:
            enabled.append(system)
    details["skippedPlatforms"] = skipped
    for system, reason in skipped.items():
        print(f"[{system}] skipped. {reason}")
    return enabled


def _virtual_scope_results(details):
    return [
        _invalid_run_result(system, reason, "__platform_skipped__")
        for system, reason in details["skippedPlatforms"].items()
    ]


def auto_run_cmd(args):
    """Orchestrate virtual automatic discovery, artifacts, comparison, and the 0/2/3 result codes."""
    cfg = load_config(args.config)
    platforms = ["android", "ios"] if args.platform == "all" else [args.platform]
    if args.platform == "all" and getattr(args, "app", None):
        raise RuntimeError(
            "--app can only be used with one platform at a time. For --platform all, "
            "set android.appPath and ios.appPath in the config file."
        )

    for platform_name in platforms:
        _apply_auto_overrides(cfg, args, platform_name)

    details = {"mode": "auto-run", "platform": args.platform, "targets": []}
    with _test_run(cfg, "-auto", details) as (run_root, report_root, _):
        executed = _available_virtual_platforms(cfg, platforms, details)
        coverage = {}
        for platform_name in executed:
            coverage[platform_name] = auto_crawl_one_platform(
                cfg, platform_name, run_root, report_targets=details["targets"]
            )
        results = _virtual_scope_results(details)
        for platform_name in executed:
            results += compare_platform(
                run_root, platform_name, cfg["comparison"], report_root
            )

        summary = write_report(
            report_root,
            results,
            cfg.get("projectName", "Mobile App"),
            coverage=coverage,
            run_details=details,
        )
        write_json(report_root / "coverage.json", coverage)

        print("\nAutomatic crawl completed.")
        _print_run_summary(summary)
        for platform_name, item in coverage.items():
            print(
                f"[{platform_name}] discovered={item['discoveredBaselineScreens']} "
                f"reproduced={item['candidateScreensReproduced']} "
                f"coverage={item['coverageStatus']} "
                f"blockedUnsafe={item['blockedUnsafeActions']} "
                f"blockedInputs={item['blockedInputs']}"
            )
        print(f"Report: {report_root / 'index.html'}")
        print(f"PDF: {summary['pdfReport']}")
        if args.open:
            webbrowser.open((report_root / "index.html").as_uri())

        incomplete_coverage = any(
            item.get("coverageStatus") != "COMPLETE_WITHIN_POLICY"
            for item in coverage.values()
        )
        if summary["invalid"] or incomplete_coverage:
            return 3
        if summary["highRisk"]:
            return 2
        return 0

def _version_tuple(text):
    """Extract a three-part numeric version for prerequisite checks, or return None."""
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not match:
        return None
    return tuple(int(value or 0) for value in match.groups())


def _node_supported(version):
    """Apply the Node engine ranges used by this tool's setup scripts."""
    if not version:
        return False
    major, minor, _ = version
    return (major == 20 and minor >= 19) or (major == 22 and minor >= 12) or major >= 24


def _run_version(cmd, args):
    """Run a bounded version command and return its code and stdout/stderr detail."""
    try:
        result = subprocess.run([cmd, *args], text=True, capture_output=True, timeout=10)
        return result.returncode, (result.stdout or result.stderr).strip()
    except Exception as exc:
        return 1, str(exc)


def _appium_doctor(driver_name):
    """Run the selected driver's prerequisite checks in the tool-local Appium environment."""
    exe = appium_bin()
    if not exe:
        return False, "Appium not found"
    try:
        result = subprocess.run(
            [exe, "driver", "doctor", driver_name, "--json"],
            text=True,
            capture_output=True,
            timeout=90,
            env=appium_env(),
        )
        detail = (result.stdout or result.stderr or "").strip()
        return result.returncode == 0, detail[-1200:]
    except Exception as exc:
        return False, str(exc)


def _installed_appium_driver(driver_name):
    """Read the selected Appium installation's registered driver inventory."""
    executable = appium_bin()
    if not executable:
        return False, "Appium not found"
    try:
        result = subprocess.run(
            [executable, "driver", "list", "--installed", "--json"],
            capture_output=True, text=True, timeout=15, env=appium_env(),
        )
        if result.returncode:
            return False, (result.stderr or result.stdout).strip() or "Could not list Appium drivers"
        driver = json.loads(result.stdout).get(driver_name, {})
        if not driver.get("installed"):
            return False, f"{driver_name} is missing from the Appium driver inventory"
        return True, driver.get("version") or driver_name
    except (AttributeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return False, f"Could not read Appium driver inventory ({exc})"


def doctor(args):
    """Report mode/platform prerequisites; passing checks is not device or signing validation."""
    cfg = load_config(args.config)
    rows = []

    def add(name, ok, detail):
        rows.append((name, bool(ok), detail))

    mode = getattr(args, "mode", "all")
    requested_platform = getattr(args, "platform", "all")
    wants_virtual = mode in ("virtual", "all")
    wants_market = mode in ("market", "all")
    wants_android = requested_platform in ("android", "all") and bool(cfg.get("android", {}).get("enabled", True))
    wants_ios = requested_platform in ("ios", "all") and bool(cfg.get("ios", {}).get("enabled", True))

    add("Python >= 3.10", sys.version_info >= (3, 10), sys.version.split()[0])
    if command_exists("node"):
        rc, value = _run_version("node", ["--version"])
        node_version = _version_tuple(value)
        add("Node.js supported", rc == 0 and _node_supported(node_version), value)
    else:
        add("Node.js supported", False, "not found")
    if command_exists("npm"):
        rc, value = _run_version("npm", ["--version"])
        npm_version = _version_tuple(value)
        add("npm >= 10", rc == 0 and npm_version and npm_version[0] >= 10, value)
    else:
        add("npm >= 10", False, "not found")
    add("Appium", bool(appium_bin()), appium_bin() or "not found")

    if wants_android:
        adb = devices.adb_path()
        add("adb", bool(adb), adb or "not found")
        java_home = devices.android_tool_env().get("JAVA_HOME")
        add("JAVA_HOME", bool(java_home), java_home or "not set")
        add("Java", command_exists("java"), shutil.which("java") or "not found")
        ok, detail = _appium_doctor("uiautomator2")
        add("UiAutomator2 doctor", ok, detail or "no output")
        if wants_virtual:
            add(
                "ANDROID SDK root",
                bool(devices.android_sdk_root()),
                devices.android_sdk_root() or "ANDROID_SDK_ROOT / ANDROID_HOME not set",
            )
            for name, fn in [
                ("emulator", devices.emulator_path),
                ("sdkmanager", lambda: devices.sdk_tool("sdkmanager")),
                ("avdmanager", lambda: devices.sdk_tool("avdmanager")),
            ]:
                value = fn()
                add(name, bool(value), value or "not found")

    if wants_ios:
        if platform.system() != "Darwin":
            add("macOS for iOS", False, "iOS testing requires macOS")
        else:
            add("Xcode/xcrun", command_exists("xcrun"), shutil.which("xcrun") or "not found")
            try:
                result = subprocess.run(["xcodebuild", "-version"], text=True, capture_output=True, timeout=20)
                add("Xcode active", result.returncode == 0, (result.stdout or result.stderr).strip())
            except Exception as exc:
                add("Xcode active", False, str(exc))
            # The upstream XCUITest doctor can stall in its optional tunnel probe.
            ok, detail = _installed_appium_driver("xcuitest")
            add("XCUITest driver installed", ok, detail)

    print(f"\n{DISPLAY_NAME} — doctor ({mode}/{requested_platform})\n")
    for name, ok, detail in rows:
        compact = " ".join(str(detail).split())
        if len(compact) > 180:
            compact = compact[:177] + "..."
        print(f"{'PASS' if ok else 'FAIL':4}  {name:24}  {compact}")
    if wants_ios and wants_market and platform.system() == "Darwin":
        print("Verify real-device WebDriverAgent signing and connectivity with check-readiness.")
    return 1 if any(not row[1] for row in rows) else 0


def list_targets(args):
    """Print configured virtual-target availability; emulator listing currently lacks a timeout."""
    print("\nAndroid AVDs")
    emulator = devices.emulator_path()
    if emulator:
        result = subprocess.run([emulator, "-list-avds"], text=True, capture_output=True)
        print(result.stdout.strip() or "(none)")
    else:
        print("(emulator tool not found)")

    if platform.system() == "Darwin":
        print("\niOS Simulator runtimes")
        try:
            for runtime in devices.ios_runtimes():
                print(
                    f"- {runtime.get('name')}  version={runtime.get('version')}  "
                    f"id={runtime.get('identifier')}"
                )
        except Exception as exc:
            print(f"(unable to read: {exc})")


def open_report(args):
    """Resolve a report file/directory and open its existing local HTML page."""
    path = Path(args.report).resolve()
    if path.is_dir():
        path = path / "index.html"
    if not path.exists():
        raise SystemExit(f"Report not found: {path}")
    webbrowser.open(path.as_uri())
    print(path)


def run_cmd(args):
    """Run explicit scenarios on enabled virtual platforms and return comparison exit status."""
    from osdiff import screen_map

    cfg = load_config(args.config)
    scenarios = scenario_files(args)
    if not scenarios:
        raise RuntimeError("No scenario files found.")
    missing_scenarios = [path for path in scenarios if not Path(path).exists()]
    if missing_scenarios:
        raise RuntimeError("Scenario file(s) not found: " + ", ".join(missing_scenarios))
    documents = [read_scenario(path) for path in scenarios]
    validate_artifact_paths(documents)
    for document in documents:
        screen_map.validate_review(document)

    details = {"mode": "run", "platform": args.platform, "targets": []}
    with _test_run(cfg, "", details, input_paths=scenarios) as (run_root, report_root, input_bundle):
        platforms = ["android", "ios"] if args.platform == "all" else [args.platform]
        executed = _available_virtual_platforms(cfg, platforms, details)
        for platform_name in executed:
            run_one_platform(cfg, platform_name, run_root, documents, report_targets=details["targets"])
        results = _virtual_scope_results(details)
        for platform_name in executed:
            results += compare_platform(
                run_root, platform_name, cfg["comparison"], report_root
            )
        summary = write_report(
            report_root, results, cfg.get("projectName", "Mobile App"), run_details=details,
            coverage=screen_map.write_coverage(report_root, documents, results, platforms=executed),
            input_bundle=input_bundle,
        )
        print("\nCompleted.")
        _print_run_summary(summary)
        print(f"Report: {report_root / 'index.html'}")
        print(f"PDF: {summary['pdfReport']}")
        if args.open:
            webbrowser.open((report_root / "index.html").as_uri())

        # Exit code contract: 0=pass/review only, 2=OS regression, 3=invalid/incomplete.
        if summary["invalid"]:
            return 3
        if summary["highRisk"]:
            return 2
        return 0



def compare_installed_cmd(args):
    """Compare two preinstalled apps using the same scenarios on one device."""
    from osdiff import installed, screen_map

    app_ids = (args.baseline_app_id, args.candidate_app_id)
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", app_id) for app_id in app_ids):
        raise ValueError("Supply valid package or bundle IDs for both installed apps")
    if app_ids[0].casefold() == app_ids[1].casefold():
        raise ValueError("The baseline and candidate need distinct installed app IDs")
    if not args.device.strip():
        raise ValueError("Supply the serial or UDID of the device carrying both apps")

    cfg = load_config(args.config)
    platform_name = args.platform
    scenario_paths = scenario_files(args)
    scenarios = installed.load_scenarios(scenario_paths, platform_name)
    server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
    runtime = {
        "udid": args.device,
        "preinstalled": True,
        "noReset": True,
        "checkpointSettleSeconds": cfg["comparison"].get("checkpointSettleSeconds", 0.25),
        "sensitiveEnvNames": cfg["appium"].get("sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"]),
        "sensitiveRegions": cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {}),
        "screenMapPolicy": cfg.get("crawler", {}),
    }

    details = {
        "mode": "compare-installed", "platform": platform_name,
        "targets": [
            {"platform": platform_name, "role": role, "appId": app_id}
            for role, app_id in zip(("baseline", "candidate"), app_ids)
        ],
    }
    with _test_run(cfg, "-installed", details, input_paths=scenario_paths,
                   sensitive_values=(args.device,)) as (run_root, report_root, input_bundle):
        comparison = installed.run_pair(
            server, runtime, platform_name, app_ids, scenarios, run_root / platform_name
        )
        comparison_cfg = installed.comparison_config(cfg["comparison"], platform_name, app_ids)
        results = compare_platform(run_root, platform_name, comparison_cfg, report_root)
        if cleanup_error := comparison.get("sessionCleanupError"):
            results.append(_invalid_run_result(platform_name, cleanup_error, "__session_cleanup__"))
        summary = write_report(
            report_root, results, cfg.get("projectName", "Mobile App"), installed_apps=comparison, run_details=details,
            coverage=screen_map.write_coverage(report_root, scenarios, results),
            input_bundle=input_bundle,
        )
        _print_run_summary(summary)
        print(f"Report: {report_root / 'index.html'}")
        print(f"PDF: {summary['pdfReport']}")
        if args.open:
            webbrowser.open((report_root / "index.html").as_uri())
        if summary["invalid"]:
            return 3
        if summary["highRisk"]:
            return 2
        return 0


def _inspect_design_target(driver, server, system, device_id, app_id, target):
    if not driver.is_app_installed(app_id):
        raise ValueError("The selected app is missing from the device.")
    device, apps = report_metadata.installed_details(driver, server, system, device_id, [app_id])
    target.update(device, **apps.get(app_id, {}))
    target["osVersion"] = driver.capabilities.get("platformVersion") or driver.capabilities.get("appium:platformVersion") or target.get("osVersion")


@contextmanager
def manual_device_lock():
    lock = _acquire_run_lock()
    try:
        yield
    finally:
        _release_run_lock(lock)


def capture_design_screen(cfg, system, device_id, app_id, name):
    """Dashboard capture. Use the CLI device lock without navigating the app."""
    import hashlib
    from PIL import Image
    from osdiff import design

    handle = None
    try:
        cfg = {**cfg, "_privateIdentifiers": [device_id]}
        folder = _new_run_root("-manual", cfg)
        handle = start_appium(cfg, folder)
        server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
        runtime = {"udid": device_id, "preinstalled": True, "noReset": True,
                   "sensitiveEnvNames": cfg["appium"].get("sensitiveEnvNames", []),
                   "sensitiveRegions": cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {}),
                   "screenMapPolicy": cfg.get("crawler", {})}
        target = {"platform": system, "role": "app", "appId": app_id}
        def inspect_capture(driver):
            observed = {}
            _inspect_design_target(driver, server, system, device_id, app_id, observed)
            require_target({**target, **observed})
            for key in ("appVersion", "appBuild", "osVersion"):
                if key in target and observed.get(key) != target[key]:
                    raise ValueError("Cannot confirm the same app version, build and OS throughout the capture.")
            target.update(observed)

        cleanup = design.capture_open_screen(server, runtime, system, app_id, folder, inspect_capture)
        run = json.loads((folder / "run-summary.json").read_text())[0]
        if cleanup or run["status"] != "passed":
            raise ValueError(cleanup or run.get("captureError") or "Could not verify the open screen.")
        path = folder / "open-screen/current/screen.png"
        # Keep the user label in metadata even when it contains path separators.
        stem = re.sub(r'[^\w .-]', "_", name)[:55].strip(" .") or "screen"
        path = path.rename(folder / f"capture-{stem}.png")
        with Image.open(path) as image:
            record = {"name": name, "file": path.name, "target": target, "size": list(image.size),
                      "systemInsets": run.get("systemInsets"),
                      "capturedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                      "digest": hashlib.sha256(path.read_bytes()).hexdigest()}
        write_json(folder / "capture.json", record)
        return {**record, "capture": str(path)}
    finally:
        stop_appium(handle, cfg)


def compare_design_cmd(args):
    """Compare one preinstalled app with approved Figma PNG exports."""
    from osdiff import design, installed
    from selenium.common.exceptions import WebDriverException

    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", args.app_id) or not args.device.strip():
        raise ValueError("Supply a connected device and a valid installed app ID.")
    cfg = load_config(args.config)
    system = args.platform
    server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
    review_layout = getattr(args, "review_layout", False) is True
    if review_layout and args.viewport == "match":
        raise ValueError("Choose native layout review or Match Figma.")
    cfg["comparison"]["reviewLayout"] = review_layout
    manual = cfg.get("_manualCaptures") if getattr(args, "manual_batch", False) else None
    if getattr(args, "manual_batch", False) and not manual:
        raise ValueError("Start a manual capture batch from the dashboard.")
    density = design.viewport_density(args.viewport, args.density, system, server, current=bool(manual) or args.current_screen)
    issues = None
    if manual:
        if args.scenario or args.design_manifest or args.design_folder or args.reference_png or args.screen_name:
            raise ValueError("Manual capture batches cannot include other navigation inputs.")
        revision, frames = design.manual_references(manual, args.design_revision, system, args.app_id,
            budget=args.max_changed_ratio, ignore_top=args.ignore_top, ignore_bottom=args.ignore_bottom,
            review_layout=review_layout)
    elif args.current_screen or args.approved_map:
        if (args.scenario or args.design_manifest or args.design_folder
                or not all((args.reference_png, args.design_revision, args.screen_name))):
            raise ValueError("Choose a design PNG, revision, and screen name for the selected navigation mode.")
        revision, frames, selected = design.direct_reference(
            Path(args.reference_png).expanduser().resolve(), args.design_revision, args.screen_name, system, args.app_id,
            screen_map=Path(args.approved_map).expanduser().resolve() if args.approved_map else None,
            budget=args.max_changed_ratio, ignore_top=args.ignore_top, ignore_bottom=args.ignore_bottom,
        )
        scenarios = [selected]
    else:
        if not args.scenario or any((
            args.reference_png, args.screen_name, args.ignore_top, args.ignore_bottom,
        )):
            raise ValueError("Choose procedure files with Figma PNG references or a design manifest.")
        scenarios = installed.load_scenarios(args.scenario, system)
        manifest = Path(args.design_manifest).expanduser().resolve() if args.design_manifest else None
        if args.design_folder:
            revision, frames, issues = design.folder_references(
                args.design_folder, args.scenario, scenarios, system, manifest=manifest, revision=args.design_revision)
        else:
            revision, frames = design.procedure_references(args.scenario, scenarios, system,
                                                           manifest=manifest, revision=args.design_revision)
    design.apply_comparison_options(frames, cfg["comparison"])
    runtime = {
        "udid": args.device, "preinstalled": True, "noReset": True,
        "checkpointSettleSeconds": cfg["comparison"].get("checkpointSettleSeconds", 0.25),
        "sensitiveEnvNames": cfg["appium"].get("sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"]),
        "sensitiveRegions": cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {}),
        "screenMapPolicy": cfg.get("crawler", {}),
    }
    target = {"platform": system, "role": "app", "appId": args.app_id}
    details = {"mode": "compare-design", "platform": system, "targets": [target],
               "designReference": {"revision": revision, "navigation": "current" if args.current_screen
                                   else "approved-screen" if args.approved_map else "procedure",
                                   "viewports": []}}
    if manual:
        target.update(manual[0]["target"])
        details["designReference"]["navigation"] = "manual"
        details["designReference"]["scope"] = cfg.get("_manualScope", {})
        details["designReference"]["captureTimes"] = [row["capturedAt"] for row in manual]
        details["designReference"]["viewports"] = [row["viewport"] for row in manual if row.get("viewport")]
    if issues is not None:
        details["designReference"]["folderBatch"] = True
    if args.approved_map:
        runtime["approvedDesignCheckpoint"] = next(iter(frames))[1]

    def inspect_session(driver):
        _inspect_design_target(driver, server, system, args.device, args.app_id, target)

    if args.viewport == "match" and not manual:
        for scenario in scenarios:
            sizes = {frame["screenshotSize"] for (name, _), frame in frames.items() if name == scenario["name"]}
            if len(sizes) > 1 and any(step["type"] != "checkpoint" for step in scenario["steps"]):
                raise ValueError("Split this procedure into one independent scenario per viewport to avoid repeating actions.")
    input_paths = [frame["png"] for frame in frames.values()]
    input_paths.extend(args.scenario or [])
    input_paths.extend(Path(path).expanduser() for path in (args.design_manifest, args.approved_map) if path)
    if args.design_folder:
        folder = Path(args.design_folder).expanduser().resolve()
        input_paths.extend(folder / filename for filename, _ in issues)
    with _test_run(cfg, "-design", details, input_paths=input_paths, sensitive_values=(args.device,),
                   needs_appium=bool(frames) and not manual) as (run_root, report_root, input_bundle):
        references = design.stage_references(frames, report_root, issues=issues)
        output = run_root / system
        verb = "Comparing saved captures for" if manual else "Capturing"
        print(f"{verb} {len(references)} mapped checkpoint(s) on {args.app_id}…", flush=True)
        failures = []
        capture_failures = []
        match_viewport = args.viewport == "match"
        if manual:
            design.stage_manual(manual, output)
        elif args.current_screen:
            cleanup = design.capture_open_screen(server, runtime, system, args.app_id, output, inspect_session)
            if cleanup:
                failures.append(cleanup)
        else:
            groups = {}
            for (scenario_name, _), frame in references.items():
                size = frame["screenshotSize"] if match_viewport else None
                groups.setdefault(size, set()).add(scenario_name)
            for size, selected in groups.items():
                evidence = {}
                if size:
                    details["designReference"]["viewports"].append(evidence)
                    print(f"Matching Android viewport to {design.viewport_name(size)}…", flush=True)
                context = design.android_viewport(args.device, size, density, evidence) if size else nullcontext()
                try:
                    with context:
                        cleanup = installed.run_preinstalled_target(
                            server, runtime, system, args.app_id,
                            [scenario if any(step["type"] != "checkpoint" for step in scenario["steps"]) else
                             {**scenario, "steps": [step for step in scenario["steps"] if
                                (scenario["name"], step["id"]) in references and
                                (not size or references[scenario["name"], step["id"]]["screenshotSize"] == size)]}
                             for scenario in scenarios if scenario["name"] in selected],
                            output / design.viewport_name(size) if size else output, inspect_session=inspect_session,
                        )
                except (RuntimeError, ValueError, OSError, WebDriverException) as exc:
                    if issues is None:
                        raise
                    viewport_name = design.viewport_name(size) if size else "native viewport"
                    capture_failures.append(_invalid_run_result(
                        system, f"Capture could not finish at {viewport_name} ({type(exc).__name__}).",
                        f"__design_capture_{len(capture_failures) + 1:03d}__"))
                    if size and not evidence.get("restored"):
                        break
                    continue
                if size:
                    print("Android display settings restored.", flush=True)
                if cleanup:
                    failures.append(cleanup)
        results = design.evaluate(output, report_root, system, references, cfg["comparison"], by_viewport=match_viewport)
        if manual:
            scope = details["designReference"]["scope"]
            scope.update(compared=sum(r["comparisonStatus"] != "INVALID" for r in results),
                         invalid=sum(r["comparisonStatus"] == "INVALID" for r in results))
        results.extend(capture_failures)
        for index, (filename, reason) in enumerate(issues or [], 1):
            row = _invalid_run_result(system, f"{filename}. {reason}", f"__design_png_{index:03d}__")
            row["designFrame"] = {"name": filename, "file": filename}
            results.append(row)
        if failures:
            results.append(_invalid_run_result(system, ", ".join(dict.fromkeys(failures)), "__session_cleanup__"))
        summary = write_report(report_root, results, cfg.get("projectName", "Mobile App"), run_details=details,
                               input_bundle=input_bundle)
        _print_run_summary(summary)
        print(f"Report: {report_root / 'index.html'}")
        print(f"PDF: {summary['pdfReport']}")
        return 3 if summary["invalid"] else 2 if summary["highRisk"] or summary["review"] else 0


def list_real_devices_cmd(args):
    """List authorized Android serials and Xcode-listed iOS devices without running the app."""
    from osdiff import market

    print("\nAndroid physical devices")
    if devices.adb_path():
        devices_found = []
        diagnostics = []
        for item in market.list_android_devices(diagnostics):
            serial = item.get("serial", "")
            try:
                if market._android_is_emulator(serial):
                    continue
            except (RuntimeError, ValueError, OSError):
                diagnostics.append("Unable to verify an Android device. Check ADB and authorization.")
                continue
            devices_found.append(item)
            print(
                f"- serial={serial} model={item.get('model','?')} "
                f"device={item.get('device','?')} product={item.get('product','?')}"
            )
        for message in diagnostics:
            print(message)
        if not devices_found and not diagnostics:
            print("(none)")
    else:
        print("(adb not found)")

    print("\niOS physical devices")
    if platform.system() != "Darwin":
        print("(requires macOS + Xcode)")
        return 0
    from osdiff.dashboard import _ios_inventory
    inventory = _ios_inventory()
    physical = [row for row in inventory["devices"] if not row["virtual"]]
    for row in physical:
        print(f"- {row['name']} {row['version']} ({row['id']})")
    for issue in inventory.get("diagnostics", []):
        print(issue)
    if not physical and not inventory.get("diagnostics"):
        print("(none detected)")
    return 0


def _market_invalid_result(platform_name, validation):
    """Create the synthetic INVALID report row for a failed provenance/environment gate."""
    reasons = list(validation.get("errors") or [])
    if not reasons:
        reasons = ["market_provenance_validation_failed"]
    return {
        "comparisonStatus": "INVALID",
        "riskScore": 100,
        "severity": "Critical",
        "platform": platform_name,
        "scenario": "market_provenance",
        "checkpoint": "__market_provenance__",
        "reasons": reasons,
        "behaviorRegressions": [],
        "visual": {},
        "hierarchyChangeRatio": 0.0,
        "images": {},
    }


def market_run_cmd(args):
    """Verify preinstalled builds and run scripted or automatic physical-device comparisons.
    
    No app binary is supplied by the normal market runtime. Preflight identity
    checks and policy-derived coverage still have the gaps in the baseline assessment."""
    from osdiff import market, screen_map
    from osdiff.crawler import crawl_baseline, replay_candidate_graph, coverage_summary

    cfg = load_config(args.config)
    platform_name = args.platform
    scenarios = None
    scenario_paths = []
    if getattr(args, "scenario", None):
        from osdiff import installed

        if args.unsafe_full_crawl:
            raise ValueError("--unsafe-full-crawl applies only to automatic market runs.")
        scenario_paths = scenario_files(args)
        scenarios = installed.load_scenarios(scenario_paths, platform_name)
        for scenario in scenarios:
            screen_map.validate_review(scenario, platform=platform_name, app_id=args.app_id)
    policy = cfg.get("marketMode", {})
    crawler_cfg = dict(cfg.get("crawler", {}))
    crawler_cfg["sensitiveValues"] = [
        *crawler_cfg.get("sensitiveValues", []),
        *(os.getenv(name) for name in cfg.get("appium", {}).get("sensitiveEnvNames", []) if os.getenv(name)),
    ]
    crawler_cfg["sensitiveRegions"] = cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {})
    if args.unsafe_full_crawl:
        crawler_cfg["safeMode"] = False

    details = {
        "mode": "market-run", "platform": platform_name,
        "targets": [
            {"platform": platform_name, "role": role, "appId": args.app_id}
            for role in ("baseline", "candidate")
        ],
    }
    with _test_run(cfg, "-market-real", details, input_paths=scenario_paths,
                   sensitive_values=(args.baseline_device, args.candidate_device)) as (run_root, report_root, input_bundle):
        server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
        if platform_name == "android":
            allowed = args.allow_android_installer or policy.get(
                "androidAllowedInstallers", ["com.android.vending"]
            )

            def probe(device_id):
                return market.probe_android_market_device(
                    device_id, args.app_id, allowed_installers=allowed, app_activity=args.app_activity)
        else:
            if platform.system() != "Darwin":
                raise RuntimeError("iOS market-run requires macOS with Xcode.")
            requires_attestation = bool(policy.get("iosRequireAppStoreAttestation", True))
            if requires_attestation and not args.ios_app_store_confirmed:
                raise RuntimeError(
                    "iOS market-run requires --ios-app-store-confirmed. XCUITest can verify "
                    "the preinstalled bundle/version/build, but public automation metadata does "
                    "not reliably prove App Store origin. Confirm both devices were installed "
                    "from the Apple App Store before proceeding."
                )

            def probe(device_id):
                return market.probe_ios_market_device(
                    server, device_id, args.app_id, app_store_confirmed=args.ios_app_store_confirmed)

        print(f"[market] Verifying baseline {platform_name} device and preinstalled app ...")
        baseline = probe(args.baseline_device)
        print(f"[market] Verifying candidate {platform_name} device and preinstalled app ...")
        candidate = probe(args.candidate_device)

        require_same_model = bool(
            args.require_same_model or policy.get("requireSameHardwareModel", False)
        )
        validation = market.validate_market_pair(
            baseline,
            candidate,
            require_same_model=require_same_model,
            require_matching_environment=bool(policy.get("requireMatchingEnvironment", True)),
        )
        provenance = market.write_provenance(
            report_root / "device-provenance.json", baseline, candidate, validation
        )

        print("\nMarket provenance gate")
        print(f"Baseline:  {baseline.get('model')} | OS {baseline.get('osVersion')} | "
              f"app {baseline.get('appVersion')} build {baseline.get('appBuild')}")
        print(f"Candidate: {candidate.get('model')} | OS {candidate.get('osVersion')} | "
              f"app {candidate.get('appVersion')} build {candidate.get('appBuild')}")
        print(f"Exact app version/build match: {validation.get('sameAppVersionAndBuild')}")
        print(f"Market provenance valid: {validation.get('valid')}")
        for warning in validation.get("warnings", []):
            print(f"WARNING: {warning}")

        if not validation.get("valid"):
            result = _market_invalid_result(platform_name, validation)
            summary = write_report(
                report_root,
                [result],
                cfg.get("projectName", "Mobile App"),
                provenance=provenance,
                run_details=details,
                input_bundle=input_bundle,
            )
            print("\nINVALID: market provenance gate failed.")
            _print_run_summary(summary)
            print(f"Report: {report_root / 'index.html'}")
            print(f"PDF: {summary['pdfReport']}")
            if args.open:
                webbrowser.open((report_root / "index.html").as_uri())
            return 3

        cleanup_results = []
        verification = {}

        def verify_capture_identity(role, before):
            try:
                verification[role] = market.market_capture_identity(before, probe(before["deviceId"]))
            except Exception:
                verification[role] = {"verified": False, "reason": "identity_probe_unavailable"}
            if not verification[role]["verified"]:
                validation["valid"] = False
                validation["errors"].append(f"{role}_post_capture_identity_unverified")

        if scenarios:
            coverage = None
            for role, device in (("baseline", baseline), ("candidate", candidate)):
                print(f"[market] Running {role} scenarios on the selected device ...")
                runtime = {
                    "udid": device["deviceId"], "preinstalled": True, "noReset": True,
                    "checkpointSettleSeconds": cfg["comparison"].get("checkpointSettleSeconds", 0.25),
                    "sensitiveEnvNames": cfg["appium"].get("sensitiveEnvNames", ["TEST_USER_EMAIL", "TEST_USER_PASSWORD"]),
                    "sensitiveRegions": crawler_cfg["sensitiveRegions"],
                    "screenMapPolicy": cfg.get("crawler", {}),
                }
                if platform_name == "android":
                    runtime["appActivity"] = device.get("appActivity")
                cleanup_error = installed.run_preinstalled_target(
                    server, runtime, platform_name, args.app_id, scenarios, run_root / platform_name / role,
                )
                verify_capture_identity(role, device)
                if not validation["valid"]:
                    break
                if cleanup_error:
                    cleanup_results.append(_invalid_run_result(
                        platform_name, cleanup_error, f"__{role}_session_cleanup__",
                    ))
                    if role == "baseline":
                        break
            comparison_cfg = installed.comparison_config(cfg["comparison"], platform_name, [args.app_id])
        else:
            comparison_cfg = cfg["comparison"]
            print("\n[market] Baseline automatic discovery on physical device ...")
            baseline_graph = crawl_baseline(
                server,
                market.market_runtime(
                    baseline,
                    platform_name,
                    reset_strategy=policy.get("androidResetStrategy") if platform_name == "android" else policy.get("iosResetStrategy"),
                    reset_command=policy.get("iosResetCommand") if platform_name == "ios" else None,
                ),
                platform_name,
                run_root / platform_name / "baseline",
                crawler_cfg,
            )
            verify_capture_identity("baseline", baseline)
            candidate_replay = {"reproducedScreens": 0, "failedPaths": [{"reason": "baseline_identity_changed"}]}
            if validation["valid"]:
                print(
                    f"[market] Replaying {baseline_graph.get('discoveredScreens', 0)} baseline screens "
                    "on candidate physical device ..."
                )
                candidate_replay = replay_candidate_graph(
                    server,
                    market.market_runtime(
                        candidate,
                        platform_name,
                        reset_strategy=policy.get("androidResetStrategy") if platform_name == "android" else policy.get("iosResetStrategy"),
                        reset_command=policy.get("iosResetCommand") if platform_name == "ios" else None,
                    ),
                    platform_name,
                    baseline_graph,
                    run_root / platform_name / "candidate",
                    crawler_cfg,
                )
                verify_capture_identity("candidate", candidate)
            coverage_item = coverage_summary(baseline_graph, candidate_replay)
            coverage = {platform_name: coverage_item}
            write_json(report_root / "coverage.json", coverage)

        validation["postCaptureIdentity"] = verification
        provenance = market.write_provenance(
            report_root / "device-provenance.json", baseline, candidate, validation
        )
        results = compare_platform(
            run_root, platform_name, comparison_cfg, report_root
        )
        results.extend(cleanup_results)
        if not validation["valid"]:
            results.append(_market_invalid_result(platform_name, validation))
        if scenarios:
            coverage = screen_map.write_coverage(report_root, scenarios, results)
        summary = write_report(
            report_root,
            results,
            cfg.get("projectName", "Mobile App"),
            coverage=coverage,
            run_details=details,
            provenance=provenance,
            input_bundle=input_bundle,
        )

        print("\nReal-device market comparison completed.")
        _print_run_summary(summary)
        if coverage and not scenarios:
            print(
                f"Coverage: {coverage_item.get('coverageStatus')} | "
                f"baseline discovered={coverage_item.get('discoveredBaselineScreens')} | "
                f"candidate reproduced={coverage_item.get('candidateScreensReproduced')}"
            )
        print(f"Report: {report_root / 'index.html'}")
        print(f"PDF: {summary['pdfReport']}")
        if args.open:
            webbrowser.open((report_root / "index.html").as_uri())

        if summary["invalid"]:
            return 3
        if summary["highRisk"]:
            return 2
        return 0

@contextmanager
def _mapping_runtime(cfg, args):
    """Use a selected installed app, or provision only the configured virtual baseline."""
    if args.device is not None:
        yield {"udid": args.device, "preinstalled": True, "noReset": True}, args.app_id
        return

    system = args.platform
    block = cfg[system]
    baseline = block["baseline"]
    app_path = resolve_path(cfg, block["appPath"])
    ensure_app(app_path, system)
    inferred = report_metadata.binary_details(system, app_path).get("appId")
    app_id = args.app_id or inferred
    if not app_id or (inferred and inferred != app_id):
        raise ValueError("Enter the package or bundle ID of the selected virtual app.")
    if system == "android":
        info = devices.prepare_android(
            baseline["apiLevel"], "OSDIFF_MAP_ANDROID", block.get("imageTag", "google_apis"),
            block.get("abi", "x86_64"), block.get("deviceProfile", "pixel"), local_only=True,
        )
        stop = devices.stop_android
    else:
        info = devices.prepare_ios(baseline["runtimeVersion"], block["deviceType"], "OSDIFF_MAP_IOS")
        stop = devices.stop_ios
    try:
        runtime = runtime_for(cfg, system, "baseline", info)
        runtime.update(noReset=True, autoGrantPermissions=False)
        runtime["appPackage" if system == "android" else "bundleId"] = app_id
        yield runtime, app_id
    finally:
        stop(info)


def map_screens_cmd(args):
    """Save a screen map and draft scenario without launching any comparison."""
    from osdiff import crawler, live_screen_map, readiness, screen_map

    keep_open = getattr(args, "keep_open", False)
    if keep_open and args.device is None:
        raise ValueError("Keep-open mapping needs an installed baseline app on a connected device.")
    if args.device is not None and not args.device.strip():
        raise ValueError("Select a connected device for the installed app.")
    if (args.device is not None or args.app_id) and not readiness.APP_ID.fullmatch(args.app_id or ""):
        raise ValueError("Enter the package or bundle ID of the selected app.")
    cfg = load_config(args.config)
    cfg["appium"]["saveServerLog"] = False
    folder = _new_run_root("-screen-map", cfg)
    output = folder / "mapping"
    policy = cfg.get("crawler", {})
    server = cfg["appium"].get("serverUrl", "http://127.0.0.1:4723")
    mapping = {"version": 1, "appId": args.app_id, "platform": args.platform, "screens": [],
               "coverageStatus": "PARTIAL", "resetIsolationStatus": "NON_DETERMINISTIC"}
    interactive = os.environ.get("OSDIFF_MAPPING_INPUT") == "1"

    def request_input(message, route, can_skip):
        print(screen_map.INPUT_PREFIX + json.dumps({"message": message, "route": route, "canSkip": can_skip}), flush=True)
        decision = sys.stdin.readline()
        if not decision or decision.strip() == "stop":
            raise screen_map.MappingStopped("Mapping stopped by the operator." if decision else
                                            "The dashboard disconnected while waiting for device input.")
        return decision.strip() == "continue"

    handle = None
    try:
        message = ("Attaching to the open baseline app to map its native screens…" if keep_open
                   else "Opening the baseline app to map its native screens…")
        print(message, flush=True)
        handle = start_appium(cfg, folder)
        with _mapping_runtime(cfg, args) as (runtime, app_id):
            runtime["skipUnlock"] = True
            runtime["waitForMappingInput"] = interactive
            runtime["keepAppOpen"] = keep_open
            driver = crawler._new_driver(server, runtime, args.platform)
            try:
                if not driver.is_app_installed(app_id):
                    raise screen_map.MappingBlocked("The selected app is missing from the baseline device.")
                options = {
                    "secrets": [runtime["udid"], *(os.getenv(name) for name in cfg["appium"].get("sensitiveEnvNames", []))],
                    "regions": cfg.get("artifactPrivacy", {}).get("sensitiveRegions", {}).get(args.platform, []),
                    "progress": lambda message: print(message, flush=True),
                    "request_input": request_input if interactive else None,
                }
                if keep_open:
                    mapping = live_screen_map.OpenScreenMap(driver, args.platform, app_id, output, policy, **options).run()
                else:
                    mapping = screen_map.crawl(driver, args.platform, app_id, output, policy,
                                               activity=runtime.get("appActivity"), **options)
            finally:
                driver.quit()
    except (screen_map.MappingBlocked, ValueError) as exc:
        mapping["error"] = str(exc)
    except Exception as exc:
        mapping["error"] = f"Screen mapping setup or cleanup failed ({type(exc).__name__}). Check your device and Appium setup."
    finally:
        stop_appium(handle, cfg)

    write_json(output / "scenario.json", screen_map.draft_scenario(folder.name, mapping))
    print(f"Screen map ID: {folder.name}")
    print(f"Draft scenario: {output / 'scenario.json'}")
    if mapping.get("error"):
        print(mapping["error"])
        return 3
    if mapping.get("stopReason"):
        print(f"Partial draft saved. {len(mapping['screens'])} screen state(s) mapped. {mapping['stopReason']}")
    else:
        print(f"Ready for review. {len(mapping['screens'])} screen state(s) mapped.")
    return 0


def dashboard_cmd(args):
    from osdiff.dashboard import serve

    return serve(TOOL_ROOT, args.config, args.port, args.open, capture=capture_design_screen, device_lock=manual_device_lock)


def check_readiness_cmd(args):
    from osdiff import readiness

    def driver_check(system):
        driver = "xcuitest" if system == "ios" else "uiautomator2"
        return _installed_appium_driver(driver)[0]

    return readiness.check(
        args, load_config(args.config), resolve_path=resolve_path,
        start_appium=start_appium, stop_appium=stop_appium, driver_check=driver_check,
    )


def main():
    """Parse CLI arguments and translate execution errors/cancellation into process exit codes."""
    parser = argparse.ArgumentParser(
        prog="osdiff",
        description=f"{DISPLAY_NAME} compares mobile UI across OS versions, installed apps, and Figma designs.",
    )
    parser.add_argument(
        "--config", default=str(TOOL_ROOT / "config" / "local-config.json")
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    doctor_parser = sub.add_parser("doctor", help="Check local prerequisites")
    doctor_parser.add_argument("--mode", choices=["virtual", "market", "all"], default="all")
    doctor_parser.add_argument("--platform", choices=["android", "ios", "all"], default="all")
    doctor_parser.set_defaults(func=doctor)
    readiness_parser = sub.add_parser("check-readiness", help="Verify local setup and launch preinstalled test apps")
    readiness_parser.add_argument("--mode", choices=["run", "compare-installed", "compare-design", "market-run"], required=True)
    readiness_parser.add_argument("--platform", choices=["android", "ios"], required=True)
    readiness_parser.add_argument("--device", help="Target for a same-device or single-app check")
    readiness_parser.add_argument("--app-id", action="append", help="Preinstalled package or bundle ID (repeatable)")
    readiness_parser.add_argument("--baseline-device")
    readiness_parser.add_argument("--candidate-device")
    readiness_parser.add_argument("--ios-app-store-confirmed", action="store_true")
    readiness_parser.set_defaults(func=check_readiness_cmd)
    map_parser = sub.add_parser("map-screens", help="Map one baseline app and save a draft scenario for review")
    map_parser.add_argument("--platform", choices=["android", "ios"], required=True)
    mapping_target = map_parser.add_mutually_exclusive_group(required=True)
    mapping_target.add_argument("--device", help="Connected device with the baseline app installed")
    mapping_target.add_argument("--virtual-baseline", action="store_true", help="Provision the configured virtual baseline")
    map_parser.add_argument("--app-id", help="Package or bundle ID of the selected app")
    map_parser.add_argument("--keep-open", action="store_true", help="Observe the currently open app without relaunching it")
    map_parser.set_defaults(func=map_screens_cmd)
    design_parser = sub.add_parser("compare-design", help="Compare an installed app with local Figma PNG exports")
    design_parser.add_argument("--platform", choices=["android", "ios"], required=True)
    design_parser.add_argument("--device", required=True)
    design_parser.add_argument("--app-id", required=True)
    design_parser.add_argument("--scenario", action="append", help="Local JSON or Excel scenario")
    design_parser.add_argument("--design-manifest", help="Local JSON mapping checkpoints to PNG exports, instead of Excel references")
    design_parser.add_argument("--design-folder", help="Compare every PNG in this local folder using procedure checkpoints")
    design_target = design_parser.add_mutually_exclusive_group()
    design_target.add_argument("--approved-map", help="Approved map containing the named screen")
    design_target.add_argument("--manual-batch", action="store_true", help=argparse.SUPPRESS)
    design_target.add_argument("--current-screen", action="store_true", help="Capture the currently open app screen")
    design_parser.add_argument("--screen-name", help="Screen name or approved screen ID")
    design_parser.add_argument("--reference-png", help="PNG for a named or currently open screen")
    design_parser.add_argument("--design-revision", help="Revision for an Excel or single-PNG reference")
    design_parser.add_argument("--max-changed-ratio", type=float, default=.005)
    design_parser.add_argument("--ignore-top", type=int, default=0, help="Ignore this many pixels at the top of a single PNG")
    design_parser.add_argument("--ignore-bottom", type=int, default=0, help="Ignore this many pixels at the bottom of a single PNG")
    design_parser.add_argument("--review-layout", action="store_true",
                               help="Review different full-screen sizes at equal width without a pixel verdict")
    design_parser.add_argument("--viewport", choices=["native", "match"], default="native")
    design_parser.add_argument("--density", help="Optional Android density in dpi when matching the viewport")
    design_parser.set_defaults(func=compare_design_cmd)
    list_parser = sub.add_parser("list-targets", help="List installed AVDs and iOS runtimes")
    list_parser.set_defaults(func=list_targets)
    run_parser = sub.add_parser("run", help="Run baseline and candidate OS comparison")
    run_parser.add_argument(
        "--platform", choices=["android", "ios", "all"], default="all"
    )
    run_parser.add_argument(
        "--scenario",
        action="append",
        help="Scenario JSON or Excel (.xlsx) file. Repeat for multiple. Default: all scenarios/*.json",
    )
    run_parser.add_argument("--open", action="store_true", help="Open HTML report when finished")
    run_parser.set_defaults(func=run_cmd)
    installed_parser = sub.add_parser(
        "compare-installed", help="Compare two preinstalled apps on one Android or iOS device"
    )
    installed_parser.add_argument("--platform", choices=["android", "ios"], required=True)
    installed_parser.add_argument("--device", required=True, help="ADB serial or iOS UDID")
    installed_parser.add_argument("--baseline-app-id", required=True, help="Baseline package or bundle ID")
    installed_parser.add_argument("--candidate-app-id", required=True, help="Candidate package or bundle ID")
    installed_parser.add_argument("--scenario", action="append", required=True, help="Scenario JSON or Excel (.xlsx) file (repeatable)")
    installed_parser.add_argument("--open", action="store_true", help="Open HTML report when finished")
    installed_parser.set_defaults(func=compare_installed_cmd)

    auto_parser = sub.add_parser(
        "auto-run",
        help="Automatically discover baseline screens and compare them on the candidate OS",
    )
    auto_parser.add_argument(
        "--platform", choices=["android", "ios", "all"], default="all"
    )
    auto_parser.add_argument(
        "--app",
        help="Test app binary: Android APK or iOS Simulator .app. Overrides config appPath.",
    )
    auto_parser.add_argument(
        "--baseline-os",
        help="Android API level or iOS Simulator runtime version for the baseline OS.",
    )
    auto_parser.add_argument(
        "--candidate-os",
        help="Android API level or iOS Simulator runtime version for the candidate/new OS.",
    )
    auto_parser.add_argument("--app-package", help="Android package ID. Optional when Appium can infer it.")
    auto_parser.add_argument("--app-activity", help="Android launch activity. Optional when Appium can infer it.")
    auto_parser.add_argument("--bundle-id", help="iOS bundle ID. Optional when Appium can infer it.")
    auto_parser.add_argument("--device-type", help="iOS Simulator device type, e.g. 'iPhone 16'.")
    auto_parser.add_argument(
        "--unsafe-full-crawl",
        action="store_true",
        help="Disable destructive-action keyword blocking. Use only with disposable test data.",
    )
    auto_parser.add_argument("--open", action="store_true", help="Open HTML report when finished")
    auto_parser.set_defaults(func=auto_run_cmd)
    real_parser = sub.add_parser(
        "list-real-devices",
        help="List connected physical Android/iOS devices for market-run",
    )
    real_parser.set_defaults(func=list_real_devices_cmd)

    market_parser = sub.add_parser(
        "market-run",
        help="Compare the same preinstalled market app on two physical devices",
    )
    market_parser.add_argument("--platform", choices=["android", "ios"], required=True)
    market_parser.add_argument(
        "--app-id", required=True,
        help="Android package ID or iOS bundle ID of the market-installed app",
    )
    market_parser.add_argument("--baseline-device", required=True, help="ADB serial or iOS UDID for old-OS device")
    market_parser.add_argument("--candidate-device", required=True, help="ADB serial or iOS UDID for new-OS device")
    market_parser.add_argument("--app-activity", help="Android launch activity if automatic resolution fails")
    market_parser.add_argument(
        "--allow-android-installer", action="append",
        help="Allowed Android installer package. Repeat as needed. Default: com.android.vending",
    )
    market_parser.add_argument(
        "--ios-app-store-confirmed", action="store_true",
        help="Attest that the preinstalled app on both iOS devices came from Apple App Store",
    )
    market_parser.add_argument(
        "--require-same-model", action="store_true",
        help="Make different baseline/candidate hardware models an INVALID condition",
    )
    market_parser.add_argument(
        "--unsafe-full-crawl", action="store_true",
        help="Disable destructive-action keyword blocking. Use only with disposable test accounts/data.",
    )
    market_parser.add_argument(
        "--scenario", action="append", help="Run explicit JSON or Excel (.xlsx) scenarios on both physical devices (repeatable)"
    )
    market_parser.add_argument("--open", action="store_true", help="Open HTML report when finished")
    market_parser.set_defaults(func=market_run_cmd)

    dashboard_parser = sub.add_parser("dashboard", help="Serve the local interactive dashboard")
    dashboard_parser.add_argument("--port", type=int, default=8765)
    dashboard_parser.add_argument("--open", action="store_true", help="Open the local dashboard in the browser")
    dashboard_parser.set_defaults(func=dashboard_cmd)

    open_parser = sub.add_parser("open-report", help="Open an existing report")
    open_parser.add_argument("report")
    open_parser.set_defaults(func=open_report)
    args = parser.parse_args()
    lock = None
    try:
        if args.cmd in {"run", "auto-run", "market-run", "compare-installed", "compare-design",
                        "check-readiness", "map-screens"}:
            lock = _acquire_run_lock()
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130
    except Exception as exc:
        ids = [value for key, value in vars(args).items() if "device" in key and isinstance(value, str)]
        try:
            config = load_config(args.config)
            ids.extend(config.get("crawler", {}).get("sensitiveValues", []))
            ids.extend(os.getenv(name) for name in config.get("appium", {}).get("sensitiveEnvNames", []))
        except (OSError, TypeError, ValueError, AttributeError):
            pass
        message = redact_values(str(exc).split("Stacktrace:")[0], ids)[:600]
        print(f"\nERROR: {message}", file=sys.stderr)
        return 1
    finally:
        _release_run_lock(lock)


if __name__ == "__main__":
    raise SystemExit(main())
