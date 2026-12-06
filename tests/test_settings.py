from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ios_control_bridge.settings import (NATIVE_SCHEMA, SETTING_SOURCES, get_setting, set_setting)

VERSION = {"ProductVersion": "16.1.1", "ProductBuildVersion": "20B101"}


class SettingsBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.binary = Path(self.temp.name) / "icb-settings"
        self.binary.touch()
        self.version = patch("ios_control_bridge.settings.ios_version", return_value=VERSION)
        self.helper = patch("ios_control_bridge.settings.helper_path", return_value=self.binary)
        self.version.start()
        self.helper.start()
        self.addCleanup(self.version.stop)
        self.addCleanup(self.helper.stop)
        self.addCleanup(self.temp.cleanup)

    def payload(self, setting="volume", **changes):
        value = {
            "schema": NATIVE_SCHEMA,
            "status": "verified",
            "setting": setting,
            "category": "Audio/Video" if setting == "volume" else "display",
            "source": SETTING_SOURCES[setting],
            "observed_at_unix": 1.0,
            "value": 0.5,
        }
        value.update(changes)
        return value

    def set_payload(self, setting="volume", **changes):
        value = self.payload(setting, before=0.0, requested=0.5, readback=0.5, delta=0.0,
                             tolerance=0.001 if setting == "volume" else 0.005, verified=True)
        value.update(changes)
        return value

    def query(self, helper_payload, exit_code=0, params=None, setting="volume"):
        process = subprocess.CompletedProcess([], exit_code, json.dumps(helper_payload), "")
        with patch("ios_control_bridge.settings.subprocess.run", return_value=process) as call:
            output = get_setting(params or {"setting": setting})
        self.assertEqual(call.call_args.args[0][1:], ["get", setting])
        return output

    def set_value(self, helper_payload, exit_code=0, params=None, setting="volume", value=0.5):
        process = subprocess.CompletedProcess([], exit_code, json.dumps(helper_payload), "")
        with patch("ios_control_bridge.settings.subprocess.run", return_value=process) as call:
            output = set_setting(params or {"setting": setting, "value": value})
        self.assertEqual(call.call_args.args[0][1:], ["set", setting, format(float(value), ".9f")])
        return output

    def test_get_volume_returns_device_value(self):
        output = self.query(self.payload())
        self.assertEqual(output["status"], "verified")
        self.assertEqual(output["data"]["value"], 0.5)
        self.assertTrue(output["complete_for_scope"])
        self.assertEqual(output["source"], "AVSystemController")

    def test_get_brightness_returns_device_value(self):
        output = self.query(self.payload("brightness", value=0.843139827), setting="brightness")
        self.assertEqual(output["status"], "verified")
        self.assertEqual(output["data"]["value"], 0.843139827)
        self.assertEqual(output["source"], "BrightnessSystemClient")

    def test_unsupported_setting_does_not_start_helper(self):
        with patch("ios_control_bridge.settings.subprocess.run",
                   side_effect=AssertionError("unexpected helper")):
            output = get_setting({"setting": "focus_mode"})
        self.assertEqual(output["status"], "unavailable")
        self.assertEqual(output["reason"], "unsupported_setting")
        self.assertEqual(output["data"]["supported_settings"],
                         ["volume", "brightness", "voiceover", "low_power", "orientation_lock",
                          "flashlight", "wifi", "airplane", "bluetooth"])

    def test_voiceover_rejects_numeric_values(self):
        for value in (1, 0, "true", None):
            self.assertEqual(set_setting({"setting": "voiceover", "value": value})["reason"],
                             "invalid_value")

    def test_voiceover_get_and_set_use_native_boolean_results(self):
        self.assertIs(self.query(self.payload("voiceover", value=False),
                                 setting="voiceover")["data"]["value"], False)
        self.assertEqual(self.query(self.payload("voiceover", value=0),
                                    setting="voiceover")["reason"], "native_value_invalid")
        with patch("ios_control_bridge.settings._invoke") as invoke:
            invoke.return_value = (self.set_payload("voiceover", before=False,
                                                   requested=True, readback=False), None)
            rejected = set_setting({"setting": "voiceover", "value": True})
            invoke.assert_called_once_with(["set", "voiceover", "true"], "settings.set", None,
                                           "libAccessibility")
            self.assertEqual(rejected["status"], "partial")
            self.assertEqual(rejected["reason"], "readback_mismatch")
            invoke.return_value[0]["readback"] = True
            with patch("ios_control_bridge.settings._native_get",
                       return_value={"status": "verified", "data": {"value": True}}) as readback:
                applied = set_setting({"setting": "voiceover", "value": True})
                readback.assert_called_once_with("settings.get", "voiceover", None)
            self.assertIs(applied["data"]["readback"], True)
            self.assertEqual(applied["status"], "verified")

    def test_voiceover_rejects_mismatched_readback_from_fresh_process(self):
        response = self.set_payload("voiceover", before=False, requested=True, readback=True)
        with patch("ios_control_bridge.settings._invoke", return_value=(response, None)), \
             patch("ios_control_bridge.settings._native_get",
                   return_value={"status": "verified", "data": {"value": False}}):
            output = set_setting({"setting": "voiceover", "value": True})
        self.assertEqual(output["status"], "partial")
        self.assertIs(output["data"]["readback"], False)

    def test_unknown_parameters_are_rejected_before_helper(self):
        with patch("ios_control_bridge.settings.subprocess.run",
                   side_effect=AssertionError("unexpected helper")):
            output = get_setting({"setting": "volume", "extra": True})
        self.assertEqual(output["reason"], "unknown_parameters")

    def test_missing_value_is_rejected(self):
        output = set_setting({"setting": "volume"})
        self.assertEqual(output["reason"], "missing_value")

    def test_value_must_be_a_finite_number_in_range(self):
        for value in (True, "0.5", -0.01, 1.01, float("nan"), float("inf")):
            output = set_setting({"setting": "volume", "value": value})
            self.assertEqual(output["reason"], "invalid_value", repr(value))

    def test_set_readback_confirms_value(self):
        output = self.set_value(self.set_payload())
        self.assertEqual(output["status"], "verified")
        self.assertTrue(output["complete_for_scope"])
        self.assertEqual(output["data"]["readback"], 0.5)

    def test_set_brightness_readback_within_device_tolerance(self):
        output = self.set_value(self.set_payload("brightness", readback=0.504, delta=0.004),
                                setting="brightness")
        self.assertEqual(output["status"], "verified")
        self.assertTrue(output["complete_for_scope"])

    def test_set_brightness_readback_outside_tolerance_is_partial(self):
        output = self.set_value(self.set_payload("brightness", readback=0.52, delta=0.02),
                                setting="brightness")
        self.assertEqual(output["status"], "partial")
        self.assertEqual(output["reason"], "readback_mismatch")

    def test_set_partial_readback_is_not_verified(self):
        output = self.set_value(self.set_payload(status="partial", readback=0.4, delta=-0.1,
                                                 verified=False, reason="readback_mismatch"), exit_code=2)
        self.assertEqual(output["status"], "partial")
        self.assertFalse(output["complete_for_scope"])
        self.assertEqual(output["reason"], "readback_mismatch")

    def test_helper_verified_with_mismatched_readback_is_not_trusted(self):
        output = self.set_value(self.set_payload(readback=0.4, delta=-0.1))
        self.assertEqual(output["status"], "partial")
        self.assertEqual(output["reason"], "readback_mismatch")

    def test_native_exit_and_status_must_agree(self):
        output = self.query(self.payload(), exit_code=3)
        self.assertEqual(output["reason"], "native_exit_status_mismatch")

    def test_native_source_is_checked_per_setting(self):
        output = self.query(self.payload("brightness", source="AVSystemController"), setting="brightness")
        self.assertEqual(output["reason"], "native_source_mismatch")

    def test_unverified_build_does_not_start_helper(self):
        with patch("ios_control_bridge.settings.ios_version",
                   return_value={"ProductVersion": "17.0", "ProductBuildVersion": "other"}), \
             patch("ios_control_bridge.settings.subprocess.run",
                   side_effect=AssertionError("unexpected helper")):
            output = get_setting({"setting": "brightness"})
        self.assertEqual(output["reason"], "unverified_os_build")

    def test_timeout_returns_unavailable(self):
        with patch("ios_control_bridge.settings.subprocess.run",
                   side_effect=subprocess.TimeoutExpired([], 1)):
            output = get_setting({"setting": "volume"})
        self.assertEqual(output["status"], "unavailable")
        self.assertEqual(output["reason"], "native_process_timeout")


class BooleanSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.binary = Path(self.temp.name) / "icb-settings"
        self.binary.touch()
        self.version = patch("ios_control_bridge.settings.ios_version", return_value=VERSION)
        self.helper = patch("ios_control_bridge.settings.helper_path", return_value=self.binary)
        self.version.start()
        self.helper.start()
        self.addCleanup(self.version.stop)
        self.addCleanup(self.helper.stop)
        self.addCleanup(self.temp.cleanup)

    def test_low_power_get_and_set_are_readback_verified(self):
        responses = [
            {"status": "ok", "value": 0, "detail": "power_mode=0"},
            {"status": "ok", "value": 0, "detail": "power_mode=0"},
            {"status": "ok", "value": 1, "detail": "power_mode=1"},
            {"status": "ok", "value": 1, "detail": "power_mode=1"},
        ]
        with patch("ios_control_bridge.settings.ellekit_bridge.available", return_value=True),              patch("ios_control_bridge.settings.ellekit_bridge.request", side_effect=responses) as call:
            queried = get_setting({"setting": "low_power"})
            changed = set_setting({"setting": "low_power", "value": True})
        self.assertEqual(queried["status"], "verified")
        self.assertFalse(queried["data"]["value"])
        self.assertEqual(changed["status"], "verified")
        self.assertEqual(changed["data"]["before"], False)
        self.assertEqual(changed["data"]["readback"], True)
        self.assertEqual([item.args[0] for item in call.call_args_list],
                         ["get_low_power", "get_low_power", "set_low_power", "get_low_power"])

    def test_boolean_value_must_be_a_bool(self):
        for value in (1, 0, "true", None):
            output = set_setting({"setting": "orientation_lock", "value": value})
            self.assertEqual(output["reason"], "invalid_value", repr(value))

    def test_boolean_bridge_unavailable(self):
        with patch("ios_control_bridge.settings.ellekit_bridge.available", return_value=False):
            output = get_setting({"setting": "low_power"})
        self.assertEqual(output["status"], "unavailable")
        self.assertEqual(output["reason"], "ellekit_bridge_unavailable")

    def test_flashlight_set_requires_a_separate_system_readback(self):
        off = {"status": "ok", "value": 0}
        on = {"status": "ok", "value": 1}
        with patch("ios_control_bridge.settings.ellekit_bridge.available", return_value=True), \
             patch("ios_control_bridge.settings.ellekit_bridge.request", side_effect=[off, off, on]) as send:
            output = set_setting({"setting": "flashlight", "value": True})
        self.assertEqual([call.args for call in send.call_args_list],
                         [("get_flashlight",), ("set_flashlight", 1), ("get_flashlight",)])
        self.assertEqual(output["status"], "verified")
        self.assertIs(output["data"]["readback"], True)

    def test_read_only_settings_are_readable(self):
        responses = [
            {"status": "ok", "value": 1, "detail": "enabled=1 associated=1"},
            {"status": "ok", "value": 0, "detail": "airplaneMode=0"},
        ]
        with patch("ios_control_bridge.settings.ellekit_bridge.available", return_value=True),              patch("ios_control_bridge.settings.ellekit_bridge.request",
                   side_effect=responses) as call:
            wifi = get_setting({"setting": "wifi"})
            airplane = get_setting({"setting": "airplane"})
        self.assertEqual(wifi["status"], "verified")
        self.assertTrue(wifi["data"]["value"])
        self.assertEqual(airplane["status"], "verified")
        self.assertFalse(airplane["data"]["value"])
        self.assertEqual([item.args[0] for item in call.call_args_list], ["get_wifi", "get_airplane"])

    def test_read_only_settings_reject_writes_without_bridge_call(self):
        with patch("ios_control_bridge.settings.ellekit_bridge.request",
                   side_effect=AssertionError("unexpected bridge write")):
            output = set_setting({"setting": "wifi", "value": True})
        self.assertEqual(output["status"], "unavailable")
        self.assertEqual(output["reason"], "read_only_setting")

    def test_boolean_bridge_timeout(self):
        with patch("ios_control_bridge.settings.ellekit_bridge.available", return_value=True),              patch("ios_control_bridge.settings.ellekit_bridge.request",
                   return_value={"status": "unavailable", "detail": "bridge_timeout"}):
            output = get_setting({"setting": "orientation_lock"})
        self.assertEqual(output["status"], "unavailable")
        self.assertEqual(output["reason"], "bridge_timeout")


if __name__ == "__main__":
    unittest.main()
