"""Provision and stop virtual Android/iOS targets with explicit runtime identity.

These helpers may install SDK images, recreate named AVDs/simulators, wipe virtual
device data, and stop owned processes. Physical market-run uses osdiff.market
instead. Every ADB operation on an owned emulator must include its selected serial.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path


def _run(args, check=True, capture=True, env=None, input_text=None, timeout=120):
    """Run a bounded SDK/ADB/simctl command, raising on timeout or checked nonzero exit."""
    try:
        p = subprocess.run(
            args,
            text=True,
            input=input_text,
            capture_output=capture,
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Command timed out after {timeout}s: {' '.join(map(str, args))}") from exc
    if check and p.returncode:
        raise RuntimeError((p.stderr or p.stdout or "").strip())
    return (p.stdout or "").strip()


def which(name):
    """Resolve a tool through PATH without executing it."""
    return shutil.which(name)


def android_sdk_root():
    """Resolve an explicit SDK path or the host's standard Android Studio location."""
    explicit = os.getenv("ANDROID_SDK_ROOT") or os.getenv("ANDROID_HOME")
    if explicit:
        return explicit
    system = platform.system()
    if system == "Darwin":
        path = Path.home() / "Library" / "Android" / "sdk"
    elif system == "Windows" and os.getenv("LOCALAPPDATA"):
        path = Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"
    else:
        path = Path.home() / "Android" / "Sdk"
    return str(path) if path.is_dir() else None


def android_tool_env():
    """Resolve the Android SDK and Java environment for child processes."""
    env = os.environ.copy()
    if sdk := android_sdk_root():
        env["ANDROID_HOME"] = sdk
        platform_tools = str(Path(sdk) / "platform-tools")
        path = env.get("PATH", os.defpath).split(os.pathsep)
        env["PATH"] = os.pathsep.join([platform_tools, *(entry for entry in path if entry != platform_tools)])
    if platform.system() == "Darwin" and not env.get("JAVA_HOME"):
        try:
            java_home = _run(["/usr/libexec/java_home"], timeout=7)
        except (OSError, RuntimeError):
            java_home = ""
        if java_home:
            env["JAVA_HOME"] = java_home
    return env


def android_system_images():
    """Enumerate installed emulator images without contacting the SDK repository."""
    root = android_sdk_root()
    if not root:
        return []
    images = []
    for path in sorted((Path(root) / "system-images").glob("android-*/*/*/system.img")):
        api, tag, abi = path.parts[-4:-1]
        version = api.removeprefix("android-")
        if version.split(".")[0].isdigit():
            images.append({"version": version, "tag": tag, "abi": abi})
    return images


def android_build_tool(name):
    """Return an installed SDK build tool or its PATH alternative."""
    root = android_sdk_root()
    executable = f"{name}.exe" if platform.system() == "Windows" else name
    candidates = (Path(root) / "build-tools").glob(f"*/{executable}") if root else ()
    versions = sorted(candidates, key=lambda path: tuple(
        int(part) for part in path.parent.name.split(".") if part.isdigit()
    ))
    return str(versions[-1]) if versions else which(executable)


def sdk_tool(name):
    """Find command-line tools in known SDK layouts before falling back to PATH."""
    root = android_sdk_root()
    candidates = []
    if root:
        exe = f"{name}.bat" if platform.system() == "Windows" else name
        candidates += [
            Path(root) / "cmdline-tools" / "latest" / "bin" / exe,
            Path(root) / "cmdline-tools" / "bin" / exe,
            Path(root) / "tools" / "bin" / exe,
        ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return which(name)


def emulator_path():
    """Find the SDK's platform-specific emulator executable or its PATH alternative."""
    root = android_sdk_root()
    exe = "emulator.exe" if platform.system() == "Windows" else "emulator"
    if root and (Path(root) / "emulator" / exe).exists():
        return str(Path(root) / "emulator" / exe)
    return which("emulator")


def adb_path():
    """Find ADB in SDK platform-tools or on PATH."""
    root = android_sdk_root()
    exe = "adb.exe" if platform.system() == "Windows" else "adb"
    if root and (Path(root) / "platform-tools" / exe).exists():
        return str(Path(root) / "platform-tools" / exe)
    return which("adb")


def _adb_serials(adb):
    """List authorized ADB targets to avoid emulator serial collisions."""
    lines = _run([adb, "devices"], check=False).splitlines()
    return {
        line.split()[0]
        for line in lines
        if "\tdevice" in line and len(line.split()) >= 2
    }


def choose_emulator_port(adb=None, start=5554, stop=5680):
    """Choose a currently unused even console port and its deterministic emulator serial.
    
    The socket check is not a reservation; the single-run lock does not cover
    other programs that could claim the port before emulator startup."""
    used_serials = _adb_serials(adb) if adb else set()
    for port in range(start, stop + 1, 2):
        if f"emulator-{port}" in used_serials:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.1)
        try:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                continue
        finally:
            sock.close()
        return port
    raise RuntimeError(f"No free Android emulator port found between {start} and {stop}.")


