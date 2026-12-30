#!/usr/bin/env python3
"""Deterministic Debian .deb packager for RootHide (iphoneos-arm64e) and Rootless (iphoneos-arm64).

Layout invariants:
  - RootHide (`iphoneos-arm64e`): prefix-free (`usr/...`), ZERO `var/jb/` paths.
  - Rootless (`iphoneos-arm64`):  prefixed (`var/jb/usr/...`), ALL paths under `var/jb/`.
  - Maintainer scripts (`postinst`, `prerm`) are POSIX `sh`, non-root mobile directory
    setup, and never automatically respring SpringBoard.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
from pathlib import Path, PurePosixPath
import tarfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "ios-control-bridge"
VERSION = "0.13.0"
DEFAULT_EPOCH = 1767052800

FALLBACK_IOSCTL_SH = b"""#!/bin/sh
set -eu
if command -v jbroot >/dev/null 2>&1; then
    ICB_ROOT=$(jbroot / 2>/dev/null || jbroot 2>/dev/null || true)
fi
case "${ICB_ROOT:-}" in
    /*) ;;
    *)
        SELF_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P) || exit 127
        if [ -d "$SELF_DIR/.jbroot" ]; then
            ICB_ROOT=$(CDPATH= cd -P "$SELF_DIR/.jbroot" && pwd -P) || exit 127
        else
            ICB_ROOT=$(CDPATH= cd -P "$SELF_DIR/../../.." && pwd -P) || exit 127
        fi
        ;;
esac
ICB_ROOT=${ICB_ROOT%/}
export ICB_BOOTSTRAP_ROOT="$ICB_ROOT"
export PYTHONPATH="$ICB_ROOT/usr/lib/ios-control-bridge/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
for py in "${ICB_PYTHON:-}" "$ICB_ROOT/usr/bin/python3" "$ICB_ROOT/usr/local/bin/python3" /usr/bin/python3; do
    if [ -n "$py" ] && [ -x "$py" ]; then
        exec "$py" -m ios_control_bridge "$@"
    fi
done
echo "iosctl: python3 not found under bootstrap '$ICB_ROOT'" >&2
exit 127
"""


def safe_name(name: str) -> str:
    cleaned = name.removeprefix("./")
    if not cleaned or cleaned.startswith("/") or ".." in PurePosixPath(cleaned).parts or "\\" in cleaned:
        raise ValueError(f"Unsafe archive name: {name!r}")
    return cleaned


def tar_xz(files: dict[str, tuple[bytes, int]], links: dict[str, str], epoch: int) -> bytes:
    directories = set()
    for name in (*files, *links):
        parent = PurePosixPath(safe_name(name)).parent
        while str(parent) != ".":
            directories.add(str(parent))
            parent = parent.parent
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for d in sorted(directories):
            ti = tarfile.TarInfo(d + "/")
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            ti.mtime = epoch
            ti.uname = "root"
            ti.gname = "wheel"
            tf.addfile(ti)
        for name, (data, mode) in sorted(files.items()):
            ti = tarfile.TarInfo(safe_name(name))
            ti.size = len(data)
            ti.mode = mode
            ti.mtime = epoch
            ti.uname = "root"
            ti.gname = "wheel"
            tf.addfile(ti, io.BytesIO(data))
        for name, target in sorted(links.items()):
            if target.startswith("/"):
                raise ValueError(f"Absolute symlink forbidden: {name} -> {target}")
            ti = tarfile.TarInfo(safe_name(name))
            ti.type = tarfile.SYMTYPE
            ti.linkname = target
            ti.mode = 0o777
            ti.mtime = epoch
            ti.uname = "root"
            ti.gname = "wheel"
            tf.addfile(ti)
    return lzma.compress(buf.getvalue(), preset=6)


def ar_member(name: str, payload: bytes, epoch: int) -> bytes:
    header = f"{name:<16}{epoch:<12}{0:<6}{0:<6}{'100644':<8}{len(payload):<10}`\n".encode("ascii")
    if len(header) != 60:
        raise ValueError(f"Invalid ar header width for {name}")
    return header + payload + (b"\n" if len(payload) % 2 else b"")


def postinst_script(scheme: str) -> bytes:
    if scheme == "roothide":
        return b"""#!/bin/sh
set -eu
RUN_DIR="/var/mobile/Library/ios-control-bridge"
mkdir -p "$RUN_DIR"
chown 501:501 "$RUN_DIR" 2>/dev/null || true
chmod 0700 "$RUN_DIR" 2>/dev/null || true
echo "ios-control-bridge (RootHide iphoneos-arm64e) installed."
echo "NOTE: Private APIs are UNVERIFIED on iOS 26 until validated with: iosctl probe-ios26"
exit 0
"""
    return b"""#!/bin/sh
set -eu
RUN_DIR="/var/jb/var/run/ios-control-bridge"
mkdir -p "$RUN_DIR"
chown 501:501 "$RUN_DIR" 2>/dev/null || true
chmod 0700 "$RUN_DIR" 2>/dev/null || true
echo "ios-control-bridge (Rootless iphoneos-arm64) installed."
exit 0
"""


def prerm_script(scheme: str) -> bytes:
    return f"""#!/bin/sh
set -eu
# Preserve user/runtime state directories during package removal ({scheme}).
exit 0
""".encode("utf-8")


def control_file(scheme: str, installed_size_kib: int, has_native: bool) -> bytes:
    arch = "iphoneos-arm64e" if scheme == "roothide" else "iphoneos-arm64"
    mode = "RootHide (prefix-free arm64e)" if scheme == "roothide" else "Rootless (/var/jb arm64)"
    status_note = "BUILD_PASSED / UNVERIFIED ON IOS 26 DEVICE" if has_native else "PYTHON_CORE_LAYOUT_ONLY / UNVERIFIED ON DEVICE"
    lines = [
        f"Package: {PACKAGE_NAME}",
        f"Name: Control API ({mode})",
        f"Version: {VERSION}",
        f"Architecture: {arch}",
        "Section: System",
        "Priority: optional",
        "Maintainer: Justintunsday <justintunsday@users.noreply.github.com>",
        "Depends: python3",
        f"Installed-Size: {max(1, installed_size_kib)}",
        f"Description: Client-neutral iOS Control API bridge for {mode}",
        f" Status: {status_note}.",
        " Verified baseline: iOS 16.1.1 (20B101). Unverified iOS 26 private APIs",
        " default to unavailable; use `iosctl probe-ios26` for read-only ABI inspection.",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def collect_package_payload(scheme: str, binaries_dir: Path | None) -> tuple[dict[str, tuple[bytes, int]], dict[str, str], bool]:
    prefix = "" if scheme == "roothide" else "var/jb/"
    files: dict[str, tuple[bytes, int]] = {}
    links: dict[str, str] = {}

    def put(rel: str, data: bytes, mode: int) -> None:
        files[prefix + rel.lstrip("/")] = (data, mode)

    def link(rel: str, target: str) -> None:
        links[prefix + rel.lstrip("/")] = target

    # 1. Python package sources
    src_root = ROOT / "src/ios_control_bridge"
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(ROOT / "src").as_posix()
        put(f"usr/lib/ios-control-bridge/src/{rel}", py_file.read_bytes(), 0o644)

    # The OpenCode launcher and its generated MCP command run this Python
    # entry point with -B. Keep the public native iosctl launcher separate.
    put("usr/lib/ios-control-bridge/bin/iosctl", (ROOT / "bin/iosctl").read_bytes(), 0o755)
    for guide in ("ios-control-bridge", "ios-computer-use"):
        folder = ROOT / "skills" / guide
        for doc in [folder / "SKILL.md", *sorted((folder / "references").glob("*.md"))]:
            rel = doc.relative_to(ROOT).as_posix()
            put(f"usr/lib/ios-control-bridge/{rel}", doc.read_bytes(), 0o644)

    # 2. Schemas & verification script
    for schema_file in sorted((ROOT / "schemas").glob("*.json")):
        put(f"usr/lib/ios-control-bridge/schemas/{schema_file.name}", schema_file.read_bytes(), 0o644)
    vphone_script = ROOT / "scripts/vphone_verify_ios26.py"
    if vphone_script.is_file():
        put("usr/lib/ios-control-bridge/scripts/vphone_verify_ios26.py", vphone_script.read_bytes(), 0o755)

    # 3. Native helpers, tweaks, and compiled Mach-O launcher (when binaries_dir provided)
    has_native = False
    packaged_native = []
    if binaries_dir is not None:
        launcher_bin = binaries_dir / "launcher/iosctl"
        if launcher_bin.is_file():
            put("usr/local/bin/iosctl", launcher_bin.read_bytes(), 0o755)
            packaged_native.append("usr/local/bin/iosctl")
            has_native = True
        else:
            put("usr/local/bin/iosctl", FALLBACK_IOSCTL_SH, 0o755)

        helpers_dir = binaries_dir / "helpers"
        if helpers_dir.is_dir():
            for binary in sorted(helpers_dir.iterdir()):
                if binary.is_file():
                    put(f"usr/libexec/ios-control-bridge/{binary.name}", binary.read_bytes(), 0o755)
                    packaged_native.append(f"usr/libexec/ios-control-bridge/{binary.name}")
                    has_native = True

        tweaks_dir = binaries_dir / "tweaks"
        if tweaks_dir.is_dir():
            dylib = tweaks_dir / "icbridge.dylib"
            plist = tweaks_dir / "icbridge.plist"
            if dylib.is_file():
                put("usr/lib/TweakInject/icbridge.dylib", dylib.read_bytes(), 0o755)
                packaged_native.append("usr/lib/TweakInject/icbridge.dylib")
                has_native = True
            if plist.is_file():
                put("usr/lib/TweakInject/icbridge.plist", plist.read_bytes(), 0o644)

        siri_dir = binaries_dir / "siri"
        if siri_dir.is_dir():
            for binary in sorted(siri_dir.glob("*.dylib")):
                put(f"usr/libexec/ios-control-bridge/siri/{binary.name}", binary.read_bytes(), 0o755)
                packaged_native.append(f"usr/libexec/ios-control-bridge/siri/{binary.name}")
                has_native = True

        manifest_file = binaries_dir / "build-manifest.json"
        if manifest_file.is_file():
            put("usr/share/ios-control-bridge/build-manifest.json", manifest_file.read_bytes(), 0o644)
    else:
        put("usr/local/bin/iosctl", FALLBACK_IOSCTL_SH, 0o755)
        put("usr/lib/TweakInject/icbridge.plist", (ROOT / "native/ellekit/icbridge.plist").read_bytes(), 0o644)

    link("usr/bin/iosctl", "../local/bin/iosctl")

    status_doc = {
        "package": PACKAGE_NAME,
        "version": VERSION,
        "scheme": scheme,
        "architecture": "iphoneos-arm64e" if scheme == "roothide" else "iphoneos-arm64",
        "build_status": "BUILD_PASSED" if has_native else "LAYOUT_ONLY_NO_NATIVE_BINARIES",
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
        "verified_builds": ["16.1.1/20B101"],
        "packaged_native_binaries": packaged_native,
    }
    put("usr/share/ios-control-bridge/BUILD_STATUS.json", (json.dumps(status_doc, indent=2) + "\n").encode("utf-8"), 0o644)
    return files, links, has_native


def build_deb_package(scheme: str, output_dir: Path, binaries_dir: Path | None = None, epoch: int = DEFAULT_EPOCH) -> Path:
    files, links, has_native = collect_package_payload(scheme, binaries_dir)
    total_bytes = sum(len(data) for data, _ in files.values())
    ctrl_bytes = control_file(scheme, (total_bytes + 1023) // 1024, has_native)
    md5sums = "".join(
        f"{hashlib.md5(data, usedforsecurity=False).hexdigest()}  {name}\n"
        for name, (data, _) in sorted(files.items())
    ).encode("utf-8")

    control_files = {
        "control": (ctrl_bytes, 0o644),
        "md5sums": (md5sums, 0o644),
        "postinst": (postinst_script(scheme), 0o755),
        "prerm": (prerm_script(scheme), 0o755),
    }

    control_tar = tar_xz(control_files, {}, epoch)
    data_tar = tar_xz(files, links, epoch)

    deb_bytes = (
        b"!<arch>\n"
        + ar_member("debian-binary", b"2.0\n", epoch)
        + ar_member("control.tar.xz", control_tar, epoch)
        + ar_member("data.tar.xz", data_tar, epoch)
    )

    arch = "iphoneos-arm64e" if scheme == "roothide" else "iphoneos-arm64"
    output_dir.mkdir(parents=True, exist_ok=True)
    dest = output_dir / f"{PACKAGE_NAME}_{VERSION}_{arch}.deb"
    dest.write_bytes(deb_bytes)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheme", choices=("roothide", "rootless", "both"), default="both")
    parser.add_argument("--binaries-dir", type=Path, default=None,
                        help="Directory containing compiled native outputs (or parent dir with roothide/ and rootless/ subdirs)")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "build/debs")
    parser.add_argument("--epoch", type=int, default=DEFAULT_EPOCH)
    args = parser.parse_args()

    schemes = ("roothide", "rootless") if args.scheme == "both" else (args.scheme,)
    built = []
    for scheme in schemes:
        bdir = args.binaries_dir
        if bdir is not None and (bdir / scheme).is_dir() and not (bdir / "helpers").is_dir():
            bdir = bdir / scheme
        deb_path = build_deb_package(scheme, args.output_dir, bdir, args.epoch)
        sha = hashlib.sha256(deb_path.read_bytes()).hexdigest()
        built.append({"scheme": scheme, "path": str(deb_path), "sha256": sha, "size_bytes": deb_path.stat().st_size})
    print(json.dumps({"packages": built, "device_verification_status": "UNVERIFIED_ON_DEVICE"}, indent=2))


if __name__ == "__main__":
    main()
