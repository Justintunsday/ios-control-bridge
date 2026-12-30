# iOS 26.6.2 / RootHide (`iphoneos-arm64e`) Porting Guide & Verification Runbook

> **Verification Status**: `HOST_TESTED` + `BUILD_PASSED` (via GitHub Actions `macos-26` / Xcode 26.2) / **`UNVERIFIED_ON_DEVICE`** for iOS 26.6.2 (`23G90`).
> The only device-verified private-API baseline remains **iOS 16.1.1 (`20B101`) / Dopamine Rootless (`iphoneos-arm64`)**.

## 1. Architecture Summary

### A. Dynamic Bootstrap Path Discovery (Zero `/var/jb` Hardcoding)
- **Python (`src/ios_control_bridge/bootstrap.py`)**:
  Resolves the active jailbreak bootstrap prefix in strict order:
  1. Environment override (`ICB_BOOTSTRAP_ROOT` / `IOS_CONTROL_BRIDGE_BOOTSTRAP_ROOT`)
  2. `jbroot /` command (RootHide official runtime resolver)
  3. Ancestor `.jbroot-<hex>` segment or sibling `.jbroot` symlink of the active executable/package
  4. Rootless fallback `/var/jb`
  5. `(None, "none")` on stock iOS or non-iOS hosts
  `device.info` now reports both `bootstrap_prefix` and `bootstrap_type` (`roothide` | `rootless` | `none`).
- **C / Objective-C (`native/common/RootHidePaths.h`)**:
  Pure POSIX/C/dyld header (safe inside injected arm64e SpringBoard constructors without Foundation constant strings):
  1. `ICB_BOOTSTRAP_ROOT` env override
  2. Compile-time `ICB_STATIC_PREFIX` (only `"/var/jb"` for Rootless builds; `""` for RootHide)
  3. `dlopen("libroot.dylib")` -> `libroot_get_jbroot_prefix()`
  4. `dladdr()` image path / `_NSGetExecutablePath()` ancestor `.jbroot-<hex>` or sibling `.jbroot` symlink
  5. `/var/jb` Rootless fallback
