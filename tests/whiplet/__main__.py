"""Entry point for Briefcase's `run iOS --test` and `python -m tests.whiplet`."""

import sys
import traceback
import unittest
from importlib import import_module

# The app bundle has no repository tools, macOS CLI or development assets.
SUITES = (
    "tests.unit.test_preferences",
    "tests.unit.test_workspace",
    "tests.integration.test_kernel",
    "tests.integration.test_controller",
    "tests.integration.test_bridge",
    "tests.integration.test_locations",
)
if sys.platform == "ios":
    SUITES += ("tests.ios.test_provider",)


def run(modules=SUITES) -> int:
    # Keep a reference to the host console while the shell tests redirect stdio.
    console = sys.stdout
    status = 1
    try:
        loader = unittest.TestLoader()
        suite = unittest.TestSuite()
        for name in modules:
            cases = loader.loadTestsFromModule(import_module(name))
            if not cases.countTestCases():
                raise RuntimeError(f"No tests in {name}")
            suite.addTests(cases)
        if not suite.countTestCases():
            raise RuntimeError("No test suites selected")
        result = unittest.TextTestRunner(stream=console, verbosity=2).run(suite)
        if result.wasSuccessful() and result.testsRun > len(result.skipped):
            status = 0
    except BaseException:
        traceback.print_exc(file=console)

    # Briefcase reads this exact marker from the console, even on failure.
    print(f">>>>>>>>>> EXIT {status} <<<<<<<<<<", file=console, flush=True)
    return status


if __name__ == "__main__":
    # Returning normally would start UIKit's application loop in the iOS stub.
    raise SystemExit(run())
