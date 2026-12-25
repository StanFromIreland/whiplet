"""Desktop development against real project directories, without the iOS picker."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from playwright.async_api import expect

from tools.desktop import window


class DesktopFolderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp) / "development"
        self.project = Path(temp) / "My project"
        self.project.mkdir()
        self.errors = []

    async def open_project(self):
        tab = await self.enterAsyncContext(
            window(
                self.root,
                folder=self.project,
                engine=os.getenv("WHIPLET_BROWSER", "webkit"),
                executable=os.getenv("WHIPLET_EXECUTABLE") or None,
            )
        )
        tab.on("pageerror", lambda exc: self.errors.append(str(exc)))
        tab.set_default_timeout(3900)
        return tab

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])

    async def test_edit_original_and_import_sibling_without_copying_project(self):
        main = self.project / "app.py"
        helper = self.project / "helper.py"
        main.write_text("print('original')\n")
        helper.write_text("answer = 21\n")
        original = main.stat()
        tab = await self.open_project()
        await expect(tab.locator("#name")).to_have_text("app.py")
        await expect(tab.locator(".cm-content")).to_contain_text("print('original')")
        self.assertEqual(main.stat().st_mtime_ns, original.st_mtime_ns)
        await tab.locator("#show-side").click()
        await expect(tab.locator("#sidebar")).to_be_visible()
        await expect(tab.locator("#native-files")).to_be_hidden()
        await tab.locator("#close-side").click()

        source = "from helper import answer\nprint(answer * 2)"
        await tab.locator(".cm-content").focus()
        await tab.keyboard.press("ControlOrMeta+a")
        await tab.keyboard.insert_text(source)
        await expect(tab.locator("#saved")).to_have_text("Unsaved")
        await expect(tab.locator("#saved")).to_have_text("Saved")
        self.assertEqual(main.read_text(), source)
        await tab.locator("#run").click()
        await expect(tab.locator("#output")).to_contain_text("42")
        self.assertEqual(helper.read_text(), "answer = 21\n")
        self.assertCountEqual(self.project.iterdir(), [main, helper])
        self.assertEqual(list(self.root.rglob("*.py")), [])
        (settings,) = self.root.rglob("settings.json")
        self.assertEqual(json.loads(settings.read_text())["last"], "app.py")
        self.assertFalse((self.root / "Config").exists())

    async def test_empty_project_stays_empty_even_when_root_is_inside_it(self):
        self.root = self.project / ".dev"
        tab = await self.open_project()
        await expect(tab.locator("#empty")).to_be_visible()
        await expect(tab.locator("#run")).to_be_disabled()
        self.assertEqual(list(self.project.iterdir()), [])

    async def test_reject_missing_directory_and_file_before_launch(self):
        missing = self.project / "missing"
        script = self.project / "main.py"
        script.touch()
        for folder in (missing, script):
            with self.subTest(folder=folder), self.assertRaises(OSError):
                async with window(self.root, folder=folder):
                    self.fail("An invalid folder opened a browser")
        self.assertFalse(missing.exists())
        self.assertFalse(self.root.exists())
