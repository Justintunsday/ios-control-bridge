"""Read-only iOS 26 / RootHide binary, Mach-O, and ObjC ABI diagnostic probe.

Never mutates device state and never invokes private write selectors.
Compares live ObjC runtime metadata (from `icb-abi-probe`) against the
verified iOS 16.1.1 (20B101) baseline from `RuntimeABI.h` and native adapters.
"""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess

from . import ellekit_bridge
from .bootstrap import detect_bootstrap, resolve_helper, resolve_tweak_path
from .device import ios_version
from .result import result
from .runtime_policy import VERIFIED_BUILD, is_ios26, is_verified_build

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ABI_PROBE_SCHEMA = "ios-control-bridge.abi-probe.v1"

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM_64 = 0xBFBAFECA
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_MASK = 0x00FFFFFF
CPU_SUBTYPE_ARM64E = 2
LC_CODE_SIGNATURE = 0x1D
LC_VERSION_MIN_IPHONEOS = 0x25
LC_BUILD_VERSION = 0x32
PLATFORM_IOS = 2

FILETYPE_NAMES = {
    2: "MH_EXECUTE",
    6: "MH_DYLIB",
    8: "MH_BUNDLE",
}

# Verified iOS 16.1.1 / 20B101 private-API ABI baseline (matches RuntimeABI.h & native sources).
BASELINE_16_1_1_ABI = [
    # SpringBoard / ElleKit bridge (SpringBridge.m)
    {"service": "settings.low_power", "framework": None, "class": "_PMLowPowerMode", "selector": "sharedInstance", "class_method": True, "expected_encoding": "@16@0:8", "context": "SpringBoard"},
    {"service": "settings.low_power", "framework": None, "class": "_PMLowPowerMode", "selector": "getPowerMode", "class_method": False, "expected_encoding": "q16@0:8", "context": "SpringBoard"},
    {"service": "settings.low_power", "framework": None, "class": "_PMLowPowerMode", "selector": "setPowerMode:fromSource:", "class_method": False, "expected_encoding": "B32@0:8q16@24", "context": "SpringBoard"},
    {"service": "settings.orientation_lock", "framework": None, "class": "SBOrientationLockManager", "selector": "sharedInstance", "class_method": True, "expected_encoding": "@16@0:8", "context": "SpringBoard"},
    {"service": "settings.orientation_lock", "framework": None, "class": "SBOrientationLockManager", "selector": "isUserLocked", "class_method": False, "expected_encoding": "B16@0:8", "context": "SpringBoard"},
    {"service": "settings.orientation_lock", "framework": None, "class": "SBOrientationLockManager", "selector": "lock", "class_method": False, "expected_encoding": "v16@0:8", "context": "SpringBoard"},
    {"service": "settings.orientation_lock", "framework": None, "class": "SBOrientationLockManager", "selector": "unlock", "class_method": False, "expected_encoding": "v16@0:8", "context": "SpringBoard"},
    {"service": "settings.wifi", "framework": None, "class": "HSWiFiManager", "selector": "sharedWiFiManager", "class_method": True, "expected_encoding": "@16@0:8", "context": "SpringBoard"},
    {"service": "settings.wifi", "framework": None, "class": "HSWiFiManager", "selector": "isWiFiEnabled", "class_method": False, "expected_encoding": "B16@0:8", "context": "SpringBoard"},
    {"service": "settings.wifi", "framework": None, "class": "HSWiFiManager", "selector": "isWiFiAssociated", "class_method": False, "expected_encoding": "B16@0:8", "context": "SpringBoard"},
    {"service": "settings.bluetooth", "framework": "/System/Library/PrivateFrameworks/BluetoothManager.framework/BluetoothManager", "class": "BluetoothManager", "selector": "enabled", "class_method": False, "expected_encoding": "B16@0:8", "context": "any"},
    {"service": "settings.airplane", "framework": "/System/Library/PrivateFrameworks/AppSupport.framework/AppSupport", "class": "RadiosPreferences", "selector": "airplaneMode", "class_method": False, "expected_encoding": "B16@0:8", "context": "any"},
    # Direct settings helper (settings.m)
    {"service": "settings.volume", "framework": "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "class": "AVSystemController", "selector": "sharedAVSystemController", "class_method": True, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "settings.volume", "framework": "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "class": "AVSystemController", "selector": "getVolume:forCategory:", "class_method": False, "expected_encoding": "B32@0:8^f16@24", "context": "any"},
    {"service": "settings.volume", "framework": "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "class": "AVSystemController", "selector": "setVolumeTo:forCategory:", "class_method": False, "expected_encoding": "B28@0:8f16@20", "context": "any"},
    {"service": "settings.brightness", "framework": "/System/Library/PrivateFrameworks/CoreBrightness.framework/CoreBrightness", "class": "BrightnessSystemClient", "selector": "copyPropertyForKey:", "class_method": False, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "settings.brightness", "framework": "/System/Library/PrivateFrameworks/CoreBrightness.framework/CoreBrightness", "class": "BrightnessSystemClient", "selector": "setProperty:forKey:", "class_method": False, "expected_encoding": "B32@0:8@16@24", "context": "any"},
    # Alarms (AlarmsBridge.m)
    {"service": "alarms", "framework": "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "class": "MTAlarmManager", "selector": "alarmsSync", "class_method": False, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "alarms", "framework": "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "class": "MTAlarmManager", "selector": "addAlarm:", "class_method": False, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "alarms", "framework": "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "class": "MTAlarmManager", "selector": "updateAlarm:", "class_method": False, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "alarms", "framework": "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "class": "MTAlarmManager", "selector": "removeAlarm:", "class_method": False, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "alarms", "framework": "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "class": "MTAlarm", "selector": "initWithHour:minute:", "class_method": False, "expected_encoding": "@32@0:8Q16Q24", "context": "any"},
    # Reminders (RemindersBridge.m)
    {"service": "reminders", "framework": "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "class": "REMStore", "selector": "fetchListsForEventKitBridgingWithError:", "class_method": False, "expected_encoding": "@24@0:8^@16", "context": "any"},
    {"service": "reminders", "framework": "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "class": "REMSaveRequest", "selector": "addReminderWithTitle:toListChangeItem:", "class_method": False, "expected_encoding": "@32@0:8@16@24", "context": "any"},
    {"service": "reminders", "framework": "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "class": "REMSaveRequest", "selector": "saveSynchronouslyWithError:", "class_method": False, "expected_encoding": "B24@0:8^@16", "context": "any"},
    # Apps / Browser (AppsBridge.m, open_url.m)
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "defaultWorkspace", "class_method": True, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "applicationIsInstalled:", "class_method": False, "expected_encoding": "B24@0:8@16", "context": "any"},
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "allInstalledApplications", "class_method": False, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "installApplication:withOptions:error:", "class_method": False, "expected_encoding": "B40@0:8@16@24^@32", "context": "any"},
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "uninstallApplication:withOptions:error:usingBlock:", "class_method": False, "expected_encoding": "B48@0:8@16@24^@32@?40", "context": "any"},
    {"service": "browser.open", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationWorkspace", "selector": "openURL:withOptions:error:", "class_method": False, "expected_encoding": "B40@0:8@16@24^@32", "context": "any"},
    {"service": "apps", "framework": "/System/Library/Frameworks/CoreServices.framework/CoreServices", "class": "LSApplicationProxy", "selector": "applicationProxyForIdentifier:", "class_method": True, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "apps.store", "framework": "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "class": "SSLookupRequest", "selector": "startWithLookupBlock:", "class_method": False, "expected_encoding": "v24@0:8@?16", "context": "any"},
    {"service": "apps.store", "framework": "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "class": "SSPurchase", "selector": "purchaseWithBuyParameters:", "class_method": True, "expected_encoding": "@24@0:8@16", "context": "any"},
    {"service": "apps.store", "framework": "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "class": "SSPurchaseRequest", "selector": "initWithPurchases:", "class_method": False, "expected_encoding": "@24@0:8@16", "context": "any"},
    # Live Activities (ActivityBridge.m)
    {"service": "activities", "framework": "/System/Library/Frameworks/ActivityKit.framework/ActivityKit", "class": "ACActivityCenter", "selector": "init", "class_method": False, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "activities", "framework": "/System/Library/Frameworks/ActivityKit.framework/ActivityKit", "class": "ACActivityCenter", "selector": "observeDescriptorsWithHandler:", "class_method": False, "expected_encoding": "@24@0:8@?16", "context": "any"},
    # Siri language (LanguageSettings.m)
    {"service": "siri.language", "framework": "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "class": "AFPreferences", "selector": "sharedPreferences", "class_method": True, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "siri.language", "framework": "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "class": "AFPreferences", "selector": "languageCode", "class_method": False, "expected_encoding": "@16@0:8", "context": "any"},
    {"service": "siri.language", "framework": "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "class": "AFPreferences", "selector": "setLanguageCode:", "class_method": False, "expected_encoding": "v24@0:8@16", "context": "any"},
    {"service": "siri.language", "framework": "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "class": "AFPreferences", "selector": "synchronize", "class_method": False, "expected_encoding": "v16@0:8", "context": "any"},
]


def abi_probe_helper_path():
    return resolve_helper("ICB_ABI_PROBE_HELPER", "icb-abi-probe", PROJECT_ROOT)


def _decode_version(packed):
    major = (packed >> 16) & 0xFFFF
    minor = (packed >> 8) & 0xFF
    patch = packed & 0xFF
    return f"{major}.{minor}.{patch}"


def _arch_name(cputype, cpusubtype):
    if cputype == CPU_TYPE_ARM64:
        subtype = cpusubtype & CPU_SUBTYPE_MASK
        return "arm64e" if subtype == CPU_SUBTYPE_ARM64E else "arm64"
    return f"0x{cputype:x}"


def _parse_macho_slice(data, offset=0):
    if len(data) < offset + 32:
        return None
    magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, _flags, _reserved = struct.unpack_from(
        "<IIIIIIII", data, offset
    )
    if magic != MH_MAGIC_64:
        return None
    pos = offset + 32
    end = min(len(data), pos + sizeofcmds)
    platforms = []
    minos = None
    sdk = None
    has_code_signature = False
    for _ in range(min(ncmds, 10000)):
        if pos + 8 > end:
            break
        cmd, cmdsize = struct.unpack_from("<II", data, pos)
        if cmdsize < 8 or pos + cmdsize > end:
            break
        if cmd == LC_BUILD_VERSION and cmdsize >= 24:
            plat, min_v, sdk_v = struct.unpack_from("<III", data, pos + 8)
            platforms.append("PLATFORM_IOS" if plat == PLATFORM_IOS else f"PLATFORM_{plat}")
            minos = _decode_version(min_v)
            sdk = _decode_version(sdk_v)
        elif cmd == LC_VERSION_MIN_IPHONEOS and cmdsize >= 16:
            min_v, sdk_v = struct.unpack_from("<II", data, pos + 8)
            platforms.append("PLATFORM_IOS")
            minos = _decode_version(min_v)
            sdk = _decode_version(sdk_v)
        elif cmd == LC_CODE_SIGNATURE and cmdsize >= 16:
            _dataoff, datasize = struct.unpack_from("<II", data, pos + 8)
            if datasize > 0:
                has_code_signature = True
        pos += cmdsize
    return {
        "arch": _arch_name(cputype, cpusubtype),
        "filetype": FILETYPE_NAMES.get(filetype, f"0x{filetype:x}"),
        "platforms": platforms,
        "minos": minos,
        "sdk": sdk,
        "has_code_signature": has_code_signature,
    }


def inspect_macho_bytes(data):
    """Parse thin or universal Mach-O bytes into structured architecture & signing metadata."""
    if len(data) < 8:
        return {"is_macho": False}
    magic_be = struct.unpack_from(">I", data, 0)[0]
    magic_le = struct.unpack_from("<I", data, 0)[0]
    slices = []
    if magic_le == MH_MAGIC_64:
        parsed = _parse_macho_slice(data, 0)
        if parsed:
            slices.append(parsed)
    elif magic_be in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = struct.unpack_from(">I", data, 4)[0]
        is_64 = magic_be == FAT_MAGIC_64
        stride = 32 if is_64 else 20
        for i in range(min(nfat, 16)):
            entry_off = 8 + i * stride
            if entry_off + stride > len(data):
                break
            if is_64:
                _ct, _st, slice_off, _sz, _al, _res = struct.unpack_from(">IIQQII", data, entry_off)
            else:
                _ct, _st, slice_off, _sz, _al = struct.unpack_from(">IIIII", data, entry_off)
            parsed = _parse_macho_slice(data, slice_off)
            if parsed:
                slices.append(parsed)
    else:
        return {"is_macho": False}
    if not slices:
        return {"is_macho": False}
    return {
        "is_macho": True,
        "universal": len(slices) > 1,
        "architectures": [s["arch"] for s in slices],
        "has_arm64e": any(s["arch"] == "arm64e" for s in slices),
        "all_platform_ios": all("PLATFORM_IOS" in s["platforms"] for s in slices),
        "all_signed": all(s["has_code_signature"] for s in slices),
        "slices": slices,
    }


def _sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_binaries():
    """Locate and statically inspect all native helpers, tweaks, and launchers."""
    targets = [
        ("icb-settings", "helper", resolve_helper("ICB_SETTINGS_HELPER", "icb-settings", PROJECT_ROOT)),
        ("icb-alarms", "helper", resolve_helper("ICB_ALARMS_HELPER", "icb-alarms", PROJECT_ROOT)),
        ("icb-apps", "helper", resolve_helper("ICB_APPS_HELPER", "icb-apps", PROJECT_ROOT)),
        ("icb-open-url", "helper", resolve_helper("ICB_OPEN_URL_HELPER", "icb-open-url", PROJECT_ROOT, installed_names=("icb-open-url", "icb-browser"))),
        ("icb-calendar", "helper", resolve_helper("ICB_CALENDAR_HELPER", "icb-calendar", PROJECT_ROOT)),
        ("icb-reminders", "helper", resolve_helper("ICB_REMINDERS_HELPER", "icb-reminders", PROJECT_ROOT)),
        ("icb-activities", "helper", resolve_helper("ICB_ACTIVITIES_HELPER", "icb-activities", PROJECT_ROOT)),
        ("icb-siri-language", "helper", resolve_helper("ICB_SIRI_LANGUAGE_HELPER", "icb-siri-language", PROJECT_ROOT, installed_names=("icb-siri-language", "LanguageSettings"))),
        ("icb-abi-probe", "probe", abi_probe_helper_path()),
        ("icbridge.dylib", "tweak", resolve_tweak_path("icbridge.dylib") or (PROJECT_ROOT / "build/native/icbridge.dylib")),
        ("icbridge.plist", "tweak_filter", resolve_tweak_path("icbridge.plist") or (PROJECT_ROOT / "native/ellekit/icbridge.plist")),
        ("RequestObserver.dylib", "tweak", resolve_tweak_path("RequestObserver.dylib") or (PROJECT_ROOT / "build/native/RequestObserver.dylib")),
        ("NativeBridge.dylib", "tweak", resolve_tweak_path("NativeBridge.dylib") or (PROJECT_ROOT / "build/native/NativeBridge.dylib")),
    ]
    rows = []
    for name, kind, path in targets:
        exists = path is not None and path.is_file()
        entry = {
            "name": name,
            "kind": kind,
            "path": str(path) if path else None,
            "exists": exists,
            "executable": bool(exists and os.access(path, os.X_OK)),
        }
        if exists:
            try:
                raw = path.read_bytes()
                entry["size_bytes"] = len(raw)
                entry["sha256"] = hashlib.sha256(raw).hexdigest()
                if kind in ("helper", "probe", "tweak", "launcher"):
                    entry["macho"] = inspect_macho_bytes(raw)
            except OSError as exc:
                entry["read_error"] = str(exc)
        rows.append(entry)
    return rows


def run_probe_ios26(request_id=None):
    """Execute read-only iOS 26 environment, binary, and ObjC runtime ABI probe."""
    version = ios_version()
    prefix, btype = detect_bootstrap()
    binaries = inspect_binaries()
    spring_dir, spring_sock = ellekit_bridge._active_paths()

    report = {
        "device_verification_status": "PROBE_ONLY_UNVERIFIED",
        "read_only": True,
        "verified_baseline_build": {"version": VERIFIED_BUILD[0], "build": VERIFIED_BUILD[1]},
        "environment": {
            "is_ios": version is not None,
            "os_version": version.get("ProductVersion") if version else None,
            "os_build": version.get("ProductBuildVersion") if version else None,
            "is_ios26": is_ios26(version),
            "is_verified_build": is_verified_build(version),
            "uid": os.geteuid() if hasattr(os, "geteuid") else None,
            "bootstrap_prefix": prefix,
            "bootstrap_type": btype,
            "spring_runtime_dir": str(spring_dir),
            "spring_socket_exists": spring_sock.exists(),
            "ellekit_bridge_available": ellekit_bridge.available(),
        },
        "binaries": binaries,
        "baseline_abi_count": len(BASELINE_16_1_1_ABI),
        "abi_probe": None,
    }

    if version is None:
        report["abi_probe"] = {
            "executed": False,
            "reason": "not_ios",
            "baseline_targets": BASELINE_16_1_1_ABI,
        }
        return result(
            "probe.ios26",
            "unavailable",
            reason="not_ios",
            source="probe_ios26+macho_inspector",
            data=report,
            request_id=request_id,
            complete=False,
        )

    probe_bin = abi_probe_helper_path()
    if not probe_bin.is_file():
        report["abi_probe"] = {
            "executed": False,
            "reason": "abi_probe_helper_missing",
            "expected_path": str(probe_bin),
            "baseline_targets": BASELINE_16_1_1_ABI,
        }
        return result(
            "probe.ios26",
            "partial",
            reason="abi_probe_helper_missing",
            source="probe_ios26+macho_inspector",
            data=report,
            request_id=request_id,
            complete=False,
        )

    try:
        completed = subprocess.run(
            [str(probe_bin)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        report["abi_probe"] = {"executed": False, "reason": "abi_probe_timeout"}
        return result(
            "probe.ios26",
            "partial",
            reason="abi_probe_timeout",
            source="probe_ios26+icb-abi-probe",
            data=report,
            request_id=request_id,
            complete=False,
        )
    except OSError as exc:
        report["abi_probe"] = {"executed": False, "reason": "abi_probe_launch_failed", "error": str(exc)[:200]}
        return result(
            "probe.ios26",
            "partial",
            reason="abi_probe_launch_failed",
            source="probe_ios26+icb-abi-probe",
            data=report,
            request_id=request_id,
            complete=False,
        )

    try:
        abi_payload = json.loads(completed.stdout)
    except (TypeError, ValueError):
        report["abi_probe"] = {
            "executed": True,
            "returncode": completed.returncode,
            "reason": "invalid_abi_probe_json",
        }
        return result(
            "probe.ios26",
            "error",
            reason="invalid_abi_probe_json",
            source="probe_ios26+icb-abi-probe",
            data=report,
            request_id=request_id,
            complete=False,
        )

    if not isinstance(abi_payload, dict) or abi_payload.get("schema") != ABI_PROBE_SCHEMA:
        report["abi_probe"] = {"executed": True, "reason": "abi_probe_schema_mismatch"}
        return result(
            "probe.ios26",
            "error",
            reason="abi_probe_schema_mismatch",
            source="probe_ios26+icb-abi-probe",
            data=report,
            request_id=request_id,
            complete=False,
        )

    report["abi_probe"] = {"executed": True, **abi_payload}
    return result(
        "probe.ios26",
        "verified",
        source="probe_ios26+icb-abi-probe",
        data=report,
        request_id=request_id,
        complete=True,
    )
