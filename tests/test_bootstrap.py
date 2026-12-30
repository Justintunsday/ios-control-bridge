from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ios_control_bridge import bootstrap, device, ellekit_bridge


class BootstrapDiscoveryTests(unittest.TestCase):
    def test_env_override_roothide_and_rootless_and_none(self):
        roothide_path = "/var/containers/Bundle/Application/.jbroot-A1B2C3D4"
        with patch.dict(os.environ, {"ICB_BOOTSTRAP_ROOT": roothide_path}, clear=False):
            self.assertEqual(bootstrap.detect_bootstrap(), (roothide_path, "roothide"))
            self.assertEqual(bootstrap.jbpath("usr/bin/python3"), Path(roothide_path) / "usr/bin/python3")

        with patch.dict(os.environ, {"ICB_BOOTSTRAP_ROOT": "/var/jb/"}, clear=False):
            self.assertEqual(bootstrap.detect_bootstrap(), ("/var/jb", "rootless"))

        with patch.dict(os.environ, {"ICB_BOOTSTRAP_ROOT": "none"}, clear=False):
            self.assertEqual(bootstrap.detect_bootstrap(), (None, "none"))
            self.assertIsNone(bootstrap.jbpath("usr/bin/python3"))

    def test_jbroot_command_discovery(self):
        roothide_path = "/var/containers/Bundle/Application/.jbroot-DEADBEEF"
        completed = subprocess.CompletedProcess(["jbroot", "/"], 0, roothide_path + "\n", "")
        with patch.dict(os.environ, {}, clear=True), \
             patch("ios_control_bridge.bootstrap.shutil.which", return_value="/usr/bin/jbroot"), \
             patch("ios_control_bridge.bootstrap.subprocess.run", return_value=completed):
            self.assertEqual(bootstrap.detect_bootstrap(), (roothide_path, "roothide"))

    def test_ancestor_jbroot_hex_and_sibling_symlink_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".jbroot-0123ABCD"
            bin_dir = root / "usr/local/bin"
            bin_dir.mkdir(parents=True)
            exe = bin_dir / "iosctl"
            exe.touch()
            prefix, btype = bootstrap._from_path_ancestors([exe])
            self.assertEqual((prefix, btype), (str(root), "roothide"))

            # Sibling .jbroot symlink discovery
            alt_dir = Path(tmp) / "launcher_dir"
            alt_dir.mkdir()
            (alt_dir / ".jbroot").symlink_to(root)
            launcher = alt_dir / "iosctl"
            launcher.touch()
            prefix2, btype2 = bootstrap._from_path_ancestors([launcher])
            self.assertEqual((prefix2, btype2), (str(root.resolve()), "roothide"))

    def test_rootless_fallback_and_none_fallback(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch("ios_control_bridge.bootstrap._from_jbroot_command", return_value=(None, "none")), \
             patch("ios_control_bridge.bootstrap._from_path_ancestors", return_value=(None, "none")), \
             patch.object(Path, "is_dir", return_value=True):
            self.assertEqual(bootstrap.detect_bootstrap(), ("/var/jb", "rootless"))

        with patch.dict(os.environ, {}, clear=True), \
             patch("ios_control_bridge.bootstrap._from_jbroot_command", return_value=(None, "none")), \
             patch("ios_control_bridge.bootstrap._from_path_ancestors", return_value=(None, "none")), \
             patch.object(Path, "is_dir", return_value=False):
            self.assertEqual(bootstrap.detect_bootstrap(), (None, "none"))

    def test_device_info_reports_bootstrap_type_and_prefix(self):
        jb = "/var/containers/Bundle/Application/.jbroot-CAFEBABE"
        with patch("ios_control_bridge.device.ios_version",
                   return_value={"ProductName": "iPhone OS", "ProductVersion": "26.6.2", "ProductBuildVersion": "23G90"}), \
             patch("ios_control_bridge.device.detect_bootstrap", return_value=(jb, "roothide")), \
             patch("ios_control_bridge.device.os.geteuid", create=True, return_value=501), \
             patch("ios_control_bridge.device.shutil.which", return_value="/usr/sbin/sysctl"), \
             patch("ios_control_bridge.device.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, "iPhone16,2\n", "")):
            out = device.device_info()
        self.assertEqual(out["status"], "verified")
        self.assertEqual(out["data"]["os_version"], "26.6.2")
        self.assertEqual(out["data"]["os_build"], "23G90")
        self.assertEqual(out["data"]["bootstrap_prefix"], jb)
        self.assertEqual(out["data"]["bootstrap_type"], "roothide")
        self.assertEqual(out["data"]["model"], "iPhone16,2")

    def test_resolve_helper_and_spring_runtime_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            jb = Path(tmp) / ".jbroot-FEEDFACE"
            helper = jb / "usr/libexec/ios-control-bridge/icb-settings"
            helper.parent.mkdir(parents=True)
            helper.touch()
            with patch.dict(os.environ, {"ICB_BOOTSTRAP_ROOT": str(jb)}, clear=False):
                os.environ.pop("ICB_SETTINGS_HELPER", None)
                os.environ.pop("ICB_ELLEKIT_DIR", None)
                self.assertEqual(bootstrap.resolve_helper("ICB_SETTINGS_HELPER", "icb-settings", Path(tmp)), helper)
                self.assertEqual(bootstrap.resolve_spring_runtime_dir(), Path("/var/mobile/Library/ios-control-bridge"))
                d, s = ellekit_bridge._active_paths()
                self.assertEqual(d, Path("/var/mobile/Library/ios-control-bridge"))
                self.assertEqual(s, Path("/var/mobile/Library/ios-control-bridge/spring.sock"))

        with patch.dict(os.environ, {"ICB_BOOTSTRAP_ROOT": "/var/jb"}, clear=False):
            os.environ.pop("ICB_ELLEKIT_DIR", None)
            self.assertEqual(bootstrap.resolve_spring_runtime_dir(), Path("/var/jb/var/run/ios-control-bridge"))


if __name__ == "__main__":
    unittest.main()
