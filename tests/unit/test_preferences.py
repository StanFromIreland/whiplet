"""Preferences validation and atomic updates in a temporary directory."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from whiplet.preferences import DEFAULTS, Preferences


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.prefs = Preferences(self.directory)

    def test_bad_preferences_fall_back_to_defaults_and_remain_writable(self):
        malformed = json.dumps({"last": "x.py", "settings": {**DEFAULTS, "font": 99}})
        for raw in [b"\xff", b"{", b"[]", b"{}", b"null", malformed.encode()]:
            self.prefs.path.write_bytes(raw)
            prefs = Preferences(self.directory)
            self.assertEqual(prefs.settings, DEFAULTS)
            self.assertIsNone(prefs.last)
            prefs.write("new.py", {**DEFAULTS, "font": 12})
            self.assertEqual(Preferences(self.directory).last, "new.py")

    def test_invalid_changes_leave_memory_and_disk_untouched(self):
        settings = {**DEFAULTS, "theme": "light"}
        self.prefs.write("last.py", settings)
        settings["theme"] = "dark"
        before = self.prefs.path.read_bytes()
        for invalid in [
            {},
            None,
            {**DEFAULTS, "theme": "arbitrary"},
            {**DEFAULTS, "font": 11},
            {**DEFAULTS, "font": 25},
            {**DEFAULTS, "font": 15.0},
            {**DEFAULTS, "wrap": 0},
            {**DEFAULTS, "suggest": "true"},
            {**DEFAULTS, "extra": False},
        ]:
            with self.assertRaises(ValueError):
                self.prefs.write("other.py", invalid)
        self.assertEqual(self.prefs.last, "last.py")
        self.assertEqual(self.prefs.settings["theme"], "light")
        self.assertEqual(self.prefs.path.read_bytes(), before)

    def test_failed_preferences_write_cleans_its_temporary_file(self):
        self.prefs.write("keep.py", DEFAULTS)
        with patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.prefs.write("new.py", {**DEFAULTS, "theme": "dark"})
        self.assertEqual(self.prefs.last, "keep.py")
        self.assertEqual(Preferences(self.directory).last, "keep.py")
        self.assertEqual(list(self.directory.iterdir()), [self.prefs.path])
