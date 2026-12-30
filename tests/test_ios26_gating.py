from pathlib import Path
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ios_control_bridge import cli, probe_ios26, registry
from ios_control_bridge.result import EXIT_CODES

IOS26 = {"ProductName": "iPhone OS", "ProductVersion": "26.6.2", "ProductBuildVersion": "23G90"}
IOS16 = {"ProductName": "iPhone OS", "ProductVersion": "16.1.1", "ProductBuildVersion": "20B101"}
RESULT_ALLOWED_KEYS = {
    "schema", "operation", "request_id", "status",
    "observed_at", "complete_for_scope", "source", "reason", "data",
}


def make_synthetic_macho(*, arm64e=False, signed=True, platform_ios=True, filetype=2):
    """Build a minimal valid 64-bit Mach-O binary for static parser testing."""
    cmds = bytearray()
    ncmds = 0
    if platform_ios:
        # LC_BUILD_VERSION (0x32), size 24, platform=2 (IOS), minos=16.1.0, sdk=26.2.0, ntools=0
        cmds += struct.pack("<IIIIII", 0x32, 24, 2, (16 << 16) | (1 << 8), (26 << 16) | (2 << 8), 0)
        ncmds += 1
    if signed:
        # LC_CODE_SIGNATURE (0x1D), size 16, dataoff=0, datasize=128
        cmds += struct.pack("<IIII", 0x1D, 16, 0, 128)
        ncmds += 1
    subtype = 2 if arm64e else 0
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, subtype, filetype, ncmds, len(cmds), 0, 0)
    return bytes(header + cmds + b"\x00" * 64)


def make_universal_macho(slices):
    """Wrap multiple thin Mach-O slices in a FAT_MAGIC universal binary."""
    nfat = len(slices)
    header_size = 8 + nfat * 20
    offset = (header_size + 15) & ~15
    fat = bytearray(struct.pack(">II", 0xCAFEBABE, nfat))
    body = bytearray()
    entries = []
    for raw in slices:
        _magic, cputype, cpusubtype = struct.unpack_from("<III", raw, 0)
        entries.append((cputype, cpusubtype, offset, len(raw), 4))
        pad = offset - (header_size + len(body))
        if pad > 0:
            body += b"\x00" * pad
        body += raw
        offset += len(raw)
        offset = (offset + 15) & ~15
    for e in entries:
        fat += struct.pack(">IIIII", *e)
    return bytes(fat + body)


