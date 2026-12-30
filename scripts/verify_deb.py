#!/usr/bin/env python3
"""Static verifier for ios-control-bridge RootHide & Rootless Debian packages.

Checks:
  1. Valid Debian ar archive (`!<arch>\\n`, `debian-binary == 2.0`, `control.tar.xz`, `data.tar.xz`).
  2. Zero path traversal (`..`, leading `/`, backslashes), duplicate entries, or absolute symlinks.
  3. Strict Architecture <-> path-layout pairing:
     - `iphoneos-arm64e` (RootHide): ZERO `var/jb/` paths allowed.
     - `iphoneos-arm64` (Rootless):  ALL paths MUST start with `var/jb/`.
  4. Maintainer scripts (`postinst`, `prerm`) pass `sh -n`.
  5. Mach-O header verification (thin 64-bit and universal/fat):
     - Every Mach-O binary must be `CPU_TYPE_ARM64` (`arm64` or `arm64e`),
       target `PLATFORM_IOS`, and contain a non-empty `LC_CODE_SIGNATURE`.
     - Every `.dylib` MUST contain an `arm64e` slice and `LC_CODE_SIGNATURE`.
     - With `--require-macho`, asserts all expected native helpers, launcher,
       and `.dylib` tweaks are present as signed iOS Mach-O binaries.
  6. Any LaunchDaemon plist under `LaunchDaemons/` MUST run as non-root `mobile`.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path, PurePosixPath
import plistlib
import struct
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ios_control_bridge.probe_ios26 import inspect_macho_bytes

EXPECTED_NATIVE_PATHS = (
    "usr/local/bin/iosctl",
    "usr/libexec/ios-control-bridge/icb-settings",
    "usr/libexec/ios-control-bridge/icb-alarms",
    "usr/libexec/ios-control-bridge/icb-apps",
    "usr/libexec/ios-control-bridge/icb-open-url",
    "usr/libexec/ios-control-bridge/icb-calendar",
    "usr/libexec/ios-control-bridge/icb-reminders",
    "usr/libexec/ios-control-bridge/icb-activities",
    "usr/libexec/ios-control-bridge/icb-siri-language",
    "usr/libexec/ios-control-bridge/icb-abi-probe",
    "usr/lib/TweakInject/icbridge.dylib",
    "usr/libexec/ios-control-bridge/siri/RequestObserver.dylib",
    "usr/libexec/ios-control-bridge/siri/NativeBridge.dylib",
)


def read_tar_xz(payload: bytes) -> tuple[dict[str, tuple[bytes, int]], dict[str, str]]:
    files: dict[str, tuple[bytes, int]] = {}
    links: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:xz") as tf:
        for item in tf:
            name = item.name.removeprefix("./")
            if not name or name.startswith("/") or ".." in PurePosixPath(name).parts or "\\" in name:
                raise AssertionError(f"Unsafe tar member path: {item.name!r}")
            if item.isdir():
                continue
            if name in files or name in links:
                raise AssertionError(f"Duplicate tar member: {name}")
            if item.isfile():
                extracted = tf.extractfile(item)
                assert extracted is not None
                files[name] = (extracted.read(), item.mode)
            elif item.issym():
                if item.linkname.startswith("/"):
                    raise AssertionError(f"Absolute symlink forbidden: {name} -> {item.linkname}")
                links[name] = item.linkname
            else:
                raise AssertionError(f"Unsupported tar member type: {name}")
    return files, links


def parse_deb(path: Path):
    raw = path.read_bytes()
    if raw[:8] != b"!<arch>\n":
        raise AssertionError(f"{path}: Not a Debian ar archive")
    pos = 8
    members: dict[str, bytes] = {}
    while pos < len(raw):
        hdr = raw[pos : pos + 60]
        if len(hdr) != 60 or hdr[-2:] != b"`\n":
            raise AssertionError(f"{path}: Malformed ar header at offset {pos}")
        name = hdr[:16].decode("ascii").strip().removesuffix("/")
        size = int(hdr[48:58])
        if name in members or size < 0 or pos + 60 + size > len(raw):
            raise AssertionError(f"{path}: Malformed ar member {name!r}")
        members[name] = raw[pos + 60 : pos + 60 + size]
        pos += 60 + size + (size % 2)
    assert set(members) == {"debian-binary", "control.tar.xz", "data.tar.xz"}, f"Unexpected members: {set(members)}"
    assert members["debian-binary"] == b"2.0\n", "Invalid debian-binary"

    ctrl_files, _ = read_tar_xz(members["control.tar.xz"])
    data_files, data_links = read_tar_xz(members["data.tar.xz"])

    assert "control" in ctrl_files, "Missing control file"
    fields: dict[str, str] = {}
    for line in ctrl_files["control"][0].decode("utf-8").splitlines():
        if line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields, ctrl_files, data_files, data_links


def is_macho_magic(data: bytes) -> bool:
    if len(data) < 4:
        return False
    magic_le = struct.unpack_from("<I", data, 0)[0]
    magic_be = struct.unpack_from(">I", data, 0)[0]
    return magic_le == 0xFEEDFACF or magic_be in (0xCAFEBABE, 0xCAFEBABF)


def verify_deb(path: Path, *, require_macho: bool = False) -> dict:
    fields, ctrl_files, data_files, data_links = parse_deb(path)
    arch = fields.get("Architecture")
    assert arch in ("iphoneos-arm64e", "iphoneos-arm64"), f"Unexpected Architecture: {arch}"

    all_paths = list(data_files.keys()) + list(data_links.keys())
    assert all_paths, "Empty data.tar.xz"

    if arch == "iphoneos-arm64e":
        for p in all_paths:
            assert not p.startswith("var/jb/") and p != "var/jb", (
                f"RootHide package MUST NOT contain var/jb prefix: {p}"
            )
    else:
        for p in all_paths:
            assert p.startswith("var/jb/"), f"Rootless package MUST place all files under var/jb/: {p}"

    # Verify maintainer scripts via sh -n
    for script_name in ("postinst", "prerm"):
        assert script_name in ctrl_files, f"Missing maintainer script: {script_name}"
        with tempfile.NamedTemporaryFile("wb", suffix=".sh", delete=True) as tf:
            tf.write(ctrl_files[script_name][0])
            tf.flush()
            res = subprocess.run(["sh", "-n", tf.name], capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"{script_name} failed sh -n: {res.stderr}"

    macho_verified = {}
    launchdaemons_verified = 0
    for p, (content, _mode) in data_files.items():
        if p.endswith(".plist") and "LaunchDaemons/" in p:
            pl = plistlib.loads(content)
            assert pl.get("UserName") == "mobile", f"{p}: LaunchDaemon MUST run as mobile, not root"
            assert pl.get("GroupName") == "mobile", f"{p}: LaunchDaemon GroupName MUST be mobile"
            launchdaemons_verified += 1
        elif is_macho_magic(content):
            info = inspect_macho_bytes(content)
            assert info.get("is_macho"), f"{p}: failed Mach-O parse"
            assert info.get("all_platform_ios"), f"{p}: missing PLATFORM_IOS: {info}"
            assert all(a in ("arm64", "arm64e") for a in info.get("architectures", [])), (
                f"{p}: unexpected architectures: {info.get('architectures')}"
            )
            assert info.get("all_signed"), f"{p}: missing LC_CODE_SIGNATURE"
            if p.endswith(".dylib"):
                assert info.get("has_arm64e"), f"{p}: dylib MUST contain an arm64e slice for RootHide/SpringBoard"
            macho_verified[p] = {
                "architectures": info["architectures"],
                "signed": info["all_signed"],
                "platform_ios": info["all_platform_ios"],
            }

    prefix = "" if arch == "iphoneos-arm64e" else "var/jb/"
    bridge = prefix + "usr/lib/ios-control-bridge/"
    for rel in ("bin/iosctl", "src/ios_control_bridge/opencode.py",
                "skills/ios-control-bridge/SKILL.md", "skills/ios-computer-use/SKILL.md",
                "skills/ios-computer-use/references/backend.md", "skills/ios-control-bridge/references/services.md"):
        assert bridge + rel in data_files and data_files[bridge + rel][0], f"Missing bridge file: {rel}"
    assert data_files[bridge + "bin/iosctl"][1] == 0o755, "Invalid private iosctl mode"
    assert data_links.get(prefix + "usr/bin/iosctl") == "../local/bin/iosctl", "Invalid public iosctl link"
    if require_macho:
        for rel in EXPECTED_NATIVE_PATHS:
            full = prefix + rel
            assert full in macho_verified, f"Expected compiled & signed Mach-O binary missing: {full}"

    return {
        "package": path.name,
        "architecture": arch,
        "version": fields.get("Version"),
        "files_count": len(data_files),
        "symlinks_count": len(data_links),
        "macho_binaries_verified": len(macho_verified),
        "macho_details": macho_verified,
        "launchdaemons_verified_non_root": launchdaemons_verified,
        "static_checks_passed": True,
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-macho", action="store_true",
                        help="Require all expected native helpers, launcher, and tweaks to be present as signed Mach-O binaries")
    parser.add_argument("debs", nargs="+", type=Path)
    args = parser.parse_args()

    results = [verify_deb(deb, require_macho=args.require_macho) for deb in args.debs]
    print(json.dumps({
        "verified_packages": results,
        "build_verification": "STATIC_CHECKS_PASSED",
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
    }, indent=2))


if __name__ == "__main__":
    main()
