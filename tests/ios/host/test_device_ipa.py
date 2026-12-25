"""Exercise the real IPA packager with stand-ins for Xcode and lipo."""

import plistlib
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from tests.ios.host.bundle_fixture import write_bundle
from tools import device_ipa as device


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Test project"
        self.app = self.root / "Whiplet.app"
        self.info = {
            **write_bundle(self.root, self.app),
            "CFBundleSupportedPlatforms": ["iPhoneOS"],
            "DTPlatformName": "iphoneos",
            "CFBundleExecutable": "Whiplet",
        }
        self.plist = self.app / "Info.plist"
        self.plist.write_bytes(plistlib.dumps(self.info))
        for name in (
            "app/whiplet/__main__.py",
            "app_packages/toga_iOS/app.py",
            "app_packages/rubicon/objc/__init__.py",
            "Whiplet",
            "Frameworks/Python.framework/Python",
            device.CTYPES,
            device.MARKER,
        ):
            file = self.app / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        (self.app / "Whiplet").chmod(0o755)
        (self.app / device.MARKER).write_text(f"{device.CTYPES}\n")
        (self.app / device.CTYPES.with_suffix(".origin")).write_text(f"{device.MARKER}\n")

    @unittest.skipUnless(shutil.which("zip"), "Requires Info-ZIP")
    def test_device_build_preserves_executables_and_excludes_other_products(self):
        real_run = subprocess.run
        verified = []
        (self.app / "link").symlink_to("Whiplet")

        def run(args, *, check, cwd=None):
            self.assertTrue(check)
            if args[0] == "xcodebuild":
                self.assertEqual(args[args.index("-sdk") + 1], "iphoneos")
                self.assertEqual(args[args.index("-arch") + 1], "arm64")
                self.assertEqual(args[args.index("-configuration") + 1], "Release")
                self.assertIn("CODE_SIGNING_ALLOWED=NO", args)
                build_dir = next(
                    a for a in map(str, args) if a.startswith("CONFIGURATION_BUILD_DIR=")
                )
                stage = Path(build_dir.split("=", 1)[1])
                shutil.copytree(self.app, stage / "Whiplet.app", symlinks=True)
                (stage / "Whiplet.app.dSYM").touch()
            elif args[:2] == ["xcrun", "lipo"]:
                self.assertEqual(args[3:], ["-verify_arch", "arm64"])
                self.assertTrue(args[2].is_file())
                verified.append(args[2].name)
            else:
                self.assertEqual(args[0], "zip")
                return real_run(args, check=check, cwd=cwd)

        with patch.object(device.subprocess, "run", side_effect=run):
            output = device.build(self.root)
        self.assertEqual(output, self.root / "dist/Whiplet-unsigned.ipa")
        self.assertEqual(verified, ["Whiplet", "Python", "_ctypes"])
        with ZipFile(output) as ipa:
            app = "Payload/Whiplet.app/"
            self.assertTrue(all(n == "Payload/" or n.startswith(app) for n in ipa.namelist()))
            self.assertTrue(ipa.getinfo(app + "Whiplet").external_attr >> 16 & 0o111)
            self.assertTrue(stat.S_ISLNK(ipa.getinfo(app + "link").external_attr >> 16))
            self.assertEqual(ipa.read(app + str(device.MARKER)), f"{device.CTYPES}\n".encode())

    def test_reject_simulator_test_target_and_phone_only(self):
        for key, value in (
            ("CFBundleSupportedPlatforms", ["iPhoneSimulator"]),
            ("DTPlatformName", "iphonesimulator"),
            ("MainModule", "tests.whiplet"),
            ("UIDeviceFamily", [1]),
        ):
            with self.subTest(key=key):
                self.plist.write_bytes(plistlib.dumps({**self.info, key: value}))
                with self.assertRaises(RuntimeError):
                    device.check_device(self.root, self.app)

    def test_refuse_signing_material(self):
        for name in ("embedded.mobileprovision", "_CodeSignature"):
            with self.subTest(name=name):
                (self.app / name).touch()
                with self.assertRaisesRegex(RuntimeError, "signature"):
                    device.check_device(self.root, self.app)
                (self.app / name).unlink()

    def test_broken_python_mapping(self):
        for path in (device.MARKER, device.CTYPES.with_suffix(".origin")):
            with self.subTest(path=path):
                original = (self.app / path).read_bytes()
                (self.app / path).write_text("wrong")
                with self.assertRaisesRegex(RuntimeError, "_ctypes"):
                    device.check_device(self.root, self.app)
                (self.app / path).write_bytes(original)

    def test_build_failure_leaves_previous_ipa_untouched(self):
        output = self.root / device.IPA
        output.parent.mkdir()
        output.write_bytes(b"old")
        with patch.object(
            device.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "xcodebuild")
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                device.build(self.root)
        self.assertEqual(list(output.parent.iterdir()), [output])
        self.assertEqual(output.read_bytes(), b"old")