class IOS26GatingAndDiagnosticTests(unittest.TestCase):
    def assertResultV1(self, output):
        self.assertEqual(output["schema"], "ios-control-bridge.result.v1")
        self.assertIn(output["status"], EXIT_CODES)
        self.assertIsInstance(output["complete_for_scope"], bool)
        self.assertTrue(set(output.keys()).issubset(RESULT_ALLOWED_KEYS))

    def test_ios26_default_mode_returns_unverified_ios26_build_without_launching_helpers(self):
        cases = [
            ("ios_control_bridge.settings.ios_version", "settings.get", {"setting": "brightness"}),
            ("ios_control_bridge.alarms.ios_version", "alarms.list", {}),
            ("ios_control_bridge.reminders.ios_version", "reminders.lists", {}),
            ("ios_control_bridge.activities.ios_version", "activities.get", {"activity_id": "11111111-1111-1111-1111-111111111111"}),
            ("ios_control_bridge.siri.ios_version", "siri.language.get", {}),
            ("ios_control_bridge.apps.ios_version", "apps.list", {}),
            ("ios_control_bridge.device.ios_version", "browser.open", {"url": "https://example.com"}),
        ]
        clean_env = {k: v for k, v in os.environ.items() if k != "ICB_DIAGNOSTIC_UNVERIFIED"}
        with patch.dict(os.environ, clean_env, clear=True), \
             patch("subprocess.run", side_effect=AssertionError("helper must not run on unverified iOS 26")):
            for target, op, params in cases:
                with patch(target, return_value=IOS26):
                    out = registry.invoke(op, params)
                self.assertResultV1(out)
                self.assertEqual(out["status"], "unavailable", op)
                self.assertEqual(out["reason"], "unverified_ios26_build", op)
                self.assertFalse(out["complete_for_scope"], op)

    def test_ios26_catalog_never_claims_verified_build_23g90(self):
        with patch("ios_control_bridge.registry.ios_version", return_value=IOS26), \
             patch("ios_control_bridge.siri.ios_version", return_value=IOS26), \
             patch("ios_control_bridge.apps.ios_version", return_value=IOS26):
            rows = {r["name"]: r for r in registry.catalog()}
        for private_op in ("settings.get", "alarms.list", "reminders.lists", "activities.get", "apps.list", "siri.language.get", "browser.open"):
            self.assertFalse(rows[private_op]["runtime"]["ready_to_query"], private_op)
            self.assertEqual(rows[private_op]["runtime"]["reason"], "unverified_ios26_build", private_op)
            self.assertEqual(rows[private_op]["verified_builds"], ["20B101"], private_op)
        # device.info is non-private API and stays ready on iOS 26
        self.assertTrue(rows["device.info"]["runtime"]["ready_to_query"])

    def test_diagnostic_mode_requires_dual_key_and_never_spoofs_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "icb-settings"
            helper.touch()
            payload = {
                "schema": "ios-control-bridge.settings.v1",
                "status": "verified",
                "setting": "brightness",
                "source": "BrightnessSystemClient",
                "value": 0.5,
            }
            proc = subprocess.CompletedProcess([], 0, json.dumps(payload), "")

            # Key 1 only (flag without env) -> unavailable / diagnostic_env_required
            clean_env = {k: v for k, v in os.environ.items() if k != "ICB_DIAGNOSTIC_UNVERIFIED"}
            with patch.dict(os.environ, clean_env, clear=True), \
                 patch("ios_control_bridge.settings.ios_version", return_value=IOS26), \
                 patch("ios_control_bridge.settings.helper_path", return_value=helper):
                out = registry.invoke("settings.get", {"setting": "brightness"}, allow_unverified_diagnostic=True)
            self.assertEqual(out["status"], "unavailable")
            self.assertEqual(out["reason"], "diagnostic_env_required")

            # Key 2 only (env without flag) -> unavailable / unverified_ios26_build
            with patch.dict(os.environ, {"ICB_DIAGNOSTIC_UNVERIFIED": "1"}, clear=False), \
                 patch("ios_control_bridge.settings.ios_version", return_value=IOS26), \
                 patch("ios_control_bridge.settings.helper_path", return_value=helper):
                out = registry.invoke("settings.get", {"setting": "brightness"}, allow_unverified_diagnostic=False)
            self.assertEqual(out["status"], "unavailable")
            self.assertEqual(out["reason"], "unverified_ios26_build")

            # Both keys -> runs helper, marks diagnostic_unverified=True, downgrades verified -> partial (exit 2)
            with patch.dict(os.environ, {"ICB_DIAGNOSTIC_UNVERIFIED": "1"}, clear=False), \
                 patch("ios_control_bridge.settings.ios_version", return_value=IOS26), \
                 patch("ios_control_bridge.settings.helper_path", return_value=helper), \
                 patch("ios_control_bridge.settings.subprocess.run", return_value=proc) as run_mock:
                out = registry.invoke("settings.get", {"setting": "brightness"}, allow_unverified_diagnostic=True)
            self.assertResultV1(out)
            self.assertEqual(out["status"], "partial")
            self.assertEqual(EXIT_CODES[out["status"]], 2)
            self.assertFalse(out["complete_for_scope"])
            self.assertEqual(out["reason"], "diagnostic_unverified_build")
            self.assertTrue(out["data"]["diagnostic_unverified"])
            self.assertFalse(out["data"]["verified_build"])
            self.assertEqual(out["data"]["diagnostic_probe_status"], "verified")
            self.assertEqual(run_mock.call_args.kwargs["env"]["ICB_DIAGNOSTIC_UNVERIFIED"], "1")

    def test_network_writes_stay_permanently_blocked_even_in_diagnostic_mode(self):
        with patch.dict(os.environ, {"ICB_DIAGNOSTIC_UNVERIFIED": "1"}, clear=False), \
             patch("ios_control_bridge.settings.ios_version", return_value=IOS26), \
             patch("ios_control_bridge.settings.ellekit_bridge.request", side_effect=AssertionError("must not call bridge")):
            for setting in ("wifi", "bluetooth", "airplane"):
                out = registry.invoke("settings.set", {"setting": setting, "value": False}, allow_unverified_diagnostic=True)
                self.assertEqual(out["status"], "unavailable")
                self.assertEqual(out["reason"], "read_only_setting")

    def test_cli_probe_ios26_on_host_and_mocked_ios26(self):
        # Host execution -> unavailable/not_ios, exit code 3, valid v1 envelope
        proc = subprocess.run([sys.executable, str(ROOT / "bin/iosctl"), "probe-ios26"],
                              capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(proc.returncode, 3)
        parsed = json.loads(proc.stdout)
        self.assertResultV1(parsed)
        self.assertEqual(parsed["operation"], "probe.ios26")
        self.assertEqual(parsed["reason"], "not_ios")
        self.assertEqual(parsed["data"]["device_verification_status"], "PROBE_ONLY_UNVERIFIED")
        self.assertGreater(parsed["data"]["baseline_abi_count"], 20)

        # Mocked iOS 26 with mocked icb-abi-probe helper
        with tempfile.TemporaryDirectory() as tmp:
            probe_bin = Path(tmp) / "icb-abi-probe"
            probe_bin.write_bytes(make_synthetic_macho(arm64e=False, signed=True))
            abi_out = {
                "schema": probe_ios26.ABI_PROBE_SCHEMA,
                "read_only": True,
                "os_version": "26.6.2",
                "os_build": "23G90",
                "summary": {"total": 42, "matched": 30, "encoding_mismatch": 2, "missing": 0, "requires_springboard_context": 10},
                "selectors": [],
            }
            fake_run = subprocess.CompletedProcess([], 0, json.dumps(abi_out), "")
            with patch("ios_control_bridge.probe_ios26.ios_version", return_value=IOS26), \
                 patch("ios_control_bridge.probe_ios26.abi_probe_helper_path", return_value=probe_bin), \
                 patch("ios_control_bridge.probe_ios26.subprocess.run", return_value=fake_run):
                report = probe_ios26.run_probe_ios26()
        self.assertResultV1(report)
        self.assertEqual(report["status"], "verified")
        self.assertTrue(report["data"]["abi_probe"]["executed"])
        self.assertEqual(report["data"]["abi_probe"]["os_build"], "23G90")
        self.assertEqual(report["data"]["device_verification_status"], "PROBE_ONLY_UNVERIFIED")

    def test_macho_inspector_thin_and_universal_slices(self):
        thin_arm64 = make_synthetic_macho(arm64e=False, signed=True, platform_ios=True)
        info = probe_ios26.inspect_macho_bytes(thin_arm64)
        self.assertTrue(info["is_macho"])
        self.assertEqual(info["architectures"], ["arm64"])
        self.assertFalse(info["has_arm64e"])
        self.assertTrue(info["all_platform_ios"])
        self.assertTrue(info["all_signed"])

        uni = make_universal_macho([
            make_synthetic_macho(arm64e=False, signed=True, filetype=6),
            make_synthetic_macho(arm64e=True, signed=True, filetype=6),
        ])
        uni_info = probe_ios26.inspect_macho_bytes(uni)
        self.assertTrue(uni_info["universal"])
        self.assertEqual(uni_info["architectures"], ["arm64", "arm64e"])
        self.assertTrue(uni_info["has_arm64e"])
        self.assertTrue(uni_info["all_platform_ios"])
        self.assertTrue(uni_info["all_signed"])


if __name__ == "__main__":
    unittest.main()
