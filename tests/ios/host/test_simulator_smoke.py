"""Simulate the Mac CLI, with real bundle and app-container files."""

import json
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, patch
from zipfile import ZipFile

from tests.ios.host.bundle_fixture import write_bundle
from tools import simulator_smoke as smoke

REAL_RUN = subprocess.run
DEVICE = "5BFC1E08-DA4D-47EB-BFF8-53A0FA20B376"
EXISTING = "45A41F85-F93B-4421-8762-F57F39B11316"
PHONE = "com.apple.CoreSimulator.SimDeviceType.iPhone-15"
IPAD = "com.apple.CoreSimulator.SimDeviceType.iPad-Pro-11-inch--M4-"
RUNTIME = "com.apple.CoreSimulator.SimRuntime.iOS-"


def runtime(version, *, available=True):
    return {
        "identifier": RUNTIME + version.replace(".", "-"),
        "version": version,
        "isAvailable": available,
        "supportedDeviceTypes": [
            {"identifier": IPAD},
            {"identifier": PHONE},
        ],
    }


class SimulatorSmokeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "Whiplet project"
        self.app = self.root / smoke.APP
        self.diagnostics = self.root / "artifacts" / "simulator"
        self.logs = "Traceback in Whiplet"
        self.capture = b"fixture"
        self.data = self.root / "Simulator Data"
        self.settings = self.data / "Library/Application Support/Config/settings.json"
        self.documents = self.data / "Documents"
        self.settings.parent.mkdir(parents=True)
        self.documents.mkdir()
        self.settings.write_text('{"last":null,"settings":{"theme":"system"}}')
        self.test_info = {**write_bundle(self.root, self.app), "MainModule": "tests.whiplet"}
        self.inventory = {
            "runtimes": [runtime("17.9"), runtime("17.10"), runtime("26.0", available=False)],
            "devices": {"some-runtime": [{"udid": EXISTING}]},
        }
        self.calls = []
        self.timeouts = {}
        self.hangs = set()
        self.new_device = DEVICE
        self.fail = set()
        self.enterContext(patch.object(smoke, "ROOT", self.root))
        self.enterContext(patch.object(smoke.subprocess, "run", side_effect=self.execute))
        self.enterContext(patch.object(smoke.time, "sleep"))
        self.output = self.enterContext(patch("builtins.print"))

    def execute(self, cmd, **kwargs):
        self.assertTrue(kwargs["check"])
        if cmd[0] == "zip":
            self.calls.append(["zip"])
            if "zip" in self.fail:
                raise subprocess.CalledProcessError(1, cmd)
            return REAL_RUN(cmd, **kwargs)
        if cmd[:2] == ["xcrun", "simctl"]:
            action, *args = cmd[2:]
        else:
            self.assertEqual(cmd[:3], [sys.executable, "-m", "briefcase"])
            self.assertEqual(kwargs["cwd"], self.root)
            self.assertNotIn("stdout", kwargs)
            action, *args = cmd[3:]
        self.calls.append([action, *args])
        self.timeouts[action] = kwargs["timeout"]
        if action in self.hangs:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if action in self.fail:
            raise subprocess.CalledProcessError(1, cmd)
        if action == "build" and not self.app.exists():
            self.app.with_name("fixture.app").rename(self.app)
        if action == "run":
            (self.app / "Info.plist").write_bytes(plistlib.dumps(self.test_info))
        if action == "io" and self.capture is not None:
            Path(args[-1]).write_bytes(self.capture)
        stdout = {
            "list": json.dumps(self.inventory),
            "create": self.new_device,
            "get_app_container": str(self.data),
            "spawn": self.logs,
        }.get(action, "")
        return subprocess.CompletedProcess(cmd, 0, stdout + "\n")

    @property
    def actions(self):
        return [cmd[0] for cmd in self.calls]

    def test_build_first_then_launch_and_test_on_the_same_simulator(self):
        # No app exists until the mocked Briefcase command creates it.
        self.app.rename(self.app.with_name("fixture.app"))
        smoke.main(
            [
                "--family",
                "ipad",
                "--build",
                "--test",
                "--timeout",
                "88",
                "--diagnostics",
                str(self.diagnostics),
            ]
        )
        self.assertEqual(self.calls[1][2], IPAD)
        self.assertEqual(
            self.actions,
            [
                "list",
                "create",
                "bootstatus",
                "build",
                "install",
                "launch",
                "get_app_container",
                "io",
                "run",
                "shutdown",
                "delete",
            ],
        )
        self.assertEqual(self.calls[3], ["build", "iOS", "--device", DEVICE, "--no-input"])
        self.assertEqual(self.calls[4], ["install", DEVICE, str(self.app)])
        self.assertEqual(self.calls[5], ["launch", DEVICE, "org.custom.whiplet"])
        self.assertEqual(self.calls[7], ["io", DEVICE, "screenshot", ANY])
        self.assertEqual((self.diagnostics / "smoke.png").read_bytes(), self.capture)
        self.assertEqual(
            self.calls[8], ["run", "iOS", "--test", "--device", DEVICE, "--no-input"]
        )
        self.assertEqual(self.timeouts["build"], 88)
        self.assertEqual(self.timeouts["run"], 88)
        labels = [call.args[0].split()[0] for call in self.output.call_args_list]
        self.assertEqual(
            list(dict.fromkeys(labels)), ["[boot]", "[build]", "[smoke]", "[test]", "[cleanup]"]
        )

    def test_build_without_tests_captures_normal_app(self):
        smoke.main(["--build"])
        self.assertEqual(self.timeouts["build"], 900)
        self.assertNotIn("run", self.actions)
        self.assertTrue((self.root / "build/simulator-smoke.png").is_file())

    @unittest.skipUnless(shutil.which("zip"), "Requires Info-ZIP")
    def test_archive_holds_the_normal_app_before_test_mode_replaces_it(self):
        (self.app / "Whiplet").touch()
        (self.app / "Whiplet").chmod(0o755)
        (self.app / "link").symlink_to("Whiplet")
        output = self.root / "dist/Whiplet-simulator.zip"
        output.parent.mkdir()
        output.write_bytes(b"old")
        smoke.main(["--build", "--test", "--archive", str(output)])
        self.assertLess(self.actions.index("launch"), self.actions.index("zip"))
        self.assertLess(self.actions.index("zip"), self.actions.index("run"))
        self.assertEqual(list(output.parent.iterdir()), [output])
        with ZipFile(output) as archive:
            self.assertTrue(all(n.startswith("Whiplet.app/") for n in archive.namelist()))
            info = plistlib.loads(archive.read("Whiplet.app/Info.plist"))
            self.assertEqual(info["MainModule"], "whiplet")
            mode = archive.getinfo("Whiplet.app/Whiplet").external_attr >> 16
            self.assertTrue(mode & 0o111)
            link = archive.getinfo("Whiplet.app/link").external_attr >> 16
            self.assertTrue(stat.S_ISLNK(link))

    def test_failed_launch_or_zip_leaves_previous_archive_untouched(self):
        output = self.root / "Whiplet-simulator.zip"
        output.write_bytes(b"old")
        for action in ("launch", "zip"):
            with self.subTest(action=action):
                self.fail = {action}
                self.calls.clear()
                with self.assertRaises(subprocess.CalledProcessError):
                    smoke.smoke(self.root, build=True, test=True, archive=output)
                self.assertEqual(output.read_bytes(), b"old")
                self.assertEqual(self.actions[-3:], [action, "shutdown", "delete"])

    def test_old_screenshot_cannot_mask_a_missing_or_empty_capture(self):
        image = self.root / "build/simulator-smoke.png"
        image.write_bytes(b"old")
        for capture in (None, b""):
            with self.subTest(capture=capture):
                self.capture = capture
                self.calls.clear()
                with self.assertRaisesRegex(RuntimeError, "did not produce a screenshot"):
                    smoke.smoke(self.root, build=True, test=True)
                self.assertEqual(image.read_bytes(), b"old")
                self.assertNotIn("run", self.actions)
                self.assertEqual(self.actions[-3:], ["io", "shutdown", "delete"])
                self.assertFalse(Path(self.calls[-3][-1]).parent.exists())
        self.capture = b"new"
        smoke.smoke(self.root, screenshot=True)
        self.assertEqual(image.read_bytes(), b"new")

    def test_invalid_options_fail_before_creating_a_simulator(self):
        for options in (["--test"], ["--build", "--timeout", "0"]):
            with self.subTest(options=options), self.assertRaises(SystemExit) as failure:
                smoke.main(options)
            self.assertNotEqual(failure.exception.code, 0)
        self.assertFalse(self.calls)

    def test_build_or_smoke_failure_prevents_test_mode_and_exits_nonzero(self):
        for action in ("build", "launch", "io"):
            with self.subTest(action=action):
                self.fail = {action}
                self.calls.clear()
                with self.assertRaises(SystemExit) as error:
                    smoke.main(["--build", "--test"])
                self.assertNotEqual(error.exception.code, 0)
                self.assertIn(action, str(error.exception))
                self.assertNotIn("run", self.actions)
                self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_test_failure_keeps_first_screenshot_and_propagates(self):
        self.fail = {"run"}
        with self.assertRaises(subprocess.CalledProcessError) as error:
            smoke.smoke(self.root, build=True, test=True, diagnostics=self.diagnostics)
        self.assertIn("--test", error.exception.cmd)
        self.assertTrue((self.diagnostics / "smoke.png").exists())
        self.assertTrue((self.diagnostics / "failure.png").exists())
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_timeouts_abort_current_stage_and_cleanup(self):
        for action, seconds in (("bootstatus", 240), ("build", 71), ("run", 71)):
            with self.subTest(action=action):
                self.hangs = {action}
                self.calls.clear()
                with self.assertRaises(subprocess.TimeoutExpired) as error:
                    smoke.smoke(self.root, build=True, test=True, timeout=71)
                self.assertEqual(error.exception.timeout, seconds)
                self.assertEqual(self.actions[-3:], [action, "shutdown", "delete"])

    def test_detect_test_bundle_or_incomplete_app_before_install(self):
        info_path = self.app / "Info.plist"
        info = plistlib.loads(info_path.read_bytes())
        for field, value in (
            ("MainModule", "tests.whiplet"),
            ("CFBundleIdentifier", ""),
            ("UIFileSharingEnabled", False),
        ):
            with self.subTest(field=field):
                info_path.write_bytes(plistlib.dumps({**info, field: value}))
                self.calls.clear()
                with self.assertRaises(RuntimeError):
                    smoke.smoke(self.root, build=True, test=True)
                self.assertEqual(self.actions[-3:], ["build", "shutdown", "delete"])

    def test_requires_an_editor_registration_for_python_scripts(self):
        path = self.app / "Info.plist"
        info = plistlib.loads(path.read_bytes())
        del info["CFBundleDocumentTypes"]
        path.write_bytes(plistlib.dumps(info))
        with self.assertRaisesRegex(RuntimeError, "public.python-script"):
            smoke.smoke(self.root)
        for entries in (
            [],
            "public.python-script",
            [{"CFBundleTypeRole": "Editor", "LSItemContentTypes": "public.python-script"}],
            [
                {"CFBundleTypeRole": "Viewer", "LSItemContentTypes": ["public.python-script"]},
                {"CFBundleTypeRole": "Editor", "LSItemContentTypes": ["public.text"]},
            ],
        ):
            with self.subTest(entries=entries):
                path.write_bytes(plistlib.dumps({**info, "CFBundleDocumentTypes": entries}))
                with self.assertRaisesRegex(RuntimeError, "public.python-script"):
                    smoke.smoke(self.root)
        self.assertFalse(self.calls)

    def test_recheck_document_types_after_test_rebuild(self):
        del self.test_info["CFBundleDocumentTypes"]
        with self.assertRaisesRegex(RuntimeError, "public.python-script"):
            smoke.smoke(self.root, build=True, test=True)
        self.assertEqual(self.actions[-3:], ["run", "shutdown", "delete"])

    def test_only_embedded_suites_are_allowed_in_test_builds(self):
        suites = self.app / "app/tests"
        (suites / "unit").mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError, "test package"):
            smoke.check_bundle(self.root, self.app)
        (self.app / "Info.plist").write_bytes(plistlib.dumps(self.test_info))
        smoke.check_bundle(self.root, self.app, test=True)
        for folder in ("ui", "ios/host"):
            with self.subTest(folder=folder):
                path = suites / folder
                path.mkdir(parents=True)
                with self.assertRaisesRegex(RuntimeError, "cleanup_paths"):
                    smoke.check_bundle(self.root, self.app, test=True)
                path.rmdir()

    def test_universal_app_requires_ipad_resizing_and_all_orientations(self):
        path = self.app / "Info.plist"
        info = plistlib.loads(path.read_bytes())
        for field, value in (
            ("UIDeviceFamily", [1]),
            ("UIRequiresFullScreen", True),
            ("UIRequiresFullScreen~ipad", True),
            ("UILaunchStoryboardName", ""),
            (
                "UISupportedInterfaceOrientations~ipad",
                info["UISupportedInterfaceOrientations~ipad"][1:],
            ),
        ):
            with self.subTest(field=field):
                path.write_bytes(plistlib.dumps({**info, field: value}))
                with self.assertRaisesRegex((RuntimeError, ValueError), "iPad"):
                    smoke.smoke(self.root, family="ipad")
        self.assertFalse(self.calls)

    def test_recheck_ipad_multitasking_after_test_rebuild(self):
        self.test_info["UIRequiresFullScreen"] = True
        with self.assertRaisesRegex(ValueError, "iPad multitasking"):
            smoke.smoke(self.root, family="ipad", build=True, test=True)
        self.assertEqual(self.actions[-3:], ["run", "shutdown", "delete"])

    def test_only_new_device_is_used_and_deleted(self):
        smoke.smoke(self.root, screenshot=True)
        name = self.calls[1][1]
        self.assertEqual(
            self.calls,
            [
                ["list", "-j"],
                ["create", name, PHONE, RUNTIME + "17-10"],
                ["bootstatus", DEVICE, "-b"],
                ["install", DEVICE, str(self.app)],
                ["launch", DEVICE, "org.custom.whiplet"],
                ["get_app_container", DEVICE, "org.custom.whiplet", "data"],
                ["io", DEVICE, "screenshot", ANY],
                ["shutdown", DEVICE],
                ["delete", DEVICE],
            ],
        )

    def test_missing_manifest_or_stale_editor_fails_before_simctl(self):
        (self.app / "app/whiplet/assets/editor.js").write_bytes(b"outdated")
        with self.assertRaisesRegex(RuntimeError, "editor.js"):
            smoke.smoke(self.root)
        (self.app / "PrivacyInfo.xcprivacy").unlink()
        with self.assertRaisesRegex(RuntimeError, "privacy.py"):
            smoke.smoke(self.root)
        self.assertFalse(self.calls)

    def test_ipad_diagnostics_save_success_screenshot_without_logs(self):
        smoke.smoke(self.root, family="ipad", diagnostics=self.diagnostics)
        self.assertEqual(self.calls[1][2:], [IPAD, RUNTIME + "17-10"])
        self.assertEqual(list(self.diagnostics.iterdir()), [self.diagnostics / "smoke.png"])
        self.assertNotIn("spawn", self.actions)
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_use_latest_compatible_runtime_for_each_family(self):
        newest = runtime("26.1")
        newest["supportedDeviceTypes"] = [PHONE, {"identifier": IPAD, "isAvailable": False}]
        older = runtime("26.0")
        older["supportedDeviceTypes"] = [
            "com.apple.CoreSimulator.SimDeviceType.iPad--10th-generation-"
        ]
        self.inventory["runtimes"].extend([older, newest])
        self.assertEqual(smoke.target(self.inventory, "iphone"), (PHONE, RUNTIME + "26-1"))
        self.assertEqual(
            smoke.target(self.inventory, "ipad"),
            (older["supportedDeviceTypes"][0], RUNTIME + "26-0"),
        )

    def test_artifacts_for_failed_launch_are_bounded_and_app_specific(self):
        self.fail = {"launch"}
        self.logs = "\n".join(
            ["old line"] * 200
            + [
                "API_KEY=private-value",
                "Authorization: Bearer private-value",
                "https://private-value",
                "Traceback: missing module",
                "x" * 1000,
            ]
        )
        with self.assertRaises(subprocess.CalledProcessError) as error:
            smoke.smoke(self.root, diagnostics=self.diagnostics)
        self.assertIn("launch", error.exception.cmd)
        self.assertTrue((self.diagnostics / "failure.png").exists())
        self.assertFalse((self.diagnostics / "smoke.png").exists())
        self.assertEqual(self.calls[-4][0:3], ["io", DEVICE, "screenshot"])
        self.assertEqual(self.calls[-3][0:4], ["spawn", DEVICE, "log", "show"])
        self.assertIn('process == "Whiplet"', self.calls[-3])
        self.assertIn("2m", self.calls[-3])
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])
        logs = (self.diagnostics / "whiplet.log").read_text()
        self.assertNotIn("private-value", logs)
        self.assertIn("Traceback: missing module", logs)
        self.assertLessEqual(len(logs.splitlines()), 150)
        self.assertLessEqual(max(map(len, logs.splitlines())), 500)

    def test_diagnostics_and_cleanup_failures_preserve_launch_failure(self):
        self.fail = {"launch", "io", "spawn", "shutdown", "delete"}
        with self.assertRaises(subprocess.CalledProcessError) as error:
            smoke.smoke(self.root, diagnostics=self.diagnostics)
        self.assertIn("launch", error.exception.cmd)
        self.assertEqual(self.actions[-4:], ["io", "spawn", "shutdown", "delete"])

    def test_cleanup_failure_after_success_fails_the_check(self):
        self.fail = {"delete"}
        with self.assertRaises(subprocess.CalledProcessError) as error:
            smoke.smoke(self.root)
        self.assertIn("delete", error.exception.cmd)

    def test_unsupported_runtimes(self):
        ipad_only = runtime("26.0")
        ipad_only["supportedDeviceTypes"].pop()
        self.inventory["runtimes"] = [
            ipad_only,
            runtime("16.9"),
            runtime("17.0", available=False),
        ]
        with self.assertRaisesRegex(RuntimeError, "iOS 17"):
            smoke.smoke(self.root)
        self.assertEqual(self.calls, [["list", "-j"]])

    def test_device_type_ranges_when_runtime_omits_supported_types(self):
        ios = runtime("17.0")
        del ios["supportedDeviceTypes"]
        models = [
            {"identifier": PHONE, "minRuntimeVersionString": "17.0.0"},
            {"identifier": PHONE + "-new", "minRuntimeVersionString": "18.0"},
            {
                "identifier": PHONE[:-2] + "11",
                "minRuntimeVersionString": "11",
                "maxRuntimeVersionString": "16.7",
            },
        ]
        self.assertEqual(
            smoke.target({"runtimes": [ios], "devicetypes": models}),
            (PHONE, RUNTIME + "17-0"),
        )

    def test_never_targets_or_cleans_an_existing_device_or_alias(self):
        for result in (EXISTING.lower(), "booted", "all", ""):
            with self.subTest(result=result):
                self.new_device = result
                self.calls.clear()
                with self.assertRaises((ValueError, RuntimeError)):
                    smoke.smoke(self.root)
                self.assertEqual(self.actions, ["list", "create"])

    def test_failed_boot_still_deletes_even_if_shutdown_fails(self):
        self.fail = {"bootstatus", "shutdown"}
        with self.assertRaises(subprocess.CalledProcessError) as error:
            smoke.smoke(self.root)
        self.assertIn("bootstatus", error.exception.cmd)
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_interrupted_build_still_cleans_the_temporary_device(self):
        with patch.object(smoke, "briefcase", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                smoke.smoke(self.root, build=True, test=True)
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_documents_alone_do_not_count_as_webview_startup(self):
        self.settings.unlink()
        with patch.object(smoke.time, "monotonic", side_effect=[0, 0, 61]):
            with self.assertRaisesRegex(TimeoutError, "empty workspace"):
                smoke.smoke(self.root, build=True, test=True)
        self.assertNotIn("run", self.actions)
        self.assertEqual(self.calls[-2:], [["shutdown", DEVICE], ["delete", DEVICE]])

    def test_start_requires_settings_and_an_empty_workspace(self):
        for state in (
            {},
            {"last": None},
            {"settings": {}},
            {"last": "main.py", "settings": {}},
        ):
            with self.subTest(state=state):
                self.settings.write_text(json.dumps(state))
                with patch.object(smoke.time, "monotonic", side_effect=[0, 0, 61]):
                    self.assertRaises(TimeoutError, smoke.await_start, self.data)
        self.settings.write_text('{"last":null,"settings":{}}')
        (self.documents / "main.py").touch()
        with patch.object(smoke.time, "monotonic", side_effect=[0, 0, 61]):
            self.assertRaises(TimeoutError, smoke.await_start, self.data)
