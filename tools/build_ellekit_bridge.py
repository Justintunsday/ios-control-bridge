#!/usr/bin/env python3
"""Build and install the optional ElleKit SpringBoard bridge (run as root on device).

The bridge is an arm64e tweak loaded into SpringBoard. It is not part of the
Debian package; it is an explicit jailbreak extension for settings that require
SpringBoard context (low power mode, orientation lock, read-only network state).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import time
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ios_control_bridge.bootstrap import jbpath, resolve_executable, resolve_spring_runtime_dir

TWEAK_DIR = jbpath("usr/lib/TweakInject") or Path("/usr/lib/TweakInject")
COMMAND_DIR = resolve_spring_runtime_dir()
DEFAULT_SDK = jbpath("opt/sdks/iPhoneOS16.5.sdk") or Path("/opt/sdks/iPhoneOS16.5.sdk")


def run(args, seconds=180):
    process = subprocess.run([str(arg) for arg in args], capture_output=True, text=True,
                             timeout=seconds, check=False)
    if process.returncode != 0:
        raise RuntimeError("%s failed: %s" % (args[0], process.stderr[-4000:]))
    return {"tool": Path(str(args[0])).name, "exit": process.returncode,
            "stdout": out_tail(process.stdout, 2000), "stderr": out_tail(process.stderr, 4000)}


def out_tail(text, limit):
    return text[-limit:]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", default=os.environ.get("ICB_SDK", str(DEFAULT_SDK)))
    parser.add_argument("--respring", action="store_true",
                        help="restart SpringBoard after installation")
    parser.add_argument("--build-only", action="store_true", help="build without installing or restarting")
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise RuntimeError("build requires the device Apple toolchain")
    if os.geteuid() != 0 and not args.build_only:
        raise RuntimeError("run as root: sudo python3 tools/build_ellekit_bridge.py")
    import pwd
    sdk = Path(args.sdk)
    if not sdk.is_dir():
        raise RuntimeError("set ICB_SDK or --sdk to an installed iPhoneOS SDK")
    clang_bin = shutil.which("clang")
    codesign_bin = shutil.which("codesign")
    ldid_bin = shutil.which("ldid")
    if not clang_bin or not (codesign_bin or ldid_bin):
        raise RuntimeError("clang and codesign (or ldid) are required")
    source = ROOT / "native/ellekit"
    build = ROOT / "build/native"
    build.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="ellekit-", dir=str(build)))
    binary = stage / "icbridge.dylib"
    steps = [
        run([clang_bin, "-target", "arm64e-apple-ios16.1", "-isysroot", sdk,
             "-dynamiclib", "-fno-objc-arc", "-O1", "-Wall",
             source / "SpringBridge.m", "-framework", "Foundation", "-o", binary]),
    ]
    if codesign_bin:
        steps.append(run([codesign_bin, "--force", "--sign", "-", "--timestamp=none", binary], 20))
    else:
        steps.append(run([ldid_bin, "-S", binary], 20))
    plist = plistlib.loads((source / "icbridge.plist").read_bytes())
    plist_path = TWEAK_DIR / "icbridge.plist"
    destination, backup = binary, None
    if not args.build_only:
        mobile = pwd.getpwnam("mobile")
        TWEAK_DIR.mkdir(parents=True, exist_ok=True)
        if COMMAND_DIR.is_symlink():
            raise RuntimeError("refusing a symlink for the IPC directory")
        COMMAND_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = COMMAND_DIR.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, mobile.pw_uid):
            raise RuntimeError("untrusted IPC directory owner")
        os.chmod(COMMAND_DIR, 0o700)
        os.chown(COMMAND_DIR, mobile.pw_uid, mobile.pw_gid)
        legacy = jbpath("var/lib/icb")
        if legacy and (legacy.exists() or legacy.is_symlink()):
            old = legacy.lstat()
            if not stat.S_ISDIR(old.st_mode) or old.st_uid != 0:
                raise RuntimeError("untrusted legacy IPC directory")
            # The v2 server never reads these old commands; retain them only for recovery.
            os.chmod(legacy, 0o700)
        backup = ROOT / "local" / ("ellekit-backup-%d" % time.time_ns())
        backup.mkdir(mode=0o700, parents=True)
        for name in ("icbridge.dylib", "icbridge.plist"):
            old = TWEAK_DIR / name
            if old.is_symlink():
                raise RuntimeError("refusing a symlink in the tweak installation")
            if old.is_file():
                shutil.copy2(old, backup / name)
        destination = TWEAK_DIR / "icbridge.dylib"
        os.chmod(binary, 0o755)
        os.chown(binary, 0, 0)
        os.replace(binary, destination)
        fd, temporary = tempfile.mkstemp(prefix="icbridge-", dir=str(TWEAK_DIR))
        with os.fdopen(fd, "wb") as stream:
            stream.write(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.chown(temporary, 0, 0)
        os.replace(temporary, plist_path)
        if args.respring:
            killall = resolve_executable("killall", "usr/bin/killall", "bin/killall") or "killall"
            run([killall, "-9", "SpringBoard"], 10)
    manifest = {
        "project": "ios-control-bridge",
        "component": "ellekit-springbridge",
        "built_at_unix": time.time(),
        "sdk": str(sdk),
        "binary": str(destination),
        "binary_sha256": digest(destination),
        "plist": str(plist_path),
        "command_directory": str(COMMAND_DIR),
        "protocol": "ios-control-bridge.spring.v2",
        "build_only": args.build_only,
        "backup_directory": str(backup) if backup else None,
        "source_sha256": {
            "SpringBridge.m": digest(source / "SpringBridge.m"),
            "SocketServer.h": digest(source / "SocketServer.h"),
            "RuntimeABI.h": digest(source.parent / "common/RuntimeABI.h"),
            "icbridge.plist": digest(source / "icbridge.plist"),
        },
        "steps": steps,
        "respring_requested": bool(args.respring),
    }
    print(json.dumps(manifest))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
