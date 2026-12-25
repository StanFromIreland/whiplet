"""Touch browser tests for scripts in Whiplet and provider-backed Files locations."""

import asyncio
import os
import tempfile
import threading
import unittest
from codecs import BOM_UTF8
from pathlib import Path

from playwright.async_api import expect

from tests.integration.providers import DiskSelection, MemoryBookmarks
from tests.ui.fixtures import create_scripts
from tools.desktop import window


class FilesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.local = self.root / "Documents"
        create_scripts(self.local)
        self.cloud = self.root / "Drive"
        self.cloud.mkdir()
        self.errors = []
        self.requests = []

    async def start(self, *, cold=None, picker=None, tablet=False):
        def configure(controller):
            self.controller = controller

            def pick(folder):
                self.requests.append(folder)
                if picker is None:
                    controller.picker_finished()
                else:
                    controller.offer(picker)

            controller.pick = pick
            if cold:
                controller.offer(cold)

        width, height = (1024, 768) if tablet else (390, 844)
        self.tab = await self.enterAsyncContext(
            window(
                self.root,
                engine=os.getenv("WHIPLET_BROWSER", "webkit"),
                executable=os.getenv("WHIPLET_EXECUTABLE") or None,
                width=width,
                height=height,
                touch=True,
                configure=configure,
            )
        )
        self.tab.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.tab.set_default_timeout(3900)
        self.node = self.tab.locator
        if cold:
            await expect(self.node("#origin")).to_be_visible()
        else:
            await expect(self.node("#name")).to_have_text("birds.py")
        await expect(self.node("#run")).to_be_enabled()

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])

    async def tap(self, *selectors):
        for selector in selectors:
            await self.node(selector).tap()

    async def enter_name(self, name):
        await self.node("#modal input").fill(name)
        await self.tap("#modal .primary")

    async def edit(self, text):
        await self.node(".cm-content").focus()
        await self.tab.keyboard.press("ControlOrMeta+a")
        await self.tab.keyboard.insert_text(text)
        await expect(self.node("#saved")).to_have_text("Unsaved")

    async def test_nested_local_creation_and_keyboard_navigation(self):
        await self.start()
        original = (self.local / "birds.py").read_bytes()
        await self.tap("#show-side", "#new-folder")
        await self.enter_name("../escape")
        await expect(self.node("#modal .error")).to_be_visible()
        self.assertFalse((self.root / "escape").exists())
        await self.enter_name("Projects")
        await expect(self.node("#folder-title")).to_have_text("Projects")
        await self.tap("#new-folder")
        await self.enter_name("Week 1")
        await expect(self.node("#folder-title")).to_have_text("Week 1")
        await self.tap("#new")
        await self.enter_name("birds.py")
        await expect(self.node("#document")).to_have_attribute(
            "aria-label", "Projects/Week 1/birds.py · File actions"
        )
        await self.edit("count = 8")
        await self.tap("#show-side", "#up")
        await expect(self.node("#folder-title")).to_have_text("Projects")
        await self.tap("#up")
        await expect(self.node("#folder-title")).to_have_text("Whiplet")
        await expect(self.node("#up")).to_be_hidden()
        await expect(self.node('#files [aria-current="true"]')).to_have_count(0)
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual((self.local / "Projects/Week 1/birds.py").read_bytes(), b"count = 8")
        self.assertEqual((self.local / "birds.py").read_bytes(), original)
        field = self.node("#filter")
        await field.fill("proJ")
        await expect(self.node("#files .picked")).to_have_attribute(
            "aria-label", "Open folder Projects"
        )
        await field.press("Enter")
        await expect(self.node("#folder-title")).to_have_text("Projects")
        await expect(field).to_have_value("")
        await self.tap('#files button:has-text("Week 1")')
        await expect(self.node('#files [aria-current="true"]')).to_have_text("birds.py")

    async def test_same_revision_in_another_folder_cannot_receive_traceback_jump(self):
        await self.start(tablet=True)
        for folder in ("First", "Second"):
            directory = self.local / folder
            directory.mkdir()
            (directory / "same.py").write_bytes(b"x = 1\nprint(x / 0)")
        await self.tap(
            "#show-side", '#files button:has-text("First")', '#files button:has-text("same.py")'
        )
        await expect(self.node("#name")).to_have_text("same.py")
        await self.tap("#run")
        await expect(self.node("#output button")).to_contain_text("line 2")
        await self.tap(
            "#show-side",
            "#up",
            '#files button:has-text("Second")',
            '#files button:has-text("same.py")',
        )
        await expect(self.node("#document")).to_have_attribute(
            "aria-label", "Second/same.py · File actions"
        )
        await self.tap("#output button")
        await expect(self.node("#notice")).to_contain_text("Open the same version")
        await expect(self.node("#position")).to_have_text("Ln 1, Col 1")

    async def test_folder_edits_and_runs_original_with_sibling_module(self):
        (self.cloud / "main.py").write_bytes(b"untouched")
        project = self.cloud / "Project"
        project.mkdir()
        (project / "whiplet_sibling.py").write_bytes(b"answer = 858")
        selection = DiskSelection(self.cloud)
        await self.start(picker=selection, tablet=True)
        await self.tap("#show-side", "#open-folder")
        await expect(self.node("#folder-title")).to_have_text("Drive")
        self.assertEqual(self.requests, [True])
        await expect(self.node("#import")).to_be_hidden()
        await self.tap('#files button:has-text("Project")')
        await expect(self.node("#folder-title")).to_have_text("Project")
        await self.tap("#new-folder")
        await self.enter_name("Drafts")
        await expect(self.node("#folder-title")).to_have_text("Drafts")
        self.assertTrue((project / "Drafts").is_dir())
        await self.tap("#up")
        await expect(self.node("#folder-title")).to_have_text("Project")
        await self.tap("#new")
        await self.enter_name("main.py")
        await expect(self.node("#origin")).to_be_visible()
        await expect(self.node("#name")).to_have_text("main.py")
        await self.tap("#show-side", "#up")
        await expect(self.node("#folder-title")).to_have_text("Drive")
        await self.tap("#close-side")
        source = "from whiplet_sibling import answer\nprint(answer + 1)"
        await self.edit(source)
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("859")
        self.assertEqual((project / "main.py").read_bytes(), source.encode())
        self.assertEqual((self.cloud / "main.py").read_bytes(), b"untouched")
        await self.tap("#show-side", "#home")
        await expect(self.node("#name")).to_have_text("birds.py")
        await expect(self.node("#origin")).to_be_hidden()
        self.assertTrue(selection.closed)
        self.assertFalse((self.local / "main.py").exists())
        self.assertFalse((self.local / "Project").exists())

    async def test_cold_single_file_has_no_siblings_and_preserves_original_encoding(self):
        path = self.cloud / "birds.py"
        path.write_bytes(BOM_UTF8 + b"# Original\r\nprint(0)")
        (self.cloud / "private.py").touch()
        selection = DiskSelection(path)
        await self.start(cold=selection)
        local = (self.local / "birds.py").read_bytes()
        await expect(self.node(".cm-content")).to_contain_text("# Original")
        await self.tap("#document")
        for action in ("Rename", "Delete", "New file"):
            await expect(self.node(f'#content button:text-is("{action}")')).to_have_count(0)
        await self.tap("#close", "#show-side")
        await expect(self.node("#files button")).to_have_text(["birds.py"])
        await expect(self.node("#create-row")).to_be_hidden()
        await self.tap("#close-side")
        await self.edit("# Revised\nprint(402)")
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual(path.read_bytes(), BOM_UTF8 + b"# Revised\r\nprint(402)")
        await self.tap("#show-side", "#home")
        await expect(self.node("#origin")).to_be_hidden()
        self.assertTrue(selection.closed)
        self.assertEqual((self.local / "birds.py").read_bytes(), local)

    async def test_cancel_and_provider_error_leave_the_open_document_available(self):
        await self.start()
        self.requests.clear()
        await self.edit("answer = 48")

        def pick(folder):
            self.requests.append(folder)
            self.controller.picker_finished("Drive offline" if folder else None)

        self.controller.pick = pick
        await self.tap("#show-side", "#open-file", "#open-folder")
        await expect(self.node("#notice")).to_contain_text("Drive offline")
        self.assertEqual(self.requests, [False, True])
        await expect(self.node("#sidebar")).to_be_visible()
        await self.tap("#close-side")
        await expect(self.node("#name")).to_have_text("birds.py")
        await expect(self.node(".cm-content")).to_contain_text("answer = 48")
        self.assertEqual((self.local / "birds.py").read_bytes(), b"answer = 48")
        self.assertIsNone(self.controller.external)

    async def test_external_conflict_can_be_recovered_with_a_local_copy(self):
        path = self.cloud / "script.py"
        path.write_bytes(b"old = True")
        grant = DiskSelection(path)
        await self.start(picker=grant)
        await self.tap("#show-side", "#open-file")
        await expect(self.node("#origin")).to_be_visible()
        self.assertEqual(self.requests, [False])
        path.write_bytes(b"outside = 8")
        await self.edit("inside = 12")
        await expect(self.node("#modal-heading")).to_have_text("Keep your edits")
        await expect(self.node("#content")).to_contain_text("changed in Files")
        await expect(self.node('#content button:text-is("Try saving again")')).to_have_count(0)
        await self.tap('#content button:text-is("Save a copy in Whiplet")')
        await self.enter_name("birds.py")
        await expect(self.node("#modal .error")).to_contain_text("already exists")
        await self.enter_name("rescued.py")
        await expect(self.node("#name")).to_have_text("rescued.py")
        await expect(self.node("#origin")).to_be_hidden()
        self.assertEqual((self.local / "rescued.py").read_bytes(), b"inside = 12")
        self.assertEqual(path.read_bytes(), b"outside = 8")
        self.assertTrue(grant.closed)

    async def test_warm_open_waits_for_edits_and_revoked_writes_can_be_retried(self):
        path = self.cloud / "opened.py"
        path.write_bytes(b"message = 'initial'")
        grant = DiskSelection(path)
        await self.start(tablet=True)
        await self.edit("local = 1")
        self.controller.offer(grant)
        await expect(self.node("#name")).to_have_text(path.name)
        self.assertEqual((self.local / "birds.py").read_bytes(), b"local = 1")
        grant.revoked = True
        await self.edit("message = 'new'")
        await expect(self.node("#modal")).to_contain_text("Access revoked")
        await expect(self.node("#saved")).to_have_text("Save failed")
        self.assertEqual(path.read_bytes(), b"message = 'initial'")
        grant.revoked = False
        await self.tap('#content button:text-is("Try saving again")')
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual(path.read_bytes(), b"message = 'new'")
        self.assertFalse((self.local / path.name).exists())

    async def test_no_import_or_silent_local_copy_on_copy_only_handoff(self):
        path = self.cloud / "birds.py"
        path.write_bytes(b"from_files = 7")
        grant = DiskSelection(path, copy_only=True)
        await self.start()
        before = {p.name: p.read_bytes() for p in self.local.iterdir()}
        self.controller.offer(grant)
        await expect(self.node("#notice")).to_contain_text("Open file or Open folder")
        await expect(self.node("#name")).to_have_text("birds.py")
        await expect(self.node("#origin")).to_be_hidden()
        await expect(self.node('#import, input[type="file"]')).to_have_count(0)
        self.assertTrue(grant.closed)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.local.iterdir()})
        self.assertEqual(path.read_bytes(), b"from_files = 7")

    async def test_refresh_updates_clean_editor_and_preserves_current_folder(self):
        path = self.cloud / "script.py"
        path.write_bytes(b"old = True")
        (self.cloud / "More").mkdir()
        await self.start(picker=DiskSelection(self.cloud))
        await self.tap("#show-side", "#open-folder", '#files button:has-text("script.py")')
        await expect(self.node("#name")).to_have_text("script.py")
        await self.tap("#show-side", '#files button:has-text("More")')
        await expect(self.node("#folder-title")).to_have_text("More")
        path.write_bytes(b"outside = 8")
        await self.tap("#refresh")
        await expect(self.node(".cm-content")).to_contain_text("outside = 8")
        await expect(self.node("#folder-title")).to_have_text("More")
        await self.tab.keyboard.press("ControlOrMeta+n")
        await self.enter_name("different.py")
        await expect(self.node("#name")).to_have_text("different.py")
        self.assertTrue((self.cloud / "More/different.py").exists())
        self.assertFalse((self.cloud / "different.py").exists())
        self.assertEqual(path.read_bytes(), b"outside = 8")
        await expect(self.node("#output")).not_to_contain_text("outside")

    async def test_edit_during_provider_download_is_never_replaced_by_refresh(self):
        path = self.cloud / "script.py"
        path.write_bytes(b"old = True")
        grant = DiskSelection(path)
        await self.start(cold=grant)
        path.write_bytes(b"outside = 8")
        reading, release = threading.Event(), threading.Event()
        read = grant.read

        def delayed_read(selected):
            snapshot = read(selected)
            reading.set()
            release.wait(timeout=5)
            return snapshot

        grant.read = delayed_read
        try:
            await self.tab.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            self.assertTrue(await asyncio.to_thread(reading.wait, 3))
            await self.edit("inside = 9")
        finally:
            release.set()
        await expect(self.node("#modal-heading")).to_have_text("Keep your edits")
        await expect(self.node(".cm-content")).to_contain_text("inside = 9")
        self.assertEqual(path.read_bytes(), b"outside = 8")

    async def test_real_text_project_on_wide_tablet_and_provider_changes(self):
        grant = DiskSelection(self.cloud)
        data = self.cloud / "data.csv"
        data.write_bytes(b"day,rain\r\nMon,3\r\n")
        (self.cloud / "README.md").write_bytes(b"# Rain")
        (self.cloud / "notes").write_bytes(b"To do")
        (self.cloud / "photo.png").write_bytes(b"\x89PNG\x00")
        await self.start(picker=grant)
        await self.tab.set_viewport_size({"width": 1194, "height": 834})
        before = {p.name: p.read_bytes() for p in self.local.iterdir()}
        await self.tap("#show-side", "#open-folder")
        await expect(self.node("#files button")).to_have_text(
            ["data.csv", "notes", "photo.png", "README.md"]
        )
        await self.tap('#files button:has-text("data.csv")')
        await expect(self.node("#name")).to_have_text("data.csv")
        await expect(self.node("#sidebar")).to_be_visible()
        await expect(self.node("#run")).to_be_disabled()
        await expect(self.node(".cm-content")).to_have_attribute("aria-label", "Text editor")
        self.assertFalse(await self.node("main").evaluate("el => el.inert"))
        self.assertTrue(
            await self.tab.evaluate(
                'document.querySelector("aside").getBoundingClientRect().right <= '
                'document.querySelector("main").getBoundingClientRect().left + 1'
            )
        )
        await self.edit("day,rain\nMon,4\n")
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual(data.read_bytes(), b"day,rain\r\nMon,4\r\n")
        await self.tab.keyboard.press("ControlOrMeta+Enter")
        self.assertFalse(self.controller.kernel.busy)
        await self.tap('#files button:has-text("photo.png")')
        await expect(self.node("#notice")).to_contain_text("UTF-8")
        await expect(self.node("#name")).to_have_text("data.csv")
        (self.cloud / "main.py").write_bytes(
            b"from pathlib import Path\nPath('result.txt').write_text('Friday')\nprint('hello')"
        )
        (self.cloud / "notes").unlink()
        data.write_bytes(b"Tuesday")
        grant.callback()
        await expect(self.node("#files button")).to_have_text(
            ["data.csv", "main.py", "photo.png", "README.md"]
        )
        await expect(self.node(".cm-content")).to_contain_text("Tuesday")
        await self.tap('#files button:has-text("main.py")')
        await expect(self.node("#run")).to_be_enabled()
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("hello")
        await expect(self.node("#sidebar")).to_be_visible()
        await self.tap('#files button:has-text("result.txt")')
        await expect(self.node(".cm-content")).to_contain_text("Friday")
        self.assertEqual((self.cloud / "result.txt").read_bytes(), b"Friday")
        await self.tap("#close-side")
        await expect(self.node("#sidebar")).to_be_hidden()
        await self.tap("#show-side", "#home")
        await expect(self.node("#origin")).to_be_hidden()
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.local.iterdir()})

    async def test_extensionless_name_and_clickable_folder_path(self):
        grant = DiskSelection(self.cloud)
        project = self.cloud / "team" / "data"
        project.mkdir(parents=True)
        await self.start(picker=grant)
        await self.tap(
            "#show-side",
            "#open-folder",
            '#files button:has-text("team")',
            '#files button:has-text("data")',
        )
        await expect(self.node("#ancestors button")).to_have_text(["Drive", "team"])
        await self.tap("#new")
        await self.enter_name("LICENSE")
        await expect(self.node("#name")).to_have_text("LICENSE")
        await self.edit("Notes for students")
        await expect(self.node("#saved")).to_have_text("Saved")
        await self.tap("#show-side", '#ancestors button:has-text("Drive")')
        await expect(self.node("#folder-title")).to_have_text("Drive")
        await expect(self.node("#ancestors")).to_be_hidden()
        self.assertEqual((project / "LICENSE").read_bytes(), b"Notes for students")
        self.assertEqual(list(project.iterdir()), [project / "LICENSE"])
        await self.tap("#new")
        await self.tab.keyboard.insert_text("example")
        await self.tap("#modal .primary")
        await expect(self.node("#name")).to_have_text("example.py")
        await expect(self.node("#run")).to_be_enabled()
        self.assertTrue((self.cloud / "example.py").exists())

    async def test_remembered_folder_starts_at_its_root_without_running_code(self):
        grant = MemoryBookmarks()
        grant.path = self.cloud
        script = self.cloud / "main.py"
        script.write_bytes(b"print('must not run')")

        def configure(controller):
            controller.pick = lambda folder: controller.picker_finished()
            controller.bookmarks = grant

        async with window(
            self.root,
            engine=os.getenv("WHIPLET_BROWSER", "webkit"),
            executable=os.getenv("WHIPLET_EXECUTABLE") or None,
            width=390,
            height=844,
            touch=True,
            configure=configure,
        ) as tab:
            await expect(tab.locator("#sidebar")).to_be_visible()
            await expect(tab.locator("#folder-title")).to_have_text("Drive")
            await expect(tab.locator("#files button")).to_have_text("main.py")
            await expect(tab.locator("#run")).to_be_disabled()
            await expect(tab.locator("#output")).to_be_empty()
            await tab.locator("#files button").tap()
            await expect(tab.locator("#name")).to_have_text("main.py")
            await expect(tab.locator("#output")).to_be_empty()
            await tab.locator("#show-side").tap()
            await tab.locator("#home").tap()
            await expect(tab.locator("#name")).to_have_text("birds.py")
            self.assertIsNone(grant.path)
            self.assertFalse((self.local / "main.py").exists())

    async def test_folder_moved_in_files_keeps_pending_edit_recoverable(self):
        await self.start()
        folder = self.local / "work"
        folder.mkdir()
        (folder / "main.py").write_bytes(b"count = 1")
        await self.tap(
            "#show-side", '#files button:has-text("work")', '#files button:has-text("main.py")'
        )
        await expect(self.node("#name")).to_have_text("main.py")
        folder.rename(self.local / "moved")
        await self.edit("count = 2")
        await expect(self.node("#modal-heading")).to_have_text("Keep your edits")
        await self.tap('#content button:text-is("Save a copy in Whiplet")')
        await self.enter_name("rescued.py")
        await expect(self.node("#name")).to_have_text("rescued.py")
        self.assertEqual((self.local / "rescued.py").read_bytes(), b"count = 2")
        self.assertEqual((self.local / "moved/main.py").read_bytes(), b"count = 1")
        self.assertFalse(folder.exists())
