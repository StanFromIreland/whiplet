"""End-to-end tests through the bundled interface and real Python interpreter."""

import os
import tempfile
import unittest
from pathlib import Path

from playwright.async_api import expect

from tests.ui.fixtures import create_scripts
from tools.desktop import window


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.scripts = self.root / "Documents"
        create_scripts(self.scripts)
        self.errors = []
        self.tab = await self.enterAsyncContext(
            window(
                self.root,
                engine=os.getenv("WHIPLET_BROWSER", "webkit"),
                executable=os.getenv("WHIPLET_EXECUTABLE") or None,
                width=390,
                height=844,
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

    async def tap(self, *selectors):
        for selector in selectors:
            await self.node(selector).tap()

    async def submit(self, text):
        await self.node("#input").fill(text)
        await self.node("#input").press("Enter")

    async def active_panel(self, name):
        output = name == "output"
        await expect(self.node("#terminal")).to_be_visible()
        await expect(self.node("#terminal")).to_have_attribute("aria-labelledby", name + "-tab")
        for tab in ("output", "repl"):
            button = self.node(f"#{tab}-tab")
            await expect(button).to_have_role("tab")
            await expect(button).to_have_attribute("aria-selected", str(tab == name).lower())
            await expect(button).to_have_js_property("tabIndex", 0 if tab == name else -1)
        # An empty transcript can have zero height until the first submission.
        await expect(self.node("#output" if output else "#transcript")).to_have_js_property(
            "hidden", False
        )
        await expect(self.node("#transcript" if output else "#output")).to_be_hidden()

    async def create(self, name):
        if not await self.node("#new").is_visible():
            await self.tap("#show-side")
        await self.tap("#new")
        await self.node("#modal input").fill(name + ".py")
        await self.tap("#modal .primary")
        await expect(self.node("#name")).to_have_text(name + ".py")

    async def source(self, text):
        await self.node(".cm-content").focus()
        await self.tab.keyboard.press("ControlOrMeta+a")
        await self.tab.keyboard.insert_text(text)
        await expect(self.node("#saved")).to_have_text("Unsaved")

    async def test_file_runs_replace_output_and_leave_the_repl_session_intact(self):
        await self.active_panel("output")
        await expect(self.node("#command")).to_be_hidden()
        await self.tap("#repl-tab")
        await self.active_panel("repl")
        await self.submit("answer = 40")
        await expect(self.node("#state")).to_have_text("Ready")
        await self.submit("answer + 2")
        await expect(self.node("#transcript")).to_contain_text("42")
        history = await self.node("#transcript").text_content()
        await self.tap("#run")
        await self.active_panel("output")
        await expect(self.node("#output")).to_contain_text("23 birds in all")
        await expect(self.node("#output")).not_to_contain_text("answer")
        await expect(self.node("#command")).to_be_hidden()
        await self.source("print('only the next run')")
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("only the next run")
        await expect(self.node("#output")).not_to_contain_text("23 birds")
        await self.tap("#clear")
        await expect(self.node("#output")).to_be_empty()
        await self.tap("#repl-tab")
        self.assertEqual(await self.node("#transcript").text_content(), history)
        await self.submit("answer * 2")
        await expect(self.node("#transcript")).to_contain_text("80")
        await self.tap("#prev")
        await expect(self.node("#input")).to_have_value("answer * 2")
        await self.tap("#reset", "#modal .primary")
        await expect(self.node("#transcript")).to_be_empty()
        await expect(self.node("#reset")).to_be_enabled()
        await self.submit("answer")
        await expect(self.node("#transcript")).to_contain_text("NameError")
        await self.tap("#clear")
        await expect(self.node("#transcript")).to_be_empty()

    async def test_file_globals_do_not_enter_repl_namespace_or_completions(self):
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("23 birds")
        await self.tap("#repl-tab")
        await self.node("#input").fill("sigh")
        await expect(self.node("#completions")).to_be_hidden()
        await self.submit("total")
        await expect(self.node("#transcript .repl-exception")).to_have_text("NameError")
        await self.tap("#clear")
        await expect(self.node("#transcript")).to_be_empty()
        await self.tap("#reset", "#modal .primary")
        await expect(self.node("#reset")).to_be_enabled()
        await self.tap("#output-tab")
        await expect(self.node("#output")).to_contain_text("23 birds")
        await expect(self.node("#output")).not_to_contain_text("NameError")

    async def test_shell_blocks_user_input_and_stop(self):
        await self.tap("#repl-tab")
        await self.submit("def double(x):")
        await expect(self.node("#prompt")).to_have_text("...")
        await expect(self.node("#input")).to_have_value("    ")
        await self.submit("    return 2 * x")
        await expect(self.node("#input")).to_have_value("    ")
        await self.tap("#send")
        await expect(self.node("#prompt")).to_have_text(">>>")
        await self.submit("double(91)")
        await expect(self.node("#transcript")).to_contain_text("182")
        await self.submit("print('Hi', input('Who? '))")
        await expect(self.node("#eof")).to_be_visible()
        await self.submit("Zoë")
        await expect(self.node("#transcript")).to_contain_text("Hi Zoë")
        await self.submit("while True: pass\n")
        await expect(self.node("#run")).to_have_text("Stop")
        await self.tap("#run")
        await expect(self.node("#transcript")).to_contain_text("KeyboardInterrupt")
        await self.submit("input()")
        await self.tap("#eof")
        await expect(self.node("#transcript")).to_contain_text("EOFError")
        await self.submit("4 + 39")
        await expect(self.node("#transcript")).to_contain_text("43")

    async def test_script_input_reply_and_repl_draft_survive_switching(self):
        await self.source("name = input('Name? ')\nprint('Hello', name)")
        await self.tap("#repl-tab")
        field = self.node("#input")
        await field.fill("6 * 9")
        await self.tap("#run")
        await self.active_panel("output")
        await expect(self.node("#output")).to_contain_text("Name?")
        await expect(self.node("#eof")).to_be_visible()
        await expect(field).to_have_value("")
        await field.fill("Ada")
        await expect(self.node("#repl-ink")).to_be_hidden()
        await self.tap("#repl-tab")
        await expect(self.node("#eof")).to_be_hidden()
        await expect(self.node("#send")).to_be_disabled()
        await expect(field).to_have_value("6 * 9")
        await field.press("Enter")
        await expect(field).to_have_value("6 * 9")
        await self.tap("#output-tab")
        await expect(self.node("#eof")).to_be_visible()
        await expect(field).to_have_value("Ada")
        await self.tap("#send")
        await expect(self.node("#output")).to_contain_text("Hello Ada")
        await expect(self.node("#command")).to_be_hidden()
        await self.tap("#repl-tab")
        await expect(field).to_have_value("6 * 9")
        await expect(self.node("#transcript")).to_be_empty()
        await self.tap("#send")
        await expect(self.node("#transcript")).to_contain_text("54")
        await expect(self.node("#output")).not_to_contain_text("6 * 9")

    async def test_file_input_eof_and_stop_are_reported_only_in_output(self):
        await self.source("input('Ready? ')")
        await self.tap("#run", "#eof")
        await expect(self.node("#output")).to_contain_text("EOFError")
        await expect(self.node("#command")).to_be_hidden()
        await self.tap("#run")
        await expect(self.node("#eof")).to_be_visible()
        await self.tap("#repl-tab", "#run")
        await expect(self.node("#output")).to_contain_text("KeyboardInterrupt")
        await expect(self.node("#output")).not_to_contain_text("EOFError")
        await expect(self.node("#transcript")).to_be_empty()
        await expect(self.node("#run")).to_have_text("Run")

    async def test_multiline_suite_and_unsubmitted_body_survive_successful_run(self):
        await self.tap("#repl-tab")
        await self.submit("def triple(value):")
        await expect(self.node("#prompt")).to_have_text("...")
        await self.node("#input").fill("    return value * 3")
        await self.tap("#collapse")
        await expect(self.node("#terminal")).to_be_hidden()
        await self.tap("#run")
        await self.active_panel("output")
        await expect(self.node("#output")).to_contain_text("23 birds")
        await expect(self.node("#state")).to_have_text("Ready")
        await self.tab.keyboard.press("Control+c")
        await self.tap("#repl-tab")
        await expect(self.node("#prompt")).to_have_text("...")
        await expect(self.node("#input")).to_have_value("    return value * 3")
        await self.tap("#send")
        await expect(self.node("#input")).to_have_value("    ")
        await self.tap("#send")
        await expect(self.node("#prompt")).to_have_text(">>>")
        await self.submit("triple(21)")
        await expect(self.node("#transcript")).to_contain_text("63")
        await expect(self.node("#transcript")).not_to_contain_text("birds")

    async def test_repl_highlights_source_without_parsing_strings_as_html(self):
        await self.tap("#repl-tab")
        source = "if 2 > 1: print('<b>yes</b>')\n"
        await self.node("#input").fill(source)
        for area in ("#repl-ink", "#transcript"):
            if area == "#transcript":
                await self.tap("#send")
                await expect(self.node(area)).to_contain_text("\n<b>yes</b>")
            for kind, token in (
                ("keyword", "if"),
                ("number", "2"),
                ("builtin", "print"),
                ("string", "'<b>yes</b>'"),
            ):
                await expect(self.node(f"{area} .py-{kind}").first).to_have_text(token)
            await expect(self.node(f"{area} b")).to_have_count(0)

    async def test_editor_repl_input_and_echo_share_syntax_colors_in_both_themes(self):
        source = "def total():\n    print('Sum', 17)  # note\n"
        await self.source(source)
        await self.tap("#repl-tab")
        await self.submit(source)
        await expect(self.node("#state")).to_have_text("Ready")
        await self.node("#input").fill(source)
        await expect(self.node("#repl-ink")).to_be_visible()
        tokens = {
            "keyword": "def",
            "definition": "total",
            "builtin": "print",
            "number": "17",
            "string": "'Sum'",
            "comment": "# note",
        }

        async def styles(area):
            result = {}
            for kind, word in tokens.items():
                token = self.node(f"{area} .py-{kind}").first
                await expect(token).to_have_text(word)
                result[kind] = await token.evaluate(
                    """el => {
                      const {color, fontWeight} = getComputedStyle(el);
                      return [color, fontWeight];
                    }"""
                )
            return result

        palettes = {}
        for theme in ("light", "dark"):
            await self.tab.emulate_media(color_scheme=theme)
            if theme == "dark":
                await expect(self.node("html")).to_have_class("dark")
            else:
                await expect(self.node("html")).not_to_have_class("dark")
            editor = await styles(".cm-content")
            self.assertEqual(await styles("#repl-ink"), editor, theme)
            self.assertEqual(await styles("#transcript .source"), editor, theme)
            self.assertEqual(editor["keyword"][1], "700")
            self.assertEqual(editor["definition"][1], "700")
            colors = {kind: color for kind, (color, _) in editor.items()}
            self.assertEqual(len(set(colors.values())), len(tokens), colors)
            palettes[theme] = colors
        self.assertNotEqual(palettes["light"], palettes["dark"])

    async def test_output_finishes_in_background_and_scrolls_to_latest_line(self):
        await self.source("input('Ready? ')\nfor n in range(120): print(n)")
        await self.tap("#run", "#expand")
        await expect(self.node("#eof")).to_be_visible()
        await self.submit("go")
        await self.tap("#repl-tab")
        await expect(self.node("#output")).to_contain_text("119")
        await expect(self.node("#transcript")).to_be_empty()
        await self.tap("#output-tab", "#expand", "#collapse", "#output-tab")
        await self.tab.wait_for_function(
            """() => {
                const log = document.getElementById("output");
                return log.clientHeight && log.scrollHeight > log.clientHeight &&
                    log.scrollHeight - log.clientHeight - log.scrollTop < 2;
            }"""
        )
        # A reader who scrolled back should return to that line, even in
        # WebKit where hiding a scroller can discard its scroll offset.
        await self.node("#output").evaluate(
            """log => new Promise(resolve => {
                log.addEventListener("scroll", () => resolve(), {once: true});
                log.scrollTop = 320;
            })"""
        )
        await self.tap("#repl-tab", "#output-tab", "#collapse", "#output-tab")
        await expect(self.node("#output")).to_have_js_property("scrollTop", 320)

    async def test_panel_keyboard_navigation_and_collapse_shortcut(self):
        output, repl = self.node("#output-tab"), self.node("#repl-tab")
        await self.tab.keyboard.press("ControlOrMeta+j")
        await expect(self.node("#terminal")).to_be_hidden()
        await expect(self.node("#collapse")).to_have_attribute("aria-expanded", "false")
        await output.press("ArrowRight")
        await expect(repl).to_be_focused()
        await self.active_panel("repl")
        await expect(self.node("#collapse")).to_have_attribute("aria-expanded", "true")
        await repl.press("Home")
        await expect(output).to_be_focused()
        await self.active_panel("output")
        await output.press("End")
        await self.active_panel("repl")
        await repl.press("ArrowLeft")
        await self.active_panel("output")

    async def test_edit_save_run_with_args_and_file_operations(self):
        await self.create("cli")
        source = "import sys\nprint(sys.argv[1:])"
        await self.source(source)
        await self.tap("#menu", 'button:text-is("Run with arguments")')
        await self.node("#modal input").fill('one "two words"')
        await self.tap("#modal .primary")
        await expect(self.node("#output")).to_contain_text("['one', 'two words']")
        await expect(self.node("#saved")).to_have_text("Saved")
        self.assertEqual((self.scripts / "cli.py").read_text(), source)
        await self.tap("#document", 'button:text-is("Rename")')
        await self.node("#modal input").fill("renamed.py")
        await self.tap("#modal .primary")
        await expect(self.node("#name")).to_have_text("renamed.py")
        self.assertFalse((self.scripts / "cli.py").exists())
        await self.tap("#document", 'button:text-is("Save a copy")', "#modal .primary")
        await expect(self.node("#name")).to_have_text("renamed_copy.py")
        await self.tap("#document", 'button:text-is("Delete")', "#modal .danger")
        await expect(self.node("#name")).to_have_text("birds.py")
        self.assertFalse((self.scripts / "renamed_copy.py").exists())
        self.assertEqual((self.scripts / "renamed.py").read_text(), source)

    async def test_external_edit_is_protected_and_copy_can_be_recovered(self):
        await self.create("race")
        (self.scripts / "race.py").write_text("outside = 3")
        await self.source("inside = 4")
        await expect(self.node("#modal")).to_contain_text("changed on disk")
        await self.tap('button:text-is("Save as a new file")', "#modal .primary")
        await expect(self.node("#name")).to_have_text("race_copy.py")
        self.assertEqual((self.scripts / "race.py").read_text(), "outside = 3")
        self.assertEqual((self.scripts / "race_copy.py").read_text(), "inside = 4")

    async def test_syntax_error_jump_and_selection(self):
        await self.create("maths")
        await self.source("x = 5\nif x")
        await self.tap("#menu", 'button:text-is("Check syntax")')
        await expect(self.node("#notice")).to_contain_text("Line 2")
        await self.source("number = 123\nprint(number / 0)")
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("ZeroDivisionError")
        await self.tap("#output button")
        await expect(self.node("#position")).to_have_text("Ln 2, Col 1")
        await self.source("7 * 9")
        await self.tab.keyboard.press("ControlOrMeta+a")
        await self.tap("#menu", 'button:text-is("Run selection in REPL")')
        await self.active_panel("repl")
        await expect(self.node("#transcript")).to_contain_text("63")
        await expect(self.node("#transcript")).not_to_contain_text("ZeroDivisionError")
        await expect(self.node("#output")).to_contain_text("ZeroDivisionError")

    async def test_new_disk_file_and_literal_output(self):
        payload = b'print("</script><img src=x onerror=alert(1)>")'
        (self.scripts / "outside.py").write_bytes(payload)
        await self.tap("#show-side", '#files button:has-text("outside.py")')
        await expect(self.node("#name")).to_have_text("outside.py")
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("</script><img")
        self.assertEqual(await self.node("img").count(), 0)
        self.assertEqual((self.scripts / "outside.py").read_bytes(), payload)

    async def test_keyboard_layout_find_and_settings(self):
        await self.tap("#repl-tab")
        for w, h in [(320, 568), (390, 844), (768, 1024), (1194, 834), (844, 390)]:
            await self.tab.set_viewport_size(dict(width=w, height=h))
            await self.tab.wait_for_timeout(90)
            for css in ("header", "#tools", ".shell-header", "#command"):
                loc = self.node(css)
                if await loc.is_visible():
                    self.assertTrue(
                        await loc.evaluate("el => el.scrollWidth <= el.clientWidth + 1"),
                        (css, w, h),
                    )
        await self.tab.set_viewport_size(dict(width=1180, height=820))
        await self.tap("#find")
        await expect(self.node(".cm-search")).to_be_visible()
        await self.node('.cm-search input[name="search"]').fill("Robin")
        await self.node('.cm-search input[name="search"]').press("Enter")
        await expect(self.node("#position")).to_contain_text("Ln 4")
        await self.tap("#show-side", "#settings")
        await expect(self.node("#modal select").first).to_have_value("system")
        await self.tab.emulate_media(color_scheme="dark")
        await expect(self.node("html")).to_have_class("dark")
        await self.node("#modal select").first.select_option("light")
        await expect(self.node("html")).not_to_have_class("dark")
        await self.node("#modal select").first.select_option("dark")
        await expect(self.node("html")).to_have_class("dark")
        await self.tap('button:text-is("Open-source licenses")')
        await expect(self.node("pre")).to_contain_text("Toga iOS")
        await expect(self.node("pre")).to_contain_text("@codemirror/view")
        await self.tap("#close", "#close-side", "#expand")
        await expect(self.node("#editor")).to_be_hidden()
        await self.tap("#expand")
        await expect(self.node("#editor")).to_be_visible()

    async def test_complete_live_names_and_keyboard_shortcuts(self):
        await self.tap("#repl-tab")
        await self.submit("repl_variable = 37")
        await expect(self.node("#state")).to_have_text("Ready")
        await self.tap("#run")
        await expect(self.node("#output")).to_contain_text("23 birds")
        await self.tap("#repl-tab")
        await self.node("#input").fill("repl_var")
        await self.tap("#completions button")
        await expect(self.node("#input")).to_have_value("repl_variable")
        await self.node("#input").fill("pri")
        await self.node("#input").press("Tab")
        await expect(self.node("#input")).to_have_value("print")
        await self.node("#input").fill("pri")
        await self.node("#input").press("Shift+Enter")
        await expect(self.node("#input")).to_have_value("pri\n")
        await self.tab.keyboard.press("ControlOrMeta+n")
        await self.node("#modal input").fill("keys.py")
        await self.node("#modal input").press("Enter")
        await expect(self.node("#name")).to_have_text("keys.py")
        await self.source("print('hotkey')")
        await self.tab.keyboard.press("ControlOrMeta+Enter")
        await expect(self.node("#output")).to_contain_text("hotkey")
        await expect(self.node("#tools")).to_be_hidden()
        await self.node(".cm-content").focus()
        await self.tap("#undo")
        await expect(self.node(".cm-content")).to_be_empty()
        await self.tap("#redo")
        await expect(self.node(".cm-content")).to_contain_text("print('hotkey')")

    async def test_swapping_panes_honors_landscape_keyboard_space(self):
        await self.tab.set_viewport_size(dict(width=844, height=355))
        await expect(self.node("#terminal")).to_be_hidden()
        await expect(self.node("#console .shell-header")).to_be_visible()
        await self.tap("#run")
        await expect(self.node("#editor")).to_be_hidden()
        await expect(self.node("#output")).to_contain_text("23 birds")
        await self.tap("#expand")
        await expect(self.node("#editor")).to_be_visible()
        await self.tap("#menu", 'button:text-is("Show panel")')
        await self.active_panel("output")
        await self.tap("#repl-tab")
        await expect(self.node("#input")).to_be_visible()

    async def test_switching_files_retains_cursor_only_for_unchanged_files(self):
        await self.tab.set_viewport_size(dict(width=1120, height=800))
        await self.tap("#menu", 'button:text-is("Go to line")')
        await self.node("#modal input").fill("9")
        await self.tap("#modal .primary")
        await expect(self.node("#position")).to_have_text("Ln 9, Col 1")
        await self.create("draft")
        await self.source("answer = 42")
        await self.tap("#show-side", '#files button:has-text("birds.py")')
        await expect(self.node("#position")).to_have_text("Ln 9, Col 1")
        self.assertEqual((self.scripts / "draft.py").read_text(), "answer = 42")
        (self.scripts / "draft.py").write_text("answer = 7")
        await self.tap("#show-side", '#files button:has-text("draft.py")')
        await expect(self.node(".cm-content")).to_contain_text("answer = 7")
        await expect(self.node("#position")).to_have_text("Ln 1, Col 1")

    async def test_switch_blocks_actions_and_rejects_stale_confirmation(self):
        await self.tab.set_viewport_size(dict(width=1080, height=800))
        await self.tap("#document", '#content button:text-is("Delete")')
        # Simulate a delayed selection followed by a queued tap on the old title.
        await self.tab.evaluate(
            """() => {
              const oldTitle = document.querySelector('#document');
              document.querySelector('#files button:nth-child(2)').click();
              oldTitle.click();
              document.querySelector('#run').click();
            }"""
        )
        await expect(self.node("#name")).to_have_text("guess.py")
        await expect(self.node("#modal-heading")).to_have_text("Delete birds.py?")
        await self.tap("#modal .danger")
        await expect(self.node("#content .error")).to_contain_text("active file changed")
        self.assertTrue((self.scripts / "birds.py").exists())
        self.assertTrue((self.scripts / "guess.py").exists())
        await expect(self.node("#output")).not_to_contain_text("guess.py")

    async def test_keyboard_script_picker_and_focus_on_compact_screens(self):
        await self.tab.set_viewport_size(dict(width=1080, height=800))
        await expect(self.node("#sidebar")).to_be_hidden()
        await self.tab.keyboard.press("ControlOrMeta+p")
        field = self.node("#filter")
        await expect(field).to_be_focused()
        await field.fill("missing")
        await expect(self.node("#files")).to_contain_text("No matching files")
        await field.fill("PY")
        await expect(self.node("#files button")).to_have_count(3)
        await field.press("ArrowUp")
        await expect(self.node("#files .picked")).to_have_text("waves.py")
        await field.press("Enter")
        await expect(self.node("#name")).to_have_text("waves.py")
        await self.tab.set_viewport_size(dict(width=320, height=568))
        await self.tap("#show-side")
        await field.fill("uess")
        await self.tap("#files button")
        await expect(self.node("#name")).to_have_text("guess.py")
        await expect(self.node("#sidebar")).to_be_hidden()
        await self.tab.keyboard.press("ControlOrMeta+p")
        await expect(field).to_have_value("")
        await field.press("Escape")
        await expect(self.node("#sidebar")).to_be_hidden()

    async def test_shell_completion_tracks_cursor_and_stop_cancels_input(self):
        await self.tap("#repl-tab")
        field = self.node("#input")
        await field.fill("pri")
        await expect(self.node("#completions")).to_be_visible()
        await field.press("Home")
        await field.press("Tab")
        await expect(field).to_have_value("    pri")
        await self.submit("input('Ready?')")
        await expect(self.node("#eof")).to_be_visible()
        await self.tab.evaluate(
            """() => {
              document.querySelector('#run').click();
              document.querySelector('#send').click();
            }"""
        )
        await expect(self.node("#transcript")).to_contain_text("KeyboardInterrupt")
        await expect(self.node("#eof")).to_be_hidden()
        await self.submit("81 + 11")
        await expect(self.node("#transcript")).to_contain_text("92")

    async def test_bad_arguments_preserve_pending_multiline_command(self):
        await self.tap("#repl-tab")
        await self.submit("def square(x):")
        await expect(self.node("#prompt")).to_have_text("...")
        await self.tap("#menu", 'button:text-is("Run with arguments")')
        await self.node("#modal input").fill('"missing')
        await self.tap("#modal .primary")
        await expect(self.node("#output")).to_contain_text("No closing quotation")
        await expect(self.node("#modal .error")).to_contain_text("No closing quotation")
        await self.tap("#close", "#repl-tab")
        await expect(self.node("#prompt")).to_have_text("...")
        await expect(self.node("#input")).to_have_value("    ")
        await self.submit("    return x*x")
        await expect(self.node("#send")).to_be_enabled()
        await self.tap("#send")
        await expect(self.node("#prompt")).to_have_text(">>>")
        await self.submit("square(19)")
        await expect(self.node("#transcript")).to_contain_text("361")

    async def test_small_width_long_unicode_name_and_no_scripts(self):
        await self.tab.set_viewport_size(dict(width=320, height=568))
        await self.create("π_" + "abcdefgh" * 7)
        for css in ("#app", "main", "header", ".shell-header", "#command"):
            self.assertTrue(
                await self.node(css).evaluate("e => e.scrollWidth <= e.clientWidth+1"), css
            )
        await self.tap("#document", 'button:text-is("Rename")')
        await self.node("#modal input").fill("tiny.py")
        await self.tap("#modal .primary")
        await expect(self.node("#name")).to_have_text("tiny.py")
        for _ in range(4):
            await self.tap("#document", '#content button:text-is("Delete")', "#modal .danger")
            await expect(self.node("#modal")).to_be_hidden()
        await expect(self.node("#empty")).to_be_visible()
        await expect(self.node("#run")).to_be_disabled()
        await self.tap("#repl-tab")
        await self.submit("5**4")
        await expect(self.node("#transcript")).to_contain_text("625")
        await self.tap("#create-empty")
        await self.node("#modal input").fill("new.py")
        await self.tap("#modal .primary")
        await expect(self.node("#name")).to_have_text("new.py")

    async def test_replayed_webkit_response_does_not_duplicate_output(self):
        await self.tap("#repl-tab")
        await self.tab.evaluate(
            """() => {
              const deliver = window.whiplet.exchange;
              window.whiplet.exchange = packet => {
                const requests = deliver(packet);
                if (packet.events.length) deliver(packet);
                return requests;
              };
            }"""
        )
        await self.submit("print(200 + 17)")
        await expect(self.node("#transcript")).to_contain_text("217")
        await expect(self.node("#state")).to_have_text("Ready")
        self.assertEqual((await self.node("#transcript").text_content()).count("217"), 1)

    async def test_keyboard_escape_then_tab_leaves_shell(self):
        await self.tap("#repl-tab")
        field = self.node("#input")
        await field.fill("pri")
        await expect(self.node("#completions")).to_be_visible()
        await field.press("Escape")
        await expect(self.node("#completions")).to_be_hidden()
        await field.press("Tab")
        await expect(field).not_to_be_focused()
        await expect(field).to_have_value("pri")

    async def test_offline_typefaces_and_readable_search(self):
        faces = await self.tab.evaluate(
            """async () => {
              await Promise.all([...document.fonts].map(f => f.load()));
              return [...document.fonts].map(f => f.status);
            }"""
        )
        self.assertEqual(faces, ["loaded"] * 4)
        for family, selectors in (
            ("JetBrains Mono", [".cm-line", "#prompt", "#input", "#transcript", "#output"]),
            ("IBM Plex Sans", ["#name", "#run"]),
        ):
            for selector in selectors:
                first = await self.node(selector).first.evaluate(
                    "e => getComputedStyle(e).fontFamily.split(',')[0]"
                )
                self.assertEqual(first.strip('"'), family)
        await expect(self.node(".cm-line").first.locator("span").first).to_have_css(
            "font-style", "italic"
        )
        await self.tap("#menu", 'button:text-is("Find and replace")')
        for selector, minimum in (("button, label", 14), (".cm-textfield", 16)):
            sizes = (
                await self.node(".cm-search")
                .locator(selector)
                .evaluate_all("els => els.map(e => parseFloat(getComputedStyle(e).fontSize))")
            )
            self.assertTrue(sizes and min(sizes) >= minimum, (selector, sizes))

    async def test_resizing_code_keeps_gutter_and_multiline_prompt_aligned(self):
        await self.tap("#repl-tab")
        field = self.node("#input")
        draft = "a = 3\nb = 4\na + b"
        await field.fill(draft)
        await self.tap("#menu", '#modal button:text-is("Settings")')
        for size in range(12, 25):
            with self.subTest(size=size):
                await self.node('#modal label:has-text("Code size") select').select_option(
                    str(size)
                )
                await expect(self.node(".cm-line").first).to_have_css("font-size", f"{size}px")
                for selector in ("#input", "#prompt"):
                    await expect(self.node(selector)).to_have_css(
                        "font-size", f"{max(16, size)}px"
                    )
                await expect(field).to_have_value(draft)
                self.assertTrue(
                    await field.evaluate(
                        "e => e.clientHeight + 1 >= Math.min(90, e.scrollHeight)"
                    )
                )
                # Check the first lines after CodeMirror measures wrapped text.
                await self.tab.wait_for_function(
                    """() => {
                      const lines = document.querySelectorAll('.cm-line');
                      const numbers = [...document.querySelectorAll('.cm-lineNumbers .cm-gutterElement')]
                        .filter(e => getComputedStyle(e).visibility !== 'hidden');
                      const top = e => e.getBoundingClientRect().top;
                      return numbers.length >= 5 && numbers.slice(0, 5).every((e, i) =>
                        Math.abs(top(e) - top(lines[i])) < 2);
                    }"""
                )
        await self.tap("#close", "#send")
        await expect(self.node("#transcript")).to_contain_text("7")


class LandscapeTests(unittest.IsolatedAsyncioTestCase):
    async def test_repl_after_launch_with_collapsed_panel(self):
        with tempfile.TemporaryDirectory() as folder:
            async with window(
                Path(folder),
                engine=os.getenv("WHIPLET_BROWSER", "webkit"),
                executable=os.getenv("WHIPLET_EXECUTABLE") or None,
                width=844,
                height=390,
                touch=True,
            ) as tab:
                await expect(tab.locator("#empty")).to_be_visible()
                await expect(tab.locator("#run")).to_be_disabled()
                await expect(tab.locator("#examples")).to_have_count(0)
                self.assertEqual(list((Path(folder) / "Documents").iterdir()), [])
                await expect(tab.locator("#terminal")).to_be_hidden()
                await expect(tab.locator("#output-tab")).to_be_visible()
                await tab.locator("#repl-tab").tap()
                field = tab.locator("#input")
                await expect(field).to_be_visible()
                for height in (390, 198):
                    await tab.set_viewport_size(dict(width=844, height=height))
                    await field.focus()
                    bounds = await field.bounding_box()
                    self.assertGreater(bounds["height"], 22)
                    self.assertLessEqual(bounds["y"] + bounds["height"], height)
                await field.fill("2 + 11")
                await field.press("Enter")
                await expect(tab.locator("#transcript")).to_contain_text("13")
