from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import package_deb
import verify_deb
import vphone_verify_ios26
from test_ios26_gating import make_synthetic_macho, make_universal_macho


class PackagingAndVerificationTests(unittest.TestCase):
    def _populate_synthetic_native_dir(self, base: Path, *, dylib_arm64e=True, signed=True):
        (base / "helpers").mkdir(parents=True)
        (base / "tweaks").mkdir(parents=True)
        (base / "siri").mkdir(parents=True)
        (base / "launcher").mkdir(parents=True)

        exe = make_synthetic_macho(arm64e=False, signed=signed, filetype=2)
        if dylib_arm64e:
            dylib = make_universal_macho([
                make_synthetic_macho(arm64e=False, signed=signed, filetype=6),
                make_synthetic_macho(arm64e=True, signed=signed, filetype=6),
            ])
        else:
            dylib = make_synthetic_macho(arm64e=False, signed=signed, filetype=6)

        for name in (
            "icb-settings", "icb-alarms", "icb-apps", "icb-open-url",
            "icb-calendar", "icb-reminders", "icb-activities",
            "icb-siri-language", "icb-abi-probe",
        ):
            (base / "helpers" / name).write_bytes(exe)
        (base / "launcher" / "iosctl").write_bytes(exe)
        (base / "tweaks" / "icbridge.dylib").write_bytes(dylib)
        (base / "tweaks" / "icbridge.plist").write_bytes((ROOT / "native/ellekit/icbridge.plist").read_bytes())
        (base / "siri" / "RequestObserver.dylib").write_bytes(dylib)
        (base / "siri" / "NativeBridge.dylib").write_bytes(dylib)

    def test_packaged_python_entry_point_is_independent_of_native_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for scheme, prefix in (("roothide", ""), ("rootless", "var/jb/")):
                deb = package_deb.build_deb_package(scheme, root, None)
                verify_deb.verify_deb(deb)
                fields, _, files, _ = verify_deb.parse_deb(deb)
                self.assertEqual(fields["Version"], package_deb.VERSION)
                base = prefix + "usr/lib/ios-control-bridge/"
                for name, (data, _) in files.items():
                    if name.startswith(base):
                        path = root / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(data)
                result = subprocess.run([sys.executable, "-B", root / base / "bin/iosctl",
                                         "opencode", "setup", "--help"], cwd=root,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--bridge-root", result.stdout)

    def test_roothide_and_rootless_debs_pass_full_macho_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bins = root / "bins"
            out = root / "debs"
            self._populate_synthetic_native_dir(bins)

            rh_deb = package_deb.build_deb_package("roothide", out, bins)
            rl_deb = package_deb.build_deb_package("rootless", out, bins)

            rh_report = verify_deb.verify_deb(rh_deb, require_macho=True)
            rl_report = verify_deb.verify_deb(rl_deb, require_macho=True)

            self.assertEqual(rh_report["architecture"], "iphoneos-arm64e")
            self.assertEqual(rl_report["architecture"], "iphoneos-arm64")
            self.assertEqual(rh_report["macho_binaries_verified"], 13)
            self.assertEqual(rl_report["macho_binaries_verified"], 13)
            self.assertEqual(rh_report["device_verification_status"], "UNVERIFIED_ON_DEVICE")

            # Confirm zero var/jb/ paths in RootHide archive
            _, _, rh_files, rh_links = verify_deb.parse_deb(rh_deb)
            self.assertFalse(any(p.startswith("var/jb") for p in (*rh_files, *rh_links)))

            # Confirm all paths under var/jb/ in Rootless archive
            _, _, rl_files, rl_links = verify_deb.parse_deb(rl_deb)
            self.assertTrue(all(p.startswith("var/jb/") for p in (*rl_files, *rl_links)))

    def test_verifier_rejects_dylib_without_arm64e_and_unsigned_binaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            no_arm64e = root / "no-arm64e"
            self._populate_synthetic_native_dir(no_arm64e, dylib_arm64e=False, signed=True)
            deb1 = package_deb.build_deb_package("roothide", root / "out1", no_arm64e)
            with self.assertRaises(AssertionError):
                verify_deb.verify_deb(deb1, require_macho=True)

            unsigned = root / "unsigned"
            self._populate_synthetic_native_dir(unsigned, dylib_arm64e=True, signed=False)
            deb2 = package_deb.build_deb_package("roothide", root / "out2", unsigned)
            with self.assertRaises(AssertionError):
                verify_deb.verify_deb(deb2, require_macho=True)

    def test_verifier_rejects_roothide_var_jb_leak_and_root_launchdaemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Construct a bogus RootHide deb with var/jb/ path
            ctrl = package_deb.control_file("roothide", 10, False)
            ctrl_tar = package_deb.tar_xz({
                "control": (ctrl, 0o644),
                "postinst": (package_deb.postinst_script("roothide"), 0o755),
                "prerm": (package_deb.prerm_script("roothide"), 0o755),
            }, {}, 1767052800)
            bad_data = package_deb.tar_xz({"var/jb/usr/bin/oops": (b"hi", 0o755)}, {}, 1767052800)
            bad_deb = root / "bad_roothide.deb"
            bad_deb.write_bytes(
                b"!<arch>\n"
                + package_deb.ar_member("debian-binary", b"2.0\n", 1767052800)
                + package_deb.ar_member("control.tar.xz", ctrl_tar, 1767052800)
                + package_deb.ar_member("data.tar.xz", bad_data, 1767052800)
            )
            with self.assertRaises(AssertionError):
                verify_deb.verify_deb(bad_deb)

            # Construct a deb with a root LaunchDaemon (must be rejected)
            bad_plist = plistlib.dumps({"Label": "dev.ioscontrol.bad", "UserName": "root", "GroupName": "wheel"})
            bad_ld_data = package_deb.tar_xz({"Library/LaunchDaemons/dev.ioscontrol.bad.plist": (bad_plist, 0o644)}, {}, 1767052800)
            bad_ld_deb = root / "bad_ld.deb"
            bad_ld_deb.write_bytes(
                b"!<arch>\n"
                + package_deb.ar_member("debian-binary", b"2.0\n", 1767052800)
                + package_deb.ar_member("control.tar.xz", ctrl_tar, 1767052800)
                + package_deb.ar_member("data.tar.xz", bad_ld_data, 1767052800)
            )
            with self.assertRaises(AssertionError):
                verify_deb.verify_deb(bad_ld_deb)

    def test_vphone_verify_script_honestly_reports_non_ios_host(self):
        evidence = vphone_verify_ios26.verify_vphone(skip_install=True)
        self.assertEqual(evidence["schema"], vphone_verify_ios26.SCHEMA)
        self.assertFalse(evidence["vphone_acceptance_passed"])
        self.assertEqual(evidence["stages"]["VPHONE_VERIFIED"], "UNVERIFIED_NON_IOS_HOST")
        self.assertTrue(evidence["steps"]["network_readonly_redline"]["passed"])


if __name__ == "__main__":
    unittest.main()