def _delete_avd(avdmanager, avd):
    """Request deletion of the named virtual device; failure is ignored by the baseline."""
    _run([avdmanager, "delete", "avd", "--name", avd], check=False)


def _create_avd(avdmanager, image, avd, device):
    """Create/replace a named AVD with the requested SDK image and device profile."""
    try:
        p = subprocess.run(
            [
                avdmanager, "create", "avd", "--force", "--name", avd,
                "--package", image, "--device", device,
            ],
            input="no\n", text=True, capture_output=True, timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("AVD creation timed out after 120 seconds") from exc
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or "AVD creation failed").strip())


def prepare_android(
    api,
    avd,
    image_tag="google_apis",
    abi="x86_64",
    device="pixel",
    recreate=True,
    boot_timeout_seconds=240,
    *,
    local_only=False,
):
    """Install the requested image, launch an isolated emulator, and verify actual API level.
    
    The returned handle owns its process, ADB path, serial, port, and log. Data is
    wiped and animations disabled on this virtual target; errors attempt cleanup."""
    sdkmanager = sdk_tool("sdkmanager")
    avdmanager = sdk_tool("avdmanager")
    emulator = emulator_path()
    adb = adb_path()
    installed = {"version": str(api), "tag": image_tag, "abi": abi} in android_system_images()
    if local_only and not installed:
        raise RuntimeError(f"Android API {api} image ({image_tag}, {abi}) is not installed locally.")
    missing = [
        name
        for name, value in [
            ("sdkmanager", sdkmanager or installed),
            ("avdmanager", avdmanager),
            ("emulator", emulator),
            ("adb", adb),
        ]
        if not value
    ]
    if missing:
        raise RuntimeError("Missing Android tools: " + ", ".join(missing))

    image = f"system-images;android-{api};{image_tag};{abi}"
    if not installed:
        _run([sdkmanager, "platform-tools", "emulator", image], check=True, timeout=900)

    if recreate:
        _delete_avd(avdmanager, avd)
        _create_avd(avdmanager, image, avd, device)
    else:
        existing = _run([emulator, "-list-avds"], check=False).splitlines()
        if avd not in existing:
            _create_avd(avdmanager, image, avd, device)

    port = choose_emulator_port(adb)
    serial = f"emulator-{port}"
    log = Path.cwd() / f"{avd}.emulator.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            emulator,
            "-avd",
            avd,
            "-port",
            str(port),
            "-no-window",
            "-no-audio",
            "-no-boot-anim",
            "-no-snapshot",
            "-wipe-data",
        ],
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    log_handle.close()

    info = {
        "udid": serial,
        "port": port,
        "process": proc,
        "log": str(log),
        "adb": adb,
        "requestedApiLevel": str(api),
        "systemImage": image,
    }

    try:
        deadline = time.time() + int(boot_timeout_seconds)
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"Android emulator {avd} exited during startup. See {log}."
                )
            serials = _adb_serials(adb)
            if serial in serials:
                complete = _run(
                    [adb, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                    check=False,
                ).strip()
                if complete == "1":
                    break
            time.sleep(2)
        else:
            raise RuntimeError(
                f"Android emulator {avd} ({serial}) did not boot within "
                f"{boot_timeout_seconds} seconds. See {log}."
            )

        actual_api = _run(
            [adb, "-s", serial, "shell", "getprop", "ro.build.version.sdk"],
            check=True,
        ).strip()
        if actual_api != str(api).split(".")[0]:
            raise RuntimeError(
                f"Android AVD runtime mismatch: requested API {api}, "
                f"but {serial} booted API {actual_api}."
            )

        for key in [
            "window_animation_scale",
            "transition_animation_scale",
            "animator_duration_scale",
        ]:
            _run(
                [adb, "-s", serial, "shell", "settings", "put", "global", key, "0"],
                check=False,
            )

        info["actualApiLevel"] = actual_api
        for key, prop in (
            ("osVersion", "ro.build.version.release"),
            ("securityPatch", "ro.build.version.security_patch"),
            ("buildFingerprint", "ro.build.fingerprint"),
        ):
            try:
                info[key] = _run([adb, "-s", serial, "shell", "getprop", prop], timeout=8)
            except (OSError, RuntimeError):
                pass
        return info
    except Exception:
        stop_android(info)
        raise


def stop_android(info):
    """Kill the owned emulator by explicit serial, then wait/terminate/kill its process."""
    if not info:
        return
    try:
        _run([info["adb"], "-s", info["udid"], "emu", "kill"], check=False)
    except Exception:
        pass
    proc = info.get("process")
    if proc is not None:
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def ios_runtimes():
    """Return available Xcode simulator runtimes on macOS, or an empty list on other hosts."""
    if platform.system() != "Darwin":
        return []
    data = json.loads(_run(["xcrun", "simctl", "list", "runtimes", "-j"]))
    return [runtime for runtime in data["runtimes"] if runtime.get("isAvailable")]


def _matching_ios_runtime(runtime_version):
    """Select an exact version first, then an unambiguous runtime name match."""
    requested = str(runtime_version)
    runtimes = ios_runtimes()
    exact = [r for r in runtimes if str(r.get("version")) == requested]
    if exact:
        return exact[0]
    named = [r for r in runtimes if requested in r.get("name", "")]
    if len(named) == 1:
        return named[0]
    if len(named) > 1:
        raise RuntimeError(
            f"iOS runtime value {requested!r} is ambiguous. Use an exact version."
        )
    raise RuntimeError(f"iOS Simulator runtime {requested} is not installed.")


def prepare_ios(runtime_version, device_type, sim_name, recreate=True):
    """Create/reuse and boot a named simulator, verifying its requested runtime identifier.
    
    Matching/mismatched named simulators can be deleted. These operations must not
    be used as physical iPhone or market-installed app reset mechanisms."""
    if platform.system() != "Darwin":
        raise RuntimeError("iOS Simulator testing requires macOS with Xcode.")

    runtime = _matching_ios_runtime(runtime_version)
    dtypes = json.loads(_run(["xcrun", "simctl", "list", "devicetypes", "-j"]))[
        "devicetypes"
    ]
    dtype = next((d for d in dtypes if d["name"] == device_type), None)
    if not dtype:
        raise RuntimeError(f"Simulator device type {device_type!r} is not installed.")

    devices = json.loads(_run(["xcrun", "simctl", "list", "devices", "-j"]))[
        "devices"
    ]
    matching = []
    mismatched = []
    for runtime_id, group in devices.items():
        for device in group:
            if device.get("name") != sim_name or not device.get("isAvailable", False):
                continue
            if runtime_id == runtime["identifier"]:
                matching.append(device)
            else:
                mismatched.append(device)

    # Names are user-controlled. Never delete an existing simulator by name.
    if recreate:
        matching = []
    if len(matching) > 1:
        raise RuntimeError("Multiple simulators match this name. Select a unique simulator.")
    if matching and matching[0].get("deviceTypeIdentifier", dtype["identifier"]) != dtype["identifier"]:
        raise RuntimeError("Existing simulator has a different device type.")
    already_booted = bool(matching and matching[0].get("state") in {"Booted", "Booting"})
    if matching:
        udid = matching[0]["udid"]
    else:
        udid = _run(
            [
                "xcrun",
                "simctl",
                "create",
                sim_name,
                dtype["identifier"],
                runtime["identifier"],
            ]
        )

    try:
        if not already_booted:
            _run(["xcrun", "simctl", "boot", udid], check=False)
        _run(["xcrun", "simctl", "bootstatus", udid, "-b"], timeout=300)

        current = json.loads(_run(["xcrun", "simctl", "list", "devices", "-j"]))["devices"]
        valid = any(
            runtime_id == runtime["identifier"]
            and any(device.get("udid") == udid for device in group)
            for runtime_id, group in current.items()
        )
        if not valid:
            raise RuntimeError(
                f"iOS simulator runtime mismatch for {sim_name}: requested {runtime_version}."
            )
    except (Exception, KeyboardInterrupt):
        if not already_booted:
            stop_ios({"udid": udid, "createdForRun": not matching})
        raise

    return {
        "udid": udid,
        "startedByRun": not already_booted,
        "createdForRun": bool(recreate),
        "runtimeVersion": str(runtime.get("version")),
        "runtimeIdentifier": runtime["identifier"],
        "buildFingerprint": runtime.get("buildversion"),
    }


def stop_ios(info):
    """Attempt to shut down only the returned simulator UDID; shutdown errors are ignored."""
    if not info or not info.get("startedByRun", True):
        return
    try:
        _run(["xcrun", "simctl", "shutdown", info["udid"]], check=False)
        if info.get("createdForRun"):
            _run(["xcrun", "simctl", "delete", info["udid"]], check=False)
    except Exception:
        pass
