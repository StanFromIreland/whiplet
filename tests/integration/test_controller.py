"""Exercise Whiplet commands as a client of the Python controller."""

import platform
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from whiplet.controller import Controller
from whiplet.preferences import DEFAULTS


class ControllerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "Documents"
        self.config = Path(temp.name) / "config"

    def launch(self, share=None):
        if hasattr(self, "app"):
            self.app.close()
        self.app = Controller(self.root, self.config, share)
        self.addCleanup(self.app.close)
        return self.app.dispatch("start", {})

    def batch(self, *commands):
        response = self.app.respond(
            [
                {"id": i, "action": action, "data": data}
                for i, (action, data) in enumerate(commands)
            ]
        )
        self.assertEqual([r["id"] for r in response["replies"]], list(range(len(commands))))
        return response

    def execute(self, action, *, until="done", **data):
        response = self.batch((action, data))
        self.assertEqual(response["replies"], [{"id": 0, "result": None}])
        events = response["events"]
        deadline = time.monotonic() + 4
        while not events or events[-1]["type"] not in (until, "done"):
            if time.monotonic() > deadline:
                self.fail(f"Timeout waiting for {until}: {events}")
            time.sleep(0.002)
            events.extend(self.app.respond([])["events"])
        self.assertEqual(events[-1]["type"], until, events)
        text = "".join(e["text"] for e in events if e["type"] in ("stdout", "stderr"))
        return text, events[-1]

    def test_first_start_opens_an_empty_workspace(self):
        state = self.launch()
        self.assertFalse(state["nativeShare"])
        self.assertEqual(state["settings"], DEFAULTS)
        self.assertEqual(state["python"], platform.python_version())
        self.assertIsNone(state["document"])
        self.assertEqual(state["files"], [])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(self.app.kernel.busy)
        self.assertEqual(self.app.respond([]), {"events": [], "replies": []})
        self.assertEqual(self.execute("submit", source="6 * 7")[0], "42\n")
        self.assertEqual(self.app.dispatch("list", {}), [])

    def test_failed_first_create_keeps_shell_available(self):
        self.launch()
        with patch("whiplet.workspace.os.fstatvfs") as capacity:
            capacity.return_value.f_bavail = 0
            capacity.return_value.f_frsize = 4096
            with self.assertRaises(OSError):
                self.app.dispatch("create", {"name": "new.py", "source": "pass"})
        self.assertEqual(self.app.dispatch("list", {}), [])
        self.assertEqual(self.execute("submit", source="6 * 7")[0], "42\n")

    def test_unusable_settings_path_keeps_existing_files_editable(self):
        self.root.mkdir()
        (self.root / "lesson.py").write_text("answer = 42", encoding="utf-8")
        (self.config / "settings.json").mkdir(parents=True)
        state = self.launch()
        self.assertIn("warning", state)
        self.assertEqual(state["settings"], DEFAULTS)
        doc = state["document"]
        self.assertEqual(doc["name"], "lesson.py")
        self.app.dispatch("save", {**doc, "source": "answer = 21"})
        self.assertEqual(self.app.files.read("lesson.py")["source"], "answer = 21")

    def test_restore_last_document_and_settings_then_honor_an_empty_workspace(self):
        self.root.mkdir()
        (self.root / "a.py").touch()
        first = self.launch()["document"]
        new = self.app.dispatch("create", {"name": "z.py"})["document"]
        settings = {**DEFAULTS, "theme": "dark", "font": 24, "wrap": False, "suggest": False}
        self.app.dispatch("settings", settings)
        state = self.launch()
        self.assertEqual(state["document"], new)
        self.assertEqual(state["settings"], settings)
        renamed = self.app.dispatch("rename", {**new, "newName": "x.py"})["document"]
        self.assertEqual(self.launch()["document"], renamed)
        self.assertEqual(self.app.dispatch("delete", renamed)["document"], first)
        self.assertEqual(self.app.dispatch("delete", first), {"files": [], "document": None})
        state = self.launch()
        self.assertIsNone(state["document"])
        self.assertEqual(state["files"], [])
        self.assertEqual(state["settings"], settings)

    def test_skip_unreadable_last_document_and_recover_with_a_new_file(self):
        self.launch()
        self.app.dispatch("create", {"name": "broken.py"})
        (self.root / "broken.py").write_bytes(b"\xff")
        (self.root / "valid.py").touch()
        self.assertEqual(self.launch()["document"]["name"], "valid.py")
        (self.root / "valid.py").unlink()
        self.assertIsNone(self.launch()["document"])
        created = self.app.dispatch("create", {"name": "recover.py"})["document"]
        self.assertEqual(self.launch()["document"], created)

    def test_existing_scripts_survive_upgrade_and_removed_commands_are_rejected(self):
        self.root.mkdir()
        path = self.root / "birds.py"
        path.write_text("answer = 6", encoding="utf-8")
        doc = self.launch()["document"]
        self.assertEqual(doc["source"], "answer = 6")
        for action in ("examples", "example", "import"):
            with self.assertRaisesRegex(ValueError, "Unknown command"):
                self.app.dispatch(action, {"name": path.name, "source": "pass"})
        self.assertEqual(self.launch()["document"], doc)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_share_only_current_file_and_surface_external_changes(self):
        shared = []
        state = self.launch(shared.append)
        self.assertTrue(state["nativeShare"])
        doc = self.app.dispatch("create", {"name": "share.py"})["document"]
        path = self.root / doc["name"]
        self.app.dispatch("share", doc)
        self.assertEqual(shared, [path])
        path.write_text("changed by Files", encoding="utf-8")
        commands = ["run", "save", "rename", "share", "delete"]
        response = self.batch(*[(action, {**doc, "newName": "copy.py"}) for action in commands])
        for reply in response["replies"]:
            self.assertTrue(reply["conflict"])
            self.assertIn("changed", reply["error"])
        self.assertEqual(response["events"], [])
        self.assertFalse(self.app.kernel.busy)
        self.assertEqual(shared, [path])
        self.assertEqual(path.read_bytes(), b"changed by Files")
        path.unlink()
        self.assertTrue(self.batch(("save", doc))["replies"][0]["conflict"])

    def test_errors_in_a_batch_do_not_discard_successful_replies(self):
        self.launch()
        doc = self.app.dispatch("create", {"name": "main.py"})["document"]
        response = self.batch(
            ("unknown", {}),
            ("open", {}),
            ("create", doc),
            ("create", {"name": "../outside.py"}),
            ("share", doc),
            ("settings", {"font": 18}),
            ("reply", {"text": "unexpected"}),
            ("run", {**doc, "args": "'unterminated"}),
            ("open", doc),
        )
        for reply in response["replies"][:-1]:
            self.assertTrue(reply["error"])
            self.assertNotIn("conflict", reply)
        self.assertEqual(response["replies"][-1]["result"]["document"], doc)
        self.assertEqual(response["events"], [])
        self.assertFalse(self.app.kernel.busy)

    def test_check_reports_syntax_location_without_executing_or_saving(self):
        self.launch()
        doc = self.app.dispatch("create", {"name": "main.py"})["document"]
        broken = self.app.dispatch("check", {**doc, "source": "a = 1\nif a\n    pass"})
        self.assertEqual(broken["line"], 2)
        self.assertTrue(broken["error"])
        valid = self.app.dispatch("check", {**doc, "source": "raise AssertionError()"})
        self.assertEqual(valid, {"line": None, "error": None})
        self.assertEqual(self.app.dispatch("open", doc)["document"], doc)

    def test_run_arguments_and_explicit_repl_selection_then_reset(self):
        self.launch()
        self.execute("submit", source="count = 9")
        doc = self.app.dispatch(
            "create",
            {
                "name": "args.py",
                "source": "import sys\nplace, count = sys.argv[1:]\nprint(place, count)",
            },
        )["document"]
        text, done = self.execute(
            "run", **{**doc, "source": "raise AssertionError()", "args": '"Lake Erie" 3'}
        )
        self.assertTrue(done["ok"], text)
        self.assertEqual(text, "Lake Erie 3\n")
        self.assertEqual(done["names"], [])
        text, done = self.execute("selection", source="    count *= 2\n    print(count)")
        self.assertEqual(text, "18\n")
        self.assertEqual(done["names"], ["count"])
        self.assertEqual(self.execute("submit", source="count + 1")[0], "19\n")
        self.assertEqual(self.execute("reset")[1]["names"], [])

    def test_selection_dedents_a_complete_block_in_the_shell(self):
        self.launch()
        source = "    def twice(x):\n        return x * 2\n    "
        text, done = self.execute("selection", source=source)
        self.assertTrue(done["ok"], text)
        self.assertFalse(done["more"])
        self.assertEqual(self.execute("submit", source="twice(21)")[0], "42\n")

    def test_late_stop_does_not_cancel_unrelated_continuations(self):
        self.launch()
        script = self.app.dispatch("create", {"name": "main.py"})["document"]
        for action in ("run", "submit"):
            with self.subTest(action=action):
                self.assertTrue(self.execute("submit", source="result = (")[1]["more"])
                if action == "run":
                    self.execute("run", **script)
                # The controller already polled done, but the client sent
                # Stop before receiving it. Keep the pending REPL expression.
                self.app.dispatch("stop", {"continuation": False})
                self.assertTrue(self.execute("submit", source="21 * 2)")[1]["ok"])
                self.assertEqual(self.execute("submit", source="result")[0], "42\n")
        self.assertTrue(self.execute("submit", source="result = (")[1]["more"])
        self.app.dispatch("stop", {"continuation": True})
        self.assertEqual(self.execute("submit", source="result")[0], "42\n")
        with self.assertRaises(ValueError):
            self.app.dispatch("stop", {"continuation": "false"})

    def test_cancel_continuation_does_not_interrupt_a_busy_session(self):
        self.launch()
        self.execute("submit", source="input()", until="input")
        self.app.dispatch("stop", {"continuation": True})
        self.assertEqual(self.execute("reply", text="still here")[0], "'still here'\n")
        self.execute("submit", source="input()", until="input")
        error, done = self.execute("stop", continuation=False)
        self.assertFalse(done["ok"])
        self.assertIn("KeyboardInterrupt", error)

    def test_busy_rejection_then_input_and_stop(self):
        self.launch()
        prompt = self.execute("submit", source="print(input('Name? '))", until="input")
        self.assertEqual(prompt[0], "Name? ")
        reply = self.batch(("submit", {"source": "1 + 1"}))["replies"][0]
        self.assertIn("busy", reply["error"])
        self.assertEqual(self.execute("reply", text="Åsa")[0], "Åsa\n")
        self.execute("submit", source="input()", until="input")
        error, done = self.execute("stop")
        self.assertFalse(done["ok"])
        self.assertIn("KeyboardInterrupt", error)
        self.assertEqual(self.execute("submit", source="7")[0], "7\n")
