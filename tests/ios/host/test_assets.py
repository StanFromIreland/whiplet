"""Checks that also work in an unzipped source release with no Node or Xcode."""

import base64
import hashlib
import re
import struct
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from whiplet.bridge import ASSETS, page
from whiplet.controller import Controller

ROOT = Path(__file__).resolve().parents[3]


class BundledAppTests(unittest.TestCase):
    def test_briefcase_target_matches_package_and_window_title(self):
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        name = config["project"]["name"]
        briefcase = config["tool"]["briefcase"]
        target = briefcase["app"][name]
        self.assertEqual(name, "whiplet")
        self.assertEqual(target["formal_name"], "Whiplet")
        self.assertEqual(briefcase["project_name"], target["formal_name"])
        self.assertEqual(target["sources"], [f"src/{name}"])
        self.assertEqual(target["icon"], f"resources/{name}")
        self.assertEqual(ASSETS.parent, ROOT / "src" / name)
        self.assertTrue((ROOT / "tests" / name / "__main__.py").is_file())
        self.assertIn(f"<title>{target['formal_name']}</title>", page())

    def test_only_bundled_script_matches_policy(self):
        html = page()
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("{{script}}", html)
        self.assertNotRegex(html, r"<(?:script|link|iframe)\b[^>]+(?:src|href)=")
        (bundle,) = re.findall("<script>(.*?)</script>", html, re.DOTALL)
        self.assertEqual(bundle, (ASSETS / "editor.js").read_text(encoding="utf-8"))
        digest = base64.b64encode(hashlib.sha256(bundle.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", html)

    def test_fonts_are_embedded_and_complete(self):
        html = page()
        self.assertIn("font-src data:;", html)
        css = (ASSETS / "editor.css").read_text(encoding="utf-8")
        self.assertIn(css, html)
        urls = re.findall(r"url\(([^)]+)\)", css)
        self.assertEqual(len(set(urls)), 4)
        for url in urls:
            mime, encoded = url.split(",", 1)
            self.assertEqual(mime, "data:font/woff2;base64")
            data = base64.b64decode(encoded, validate=True)
            self.assertEqual(data[:4], b"wOF2")
            self.assertEqual(struct.unpack_from(">I", data, 8)[0], len(data))

    def test_frontend_version_matches_project_and_licenses_are_present(self):
        with (ROOT / "pyproject.toml").open("rb") as stream:
            config = tomllib.load(stream)
        self.assertIn("Whiplet " + config["project"]["version"], page())
        self.assertEqual((ASSETS / "LICENSE.txt").read_bytes(), (ROOT / "LICENSE").read_bytes())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = Controller(root / "docs", root / "config")
            self.addCleanup(app.close)
            licenses = app.dispatch("licenses", {})
            for term in (
                "CPython",
                "Toga iOS",
                "lucide",
                "@codemirror/view",
                "@fontsource/jetbrains-mono",
                "@fontsource-variable/ibm-plex-sans",
                "SIL Open Font License",
            ):
                self.assertIn(term, licenses)

    def test_all_opaque_icons_and_splashes(self):
        sizes = (20, 29, 40, 58, 60, 76, 80, 87, 120, 152, 167, 180, 640, 1024, 1280, 1920)
        for size in sizes:
            data = (ROOT / "resources" / f"whiplet-{size}.png").read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack_from(">IIBB", data, 16), (size, size, 8, 2))

    def test_malformed_commands_and_preference_failure_do_not_lose_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = Controller(root / "docs", root / "config")
            self.addCleanup(app.close)
            with patch.object(app.prefs, "write", side_effect=OSError("Write failed")):
                payload = app.respond(
                    [
                        None,
                        {},
                        {"id": 1, "action": "create", "data": None},
                        {"id": 2, "action": "create", "data": {"name": "new.py"}},
                    ]
                )
                bad, created = payload["replies"]
                self.assertIn("error", bad)
                self.assertIn("warning", created["result"])
                self.assertEqual(created["result"]["document"], app.files.read("new.py"))