- **SpringBoard IPC Socket Path**:
  - RootHide: `/var/mobile/Library/ios-control-bridge/spring.sock` (owned by `mobile:mobile` UID 501, mode `0700`; avoids `/var/jb` and stays well within Darwin's 104-byte `sockaddr_un.sun_path` limit).
  - Rootless: `/var/jb/var/run/ios-control-bridge/spring.sock` (100% backward-compatible with existing 16.1.1 / `20B101` installs).

### B. Layered Build Verification & iOS 26 Diagnostic Mode (`src/ios_control_bridge/runtime_policy.py`)
1. **Verified Build Matrix**: Retains `("16.1.1", "20B101")` unchanged. No iOS 26 build is ever pre-added offline.
2. **Public / Non-Private API Services** (`device.info`, `weather.*`, `files.*`, `browser.search`, `browser.read`, and pure EventKit `calendar.*`): Not blocked by the `20B101` private-API gate; evaluated by real runtime capability and TCC authorization (`EKAuthorizationStatusFullAccess` on iOS 17–26).
3. **Private-API Services on iOS 26 (Default Mode)**:
   Honest `status: "unavailable"`, `reason: "unverified_ios26_build"`, exit code `3`.
4. **Read-Only ABI Probe (`iosctl probe-ios26`)**:
   - Inspects all native helper/tweak binaries, Mach-O architectures (`arm64`/`arm64e`), `PLATFORM_IOS`, and `LC_CODE_SIGNATURE`.
   - Invokes `icb-abi-probe` (`native/probe/ABIProbe.m`), which uses **only** read-only ObjC runtime reflection (`dlopen`, `objc_getClass`, `class_getInstanceMethod`, `method_getTypeEncoding`, `protocol_getMethodDescription`, `dlsym`) and **never invokes any private selector**.
5. **Dual-Key Diagnostic Mode** (`--allow-unverified-diagnostic` **AND** `ICB_DIAGNOSTIC_UNVERIFIED=1`):
   - Enables controlled on-device readback testing on vPhone iOS 26.6.2.
   - Always marks `data.diagnostic_unverified = true`, `data.verified_build = false`, and downgrades any `verified` probe to `status: "partial"` (`exit 2`, `complete_for_scope: false`, `reason: "diagnostic_unverified_build"`) so unverified runs never spoof verified capabilities.
   - Network write redline (`wifi`, `bluetooth`, `airplane`) remains permanently blocked (`read_only_setting`) even in diagnostic mode.

### C. Compiled Mach-O Launcher & Dual `.deb` Packaging
- `native/launcher/iosctl-launcher.c`: Compiled Mach-O executable that resolves `.jbroot` via `RootHidePaths.h`, configures `PATH`, `PYTHONPATH`, `ICB_BOOTSTRAP_ROOT`, `SSL_CERT_FILE`, and `TMPDIR`, and `execv()`s `python3 -m ios_control_bridge` without relying on virtual `#!/usr/bin/env python3` shebangs under RootHide/launchd.
- Dual packages produced by `scripts/build_native_ios26.py` + `scripts/package_deb.py` and statically verified by `scripts/verify_deb.py`:
  - **RootHide**: `ios-control-bridge_0.13.0_iphoneos-arm64e.deb` (prefix-free `usr/...`, zero `var/jb/` paths; universal `arm64`+`arm64e` `.dylib` tweaks signed strictly with Apple `codesign`).
  - **Rootless**: `ios-control-bridge_0.13.0_iphoneos-arm64.deb` (`var/jb/usr/...` layout for Dopamine iOS 16.1.1 compatibility).

---

## 2. Unverified-on-Device Risk Register (iOS 16.1.1 `20B101` -> iOS 26.6.2 `23G90`)

The following private ObjC classes, frameworks, and `ICBABI` type encodings have **not** yet been observed on a live iOS 26.6.2 (`23G90`) device and carry drift risk:

| Component | Framework / Context | Watched Symbols & `20B101` Baseline Encodings | Risk & Guardrail |
|---|---|---|---|
| `icb-activities` (`ActivityBridge.m`, `main.swift`) | `ActivityKit.framework` | `ACActivityCenter` (`_activityCenter` ivar, `observeDescriptorsWithHandler:`), Swift `Mirror` path `_activityCenter._manager.store.singleton._queue_target.connection`, protocol `ACActivityOutputXPCServer` | **High**: Swift internal field layout & XPC protocol frequently change across major iOS releases. Guarded by `ICBABI`, `protocol_getMethodDescription`, and `unverified_ios26_build`. |
| `icbridge.dylib` (`SpringBridge.m`) | `SpringBoard` (injected `arm64e`) | `_PMLowPowerMode` (`getPowerMode`, `setPowerMode:fromSource:`), `SBOrientationLockManager` (`isUserLocked`, `lock`, `unlock`), `HSWiFiManager`, `BluetoothManager`, `RadiosPreferences` | **Medium-High**: SpringBoard internal managers (`HSWiFiManager`, `_PMLowPowerMode`) may rename or move frameworks. Guarded by `ICBABI` + `@try/@catch` + inactive by default on non-`20B101` unless explicit mobile-owned `diagnostic_unverified` marker exists. |
| `icb-settings` (`settings.m`) | `Celestial` / `MediaExperience`, `CoreBrightness` | `AVSystemController` (`getVolume:forCategory:` `B32@0:8^f16@24`, `setVolumeTo:forCategory:` `B28@0:8f16@20`), `BrightnessSystemClient` (`copyPropertyForKey:`, `setProperty:forKey:`) | **Medium**: `AVSystemController` moved from `Celestial` to `MediaExperience` on newer iOS versions; both frameworks are `dlopen`'d and checked with `ICBABI`. |
| `icb-alarms` (`AlarmsBridge.m`) | `MobileTimer.framework` | `MTAlarmManager` (`alarmsSync`, `addAlarm:`, `updateAlarm:`, `removeAlarm:`), `MTAlarm` (`initWithHour:minute:`) | **Medium**: Entitlements (`com.apple.private.mobiletimerd`) and `MTAlarmManager` synchronous methods may change on iOS 26. Guarded by `ICBABI` + `@try/@catch`. |
| `icb-reminders` (`RemindersBridge.m`) | `ReminderKit.framework` | `REMStore` (`fetchListsForEventKitBridgingWithError:`), `REMSaveRequest` (`addReminderWithTitle:toListChangeItem:`, `saveSynchronouslyWithError:`) | **Medium**: `ReminderKit` SPI signatures & TCC entitlements (`kTCCServiceReminders`) must be re-verified on `23G90`. |
| `icb-apps` (`AppsBridge.m`) | `CoreServices`, `StoreServices` | `LSApplicationWorkspace` (`installApplication:withOptions:error:`, `uninstallApplication:withOptions:error:usingBlock:`), `SSLookupRequest`, `SSPurchase`, `SSPurchaseRequest` | **High**: Legacy `StoreServices` (`SSPurchaseRequest`) has been progressively deprecated in favor of `AMS` / `ASD` in newer iOS releases; checked via `NSMethodSignature` before every call. |
| `icb-siri-language` & Siri tweaks | `AssistantServices`, `assistantd` | `AFPreferences` (`sharedPreferences`, `languageCode`, `setLanguageCode:`, `synchronize`), `ADCommandCenter`, `ADClientConnection` | **High**: `assistantd` hooks (`RequestObserver.dylib`, `NativeBridge.dylib`) are NOT auto-injected into `TweakInject` by the `.deb` and remain gated to `20B101`. |
| `icb-calendar` (`CalendarBridge.m`) | `EventKit.framework` (Public) | `EKEventStore` + `EKAuthorizationStatusFullAccess` | **Low**: Pure public EventKit API; depends only on TCC entitlement acceptance on iOS 26. |

---

## 3. One-Command vPhone iOS 26.6.2 Acceptance Procedure

Once the iOS 26.6.2 (`23G90`) RootHide vPhone is online and the `ios-control-bridge_0.13.0_iphoneos-arm64e.deb` artifact from GitHub Actions has been copied onto the device:

```sh
# 1. One-command install + architecture check + device.info + read-only ABI diff + safety gate audit:
python3 "$(jbroot /)/usr/lib/ios-control-bridge/scripts/vphone_verify_ios26.py" \
  --deb /tmp/ios-control-bridge_0.13.0_iphoneos-arm64e.deb \
  --expected-arch iphoneos-arm64e \
  --output /var/mobile/Library/ios-control-bridge/vphone-ios26-evidence.json
```

If installing from a repo checkout before the `.deb` is unpacked:

```sh
dpkg --print-architecture && dpkg -i /tmp/ios-control-bridge_0.13.0_iphoneos-arm64e.deb && \
python3 "$(jbroot /)/usr/lib/ios-control-bridge/scripts/vphone_verify_ios26.py" \
  --expected-arch iphoneos-arm64e \
  --output /var/mobile/Library/ios-control-bridge/vphone-ios26-evidence.json
```

### Rootless (`iphoneos-arm64`, `/var/jb`) Build & Verification
CI also uploads a standalone Rootless artifact (`ios-control-bridge-rootless-iphoneos-arm64-BUILD_PASSED-UNVERIFIED_ON_DEVICE`) containing `ios-control-bridge_0.13.0_iphoneos-arm64.deb` and all 13 native binaries/tweaks built with `-DICB_STATIC_PREFIX="/var/jb"` (compatible with Dopamine Rootless iOS 16.1.1 `20B101` and Rootless iOS 26 environments):

```sh
dpkg --print-architecture && dpkg -i /tmp/ios-control-bridge_0.13.0_iphoneos-arm64.deb && \
python3 /var/jb/usr/lib/ios-control-bridge/scripts/vphone_verify_ios26.py \
  --expected-arch iphoneos-arm64 \
  --output /var/jb/var/run/ios-control-bridge/rootless-verify-evidence.json
```

### Controlled Per-Service Diagnostic Probing (Only After Inspecting `probe-ios26` ABI Diff)
After confirming in `vphone-ios26-evidence.json` that a service's `expected_encoding == actual_encoding` (`status: "matched"`), run a readback probe using the explicit dual-key opt-in:

```sh
ICB_DIAGNOSTIC_UNVERIFIED=1 iosctl call settings.get \
  --allow-unverified-diagnostic \
  --params '{"setting":"brightness"}'
```

Expected response on an unverified iOS 26 build:
- Exit code `2` (`status: "partial"`, `reason: "diagnostic_unverified_build"`, `complete_for_scope: false`)
- `data.diagnostic_unverified: true`, `data.verified_build: false`, `data.diagnostic_probe_status: "verified"`
- Only after real on-device readback evidence is captured and reviewed should a build tuple be promoted into `VERIFIED_BUILDS` in `src/ios_control_bridge/runtime_policy.py`.
