"""Verify the Briefcase console contract without a simulator or extra dependencies."""

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from tests.whiplet import __main__ as runner


class IOSRunnerTests(unittest.TestCase):
    def test_every_portable_module_is_registered_for_embedded_runs(self):
        tests = Path(__file__).resolve().parents[2]
        portable = [
            f"tests.{suite}.{path.stem}"
            for suite in ("unit", "integration")
            for path in (tests / suite).glob("test_*.py")
        ]
        self.assertCountEqual(runner.SUITES, portable)

    def report(self, modules, expected):
        with redirect_stdout(io.StringIO()) as console:
            self.assertEqual(runner.run(modules), expected)
        report = console.getvalue()
        self.assertEqual(report.count(">>>>>>>>>> EXIT "), 1)
        self.assertTrue(report.endswith(f">>>>>>>>>> EXIT {expected} <<<<<<<<<<\n"))
        return report

    def example(self, test, expected):
        module = ModuleType("sample")
        module.Example = type("Example", (unittest.TestCase,), {"test_one": test})
        with patch.object(runner, "import_module", return_value=module):
            return self.report(["sample"], expected)

    def test_marker_uses_original_console(self):
        def change_stream(case):
            sys.stdout = io.StringIO()

        self.assertIn("Ran 1 test", self.example(change_stream, 0))

    def test_no_suites_or_empty_module_is_a_failure(self):
        self.assertIn("No test suites", self.report([], 1))
        self.assertIn("No tests in", self.report(["tests"], 1))

    def test_missing_module_or_aborted_import_reports_failure(self):
        self.assertIn("ModuleNotFoundError", self.report(["tests.missing_whiplet_suite"], 1))
        with patch.object(runner, "import_module", side_effect=SystemExit(3)):
            self.assertIn("SystemExit", self.report(["sample"], 1))

    def test_failing_broken_and_entirely_skipped_suites_report_failure(self):
        def broken(case):
            raise RuntimeError("fixture error")

        self.assertIn("fixture error", self.example(broken, 1))
        self.assertIn("FAIL", self.example(lambda case: case.fail("bad result"), 1))
        self.assertIn("skipped", self.example(lambda case: case.skipTest("unsupported"), 1))
