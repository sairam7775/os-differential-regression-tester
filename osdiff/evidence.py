"""Shared identity, coverage and failure rules for comparison evidence."""

from __future__ import annotations

from enum import Enum
import re
from typing import TypedDict


class ApplicationFacts(TypedDict):
    appId: str
    appVersion: str
    appBuild: str


class CaptureTarget(ApplicationFacts):
    platform: str
    osVersion: str


class DeviceIdentity(TypedDict, total=False):
    platform: str
    osVersion: str
    apiLevel: str
    securityPatch: str
    buildFingerprint: str


class ReplayEvidence(TypedDict):
    reproducedScreens: int
    failedPaths: list
    deterministicReset: bool
    blockedInputs: list


class FailureKind(str, Enum):
    SESSION = "session"
    TRANSPORT = "transport"
    ENVIRONMENT = "environment"
    CLEANUP = "cleanup"
    NAVIGATION = "navigation"
    ASSERTION = "assertion"
    EVIDENCE = "evidence"


INFRASTRUCTURE = frozenset({FailureKind.SESSION, FailureKind.TRANSPORT, FailureKind.ENVIRONMENT,
                            FailureKind.CLEANUP, FailureKind.EVIDENCE})


def known(value: object) -> bool:
    return type(value) in (str, int) and str(value).strip().casefold() not in {
        "", "unknown", "unavailable", "n/a", "null", "none", "undefined", "(null)", "<null>"
    }


def require_target(target: CaptureTarget) -> None:
    if not all(known(target.get(key)) for key in ("appId", "appVersion", "appBuild", "platform", "osVersion")):
        raise ValueError("Verify the app ID, version, build and OS before manual comparison.")


def os_identity(device: DeviceIdentity) -> tuple[str, ...]:
    fields = ("osVersion", "apiLevel", "securityPatch", "buildFingerprint")
    values = [str(device[key]).strip() if known(device.get(key)) else "" for key in fields]
    if device.get("platform") == "android":
        # Ignore brand/product/device and build signing tags.
        match = re.fullmatch(r"[^:/]+/[^:/]+/[^:/]+:([^:/]+/[^:/]+/[^:/]+):[^:/]+/[^:/]+", values[-1])
        values[-1] = match.group(1) if match and all(map(known, match.group(1).split("/"))) else ""
    return tuple(values)


def is_android_emulator(serial: str, properties: dict) -> bool:
    flags = [properties.get(key, "") for key in ("ro.kernel.qemu", "ro.boot.qemu")]
    if serial.startswith("emulator-") or "1" in flags:
        return True
    # Physical devices commonly omit both properties. A failed getprop must
    # raise at the caller, and unexpected values cannot establish a phone.
    if any(value not in {"", "0"} for value in flags):
        raise ValueError("Android virtualization flags could not be verified.")
    return False
