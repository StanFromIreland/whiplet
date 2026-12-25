"""Exercise iOS project preparation and the actual copy command without Xcode."""

import json
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.privacy import INFO, MANIFEST, PROJECT, ROOT, install

# This is the end of the pinned template's Process Python libraries build phase.
SCRIPT = (
    r'shellScript = "set -e\ninstall_python Support/Python.xcframework app app_packages\n";'
)


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "Whiplet Projects" / "Whiplet"
        self.project = self.root / PROJECT
        self.project.parent.mkdir(parents=True)
        self.manifest = self.root / MANIFEST
        self.manifest.parent.mkdir()
        shutil.copyfile(ROOT / MANIFEST, self.manifest)
        self.plist = self.root / INFO
        self.plist.parent.mkdir()
        self.storyboard = self.plist.with_name("Launch Screen.storyboard")
        self.storyboard.touch()
        self.info = {
            "MainModule": "whiplet",
            "UIRequiresFullScreen": True,
            "UILaunchStoryboardName": "Launch Screen",
            "UISupportedInterfaceOrientations~ipad": [
                "UIInterfaceOrientationPortrait",
                "UIInterfaceOrientationPortraitUpsideDown",
                "UIInterfaceOrientationLandscapeLeft",
                "UIInterfaceOrientationLandscapeRight",
            ],
            "UIApplicationSceneManifest": {"UIApplicationSupportsMultipleScenes": False},
            "UIFileSharingEnabled": True,
        }
        self.plist.write_bytes(plistlib.dumps(self.info))

    def test_ipad_resizing_preserves_the_single_scene_and_both_entry_points(self):
        self.project.write_text(SCRIPT)
        for module in ("whiplet", "tests.whiplet"):
            with self.subTest(module=module):
                original = {**self.info, "MainModule": module}
                self.plist.write_bytes(plistlib.dumps(original))
                self.assertTrue(install(self.root))
                patched = self.plist.read_bytes()
                del original["UIRequiresFullScreen"]
                self.assertEqual(plistlib.loads(patched), original)
                self.assertFalse(install(self.root))
                self.assertEqual(self.plist.read_bytes(), patched)
                self.assertEqual(self.project.read_text().count("/bin/cp"), 1)

    def test_reject_incompatible_ipad_settings_without_patching_either_file(self):
        self.project.write_text(SCRIPT)
        for key, value in (
            ("MainModule", "another_app"),
            ("UISupportedInterfaceOrientations~ipad", ["UIInterfaceOrientationPortrait"]),
            ("UIRequiresFullScreen", "YES"),
            ("UIRequiresFullScreen~ipad", True),
            ("UILaunchStoryboardName", "Other"),
        ):
            with self.subTest(key=key):
                original = plistlib.dumps({**self.info, key: value})
                self.plist.write_bytes(original)
                with self.assertRaises(ValueError):
                    install(self.root)
                self.assertEqual(self.project.read_text(), SCRIPT)
                self.assertEqual(self.plist.read_bytes(), original)

    def test_missing_launch_storyboard_and_duplicate_fullscreen_flags(self):
        self.project.write_text(SCRIPT)
        original = self.plist.read_bytes()
        duplicate = original.replace(
            b"<key>UIRequiresFullScreen</key>",
            b"<key>UIRequiresFullScreen</key><false/><key>UIRequiresFullScreen</key>",
        )
        self.plist.write_bytes(duplicate)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            install(self.root)
        self.assertEqual(self.plist.read_bytes(), duplicate)
        self.plist.write_bytes(original)
        self.storyboard.unlink()
        with self.assertRaisesRegex(ValueError, "Launch Screen"):
            install(self.root)
        self.assertEqual(self.project.read_text(), SCRIPT)
        self.assertEqual(self.plist.read_bytes(), original)

    def test_normal_sources_after_simulator_tests_restore_app_entry_point(self):
        self.project.write_text(SCRIPT)
        sources = self.plist.parent / "app"
        (sources / "whiplet").mkdir(parents=True)
        (sources / "whiplet/__main__.py").touch()
        (sources / "tests").mkdir()
        self.plist.write_bytes(plistlib.dumps({**self.info, "MainModule": "tests.whiplet"}))
        install(self.root)
        self.assertEqual(plistlib.loads(self.plist.read_bytes())["MainModule"], "tests.whiplet")
        (sources / "tests").rmdir()
        self.assertTrue(install(self.root))
        self.assertEqual(plistlib.loads(self.plist.read_bytes())["MainModule"], "whiplet")
        self.assertFalse(install(self.root))

    def test_manifest(self):
        manifest = plistlib.loads(self.manifest.read_bytes())
        self.assertIs(manifest["NSPrivacyTracking"], False)
        self.assertEqual(manifest["NSPrivacyCollectedDataTypes"], [])
        self.assertEqual(
            {
                entry["NSPrivacyAccessedAPIType"]: entry["NSPrivacyAccessedAPITypeReasons"]
                for entry in manifest["NSPrivacyAccessedAPITypes"]
            },
            {
                "NSPrivacyAccessedAPICategoryFileTimestamp": ["C617.1", "3B52.1"],
                "NSPrivacyAccessedAPICategorySystemBootTime": ["35F9.1"],
                "NSPrivacyAccessedAPICategoryDiskSpace": ["E174.1"],
            },
        )

    @unittest.skipUnless(Path("/bin/sh").exists(), "Uses a POSIX build phase")
    def test_idempotent_and_copies_current_manifest_before_signing(self):
        self.project.write_text(SCRIPT)
        self.assertTrue(install(self.root))
        patched = self.project.read_text()
        self.assertFalse(install(self.root))
        self.assertEqual(self.project.read_text(), patched)
        self.assertEqual(patched.count("/bin/cp"), 1)
        # Decode the quoted string, then stub the SDK-specific installation step.
        script = json.loads(patched.removeprefix("shellScript = ").removesuffix(";"))
        destination = self.root / "Build Products/Whiplet.app"
        destination.mkdir(parents=True)
        self.manifest.write_bytes(self.manifest.read_bytes() + b"\n")
        subprocess.run(
            ["/bin/sh", "-c", "install_python() { :; }\n" + script],
            env={
                "PROJECT_DIR": str(self.project.parents[1]),
                "CODESIGNING_FOLDER_PATH": str(destination),
            },
            check=True,
        )
        self.assertEqual(
            (destination / "PrivacyInfo.xcprivacy").read_bytes(), self.manifest.read_bytes()
        )

    def test_missing_project(self):
        with self.assertRaisesRegex(ValueError, "briefcase create iOS"):
            install(self.root)

    @unittest.skipUnless(Path("/bin/sh").exists(), "Uses a POSIX build phase")
    def test_only_unsigned_builds_override_the_extension_signer(self):
        self.project.write_text(SCRIPT)
        install(self.root)
        patched = self.project.read_text()
        script = json.loads(patched.removeprefix("shellScript = ").removesuffix(";"))
        for allowed, expected in (("NO", "-"), ("YES", "team-identity")):
            with self.subTest(allowed=allowed):
                app = self.root / allowed / "Whiplet.app"
                app.mkdir(parents=True)
                result = subprocess.run(
                    [
                        "/bin/sh",
                        "-c",
                        'install_python() { echo "$EXPANDED_CODE_SIGN_IDENTITY"; }\n' + script,
                    ],
                    env={
                        "PROJECT_DIR": str(self.project.parents[1]),
                        "CODE_SIGNING_ALLOWED": allowed,
                        "CODESIGNING_FOLDER_PATH": str(app) if allowed == "YES" else "",
                        "TARGET_BUILD_DIR": str(app.parent) if allowed == "NO" else "",
                        "WRAPPER_NAME": app.name,
                        "EXPANDED_CODE_SIGN_IDENTITY": "team-identity",
                    },
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)
                self.assertEqual(
                    (app / self.manifest.name).read_bytes(), self.manifest.read_bytes()
                )

    def test_upgrade_the_old_copy_phase_once(self):
        self.project.write_text(SCRIPT)
        install(self.root)
        current = self.project.read_text()
        old = (
            SCRIPT.split("install_python")[0]
            + "install_python"
            + current.split("install_python")[1]
        )
        self.project.write_text(old)
        self.assertTrue(install(self.root))
        self.assertEqual(self.project.read_text(), current)
        self.assertFalse(install(self.root))

    def test_unexpected_or_ambiguous_template_is_left_alone(self):
        for text in ("unrelated", SCRIPT * 2, SCRIPT + " /* PrivacyInfo.xcprivacy */"):
            with self.subTest(text=text):
                self.project.write_text(text)
                with self.assertRaises(ValueError):
                    install(self.root)
                self.assertEqual(self.project.read_text(), text)
                self.assertEqual(self.plist.read_bytes(), plistlib.dumps(self.info))

    def test_malformed_manifest(self):
        self.manifest.write_text("invalid plist")
        self.project.write_text(SCRIPT)
        with self.assertRaises(plistlib.InvalidFileException):
            install(self.root)
        self.assertEqual(self.project.read_text(), SCRIPT)
