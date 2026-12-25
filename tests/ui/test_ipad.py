"""Tablet layouts and shared state in a touch browser window with a real interpreter."""

import os
import tempfile
import unittest
from pathlib import Path

from playwright.async_api import expect

from tests.ui.fixtures import create_scripts
from tools.desktop import window


class IPadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        create_scripts(self.root / "Documents")
        self.errors = []
        self.tab = await self.enterAsyncContext(
            window(
                self.root,
                engine=os.getenv("WHIPLET_BROWSER", "webkit"),
                executable=os.getenv("WHIPLET_EXECUTABLE") or None,
                width=1024,
                height=768,
                touch=True,
            )
        )
        self.tab.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.tab.set_default_timeout(3900)
        self.node = self.tab.locator
        await expect(self.node("#name")).to_have_text("birds.py")
        await expect(self.node("#run")).to_be_enabled()

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])

    async def resize(self, width, height):
        await self.tab.set_viewport_size(dict(width=width, height=height))
        # Let both the viewport listener and the editor's resize observer run.
        await self.tab.evaluate(
            "() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"
        )

    async def large_code(self):
        await self.node("#menu").tap()
        await self.node('#modal button:text-is("Settings")').tap()
        await self.node('#modal label:has-text("Code size") select').select_option("24")
        await self.node("#close").tap()

    async def targets(self, ids, minimum=44):
        """Check hit testing as well as size. A visible control can still be covered."""
        failures = await self.tab.evaluate(
            """([ids, minimum]) => ids.flatMap(id => {
              const e = document.getElementById(id);
              const r = e.getBoundingClientRect();
              const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
              if (!e.contains(hit)) return [id + " obscured"];
              if (r.left < -1 || r.right > innerWidth + 1 ||
                  r.top < -1 || r.bottom > innerHeight + 1) return [id + " clipped"];
              if (Math.min(r.width, r.height) < minimum)
                return [id + " too small at " + r.width + "×" + r.height];
              return [];
            })""",
            [ids.split(), minimum],
        )
        self.assertEqual(failures, [], self.tab.viewport_size)

    async def split(self, orientation):
        await expect(self.node("#splitter")).to_have_attribute("aria-orientation", orientation)
        editor = await self.node("#editor").bounding_box()
        shell = await self.node("#console").bounding_box()
        self.assertIsNotNone(editor)
        self.assertIsNotNone(shell)
        if orientation == "vertical":
            self.assertLessEqual(editor["x"] + editor["width"], shell["x"] + 1)
        else:
            self.assertLessEqual(editor["y"] + editor["height"], shell["y"] + 1)

    async def test_tablet_layouts_with_large_code(self):
        await self.large_code()
        await self.node("#repl-tab").tap()
        await self.node("#input").fill("3 ** 7")
        await self.node("#send").tap()
        await expect(self.node("#transcript")).to_contain_text("2187")
        for width, height in ((768, 1024), (834, 1194), (1024, 1366)):
            for w, h in ((width, height), (height, width)):
                with self.subTest(viewport=(w, h)):
                    await self.resize(w, h)
                    await self.split("vertical" if w > h else "horizontal")
                    await self.targets("show-side document saved find menu run")
                    await self.targets("output-tab repl-tab clear reset collapse expand")
                    await self.targets("prev next send")
                    await self.node(".cm-content").focus()
                    await self.targets("undo redo indent")
                    await self.targets("input", minimum=28)

    async def test_multitasking_widths_keep_input_and_stop_reachable(self):
        await self.large_code()
        await self.tab.keyboard.press("Meta+n")
        title = "π_" + "abcdefgh" * 7
        await self.node("#modal input").fill(title + ".py")
        await self.node("#modal input").press("Enter")
        await expect(self.node("#name")).to_have_text(title + ".py")
        await self.node("#repl-tab").tap()
        await self.node("#input").fill("print('Hello', input('Who? '))")
        await self.node("#input").press("Enter")
        await expect(self.node("#eof")).to_be_visible()
        for width in (678, 507, 375, 320):
            with self.subTest(width=width):
                await self.resize(width, 1024)
                await self.split("horizontal")
                await self.targets("show-side document menu")
                await self.targets(
                    "output-tab repl-tab clear reset collapse expand", minimum=36
                )
                await self.targets("run eof send", minimum=36)
                await self.targets("saved input", minimum=28)
                await expect(self.node("#run")).to_have_text("Stop")
        await self.node("#input").fill("Ada")
        await self.node("#send").tap()
        await expect(self.node("#transcript")).to_contain_text("Hello Ada")

    async def test_rotation_retains_source_input_and_repl_draft(self):
        await self.resize(834, 1194)
        await self.tab.keyboard.press("Meta+n")
        await self.node("#modal input").fill("rotate.py")
        await self.node("#modal input").press("Enter")
        await expect(self.node("#name")).to_have_text("rotate.py")
        source = "n = int(input('How many? '))\nprint(n * 7)"
        await self.node(".cm-content").focus()
        await self.tab.keyboard.insert_text(source)
        await self.resize(1194, 834)
        await expect(self.node(".cm-content")).to_contain_text("print(n * 7)")
        await self.tab.keyboard.press("Meta+s")
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual((self.root / "Documents" / "rotate.py").read_text(), source)
        await self.node("#repl-tab").tap()
        await self.node("#input").fill("36 + 101")
        await self.tab.keyboard.press("Meta+Enter")
        await expect(self.node("#eof")).to_be_visible()
        await self.node("#input").fill("36")
        await self.resize(834, 1194)
        await expect(self.node("#input")).to_have_value("36")
        await expect(self.node("#output")).to_contain_text("How many?")
        await self.node("#send").tap()
        await expect(self.node("#output")).to_contain_text("252")
        await expect(self.node("#command")).to_be_hidden()
        await self.node("#repl-tab").tap()
        await self.resize(1194, 834)
        await expect(self.node("#input")).to_have_value("36 + 101")
        await self.node("#input").press("Enter")
        await expect(self.node("#transcript")).to_contain_text("137")
        await expect(self.node("#transcript")).not_to_contain_text("How many?")
        await expect(self.node("#name")).to_have_text("rotate.py")

    async def test_collapsed_panel_keeps_tabs_and_remembers_split_and_draft(self):
        terminal = self.node("#terminal")
        grip = self.node("#splitter")
        await grip.press("ArrowLeft")
        percent = await grip.get_attribute("aria-valuenow")
        await self.node("#repl-tab").tap()
        await self.node("#input").fill("pending = 7")
        await self.node("#collapse").tap()
        await expect(terminal).to_be_hidden()
        await expect(grip).to_be_hidden()
        await self.targets("output-tab repl-tab collapse")
        editor = await self.node("#editor").bounding_box()
        strip = await self.node("#console .shell-header").bounding_box()
        self.assertGreater(editor["width"], 1000)
        self.assertGreaterEqual(strip["y"] + 1, editor["y"] + editor["height"])
        await self.node("#collapse").tap()
        await expect(terminal).to_be_visible()
        await self.split("vertical")
        await expect(grip).to_have_attribute("aria-valuenow", percent)
        await expect(self.node("#input")).to_have_value("pending = 7")
        await self.node("#collapse").tap()
        await self.resize(768, 1024)
        await expect(terminal).to_be_hidden()
        await self.node("#output-tab").tap()
        await expect(terminal).to_be_visible()
        await expect(self.node("#command")).to_be_hidden()
        await self.split("horizontal")
        await self.node("#collapse").tap()
        await self.node("#repl-tab").tap()
        await expect(self.node("#input")).to_have_value("pending = 7")
        await expect(self.node("#input")).to_be_visible()

    async def test_keyboard_script_picker_across_window_sizes(self):
        await self.resize(1366, 1024)
        await self.tab.keyboard.press("Meta+p")
        field = self.node("#filter")
        await expect(field).to_be_focused()
        await field.fill("wave")
        await self.resize(375, 1024)
        await self.targets("refresh close-side new new-folder settings")
        await expect(field).to_be_focused()
        await expect(self.node("#files button")).to_have_text("waves.py")
        await field.press("Enter")
        await expect(self.node("#name")).to_have_text("waves.py")
        await expect(self.node("#sidebar")).to_be_hidden()
        await self.node("#show-side").tap()
        await self.resize(1366, 1024)
        await expect(self.node("#show-side")).to_have_attribute("aria-expanded", "true")
        await self.tab.keyboard.press("Escape")
        await expect(self.node("#sidebar")).to_be_hidden()
        await self.tab.keyboard.press("Meta+f")
        await expect(self.node(".cm-search")).to_be_visible()

    async def test_separator_keys_resize_both_orientations(self):
        grip = self.node("#splitter")
        shell = self.node("#console")
        for width, height, orientation, axis, grow, shrink in (
            (1024, 768, "vertical", "width", "ArrowLeft", "ArrowRight"),
            (768, 1024, "horizontal", "height", "ArrowUp", "ArrowDown"),
        ):
            with self.subTest(orientation=orientation):
                await self.resize(width, height)
                await self.split(orientation)
                before = (await shell.bounding_box())[axis]
                await grip.press(grow)
                larger = (await shell.bounding_box())[axis]
                self.assertGreater(larger, before)
                await grip.press(shrink)
                self.assertLess((await shell.bounding_box())[axis], larger)
                await self.split(orientation)

    async def test_dragging_divider_remembers_each_layout(self):
        grip = self.node("#splitter")
        for width, height, orientation, percent in (
            (1024, 768, "vertical", 46),
            (768, 1024, "horizontal", 57),
        ):
            await self.resize(width, height)
            await self.split(orientation)
            rect = await grip.bounding_box()
            x = rect["x"] + rect["width"] / 2
            y = rect["y"] + rect["height"] / 2
            await self.tab.mouse.move(x, y)
            await self.tab.mouse.down()
            area = await self.node("#panes").bounding_box()
            if orientation == "vertical":
                x = area["x"] + area["width"] * (1 - percent / 100)
            else:
                y = area["y"] + area["height"] * (1 - percent / 100)
            await self.tab.mouse.move(x, y, steps=4)
            await self.tab.mouse.up()
            await expect(grip).to_have_attribute("aria-valuenow", str(percent))
        await self.resize(1024, 768)
        await expect(grip).to_have_attribute("aria-valuenow", "46")
        await self.resize(768, 1024)
        await expect(grip).to_have_attribute("aria-valuenow", "57")

    async def test_short_wide_window_keeps_both_panes_usable(self):
        await self.large_code()
        await self.node(".cm-content").focus()
        await self.resize(1024, 380)
        await self.split("vertical")
        await self.targets("undo redo indent")
        await self.tab.keyboard.press("Meta+Enter")
        await expect(self.node("#output")).to_contain_text("23 birds")
        await self.node("#repl-tab").tap()
        await self.node("#input").fill("23")
        await self.node("#input").press("Enter")
        await expect(self.node("#transcript")).to_contain_text("23\n23")
        await self.node("#input").fill("extra = 6\nprint(23 * extra)")
        await self.resize(1194, 355)
        await self.split("vertical")
        await self.targets("clear reset expand send")
        await self.targets("input", minimum=28)
        enough_room = await self.node("#transcript").evaluate(
            "e => e.clientHeight + 1 >= parseFloat(getComputedStyle(e).lineHeight)"
        )
        self.assertTrue(enough_room, "At least one output line should fit above the prompt")
        await self.node("#send").tap()
        await expect(self.node("#transcript")).to_contain_text("138")
        await self.node("#expand").tap()
        await expect(self.node("#editor")).to_be_hidden()
        await self.node("#expand").tap()
        await self.split("vertical")
