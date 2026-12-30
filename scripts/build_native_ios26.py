#!/usr/bin/env python3
"""Compile all ios-control-bridge native helpers, tweaks, and launchers with iPhoneOS SDK (Xcode 26.2).

Builds:
  - icb-settings       (native/settings/settings.m)
  - icb-alarms         (native/alarms/AlarmsBridge.m)
  - icb-apps           (native/apps/AppsBridge.m)
  - icb-open-url       (native/browser/open_url.m)
  - icb-calendar       (native/calendar/CalendarBridge.m)
  - icb-reminders      (native/reminders/RemindersBridge.m)
  - icb-activities     (native/activities/ActivityBridge.m + main.swift)
  - icb-siri-language  (native/siri/LanguageSettings.m)
  - icb-abi-probe      (native/probe/ABIProbe.m)
  - iosctl             (native/launcher/iosctl-launcher.c)
  - icbridge.dylib     (native/ellekit/SpringBridge.m, universal arm64+arm64e)
  - RequestObserver.dylib (native/siri/RequestObserver.m, universal arm64+arm64e)
  - NativeBridge.dylib    (native/siri/NativeTransport.m, universal arm64+arm64e)

Signing discipline:
  - Uses Apple `codesign --force --sign - --timestamp=none` on macOS for all
    `.dylib` tweaks (never legacy `ldid`) and `--entitlements` for executables.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.13.0"
DEFAULT_MIN_IOS = "16.1"


def run(cmd, *, timeout=180):
    proc = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {proc.returncode}): {' '.join(str(c) for c in cmd)}\n"
            f"STDOUT:\n{proc.stdout[-3000:]}\nSTDERR:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout.strip()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sign_executable(binary: Path, entitlements: Path) -> None:
    run([
        "codesign", "--force", "--sign", "-", "--timestamp=none",
        "--entitlements", str(entitlements),
        str(binary),
    ])


def sign_dylib(dylib: Path) -> None:
    # Strictly use Apple codesign for .dylibs on RootHide/arm64e (never legacy ldid).
    run(["codesign", "--force", "--sign", "-", "--timestamp=none", str(dylib)])


def build_universal_dylib(name: str, src: Path, extra_flags: list[str], sdk: str, min_ios: str, out_dir: Path, stage: Path) -> Path:
    slices = []
    for arch in ("arm64", "arm64e"):
        slice_out = stage / f"{name}.{arch}.dylib"
        run([
            "xcrun", "--sdk", "iphoneos", "clang",
            "-target", f"{arch}-apple-ios{min_ios}",
            "-isysroot", sdk,
            "-dynamiclib",
            *extra_flags,
            str(src),
            "-framework", "Foundation",
            "-o", str(slice_out),
        ])
        slices.append(slice_out)
    final = out_dir / f"{name}.dylib"
    run(["xcrun", "lipo", "-create", *[str(s) for s in slices], "-output", str(final)])
    sign_dylib(final)
    final.chmod(0o755)
    return final


def build_scheme(scheme: str, sdk: str, sdk_version: str, min_ios: str, out_root: Path) -> dict:
    scheme_dir = out_root / scheme
    if scheme_dir.exists():
        shutil.rmtree(scheme_dir)
    helpers_dir = scheme_dir / "helpers"
    tweaks_dir = scheme_dir / "tweaks"
    siri_dir = scheme_dir / "siri"
    launcher_dir = scheme_dir / "launcher"
    stage = scheme_dir / ".stage"
    for d in (helpers_dir, tweaks_dir, siri_dir, launcher_dir, stage):
        d.mkdir(parents=True, exist_ok=True)

    static_prefix = "/var/jb" if scheme == "rootless" else ""
    prefix_define = f'-DICB_STATIC_PREFIX="{static_prefix}"'
    target_arm64 = f"arm64-apple-ios{min_ios}"
    components = {}

    def record(key: str, path: Path, kind: str) -> None:
        lipo_info = run(["xcrun", "lipo", "-info", str(path)])
        vtool_info = run(["xcrun", "vtool", "-show-build", str(path)])
        components[key] = {
            "kind": kind,
            "path": str(path.relative_to(out_root)),
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "lipo": lipo_info,
            "vtool_summary": " | ".join(line.strip() for line in vtool_info.splitlines()[:8]),
            "compile_status": "BUILD_PASSED",
            "device_verification_status": "UNVERIFIED_ON_DEVICE",
        }

    # 1. icb-settings
    settings_bin = helpers_dir / "icb-settings"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-fblocks", "-O2", "-Wall", "-Wextra",
        str(ROOT / "native/settings/settings.m"),
        "-framework", "Foundation", "-framework", "UIKit", "-framework", "AVFoundation",
        "-o", str(settings_bin),
    ])
    sign_executable(settings_bin, ROOT / "native/settings/entitlements.plist")
    settings_bin.chmod(0o755)
    record("icb-settings", settings_bin, "helper")

    # 2. icb-alarms
    alarms_bin = helpers_dir / "icb-alarms"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fno-objc-arc", "-O2", "-Wall", "-Wextra",
        str(ROOT / "native/alarms/AlarmsBridge.m"),
        "-framework", "Foundation",
        "-o", str(alarms_bin),
    ])
    sign_executable(alarms_bin, ROOT / "native/alarms/entitlements.plist")
    alarms_bin.chmod(0o755)
    record("icb-alarms", alarms_bin, "helper")

    # 3. icb-apps
    apps_bin = helpers_dir / "icb-apps"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-fblocks", "-O2", "-Wall", "-Wextra", "-Werror",
        prefix_define,
        str(ROOT / "native/apps/AppsBridge.m"),
        "-framework", "Foundation",
        "-o", str(apps_bin),
    ])
    sign_executable(apps_bin, ROOT / "native/apps/entitlements.plist")
    apps_bin.chmod(0o755)
    record("icb-apps", apps_bin, "helper")

    # 4. icb-open-url (browser.open)
    browser_bin = helpers_dir / "icb-open-url"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-fblocks", "-O2", "-Wall", "-Wextra",
        str(ROOT / "native/browser/open_url.m"),
        "-framework", "Foundation", "-framework", "UIKit",
        "-o", str(browser_bin),
    ])
    sign_executable(browser_bin, ROOT / "native/browser/entitlements.plist")
    browser_bin.chmod(0o755)
    record("icb-open-url", browser_bin, "helper")

    # 5. icb-calendar
    calendar_bin = helpers_dir / "icb-calendar"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fno-objc-arc", "-O2", "-Wall", "-Wextra",
        str(ROOT / "native/calendar/CalendarBridge.m"),
        "-framework", "Foundation", "-framework", "EventKit",
        "-o", str(calendar_bin),
    ])
    sign_executable(calendar_bin, ROOT / "native/calendar/entitlements.plist")
    calendar_bin.chmod(0o755)
    record("icb-calendar", calendar_bin, "helper")

    # 6. icb-reminders
    reminders_bin = helpers_dir / "icb-reminders"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fno-objc-arc", "-O2", "-Wall", "-Wextra",
        str(ROOT / "native/reminders/RemindersBridge.m"),
        "-framework", "Foundation",
        "-o", str(reminders_bin),
    ])
    sign_executable(reminders_bin, ROOT / "native/reminders/entitlements.plist")
    reminders_bin.chmod(0o755)
    record("icb-reminders", reminders_bin, "helper")

    # 7. icb-activities (ObjC + Swift)
    activities_obj = stage / "ActivityBridge.o"
    activities_bin = helpers_dir / "icb-activities"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-fblocks", "-O2", "-Wall", "-Wextra", "-c",
        str(ROOT / "native/activities/ActivityBridge.m"),
        "-o", str(activities_obj),
    ])
    run([
        "xcrun", "--sdk", "iphoneos", "swiftc",
        "-sdk", sdk, "-target", target_arm64,
        "-swift-version", "5", "-O",
        "-module-cache-path", str(stage / "ModuleCache"),
        "-import-objc-header", str(ROOT / "native/activities/ActivityBridge.h"),
        str(ROOT / "native/activities/main.swift"),
        str(activities_obj),
        "-o", str(activities_bin),
    ])
    sign_executable(activities_bin, ROOT / "native/activities/entitlements.plist")
    activities_bin.chmod(0o755)
    record("icb-activities", activities_bin, "helper")

    # 8. icb-siri-language (LanguageSettings.m)
    siri_lang_bin = helpers_dir / "icb-siri-language"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror",
        str(ROOT / "native/siri/LanguageSettings.m"),
        "-framework", "Foundation",
        "-o", str(siri_lang_bin),
    ])
    sign_executable(siri_lang_bin, ROOT / "native/siri/language-entitlements.plist")
    siri_lang_bin.chmod(0o755)
    record("icb-siri-language", siri_lang_bin, "helper")

    # 9. icb-abi-probe (read-only iOS 26 ObjC ABI reflection probe)
    probe_bin = helpers_dir / "icb-abi-probe"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror",
        prefix_define,
        str(ROOT / "native/probe/ABIProbe.m"),
        "-framework", "Foundation",
        "-o", str(probe_bin),
    ])
    sign_executable(probe_bin, ROOT / "native/probe/entitlements.plist")
    probe_bin.chmod(0o755)
    record("icb-abi-probe", probe_bin, "probe")

    # 10. iosctl compiled C Mach-O RootHide/Rootless launcher
    launcher_bin = launcher_dir / "iosctl"
    run([
        "xcrun", "--sdk", "iphoneos", "clang",
        "-target", target_arm64, "-isysroot", sdk,
        "-O2", "-Wall", "-Wextra", "-Werror",
        prefix_define,
        str(ROOT / "native/launcher/iosctl-launcher.c"),
        "-o", str(launcher_bin),
    ])
    sign_executable(launcher_bin, ROOT / "native/launcher/entitlements.plist")
    launcher_bin.chmod(0o755)
    record("iosctl", launcher_bin, "launcher")

    # 11. ElleKit SpringBoard tweak (icbridge.dylib, universal arm64 + arm64e)
    icbridge_dylib = build_universal_dylib(
        "icbridge",
        ROOT / "native/ellekit/SpringBridge.m",
        ["-fno-objc-arc", "-O1", "-Wall", "-Wextra", prefix_define],
        sdk,
        min_ios,
        tweaks_dir,
        stage,
    )
    record("icbridge.dylib", icbridge_dylib, "tweak")
    # Convert filter plist cleanly
    plist_data = plistlib.loads((ROOT / "native/ellekit/icbridge.plist").read_bytes())
    (tweaks_dir / "icbridge.plist").write_bytes(plistlib.dumps(plist_data, fmt=plistlib.FMT_XML))

    # 12. Optional Siri tweaks (universal arm64 + arm64e)
    req_observer = build_universal_dylib(
        "RequestObserver",
        ROOT / "native/siri/RequestObserver.m",
        ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror"],
        sdk,
        min_ios,
        siri_dir,
        stage,
    )
    record("RequestObserver.dylib", req_observer, "siri_tweak")

    native_bridge = build_universal_dylib(
        "NativeBridge",
        ROOT / "native/siri/NativeTransport.m",
        ["-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror"],
        sdk,
        min_ios,
        siri_dir,
        stage,
    )
    record("NativeBridge.dylib", native_bridge, "siri_tweak")

    shutil.rmtree(stage, ignore_errors=True)

    manifest = {
        "project": "ios-control-bridge",
        "version": VERSION,
        "scheme": scheme,
        "architecture": "iphoneos-arm64e" if scheme == "roothide" else "iphoneos-arm64",
        "min_ios": min_ios,
        "sdk_version": sdk_version,
        "sdk_path": sdk,
        "built_at_unix": time.time(),
        "build_status": "BUILD_PASSED",
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
        "verified_builds": ["16.1.1/20B101"],
        "components": components,
    }
    (scheme_dir / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheme", choices=("roothide", "rootless", "both"), default="both")
    parser.add_argument("--min-ios", default=DEFAULT_MIN_IOS)
    parser.add_argument("--sdk", default=os.environ.get("ICB_SDK"))
    parser.add_argument("--output-dir", type=Path, default=ROOT / "build/ios26-out")
    parser.add_argument("--package", action="store_true", help="Also package and statically verify .deb artifacts")
    args = parser.parse_args()

    if sys.platform != "darwin":
        raise SystemExit("ERROR: iOS 26 SDK compilation requires macOS with Xcode iPhoneOS SDK (see GitHub Actions macos-26 job).")

    sdk = args.sdk or run(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"])
    sdk_version = run(["xcrun", "--sdk", "iphoneos", "--show-sdk-version"])
    args.output_dir.mkdir(parents=True, exist_ok=True)

    schemes = ("roothide", "rootless") if args.scheme == "both" else (args.scheme,)
    manifests = {}
    for scheme in schemes:
        print(f"==> Building {scheme} with iPhoneOS SDK {sdk_version} ({sdk})", flush=True)
        manifests[scheme] = build_scheme(scheme, sdk, sdk_version, args.min_ios, args.output_dir)

    summary = {
        "project": "ios-control-bridge",
        "version": VERSION,
        "sdk_version": sdk_version,
        "build_status": "BUILD_PASSED",
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
        "schemes": manifests,
    }
    summary_path = args.output_dir / "BUILD_SUMMARY_UNVERIFIED_ON_DEVICE.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    if args.package:
        deb_dir = args.output_dir / "debs"
        deb_dir.mkdir(parents=True, exist_ok=True)
        for scheme in schemes:
            run([
                sys.executable,
                str(ROOT / "scripts/package_deb.py"),
                "--scheme", scheme,
                "--binaries-dir", str(args.output_dir / scheme),
                "--output-dir", str(deb_dir),
            ])
        debs = sorted(deb_dir.glob("*.deb"))
        verify_out = run([
            sys.executable,
            str(ROOT / "scripts/verify_deb.py"),
            "--require-macho",
            *[str(p) for p in debs],
        ])
        print(verify_out)

    print(json.dumps({
        "build_status": "BUILD_PASSED",
        "device_verification_status": "UNVERIFIED_ON_DEVICE",
        "sdk_version": sdk_version,
        "schemes": list(schemes),
        "component_counts": {k: len(v["components"]) for k, v in manifests.items()},
    }, indent=2))


if __name__ == "__main__":
    main()
