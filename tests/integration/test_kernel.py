"""Integration tests against a real CPython worker; no platform UI required."""

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from itertools import groupby
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

from whiplet.kernel import Kernel


def output(events, channel="stdout"):
    return "".join(event["text"] for event in events if event["type"] == channel)


class KernelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.kernel = Kernel(self.root)
        self.addCleanup(self.kernel.close)

    def wait(self, target="done", *, ok=True):
        events = []
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            events.extend(self.kernel.poll())
            if events and events[-1]["type"] == "done":
                self.assertEqual(target, "done", events)
                self.assertIs(events[-1]["ok"], ok, events)
                self.assertFalse(self.kernel.busy)
                self.assertEqual(self.kernel.poll(), [])
                json.dumps(events)  # all events cross a JSON boundary
                return events
            if events and events[-1]["type"] == target:
                self.assertTrue(self.kernel.busy)
                return events
            time.sleep(0.002)
        self.fail(f"Timeout waiting for {target}, got {events}")

    def shell(self, source, *, ok=True):
        self.kernel.submit(source)
        return self.wait(ok=ok)

    def external_folder(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name).resolve()

    def test_expressions_persist_between_commands(self):
        self.assertEqual(output(self.shell("x = 21")), "")
        self.assertEqual(output(self.shell("x * 2")), "42\n")
        self.assertEqual(output(self.shell("_ + 1")), "43\n")
        self.assertEqual(output(self.shell("None")), "")
        self.assertEqual(output(self.shell("print(_)")), "43\n")
        self.assertEqual(output(self.shell("'🪶'")), "'🪶'\n")

    def test_statement_continuation_and_cancel(self):
        self.assertTrue(self.shell("def double(x):")[-1]["more"])
        self.assertTrue(self.shell("    return 2 * x")[-1]["more"])
        self.assertFalse(self.shell("")[-1]["more"])
        self.assertEqual(output(self.shell("double(2)")), "4\n")
        self.assertTrue(self.shell("x = (")[-1]["more"])
        self.kernel.interrupt()
        self.assertEqual(output(self.shell("double(3)")), "6\n")

    def test_stop_during_compilation_discards_incomplete_command(self):
        session = self.kernel._session
        compile_shell = session._compile_shell

        def stop_then_compile(source, filename):
            self.kernel.interrupt()
            return compile_shell(source, filename)

        with patch.object(session, "_compile_shell", stop_then_compile):
            events = self.shell("def unfinished():", ok=False)
        self.assertFalse(events[-1]["more"])
        self.assertIn("KeyboardInterrupt", output(events, "stderr"))
        self.assertEqual(output(self.shell("42")), "42\n")

    def test_stop_after_compilation_before_poll(self):
        self.kernel.submit("def unfinished():")
        deadline = time.monotonic() + 4
        while self.kernel.busy and time.monotonic() < deadline:
            time.sleep(0.002)
        self.assertFalse(self.kernel.busy)
        self.kernel.interrupt()
        self.assertFalse(self.wait()[-1]["more"])
        self.assertEqual(output(self.shell("42")), "42\n")

    def test_file_preserves_shell_continuation_last_value_and_compiler(self):
        self.shell("from __future__ import barry_as_FLUFL")
        self.assertEqual(output(self.shell("41")), "41\n")
        self.assertTrue(self.shell("def twice(number):")[-1]["more"])
        self.kernel.run(
            "separate.py",
            "assert 2 != 3 and '_' not in globals()\n_ = 100\nfile_only = 8\nprint(_)",
        )
        events = self.wait()
        self.assertEqual(output(events), "100\n")
        self.assertEqual(
            events[-1], dict(type="done", ok=True, more=False, names=[], line=None)
        )
        self.assertTrue(self.shell("    return number * 2")[-1]["more"])
        done = self.shell("")[-1]
        self.assertFalse(done["more"])
        self.assertIn("twice", done["names"])
        self.assertNotIn("file_only", done["names"])
        self.assertEqual(output(self.shell("twice(_)")), "82\n")
        self.assertEqual(output(self.shell("1 <> 2")), "True\n")

    def test_file_stdin_and_stop_leave_pending_shell_input_alone(self):
        self.assertTrue(self.shell("answer = (")[-1]["more"])
        self.kernel.run("ask.py", "print('Hi', input('Who? '))")
        self.assertEqual(output(self.wait("input")), "Who? ")
        self.kernel.reply("Jo")
        self.assertEqual(output(self.wait()), "Hi Jo\n")
        self.kernel.run("ask.py", "answer = input()")
        self.wait("input")
        self.kernel.interrupt()
        self.assertIn("KeyboardInterrupt", output(self.wait(ok=False), "stderr"))
        self.shell("    7 * 6)")
        self.assertEqual(output(self.shell("answer")), "42\n")

    def test_stop_before_draining_file_completion_keeps_shell_continuation(self):
        self.assertTrue(self.shell("a = (")[-1]["more"])
        self.kernel.run("short.py", "pass")
        deadline = time.monotonic() + 4
        while self.kernel.busy:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.002)
        self.kernel.interrupt()
        self.wait()
        self.shell("42)")
        self.assertEqual(output(self.shell("a")), "42\n")

    def test_interactive_help(self):
        self.assertIn("len(", output(self.shell("help(len)")))

    def test_paste_validation_and_echo(self):
        self.assertEqual(output(self.shell("x = 2\nx + 1\nx + 2")), "3\n4\n")
        self.shell("x = 7\nthis is ???", ok=False)
        self.assertEqual(output(self.shell("x")), "2\n")
        self.assertEqual(output(self.shell("x = 10\nfor i in range(2):\n    x+i")), "10\n11\n")

    def test_compiler_state_does_not_survive_reset(self):
        self.shell("from __future__ import barry_as_FLUFL")
        self.assertEqual(output(self.shell("1 <> 2")), "True\n")
        self.kernel.reset()
        self.assertEqual(self.wait()[-1]["names"], [])
        self.shell("1 <> 2", ok=False)
        self.assertEqual(output(self.shell("1 != 2")), "True\n")

    def test_shell_errors_keep_source_and_recover(self):
        self.shell("def bad():\n    return 'a' + 1\n")
        events = self.shell("bad()", ok=False)
        error = output(events, "stderr")
        self.assertIn("return 'a' + 1", error)
        self.assertIn("TypeError", error)
        self.assertNotIn("_session.py", error)
        self.assertIsNone(events[-1]["line"])
        error = output(self.shell("1 + )", ok=False), "stderr")
        self.assertIn("SyntaxError", error)
        self.assertNotIn("codeop.py", error)
        self.assertEqual(output(self.shell("print('ok')")), "ok\n")

    def test_run_has_real_main_working_directory_and_arguments(self):
        self.shell("first = 1")
        self.kernel.run(
            "π.py",
            dedent("""
                from pathlib import Path
                import __main__, sys
                assert __main__.__dict__ is globals()
                assert __name__ == '__main__'
                assert 'first' not in globals()
                assert Path(__file__) == Path.cwd() / 'π.py'
                assert sys.argv == [__file__, 'New York', 'β']
                from dataclasses import dataclass
                @dataclass
                class Note:
                    text: str
                note = Note('hello')
                Path('result.txt').write_text(note.text)
            """),
            ["New York", "β"],
        )
        self.assertEqual(self.wait()[-1]["names"], [])
        self.assertEqual((self.root / "result.txt").read_text(), "hello")
        self.assertEqual(output(self.shell("first")), "1\n")
        self.assertEqual(output(self.shell("import sys; print(sys.argv)")), "['']\n")
        self.shell("assert 'note' not in globals() and '__file__' not in globals()")
        self.kernel.run("next.py", "print('note' in globals())")
        self.assertEqual(output(self.wait()), "False\n")

    def test_imports_survive_shell_but_refresh_on_run(self):
        module = self.root / "whiplet_sibling.py"
        module.write_text("answer = 21\n")
        mtime = module.stat().st_mtime
        source = "import whiplet_sibling\nprint(whiplet_sibling.answer)"
        self.assertEqual(output(self.shell(source)), "21\n")
        self.shell("whiplet_sibling.answer = 7")
        self.kernel.run("main.py", source)
        self.assertEqual(output(self.wait()), "21\n")
        self.assertNotIn("whiplet_sibling", sys.modules)
        module.write_text("answer = 33\n")
        os.utime(module, (mtime, mtime))  # stale bytecode is plausible
        self.assertEqual(output(self.shell(source)), "7\n")
        self.kernel.run("main.py", source)
        self.assertEqual(output(self.wait()), "33\n")
        self.assertEqual(output(self.shell(source)), "7\n")
        self.assertFalse((self.root / "__pycache__").exists())

    def test_idle_worker_releases_disposable_main(self):
        # A trace callback closing over itself used to keep even an acyclic
        # script (and all its data) alive until the next cyclic collection.
        with patch.object(sys, "_whiplet_test_refs", [], create=True) as refs:
            self.kernel.run(
                "memory.py",
                "import sys, weakref\n"
                "sys._whiplet_test_refs.append(weakref.ref(sys.modules['__main__']))\n"
                "buffer = bytearray(1024)",
            )
            self.wait()
            self.assertIsNone(refs[0]())

    def test_nested_file_importing_project_root_never_seeds_shell_or_next_run(self):
        project = self.external_folder()
        self.kernel.use_project_directory(project)
        (project / "whiplet_counter.py").write_text("counter = 0")
        child = project / "scripts"
        child.mkdir()
        source = dedent("""
            from pathlib import Path
            import sys
            sys.path.insert(0, str(Path.cwd().parent))
            import whiplet_counter
            whiplet_counter.counter += 1
            print(whiplet_counter.counter)
        """)
        for _ in range(2):
            self.kernel.run("main.py", source, directory=child)
            self.assertEqual(output(self.wait()), "1\n")
            self.assertNotIn("whiplet_counter", sys.modules)
        command = "import whiplet_counter; print(whiplet_counter.counter)"
        self.assertEqual(output(self.shell(command)), "0\n")

    def test_shell_variables_and_modules_survive_failed_and_aborted_files(self):
        (self.root / "whiplet_state.py").write_text("value = 1")
        self.shell("import whiplet_state; whiplet_state.value = 6; n = 7")
        for ending in ("raise SystemExit(4)", "raise ValueError()", "if )"):
            with self.subTest(ending=ending):
                source = f"import whiplet_state\nwhiplet_state.value = 99\nn = 5\n{ending}"
                self.kernel.run("bad.py", source)
                self.assertEqual(self.wait(ok=False)[-1]["line"], 4)
                self.assertNotIn("whiplet_state", sys.modules)
                self.assertEqual(output(self.shell("n * whiplet_state.value")), "42\n")

    def test_nested_run_preserves_shell_working_directory_until_reset(self):
        folder = self.root / "Projects" / "Lesson 1"
        folder.mkdir(parents=True)
        host = Path.cwd()
        self.shell("from pathlib import Path; import os; os.chdir('Projects')")
        source = dedent("""
            from pathlib import Path
            import sys
            assert sys.path[0] == str(Path.cwd())
            assert Path(__file__) == Path.cwd() / 'main.py'
            assert sys.argv == [__file__, 'a b']
            Path('run.txt').write_text('run')
        """)
        self.kernel.run("main.py", source, ["a b"], directory=folder)
        self.wait()
        self.assertEqual((folder / "run.txt").read_text(), "run")
        self.shell("Path('shell.txt').write_text(Path.cwd().name)")
        self.assertEqual((folder.parent / "shell.txt").read_text(), "Projects")
        self.assertEqual(Path.cwd(), host)
        self.kernel.run("main.py", "print(__file__)")
        self.assertEqual(output(self.wait()).strip(), str(self.root / "main.py"))
        self.kernel.run("main.py", "a = 1", directory=folder)
        self.wait()
        self.kernel.reset()
        self.wait()
        command = "import os; print(os.getcwd(), '__file__' in globals())"
        self.assertEqual(output(self.shell(command)), f"{self.root} False\n")

    def test_external_imports_are_scoped_to_run_and_disconnect_keeps_variables(self):
        folder = self.external_folder()
        module = "whiplet_project.py"
        (self.root / module).write_text("answer = 2")
        (folder / module).write_text("answer = 7")
        script = "import whiplet_project\nprint(whiplet_project.answer)"
        self.kernel.use_project_directory(folder)
        self.assertEqual(output(self.shell(script)), "7\n")
        self.kernel.run("main.py", script, directory=folder)
        self.assertEqual(output(self.wait()), "7\n")
        self.assertNotIn("whiplet_project", sys.modules)
        (folder / module).write_text("answer = 9")
        self.assertEqual(output(self.shell(script)), "7\n")
        self.kernel.run("main.py", script, directory=folder)
        self.assertEqual(output(self.wait()), "9\n")
        self.shell("previous = whiplet_project")
        self.kernel.use_local_directory()
        self.assertFalse(self.kernel.busy)
        self.assertEqual(self.kernel.poll(), [])
        self.assertEqual(output(self.shell(script)), "2\n")
        self.assertEqual(output(self.shell("previous.answer")), "7\n")
        self.assertEqual(output(self.shell("import os; print(os.getcwd())")), f"{self.root}\n")
        self.assertNotIn("whiplet_project", sys.modules)

    def test_namespace_package_children_do_not_leak_across_projects(self):
        for project in ("one", "two"):
            directory = self.root / project
            package = directory / "whiplet_lessons" / "unit"
            package.mkdir(parents=True)
            (package / "data.py").write_text(f"value = {project!r}")
            command = "from whiplet_lessons.unit import data\nprint(data.value)"
            self.kernel.use_project_directory(directory)
            self.shell("import whiplet_lessons")
            self.assertNotIn("whiplet_lessons", sys.modules)
            self.assertEqual(output(self.shell(command)), project + "\n")
            self.shell("data.value = 'shell'")
            self.kernel.run("main.py", command, directory=directory)
            self.assertEqual(output(self.wait()), project + "\n")
            self.assertEqual(output(self.shell(command)), "shell\n")
            self.assertNotIn("whiplet_lessons", sys.modules)
            self.assertNotIn("whiplet_lessons.unit", sys.modules)
            self.assertNotIn("whiplet_lessons.unit.data", sys.modules)

    def test_single_file_uses_its_path_for_argv_and_errors_but_local_directory(self):
        selected = self.external_folder() / "π.py"
        selected.write_text("changed on disk")
        (selected.parent / "whiplet_peer.py").write_text("answer = 1")
        (self.root / "whiplet_peer.py").write_text("answer = 2")
        source = (
            "from pathlib import Path\n"
            "import whiplet_peer, sys\n"
            "assert sys.argv == [__file__, 'test']\n"
            "assert str(Path(__file__).parent) not in sys.path\n"
            "print(__file__, Path.cwd(), sys.path[0], whiplet_peer.answer)\n"
            "def fail():\n    return 17 / 0\nfail()"
        )
        self.kernel.run(selected.name, source, ["test"], script_path=selected)
        events = self.wait(ok=False)
        self.assertEqual(output(events), f"{selected} {self.root} {self.root} 2\n")
        self.assertEqual(events[-1]["line"], 7)
        self.assertIn(str(selected), output(events, "stderr"))
        self.assertIn("return 17 / 0", output(events, "stderr"))
        events = self.shell("fail()", ok=False)
        self.assertIn("NameError", output(events, "stderr"))
        self.assertIsNone(events[-1]["line"])
        self.kernel.run(selected.name, "x = 0\nif True", script_path=selected)
        events = self.wait(ok=False)
        self.assertIn(str(selected), output(events, "stderr"))
        self.assertEqual(events[-1]["line"], 2)

    def test_stop_in_external_sibling_and_saved_reference_after_disconnect(self):
        folder = self.external_folder()
        (folder / "whiplet_spin.py").write_text(
            "import time\ndef spin():\n"
            "    end = time.monotonic() + 2\n    print('running')\n"
            "    while time.monotonic() < end: pass\n"
        )
        self.kernel.use_project_directory(folder)
        self.shell("from whiplet_spin import spin")
        self.kernel.run("main.py", "from whiplet_spin import spin\nspin()", directory=folder)
        self.wait("stdout")
        with self.assertRaises(RuntimeError):
            self.kernel.use_local_directory()
        self.kernel.interrupt()
        events = self.wait(ok=False)
        self.assertIn("whiplet_spin.py", output(events, "stderr"))
        self.assertIn("KeyboardInterrupt", output(events, "stderr"))
        self.assertEqual(events[-1]["line"], 2)
        self.kernel.use_local_directory()
        self.kernel.submit("spin()")
        self.wait("stdout")
        self.kernel.interrupt()
        self.assertIn("KeyboardInterrupt", output(self.wait(ok=False), "stderr"))

    def test_vanished_directory_never_runs_pending_code_in_local_folder(self):
        folder = self.root / "moved"
        folder.mkdir()
        self.kernel.use_project_directory(folder)
        self.shell("value = 22")
        folder.rmdir()
        events = self.shell("value = 33", ok=False)
        self.assertIn("FileNotFoundError", output(events, "stderr"))
        self.assertNotIn("_session.py", output(events, "stderr"))
        self.kernel.run("main.py", "print('unexpected')", directory=folder)
        self.assertEqual(output(self.wait(ok=False)), "")
        self.shell("value = 44", ok=False)
        self.kernel.use_local_directory()
        self.assertEqual(output(self.shell("value")), "22\n")
        self.assertEqual(output(self.shell("import os; print(os.getcwd())")), f"{self.root}\n")

    def test_script_error_selects_innermost_line_from_run_snapshot(self):
        self.shell("x = 22")
        self.shell("def fail():\n    return 'shell' + 1\n")
        (self.root / "bug.py").write_text("changed\n")
        self.kernel.run("bug.py", "def fail():\n    return 1 / 0\nx = 3\nfail()")
        events = self.wait(ok=False)
        self.assertEqual(events[-1]["line"], 2)
        self.assertIn("return 1 / 0", output(events, "stderr"))
        self.assertIn("ZeroDivisionError", output(events, "stderr"))
        self.assertEqual(output(self.shell("x")), "22\n")
        events = self.shell("fail()", ok=False)
        self.assertIsNone(events[-1]["line"])
        self.assertIn("return 'shell' + 1", output(events, "stderr"))
        self.assertNotIn("bug.py", output(events, "stderr"))
        self.kernel.run("bug.py", "a = 1\nif True\n    pass")
        events = self.wait(ok=False)
        self.assertEqual(events[-1]["line"], 2)
        self.assertIn("SyntaxError", output(events, "stderr"))

    def test_termination_does_not_kill_worker(self):
        self.shell("exit()")
        error = output(self.shell("raise SystemExit(4)", ok=False), "stderr")
        self.assertIn("SystemExit: 4", error)
        self.assertEqual(output(self.shell("1 + 1")), "2\n")

    def test_interleaved_output_and_input(self):
        self.kernel.run(
            "name.py",
            "import sys\nprint('start', file=sys.stderr)\n"
            "name = input('Name? ')\nprint('Hi', name)\n"
            "print(sys.stdin.read(2), repr(sys.stdin.readline()))\n"
            "print(repr(sys.stdin.read()))",
        )
        events = self.wait("input")
        # A poll can split print's text and newline into separate writes.
        channels = [kind for kind, _ in groupby(e["type"] for e in events)]
        self.assertEqual(channels, ["stderr", "stdout", "input"])
        self.assertEqual(output(events), "Name? ")
        self.assertEqual(output(events, "stderr"), "start\n")
        self.kernel.reply("Río")
        self.assertEqual(output(self.wait("input")), "Hi Río\n")
        self.kernel.reply("abcd")
        self.assertEqual(output(self.wait("input")), "ab 'cd\\n'\n")
        self.kernel.reply(None)
        self.assertEqual(output(self.wait()), "''\n")

    def test_input_eof_and_stale_reply(self):
        self.kernel.submit("input()")
        self.wait("input")
        self.kernel.reply(None)
        self.assertIn("EOFError", output(self.wait(ok=False), "stderr"))
        with self.assertRaises(RuntimeError):
            self.kernel.reply("too late")
        self.kernel.submit("input()")
        self.wait("input")
        self.kernel.reply("")
        self.assertEqual(output(self.wait()), "''\n")

    def test_pasted_input_and_ui_logs_use_separate_streams(self):
        # An embedded host can lack stdin and have non-file logging streams.
        with (
            patch.object(sys, "stdin", None),
            redirect_stdout(io.StringIO()) as host,
            redirect_stderr(io.StringIO()) as errors,
        ):
            self.kernel.submit("print(input(), input())")
            self.wait("input")
            print("Host diagnostics")
            print("Host warning", file=sys.stderr)
            self.kernel.reply("first\nsecond")
            events = self.wait()
            self.assertEqual(output(events), "first second\n")
            self.assertEqual(output(events, "stderr"), "")
            self.assertIsNone(sys.stdin)
        self.assertEqual(host.getvalue(), "Host diagnostics\n")
        self.assertEqual(errors.getvalue(), "Host warning\n")

    def test_string_subclass_callbacks_do_not_run_under_output_lock(self):
        self.kernel.run(
            "subclass.py",
            dedent("""
                import sys
                class Message(str):
                    def __len__(self):
                        raise RuntimeError('custom length')
                    def __getitem__(self, index):
                        raise RuntimeError('custom indexing')
                sys.stdout.write(Message('ok'))
            """),
        )
        self.assertEqual(output(self.wait()), "ok")

    def test_busy_rejection_and_interrupt_waiting_for_input(self):
        self.kernel.submit("input()")
        self.wait("input")
        with self.assertRaises(RuntimeError):
            self.kernel.submit("1")
        with self.assertRaises(RuntimeError):
            self.kernel.run("main.py", "")
        with self.assertRaises(RuntimeError):
            self.kernel.reset()
        self.kernel.interrupt()
        error = output(self.wait(ok=False), "stderr")
        self.assertIn("KeyboardInterrupt", error)
        self.assertNotIn("kernel.py", error)
        self.assertEqual(output(self.shell("42")), "42\n")

    def test_interrupt_tight_single_line_loop(self):
        self.kernel.run("loop.py", "print('running')\nwhile True: pass")
        self.wait("stdout")
        self.kernel.interrupt()
        events = self.wait(ok=False)
        self.assertIn("KeyboardInterrupt", output(events, "stderr"))
        self.assertEqual(events[-1]["line"], 2)
        self.assertEqual(output(self.shell("3")), "3\n")

    def test_interrupt_dynamic_code_with_its_own_namespace(self):
        inner = (
            "import time\nend = time.monotonic() + 2\nprint('running')\n"
            "while time.monotonic() < end: pass\nprint('finished')"
        )
        self.kernel.run("dynamic.py", f"exec({inner!r}, {{}})")
        self.wait("stdout")
        self.kernel.interrupt()
        events = self.wait(ok=False)
        self.assertIn("KeyboardInterrupt", output(events, "stderr"))
        self.assertNotIn("finished", output(events))

    def test_interrupt_during_exception_formatting(self):
        self.kernel.run(
            "exception.py",
            dedent("""
                class Error(Exception):
                    def __str__(self):
                        print('formatting')
                        while True: pass
                raise Error()
            """),
        )
        self.wait("stdout")
        self.kernel.interrupt()
        self.wait(ok=False)
        self.assertEqual(output(self.shell("42")), "42\n")

    def test_large_writes_truncate_once_and_later_commands_still_work(self):
        events = self.shell("print('a' * 1_000_000)")
        self.assertEqual(len(output(events)), 128 * 1024)
        self.assertEqual(output(events, "stderr").count("truncated"), 1)
        self.assertEqual(output(self.shell("42")), "42\n")

    def test_bounded_exception_survives_exhausted_output(self):
        self.kernel.run(
            "verbose.py",
            "print('x' * 150000)\nraise ValueError('bad input ' + '!' * 50000 + ' end')",
        )
        events = self.wait(ok=False)
        error = output(events, "stderr")
        self.assertIn("[Output truncated]", error)
        self.assertIn("ValueError: bad input", error)
        self.assertIn("[Traceback truncated]", error)
        self.assertTrue(error.endswith(" end\n"))
        self.assertLess(len(error), 16500)
        self.assertEqual(events[-1]["line"], 2)

    def test_shell_source_history_bounds_pastes_and_excludes_run_files(self):
        for _ in range(66):
            self.shell("pass")
        sources = self.kernel._session.sources
        self.assertEqual(len(sources), 64)
        previous = sources.copy()
        self.kernel.run("bug.py", "def fail():\n    return 1 / 0")
        self.wait()
        self.assertEqual(self.kernel._session.sources, previous)
        for _ in range(3):
            self.shell("#" + "x" * 200_000)
        for _ in range(4):
            self.shell("#\n" * 5000)
        shell = [entry for name, entry in sources.items() if name.startswith("<shell ")]
        self.assertLessEqual(sum(entry[0] for entry in shell), 512 * 1024)
        self.assertLessEqual(sum(len(entry[2]) for entry in shell), 16_384)
        self.shell("assert 'fail' not in globals()")

    def test_oversized_names_are_not_sent_as_completions(self):
        events = self.shell("globals()['n' * 1_000_000] = 123\nnormal = 42")
        self.assertEqual(events[-1]["names"], ["normal"])

    def test_tiny_writes_cannot_flood_ui(self):
        self.kernel.run(
            "log.py",
            "import sys\nfor i in range(3000):\n"
            "    print('a', file=sys.stdout if i % 2 else sys.stderr, end='')",
        )
        events = self.wait()
        self.assertLessEqual(len(events), 1026)
        self.assertIn("truncated", output(events, "stderr"))

    def test_completions_are_bounded_and_never_inspect_values(self):
        events = self.shell(
            dedent("""
                class Student:
                    def __repr__(self):
                        print('unexpected repr')
                        return 'private details'
                example = Student()
                _private = 3
                globals().update({123: 'x', 'bad key': 0, 'class': 1})
                for i in range(200):
                    globals()['v' + str(i)] = i
            """),
        )
        self.assertEqual(output(events), "")
        done = events[-1]
        self.assertEqual(set(done), {"type", "ok", "line", "more", "names"})
        expected = sorted(["Student", "example", "i", *(f"v{i}" for i in range(200))])
        self.assertEqual(done["names"], expected[:100])

    def test_live_names_follow_edits_and_survive_failed_commands(self):
        self.assertEqual(self.shell("π = 3.14")[-1]["names"], ["π"])
        events = self.shell("radius = 3; 1/0", ok=False)
        self.assertEqual(events[-1]["names"], ["radius", "π"])
        self.assertEqual(self.shell("del radius")[-1]["names"], ["π"])

    def test_host_state_restored_after_exception(self):
        old_main = sys.modules["__main__"]
        old_cwd = os.getcwd()
        old_path = sys.path.copy()
        fields = (
            "argv",
            "path",
            "stdin",
            "stdout",
            "stderr",
            "displayhook",
            "dont_write_bytecode",
        )
        original = {key: getattr(sys, key) for key in fields}
        self.kernel.run(
            "oops.py",
            "import sys, os\nos.chdir('..')\nsys.argv.clear()\nsys.path.clear()\n"
            "sys.stdout = None\nraise RuntimeError('oops')",
        )
        self.wait(ok=False)
        self.assertIs(sys.modules["__main__"], old_main)
        self.assertEqual(os.getcwd(), old_cwd)
        self.assertEqual(sys.path, old_path)
        for key in fields:
            self.assertIs(getattr(sys, key), original[key])

    def test_reject_invalid_submissions(self):
        for name in ("../escape.py", "/root.py", "code.txt", "a/b.py", "bad\0.py"):
            with self.assertRaises(ValueError):
                self.kernel.run(name, "")
        with self.assertRaises(ValueError):
            self.kernel.run("a.py", "print(1)", [2])
        with self.assertRaises(ValueError):
            self.kernel.submit(None)
        self.assertFalse(self.kernel.busy)

    def test_only_absolute_locations_and_matching_script_names_are_accepted(self):
        for locations in (
            dict(directory=Path("project")),
            dict(directory=self.root / ".."),
            dict(directory=str(self.root)),
            dict(script_path=Path("main.py")),
            dict(script_path=self.root / "other.py"),
            dict(script_path=self.root / "main.py", directory=self.root),
        ):
            with self.subTest(locations=locations), self.assertRaises(ValueError):
                self.kernel.run("main.py", "", **locations)
        with self.assertRaises(ValueError):
            self.kernel.run("sub/main.py", "", directory=self.root)
        self.assertFalse(self.kernel.busy)

    def test_close_cancels_stdin_and_refuses_new_work(self):
        self.kernel.submit("input()")
        self.wait("input")
        self.kernel.close()
        self.wait(ok=False)
        self.kernel.close()
        with self.assertRaises(RuntimeError):
            self.kernel.submit("1")
