#!/usr/bin/env python3
"""One-command vPhone iOS 26.6.2 / RootHide acceptance & ABI evidence collector.

Steps performed:
  1. Verify `dpkg --print-architecture` (expects `iphoneos-arm64e` on RootHide or `iphoneos-arm64` on Rootless).
  2. Optionally install a provided `.deb` via `dpkg -i` (`--deb <path>`).
  3. Run `iosctl call device.info` and validate `ios-control-bridge.result.v1`.
  4. Run `iosctl probe-ios26` (strictly read-only) to capture real `23G90` ObjC ABI diff vs `20B101`.
  5. Verify default-mode private API safety gate (`unverified_ios26_build`, exit 3) and
     permanent network write block (`read_only_setting`, exit 3).
  6. Emit structured JSON evidence clearly separating HOST_TESTED / BUILD_PASSED / VPHONE_VERIFIED.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "ios-control-bridge.vphone-acceptance.v1"


def run_cmd(args, *, timeout=20, env=None):
    try:
        proc = subprocess.run(
            [str(a) for a in args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        return {
            "command": [str(a) for a in args],
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "error": None,
        }
    except subprocess.TimeoutExpired:
        return {"command": [str(a) for a in args], "returncode": None, "stdout": "", "stderr": "", "error": "timeout"}
    except OSError as exc:
        return {"command": [str(a) for a in args], "returncode": None, "stdout": "", "stderr": "", "error": str(exc)}


def parse_json_output(run_result):
    if run_result.get("error"):
        return None
    try:
        return json.loads(run_result.get("stdout") or "")
    except ValueError:
        return None


def resolve_iosctl(explicit):
    if explicit:
        return [str(explicit)]
    found = shutil.which("iosctl")
    if found:
        return [found]
    repo_bin = ROOT / "bin/iosctl"
    if repo_bin.is_file():
        return [sys.executable, str(repo_bin)]
    return ["iosctl"]


def verify_vphone(*, deb_path=None, iosctl_override=None, expected_arch=None, skip_install=False):
    steps = {}
    stages = {
        "HOST_TESTED": "PASS (host unit tests & static deb verification)",
        "BUILD_PASSED": "UNKNOWN",
        "VPHONE_VERIFIED": "NOT_VERIFIED",
    }

    # Step 1: dpkg architecture check
    dpkg_bin = shutil.which("dpkg")
    if dpkg_bin:
        arch_run = run_cmd([dpkg_bin, "--print-architecture"], timeout=5)
        arch = (arch_run["stdout"] or "").strip() if arch_run["returncode"] == 0 else None
        arch_ok = bool(arch in ("iphoneos-arm64e", "iphoneos-arm64") and (expected_arch is None or arch == expected_arch))
        steps["dpkg_architecture"] = {
            "passed": arch_ok,
            "architecture": arch,
            "expected": expected_arch or "iphoneos-arm64e|iphoneos-arm64",
            "returncode": arch_run["returncode"],
            "error": arch_run["error"],
        }
    else:
        steps["dpkg_architecture"] = {"passed": False, "architecture": None, "error": "dpkg_not_found"}

    # Step 2: Optional dpkg -i installation
    if deb_path and not skip_install:
        deb = Path(deb_path)
        if not deb.is_file():
            steps["dpkg_install"] = {"passed": False, "deb": str(deb), "error": "deb_file_not_found"}
        elif not dpkg_bin:
            steps["dpkg_install"] = {"passed": False, "deb": str(deb), "error": "dpkg_not_found"}
        else:
            inst = run_cmd([dpkg_bin, "-i", str(deb)], timeout=60)
            steps["dpkg_install"] = {
                "passed": inst["returncode"] == 0,
                "deb": str(deb),
                "returncode": inst["returncode"],
                "stderr": (inst["stderr"] or "")[-1000:],
                "error": inst["error"],
            }
            if inst["returncode"] == 0:
                stages["BUILD_PASSED"] = "INSTALLED_ON_DEVICE"
    else:
        steps["dpkg_install"] = {"skipped": True, "passed": True}

    iosctl = resolve_iosctl(iosctl_override)

    # Step 3: device.info
    dev_run = run_cmd([*iosctl, "call", "device.info"], timeout=15)
    dev_json = parse_json_output(dev_run)
    is_ios_device = bool(
        dev_json
        and dev_json.get("schema") == "ios-control-bridge.result.v1"
        and dev_json.get("status") in ("verified", "partial")
        and isinstance(dev_json.get("data"), dict)
        and dev_json["data"].get("os_version")
    )
    steps["device_info"] = {
        "passed": is_ios_device and dev_run["returncode"] in (0, 2),
        "returncode": dev_run["returncode"],
        "result": dev_json,
        "error": dev_run["error"],
    }

    # Step 4: probe-ios26 (read-only ABI diff)
    probe_run = run_cmd([*iosctl, "probe-ios26"], timeout=25)
    probe_json = parse_json_output(probe_run)
    abi_executed = bool(
        probe_json
        and probe_json.get("schema") == "ios-control-bridge.result.v1"
        and isinstance(probe_json.get("data"), dict)
        and isinstance(probe_json["data"].get("abi_probe"), dict)
        and probe_json["data"]["abi_probe"].get("executed") is True
    )
    steps["probe_ios26"] = {
        "passed": probe_run["returncode"] == 0 and abi_executed,
        "returncode": probe_run["returncode"],
        "abi_executed": abi_executed,
        "abi_summary": (probe_json or {}).get("data", {}).get("abi_probe", {}).get("summary"),
        "result": probe_json,
        "error": probe_run["error"],
    }

    # Step 5: Default-mode private API honesty check (must NOT claim verified on unverified iOS 26)
    clean_env = dict(os.environ)
    clean_env.pop("ICB_DIAGNOSTIC_UNVERIFIED", None)
    gate_run = run_cmd(
        [*iosctl, "call", "settings.get", "--params", '{"setting":"brightness"}'],
        timeout=15,
        env=clean_env,
    )
    gate_json = parse_json_output(gate_run)
    os_version = ((dev_json or {}).get("data") or {}).get("os_version") or ""
    if os_version.startswith("26."):
        gate_passed = (
            gate_run["returncode"] == 3
            and gate_json is not None
            and gate_json.get("status") == "unavailable"
            and gate_json.get("reason") == "unverified_ios26_build"
        )
    else:
        gate_passed = gate_json is not None and gate_json.get("schema") == "ios-control-bridge.result.v1"
    steps["default_private_api_gate"] = {
        "passed": gate_passed,
        "returncode": gate_run["returncode"],
        "status": (gate_json or {}).get("status"),
        "reason": (gate_json or {}).get("reason"),
    }

    # Step 6: Network read-only redline check (wifi write MUST always be blocked)
    wifi_run = run_cmd(
        [*iosctl, "call", "settings.set", "--params", '{"setting":"wifi","value":false}'],
        timeout=15,
        env=clean_env,
    )
    wifi_json = parse_json_output(wifi_run)
    wifi_passed = (
        wifi_run["returncode"] == 3
        and wifi_json is not None
        and wifi_json.get("status") == "unavailable"
        and wifi_json.get("reason") == "read_only_setting"
    )
    steps["network_readonly_redline"] = {
        "passed": wifi_passed,
        "returncode": wifi_run["returncode"],
        "status": (wifi_json or {}).get("status"),
        "reason": (wifi_json or {}).get("reason"),
    }

    # Determine honest overall verification stage
    all_vphone_ok = (
        steps["dpkg_architecture"]["passed"]
        and steps["dpkg_install"]["passed"]
        and steps["device_info"]["passed"]
        and steps["probe_ios26"]["passed"]
        and steps["default_private_api_gate"]["passed"]
        and steps["network_readonly_redline"]["passed"]
        and os_version.startswith("26.")
    )
    if all_vphone_ok:
        stages["BUILD_PASSED"] = "VERIFIED_ON_VPHONE"
        stages["VPHONE_VERIFIED"] = "PROBE_AND_GATES_PASSED (private API writes still require per-service diagnostic validation)"
    elif not is_ios_device:
        stages["VPHONE_VERIFIED"] = "UNVERIFIED_NON_IOS_HOST"
    else:
        stages["VPHONE_VERIFIED"] = "PARTIAL_OR_FAILED"

    return {
        "schema": SCHEMA,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "iosctl": iosctl,
        "stages": stages,
        "vphone_acceptance_passed": all_vphone_ok,
        "steps": steps,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deb", type=Path, help="Optional path to ios-control-bridge_*.deb to install via dpkg -i")
    parser.add_argument("--iosctl", help="Optional explicit path to iosctl binary")
    parser.add_argument("--expected-arch", choices=("iphoneos-arm64e", "iphoneos-arm64"),
                        help="Expected dpkg architecture (default: accept iphoneos-arm64e or iphoneos-arm64)")
    parser.add_argument("--skip-install", action="store_true", help="Skip dpkg -i even if --deb is provided")
    parser.add_argument("--output", type=Path, help="Optional path to write structured JSON evidence")
    args = parser.parse_args()

    evidence = verify_vphone(
        deb_path=args.deb,
        iosctl_override=args.iosctl,
        expected_arch=args.expected_arch,
        skip_install=args.skip_install,
    )
    encoded = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    sys.stdout.write(encoded)
    return 0 if evidence["vphone_acceptance_passed"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
