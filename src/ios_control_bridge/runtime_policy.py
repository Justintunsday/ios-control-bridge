"""Layered build-verification policy and controlled iOS 26 diagnostic gating.

Policy tiers:
  1. Verified Build Matrix: retains `("16.1.1", "20B101")` unchanged. No iOS 26
     build may be added here until real on-device verification evidence exists.
  2. Public / non-private API services (`device.info`, `weather.*`, `files.*`,
     `browser.search`, `browser.read`, and pure public EventKit `calendar.*`):
     not blocked by the 20B101 private-API gate; evaluated by actual runtime
     availability and TCC authorization.
  3. Unverified builds for private-API services:
     - Default mode: always return `unavailable` (`unverified_ios26_build` on
       iOS 26+, `unverified_os_build` on other unverified builds).
     - Explicit dual-key diagnostic mode (`--allow-unverified-diagnostic` AND
       `ICB_DIAGNOSTIC_UNVERIFIED=1`): permits controlled probing / readback
       testing on a real device while downgrading any verified probe to
       `status="partial"` (`complete_for_scope=False`,
       `reason="diagnostic_unverified_build"`) with `diagnostic_unverified=True`
       in `data` so unverified runs never impersonate verified capabilities.
"""
from contextlib import contextmanager
import contextvars
import os

from .result import result

VERIFIED_BUILD = ("16.1.1", "20B101")
VERIFIED_BUILDS = {
    "settings": (VERIFIED_BUILD,),
    "alarms": (VERIFIED_BUILD,),
    "reminders": (VERIFIED_BUILD,),
    "apps": (VERIFIED_BUILD,),
    "activities": (VERIFIED_BUILD,),
    "siri": (VERIFIED_BUILD,),
    "browser.open": (VERIFIED_BUILD,),
}
DIAGNOSTIC_ENV_VAR = "ICB_DIAGNOSTIC_UNVERIFIED"

_ALLOW_DIAGNOSTIC_FLAG = contextvars.ContextVar("icb_allow_unverified_diagnostic", default=False)


def parse_major_version(version):
    if not isinstance(version, dict):
        return None
    raw = version.get("ProductVersion")
    if not isinstance(raw, str) or not raw:
        return None
    head = raw.split(".", 1)[0]
    return int(head) if head.isdigit() else None


def is_ios26(version):
    major = parse_major_version(version)
    return major is not None and major >= 26


def build_tuple(version):
    if not isinstance(version, dict):
        return (None, None)
    return (version.get("ProductVersion"), version.get("ProductBuildVersion"))


def is_verified_build(version, service="default"):
    if version is None:
        return False
    allowed = VERIFIED_BUILDS.get(service, (VERIFIED_BUILD,))
    return build_tuple(version) in allowed


def unverified_build_reason(version):
    if is_ios26(version):
        return "unverified_ios26_build"
    return "unverified_os_build"


def diagnostic_env_enabled():
    return os.environ.get(DIAGNOSTIC_ENV_VAR) == "1"


def diagnostic_flag_enabled():
    return bool(_ALLOW_DIAGNOSTIC_FLAG.get())


def diagnostic_mode_active():
    return diagnostic_flag_enabled() and diagnostic_env_enabled()


@contextmanager
def diagnostic_unverified_context(enabled):
    token = _ALLOW_DIAGNOSTIC_FLAG.set(bool(enabled))
    try:
        yield
    finally:
        _ALLOW_DIAGNOSTIC_FLAG.reset(token)


def subprocess_env_for_helper(version, service="default"):
    """Return environment dict for a native helper subprocess.

    Only passes `ICB_DIAGNOSTIC_UNVERIFIED=1` to child helpers when the
    dual-key diagnostic mode is explicitly active on an unverified build.
    """
    env = dict(os.environ)
    if not is_verified_build(version, service) and diagnostic_mode_active():
        env[DIAGNOSTIC_ENV_VAR] = "1"
    else:
        env.pop(DIAGNOSTIC_ENV_VAR, None)
    return env


def check_private_api_build(operation, version, request_id=None, *, service="default"):
    """Enforce the verified-build gate for private-API services.

    Returns `(gate_error_result, is_diagnostic_run)`.
    """
    if version is None:
        return result(operation, "unavailable", reason="not_ios", request_id=request_id), False
    if is_verified_build(version, service):
        return None, False
    if diagnostic_flag_enabled():
        if not diagnostic_env_enabled():
            return result(
                operation,
                "unavailable",
                reason="diagnostic_env_required",
                data={
                    "os_version": version.get("ProductVersion"),
                    "os_build": version.get("ProductBuildVersion"),
                    "required_env": f"{DIAGNOSTIC_ENV_VAR}=1",
                    "verified_builds": [f"{v}/{b}" for v, b in VERIFIED_BUILDS.get(service, (VERIFIED_BUILD,))],
                },
                request_id=request_id,
            ), False
        return None, True
    return result(
        operation,
        "unavailable",
        reason=unverified_build_reason(version),
        request_id=request_id,
    ), False


def annotate_diagnostic_result(output, version, *, service="default"):
    """Mark an unverified diagnostic execution honestly and prevent `verified` spoofing."""
    if not isinstance(output, dict):
        return output
    if is_verified_build(version, service):
        return output
    annotated = dict(output)
    raw_data = annotated.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else ({} if raw_data is None else {"result": raw_data})
    data["diagnostic_unverified"] = True
    data["verified_build"] = False
    if isinstance(version, dict):
        data["os_version"] = version.get("ProductVersion")
        data["os_build"] = version.get("ProductBuildVersion")
    data["diagnostic_probe_status"] = annotated.get("status")
    annotated["data"] = data
    if annotated.get("status") == "verified":
        annotated["status"] = "partial"
        annotated["complete_for_scope"] = False
        annotated["reason"] = "diagnostic_unverified_build"
    else:
        annotated["complete_for_scope"] = False
    return annotated
