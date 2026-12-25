"""Use independent temporary directories to exercise Files without UIKit."""

import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tests.integration.providers import DiskSelection, MemoryBookmarks
from whiplet.controller import Controller
from whiplet.workspace import ConflictError


class LocationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root = base / "Local"
        self.config = base / "Config"
        self.drive = base / "Cloud"
        self.drive.mkdir()
        self.path = self.drive / "birds.py"
        self.path.write_bytes(b"print(99)\n")
        self.shared = []
        self.bookmarks = MemoryBookmarks()
        self.launch()
        self.app.files.create("birds.py", "print(42)")
        self.local = self.call("start", {})["document"]

    def launch(self):
        self.app = Controller(
            self.root, self.config, self.shared.append, bookmarks=self.bookmarks
        )
        self.addCleanup(self.app.close)
        self.call = self.app.dispatch

    def offer(self, selection):
        self.app.offer(selection)
        (event,) = self.app.respond([])["events"]
        self.assertEqual(event["type"], "files")
        self.assertNotIn(str(self.drive), json.dumps(event))
        return {"token": event["token"]}

    def attach(self, selection):
        result = self.call("attach", self.offer(selection))
        self.assertNotIn(str(self.drive), json.dumps(result))
        return {"location": result["location"]["id"]}, result

    def execute(self, action, args):
        self.call(action, args)
        deadline = time.monotonic() + 5
        events = []
        while time.monotonic() < deadline:
            events.extend(self.app.respond([])["events"])
            if events and events[-1]["type"] == "done":
                break
            time.sleep(0.002)
        self.assertTrue(events and events[-1].get("ok"), events)
        return "".join(e["text"] for e in events if e["type"] == "stdout")

    def test_local_nested_folder_lifecycle_and_restore(self):
        self.call("mkdir", {"name": "My scripts"})
        self.call("mkdir", {"folder": "My scripts", "name": "庭"})
        folder = "My scripts/庭"
        data = {"folder": folder, "name": "birds.py", "source": "print('nested')"}
        doc = self.call("create", data)["document"]
        state = self.call("start", {})
        self.assertEqual((state["folder"], state["document"]), (folder, doc))
        self.assertEqual(self.call("list", {"folder": "My scripts"})[0]["name"], "庭")
        self.assertEqual(self.execute("run", {**data, **doc}), "nested\n")
        renamed = self.call("rename", {**doc, "folder": folder, "newName": "x.py"})
        self.call("share", {**renamed["document"], "folder": folder})
        self.assertEqual(self.shared, [self.root / folder / "x.py"])
        result = self.call("delete", {**renamed["document"], "folder": folder})
        self.assertEqual(result, {"files": [], "document": None, "folder": folder})
        self.assertEqual(self.app.files.read("birds.py"), self.local)

    def test_untrusted_restored_path_never_opens_external_folder(self):
        self.app.prefs.write("../Cloud/birds.py", self.app.prefs.settings)
        self.assertEqual(self.call("start", {})["document"], self.local)

    def test_single_file_updates_original_without_granting_adjacent_files(self):
        other = self.drive / "private.py"
        other.write_text("hidden")
        self.path.write_bytes(b"\xef\xbb\xbfprint(1)\r\n")
        grant = DiskSelection(self.path)
        ref, result = self.attach(grant)
        self.assertTrue(result["location"]["single"])
        self.assertEqual(result["files"], [{"name": "birds.py"}])
        doc = {**result["document"], **ref}
        for action, args in [
            ("list", {"folder": "elsewhere"}),
            ("open", {"name": "private.py"}),
            ("mkdir", {"name": "other"}),
            ("create", {"name": "new.py"}),
            ("rename", {**doc, "newName": "moved.py"}),
            ("delete", doc),
            ("save", self.local),
        ]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.call(action, {**ref, **args} if action != "save" else args)
        saved = self.call("save", {**doc, "source": "print(2)\n"})
        self.assertEqual(self.path.read_bytes(), b"\xef\xbb\xbfprint(2)\r\n")
        self.assertEqual(self.app.files.read("birds.py"), self.local)
        self.assertEqual(self.execute("run", {**doc, **saved}), "2\n")
        self.call("share", {**doc, **saved})
        self.assertEqual(self.shared, [self.path])
        self.assertFalse(grant.closed)
        self.assertEqual(self.call("home", ref)["document"], self.local)
        self.assertTrue(grant.closed)
        self.assertTrue(all(path == self.path for path, _, _ in grant.accesses))
        with self.assertRaises(ValueError):
            self.call("save", {**doc, "source": "stale command"})

    def test_folder_navigation_creates_in_place_and_runs_with_siblings(self):
        selection = DiskSelection(self.drive)
        ref, result = self.attach(selection)
        self.assertFalse(result["location"]["single"])
        self.assertIsNone(result["document"])
        self.assertFalse(self.app.kernel.busy)
        self.call("mkdir", {**ref, "name": "lessons"})
        self.call("mkdir", {**ref, "folder": "lessons", "name": "one"})
        folder = "lessons/one"
        sub = {**ref, "folder": folder}
        self.call("create", {**sub, "name": "whiplet_peer.py", "source": "score=42"})
        doc = self.call("create", {**sub, "name": "birds.py"})["document"]
        source = "import whiplet_peer\nprint(whiplet_peer.score)"
        saved = self.call("save", {**sub, **doc, "source": source})
        self.assertEqual(self.execute("run", {**sub, **doc, **saved}), "42\n")
        self.assertEqual((self.drive / folder / "birds.py").read_text(), source)
        self.assertEqual(self.path.read_bytes(), b"print(99)\n")
        self.assertNotIn("lessons", self.app.prefs.path.read_text())
        self.assertIn((self.drive / folder, True), [(p, w) for p, w, _ in selection.accesses])
        with self.assertRaises(FileExistsError):
            self.call("create", {**sub, "name": "birds.py"})
        self.call("home", ref)
        self.assertTrue(selection.closed)
        self.assertEqual(
            self.execute(
                "submit", {"source": "import os; print(os.path.basename(os.getcwd()))"}
            ),
            "Local\n",
        )

    def test_scope_and_relative_paths_reject_stale_or_escaping_requests(self):
        old = DiskSelection(self.drive)
        ref, _ = self.attach(old)
        for folder in ("..", "/etc", "nested/../..", "one//two", "two/", "a\\b", None):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                self.call("list", {**ref, "folder": folder})
        for action in ("list", "save", "create", "delete", "rename", "run", "share", "home"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.call(action, self.local)
        new, _ = self.attach(DiskSelection(self.drive))
        self.assertTrue(old.closed)
        self.assertNotEqual(ref, new)
        with self.assertRaises(ValueError):
            self.call("open", {**ref, "name": "birds.py"})
        self.assertEqual(self.path.read_bytes(), b"print(99)\n")

    def test_external_change_and_revocation_allow_rescuing_buffer_locally(self):
        grant = DiskSelection(self.path)
        ref, result = self.attach(grant)
        doc = {**ref, **result["document"]}
        self.path.write_bytes(b"print(77)\n")
        for action in ("share", "save", "run"):
            with self.assertRaises(ConflictError):
                self.call(action, {**doc, "source": "print(123)"})
        self.assertFalse(self.shared)
        grant.revoked = True
        with self.assertRaises(PermissionError):
            self.call("save", doc)
        saved = self.call("localCopy", {**ref, "name": "rescue.py", "source": "print(123)"})
        self.assertEqual(saved["document"]["name"], "rescue.py")
        self.assertEqual((self.root / "rescue.py").read_bytes(), b"print(123)")
        self.assertEqual(self.path.read_bytes(), b"print(77)\n")
        self.assertTrue(grant.closed)

    def test_copy_only_handoff_never_reads_or_imports_an_attachment(self):
        old = DiskSelection(self.drive)
        ref, result = self.attach(old)
        before = self.app.files.list()
        grant = DiskSelection(self.path, copy_only=True)
        with self.assertRaisesRegex(ValueError, "Open file"):
            self.call("attach", self.offer(grant))
        self.assertTrue(grant.closed)
        self.assertFalse(grant.accesses)
        self.assertEqual(self.app.files.list(), before)
        self.assertEqual(self.call("list", ref), result["files"])
        self.assertFalse(old.closed)

    def test_invalid_selection_releases_new_scope_and_preserves_old_one(self):
        first = DiskSelection(self.drive)
        ref, _ = self.attach(first)
        self.path.write_bytes(b"\xff")
        bad = DiskSelection(self.path)
        token = self.offer(bad)
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            self.call("attach", token)
        self.assertTrue(bad.closed)
        self.assertFalse(first.closed)
        self.assertEqual(self.call("list", ref)[0]["name"], "birds.py")
        with self.assertRaises(ValueError):
            self.call("attach", token)
        self.call("dismiss", token)
        queued = DiskSelection(self.drive)
        self.call("dismiss", self.offer(queued))
        self.assertTrue(queued.closed)
        another = DiskSelection(self.path)
        self.offer(another)
        self.app.close()
        self.assertTrue(first.closed and another.closed)

    def test_busy_script_keeps_its_grant_until_stopped(self):
        original = DiskSelection(self.drive)
        ref, _ = self.attach(original)
        self.call("submit", {"source": "input()"})
        try:
            with self.assertRaises(RuntimeError):
                self.call("home", ref)
            other = DiskSelection(self.path)
            self.app.offer(other)
            events = self.app.respond([])["events"]
            picked = next(e for e in events if e["type"] == "files")
            with self.assertRaises(RuntimeError):
                self.call("attach", picked)
            self.assertTrue(other.closed)
            self.assertFalse(original.closed)
        finally:
            self.call("stop", {})

    def test_slow_open_or_late_offer_cannot_retain_a_grant_after_shutdown(self):
        grant = DiskSelection(self.path)
        offered = self.offer(grant)
        started = threading.Event()
        resume = threading.Event()
        original = grant.read

        def delayed(path):
            data = original(path)
            started.set()
            resume.wait(timeout=5)
            return data

        grant.read = delayed
        replies = []
        request = {"id": 2, "action": "attach", "data": offered}
        thread = threading.Thread(target=lambda: replies.append(self.app.respond([request])))
        thread.start()
        try:
            self.assertTrue(started.wait(timeout=5))
            self.app.close()
        finally:
            resume.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(grant.closed)
        self.assertIn("closed", replies[0]["replies"][0]["error"])
        self.assertIsNone(self.app.external)
        late = DiskSelection(self.drive)
        self.app.offer(late)
        self.assertTrue(late.closed)
        self.assertEqual(self.app.respond([])["events"], [])

    def test_reload_during_input_interrupts_the_user_script_and_releases_access(self):
        self.path.write_bytes(b"answer = input()")
        grant = DiskSelection(self.path)
        ref, result = self.attach(grant)
        self.call("run", {**ref, **result["document"]})
        deadline = time.monotonic() + 5
        while not any(e["type"] == "input" for e in self.app.respond([])["events"]):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.002)
        self.assertEqual(self.call("start", {})["document"], self.local)
        while not grant.closed:
            self.app.respond([])
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.002)
        self.assertFalse(self.app.kernel.busy)
        self.assertIsNone(self.app.external)

    def test_recheck_only_transmits_new_revisions(self):
        ref, result = self.attach(DiskSelection(self.path))
        doc = {**ref, **result["document"]}
        self.assertIsNone(self.call("recheck", doc))
        self.path.write_bytes(b"print(44)\n")
        changed = self.call("recheck", doc)
        self.assertEqual(changed["source"], "print(44)\n")
        self.assertNotEqual(doc["revision"], changed["revision"])
        self.assertFalse(self.app.kernel.busy)

    def test_failed_return_to_local_preserves_the_active_files_selection(self):
        grant = DiskSelection(self.path)
        ref, result = self.attach(grant)
        moved = self.root.with_name("Moved")
        self.root.rename(moved)
        try:
            with self.assertRaises(FileNotFoundError):
                self.call("home", ref)
        finally:
            moved.rename(self.root)
        self.assertFalse(grant.closed)
        self.assertEqual(self.call("list", ref), result["files"])

    def test_bookmark_reopens_live_folder_and_home_forgets_it(self):
        before = self.app.files.list()
        original = DiskSelection(self.drive)
        old, _ = self.attach(original)
        self.call("open", {**old, "name": self.path.name})
        self.assertEqual(self.bookmarks.path, self.drive)
        self.app.close()
        self.assertTrue(original.closed)
        self.assertIsNone(original.callback)
        self.assertEqual(self.bookmarks.path, self.drive)

        # The provider changes while Whiplet is closed.
        self.path.write_bytes(b"print(123)\n")
        (self.drive / "data.csv").touch()
        self.launch()
        state = self.call("start", {})
        ref = {"location": state["location"]["id"]}
        self.assertNotEqual(ref, old)
        self.assertNotIn(str(self.drive), json.dumps(state))
        self.assertNotIn(str(self.drive), self.app.prefs.path.read_text())
        self.assertIsNone(state["document"])
        self.assertEqual([f["name"] for f in state["files"]], ["birds.py", "data.csv"])
        (restored,) = self.bookmarks.restored
        self.assertTrue(callable(restored.callback))
        self.assertEqual([path for path, _, _ in restored.accesses], [self.drive])
        with self.assertRaises(ValueError):
            self.call("list", old)
        result = self.call("open", {**ref, "name": "birds.py"})
        self.assertEqual(result["document"]["source"], "print(123)\n")
        self.assertEqual(self.app.files.list(), before)
        self.assertEqual(self.call("home", ref)["document"], self.local)
        self.assertTrue(restored.closed)
        self.assertIsNone(self.bookmarks.path)
        self.assertNotIn("location", self.call("start", {}))

    def test_explicit_folder_switch_replaces_bookmark_and_single_file_clears_it(self):
        first = DiskSelection(self.drive)
        self.attach(first)
        other = self.drive / "Other"
        other.mkdir()
        second = DiskSelection(other)
        self.attach(second)
        self.assertTrue(first.closed)
        self.assertEqual(self.bookmarks.path, other)
        self.assertEqual(self.call("start", {})["location"]["label"], "Other")
        self.assertTrue(second.closed)
        restored = self.bookmarks.restored[-1]
        one = DiskSelection(self.path)
        self.attach(one)
        self.assertTrue(restored.closed)
        self.assertIsNone(self.bookmarks.path)
        self.assertEqual(self.call("start", {})["document"], self.local)
        self.assertTrue(one.closed)

    def test_only_a_successful_explicit_rescue_forgets_the_folder(self):
        grant = DiskSelection(self.drive)
        ref, _ = self.attach(grant)
        with self.assertRaises(FileExistsError):
            self.call("localCopy", {**ref, "name": "birds.py", "source": "lost"})
        self.assertFalse(grant.closed)
        self.assertEqual(self.bookmarks.path, self.drive)
        self.assertEqual(self.app.files.read("birds.py"), self.local)
        result = self.call("localCopy", {**ref, "name": "notes.md", "source": "# Saved"})
        self.assertNotIn("location", result)
        self.assertTrue(grant.closed)
        self.assertIsNone(self.bookmarks.path)
        self.assertEqual(self.call("start", {})["document"], result["document"])

    def test_incoming_file_takes_precedence_over_the_saved_folder(self):
        self.bookmarks.path = self.drive
        grant = DiskSelection(self.path)
        token = self.offer(grant)
        self.assertNotIn("location", self.call("start", {}))
        self.assertEqual(self.bookmarks.restored, [])
        self.assertEqual(grant.accesses, [])
        doc = self.call("attach", token)["document"]
        self.assertEqual(doc["source"], "print(99)\n")
        self.assertIsNone(self.bookmarks.path)
        self.assertEqual(self.app.files.read("birds.py"), self.local)

    def test_copy_only_offer_does_not_block_restoration_or_allow_an_import(self):
        self.bookmarks.path = self.drive
        before = self.app.files.list()
        handoff = DiskSelection(self.path, copy_only=True)
        token = self.offer(handoff)
        state = self.call("start", {})
        ref = {"location": state["location"]["id"]}
        with self.assertRaises(ValueError):
            self.call("attach", token)
        self.assertTrue(handoff.closed)
        self.assertFalse(handoff.accesses)
        self.assertEqual(self.bookmarks.path, self.drive)
        self.assertEqual(self.call("list", ref), state["files"])
        self.call("home", ref)
        with self.assertRaises(ValueError):
            self.call("import", {"name": "dropped.py", "source": "pass"})
        self.assertEqual(self.app.files.list(), before)

    def test_failed_restore_returns_to_local_and_releases_invalid_grants(self):
        revoked = DiskSelection(self.drive)
        revoked.revoked = True
        for invalid in [
            revoked,
            DiskSelection(self.path),
            DiskSelection(self.drive, copy_only=True),
        ]:
            with self.subTest(path=invalid.path, copy=invalid.copy_only):
                self.bookmarks.path = self.drive
                with patch.object(self.bookmarks, "load", return_value=invalid):
                    state = self.call("start", {})
                self.assertIn("warning", state)
                self.assertEqual(state["document"], self.local)
                self.assertNotIn("location", state)
                self.assertTrue(invalid.closed)
                self.assertIsNone(self.bookmarks.path)
        self.bookmarks.path = self.drive
        with patch.object(self.bookmarks, "load", side_effect=ValueError("Stale bookmark")):
            state = self.call("start", {})
        self.assertIn("warning", state)
        self.assertIsNone(self.bookmarks.path)
        self.assertEqual(state["document"], self.local)

    def test_save_or_clear_failure_warns_without_undoing_the_switch(self):
        self.bookmarks.path = self.drive
        other = self.drive / "Other"
        other.mkdir()
        grant = DiskSelection(other)
        with patch.object(self.bookmarks, "save", side_effect=OSError("disk full")):
            ref, result = self.attach(grant)
        self.assertIn("warning", result)
        self.assertIsNone(self.bookmarks.path)
        self.assertFalse(grant.closed)
        self.assertEqual(self.call("list", ref), [])
        self.bookmarks.path = other
        with patch.object(self.bookmarks, "clear", side_effect=PermissionError()):
            state = self.call("home", ref)
        self.assertIn("warning", state)
        self.assertEqual(state["document"], self.local)
        self.assertTrue(grant.closed)

    def test_observer_coalesces_bursts_without_reading_or_sending_paths(self):
        grant = DiskSelection(self.drive)
        ref, _ = self.attach(grant)
        accesses = list(grant.accesses)
        (self.drive / "another.txt").write_bytes(b"new")
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(grant.callback) for _ in range(24)]
            for job in jobs:
                job.result(timeout=5)
        expected = [{"type": "files", "changed": ref["location"]}]
        self.assertEqual(self.app.respond([])["events"], expected)
        self.assertEqual(self.app.respond([])["events"], [])
        self.assertEqual(grant.accesses, accesses)
        self.assertIn("another.txt", [item["name"] for item in self.call("list", ref)])
        grant.callback()
        self.assertEqual(self.app.respond([])["events"], expected)

    def test_late_and_queued_observer_events_cannot_refresh_another_location(self):
        previous = DiskSelection(self.drive)
        self.attach(previous)
        stale = previous.callback
        current = DiskSelection(self.path)
        token = self.offer(current)
        stale()
        result = self.call("attach", token)
        self.assertTrue(previous.closed)
        self.assertIsNone(previous.callback)
        self.assertEqual(self.app.respond([])["events"], [])
        changed = current.callback
        changed()
        stale()
        self.assertEqual(
            self.app.respond([])["events"],
            [{"type": "files", "changed": result["location"]["id"]}],
        )
        changed()
        self.app.close()
        changed()
        self.assertIsNone(current.callback)
        self.assertEqual(self.app.respond([])["events"], [])

    def test_external_text_can_be_edited_and_shared_but_never_run(self):
        path = self.drive / "data.csv"
        path.write_bytes(b"count,letter\r\n1,a\r\n")
        grant = DiskSelection(self.drive)
        ref, result = self.attach(grant)
        self.assertIn(path.name, [item["name"] for item in result["files"]])
        doc = self.call("open", {**ref, "name": path.name})["document"]
        saved = self.call("save", {**ref, **doc, "source": "count,letter\n2,β\n"})
        self.assertEqual(path.read_bytes(), "count,letter\r\n2,β\r\n".encode())
        self.assertFalse((self.root / path.name).exists())
        self.assertIsNone(self.call("recheck", {**ref, **doc, **saved}))
        self.call("share", {**ref, **doc, **saved})
        self.assertEqual(self.shared, [path])
        with self.assertRaises(ValueError):
            self.call("run", {**ref, **doc, **saved})
        self.assertFalse(self.app.kernel.busy)
        path.write_bytes(b"external")
        changed = self.call("recheck", {**ref, **doc, **saved})
        self.assertEqual(changed["source"], "external")
        with self.assertRaises(ConflictError):
            self.call("save", {**ref, **doc, **saved, "source": "conflict"})
        self.assertEqual(path.read_bytes(), b"external")
        created = self.call(
            "create", {**ref, "name": "Makefile", "source": "all:\n\t@echo ready\n"}
        )
        self.assertEqual(created["document"]["name"], "Makefile")
        self.assertTrue((self.drive / "Makefile").is_file())
        self.assertFalse((self.root / "Makefile").exists())

    def test_single_text_file_has_no_sibling_access_or_automatic_local_copy(self):
        path = self.drive / "README.md"
        path.write_bytes(b"# Original")
        grant = DiskSelection(path)
        ref, result = self.attach(grant)
        self.assertEqual(result["files"], [{"name": path.name}])
        self.assertEqual(result["document"]["source"], "# Original")
        with self.assertRaises(ValueError):
            self.call("open", {**ref, "name": self.path.name})
        self.call("save", {**ref, **result["document"], "source": "# Updated"})
        self.assertEqual(path.read_bytes(), b"# Updated")
        self.assertFalse((self.root / path.name).exists())
        self.assertTrue(all(item == path for item, _, _ in grant.accesses))
        self.assertEqual(self.call("home", ref)["document"], self.local)

    def test_external_binary_files_are_visible_but_cannot_be_opened_or_replaced(self):
        binary = self.drive / "sample.bin"
        binary.write_bytes(b"opaque\0data")
        grant = DiskSelection(self.drive)
        ref, result = self.attach(grant)
        self.assertIn(binary.name, [item["name"] for item in result["files"]])
        self.assertTrue(all(item == self.drive for item, _, _ in grant.accesses))
        for action in ("open", "save", "recheck", "share", "run"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "binary"):
                self.call(action, {**ref, **self.local, "name": binary.name})
        self.assertFalse(any(write for _, write, _ in grant.accesses))
        self.assertEqual(binary.read_bytes(), b"opaque\0data")
        self.assertFalse(self.shared)
        self.assertEqual(self.call("list", ref), result["files"])

    def test_existing_project_without_scripts_stays_unchanged(self):
        project = self.drive / "Data"
        project.mkdir()
        (project / "notes.md").write_bytes(b"# Research")
        (project / "photo.jpg").write_bytes(b"\xff\xd8\xff")
        app = Controller(project, self.config / "Project", project=True)
        self.addCleanup(app.close)
        state = app.dispatch("start", {})
        self.assertEqual(state["projectRoot"], "Data")
        self.assertIsNone(state["document"])
        self.assertEqual([f["name"] for f in state["files"]], ["notes.md", "photo.jpg"])
        for action in ("example", "import"):
            with self.assertRaises(ValueError):
                app.dispatch(action, {"name": "birds.py", "source": "pass"})
        self.assertEqual(sorted(p.name for p in project.iterdir()), ["notes.md", "photo.jpg"])
        doc = app.dispatch("open", {"name": "notes.md"})["document"]
        self.assertEqual(app.dispatch("start", {})["document"], doc)

    def test_shell_uses_folder_on_open_restore_reset_and_disconnect(self):
        (self.drive / "data.txt").write_bytes(b"project")
        (self.root / "data.txt").write_bytes(b"local")
        (self.drive / "folder_value.py").write_bytes(b"value = 7")
        ref, _ = self.attach(DiskSelection(self.drive))
        show = {"source": "from pathlib import Path; print(Path('data.txt').read_text())"}
        self.assertEqual(self.execute("submit", show), "project\n")
        self.assertEqual(
            self.execute(
                "submit", {"source": "import folder_value; print(folder_value.value)"}
            ),
            "7\n",
        )
        self.execute("submit", {"source": "_ = Path('created.txt').write_text('here')"})
        self.assertEqual((self.drive / "created.txt").read_bytes(), b"here")
        self.assertFalse((self.root / "created.txt").exists())
        self.call("mkdir", {**ref, "name": "nested"})
        sub = {**ref, "folder": "nested", "name": "test.py"}
        source = "from pathlib import Path\nprint(Path.cwd().name)"
        doc = self.call("create", {**sub, "source": source})["document"]
        self.assertEqual(self.execute("submit", show), "project\n")
        self.assertEqual(self.execute("run", {**sub, **doc}), "nested\n")
        self.assertEqual(self.execute("submit", show), "project\n")
        self.assertEqual(self.execute("submit", {"source": "folder_value.value"}), "7\n")
        self.execute("reset", {})
        self.assertEqual(self.execute("submit", show), "project\n")
        restored = self.call("start", {})
        self.assertEqual(self.execute("submit", show), "project\n")
        self.call("home", {"location": restored["location"]["id"]})
        self.assertEqual(self.execute("submit", show), "local\n")

    def test_missing_folder_never_redirects_repl_writes_to_local_files(self):
        ref, _ = self.attach(DiskSelection(self.drive))
        self.drive.rename(self.drive.with_name("Moved"))
        for _ in range(2):
            self.call("submit", {"source": "from pathlib import Path; Path('oops').touch()"})
            deadline = time.monotonic() + 4
            while self.app.kernel.busy:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.002)
            self.assertFalse(self.app.respond([])["events"][-1]["ok"])
            self.assertFalse((self.root / "oops").exists())
        self.call("home", ref)
        self.assertEqual(self.execute("submit", {"source": "print(2+2)"}), "4\n")
