"""Filesystem tests use real directories and independent external writers."""

import errno
import os
import tempfile
import unittest
from codecs import BOM_UTF8
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from whiplet.workspace import (
    MAX_SCRIPT_BYTES,
    ConflictError,
    Workspace,
    decode_script,
    encode_source,
    folder_parts,
    validate_file_name,
    validate_folder_name,
    validate_name,
)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "Documents" / "Scripts"
        self.workspace = Workspace(self.root)

    def symlink(self, path, target, *, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except PermissionError as exc:
            self.skipTest(f"The host denied creation of the symlink fixture ({exc})")

    def test_round_trip_across_restarts(self):
        ws = self.workspace
        name = "my π experiment.py"
        created = ws.create(name)
        self.assertEqual(created["source"], "")
        self.assertEqual(ws.read(name), created)
        source = "π = 3.14\r\nprint('✅', π)"
        saved = ws.save(name, source, created["revision"])
        self.assertNotEqual(created["revision"], saved["revision"])
        self.assertEqual((self.root / name).read_bytes(), source.encode())
        self.assertEqual(Workspace(self.root).read(name), saved)
        self.assertEqual(ws.rename(name, name, saved["revision"]), saved)
        renamed = ws.rename(name, "circle.py", saved["revision"])
        self.assertEqual(renamed, {**saved, "name": "circle.py"})
        self.assertEqual(ws.read("circle.py"), renamed)
        with self.assertRaises(FileNotFoundError):
            ws.read(name)
        ws.delete("circle.py", renamed["revision"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_list_visible_folders_then_regular_files_and_report_byte_size(self):
        ws = self.workspace
        (self.root / "folder.py").mkdir()
        (self.root / ".private").mkdir()
        ws.mkdir("Apple")
        ws.mkdir("books")
        (self.root / "notes.txt").touch()
        (self.root / "Makefile").touch()
        (self.root / ".private.py").touch()
        (self.root / ".env").touch()
        ws.create("Beta.py")
        ws.create("alpha.py", "⚡")
        files = ws.list()
        self.assertEqual(
            [entry["name"] for entry in files],
            ["Apple", "books", "folder.py", "alpha.py", "Beta.py", "Makefile", "notes.txt"],
        )
        self.assertTrue(all(entry["folder"] is True for entry in files[:3]))
        self.assertFalse(any(entry.get("folder") for entry in files[3:]))
        self.assertEqual(files[3]["size"], 3)
        self.assertEqual(files[3]["modified"], (self.root / "alpha.py").stat().st_mtime)
        with self.assertRaises(ValueError):
            ws.read("folder.py")

    def test_text_names_are_not_executable(self):
        ws = self.workspace
        for name in ("data.csv", "README.md", "requirements.txt", "Makefile", "sample.PY"):
            with self.subTest(name=name):
                validate_file_name(name)
                self.assertRaises(ValueError, validate_name, name)
                created = ws.create(name, "A\tβ\n")
                self.assertEqual(ws.read(name), created)
                self.assertEqual(ws.read_bytes(name), "A\tβ\n".encode())
                self.assertEqual(ws.check_file(name), self.root / name)
                self.assertRaises(FileExistsError, ws.create_exclusive, name)

    def test_nested_text_edits_protect_revisions_and_keep_encoding(self):
        self.workspace.mkdir("Project")
        ws = self.workspace.at("Project")
        data = BOM_UTF8 + b"count,value\r\n1,42\r\n"
        original = ws.create_exclusive("data.csv", data.decode())
        self.assertEqual(original, decode_script("data.csv", data))
        saved = ws.save("data.csv", "count,value\n1,43\n", original["revision"])
        self.assertEqual(ws.read_bytes("data.csv"), data.replace(b"42", b"43"))
        with self.assertRaises(ConflictError):
            ws.save("data.csv", "stale", original["revision"])
        with self.assertRaises(ConflictError):
            ws.rename("data.csv", "source", original["revision"])
        with self.assertRaises(ConflictError):
            ws.delete("data.csv", original["revision"])
        renamed = ws.rename("data.csv", "source", saved["revision"])
        self.assertEqual(ws.read("source"), renamed)
        ws.delete("source", renamed["revision"])
        self.assertEqual(ws.list(), [])

    def test_regular_binary_and_oversized_files_are_listed_but_protected(self):
        ws = self.workspace
        cases = {
            "photo.png": (b"\x89PNG\r\n\x1a\n", "binary"),
            "null.dat": (b"a\0b", "binary"),
            "legacy.txt": (b"caf\xe9", "UTF-8"),
            "huge": (b"a" * (MAX_SCRIPT_BYTES + 1), "512 KiB"),
        }
        for name, (data, _) in cases.items():
            (self.root / name).write_bytes(data)
        with patch("whiplet.workspace.os.fdopen", side_effect=AssertionError("read contents")):
            self.assertEqual([entry["name"] for entry in ws.list()], sorted(cases))
        for name, (data, message) in cases.items():
            with self.subTest(name=name):
                self.assertRaisesRegex(ValueError, message, ws.read, name)
                self.assertRaisesRegex(ValueError, message, ws.save, name, "replacement", "")
                self.assertRaisesRegex(ValueError, message, ws.rename, name, "new", "")
                self.assertRaisesRegex(ValueError, message, ws.delete, name, "")
                self.assertEqual((self.root / name).read_bytes(), data)

    def test_reject_binary_editor_input_before_writing(self):
        ws = self.workspace
        file = ws.create("notes", "notes\twith\r\npage\fbreak")
        for data in ("\x00", "\x01", "\x07", "\x7f"):
            self.assertRaisesRegex(ValueError, "binary", ws.create, "bad", data)
            self.assertRaisesRegex(ValueError, "binary", ws.create_exclusive, "bad", data)
            self.assertRaisesRegex(
                ValueError, "binary", ws.save, "notes", data, file["revision"]
            )
        self.assertFalse((self.root / "bad").exists())
        self.assertEqual(ws.read("notes"), file)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires POSIX FIFOs")
    def test_reject_fifo_without_blocking(self):
        try:
            os.mkfifo(self.root / "pipe.py")
        except PermissionError as exc:
            self.skipTest(f"The host denied creation of the FIFO fixture ({exc})")
        self.assertEqual(self.workspace.list(), [])
        with self.assertRaises(ValueError):
            self.workspace.read("pipe.py")

    def test_no_paths_hidden_names_or_control_characters(self):
        ws = self.workspace
        rev = ws.create("keep.py")["revision"]
        for name in (
            "",
            ".py",
            ".hidden.py",
            " space.py",
            "../outside.py",
            "subdir/script.py",
            str(self.base / "outside.py"),
            r"folder\file.py",
            "a:b.py",
            "line\nbreak.py",
            "bad\0.py",
            "bad\u202e.py",
            ".env",
            "../escape.csv",
            "subdir/Makefile",
            "π" * 127 + ".py",
            None,
        ):
            with self.subTest(name=name):
                self.assertRaises(ValueError, validate_file_name, name)
                self.assertRaises(ValueError, ws.create, name)
                self.assertRaises(ValueError, ws.create_exclusive, name)
                self.assertRaises(ValueError, ws.read, name)
                self.assertRaises(ValueError, ws.save, name, "pass", rev)
                self.assertRaises(ValueError, ws.rename, name, "safe.py", rev)
                self.assertRaises(ValueError, ws.rename, "keep.py", name, rev)
                self.assertRaises(ValueError, ws.delete, name, rev)
        self.assertEqual(list(self.root.iterdir()), [self.root / "keep.py"])

    def test_no_overwrites_on_create_or_rename(self):
        ws = self.workspace
        original = ws.create("lesson.py", "original")
        with self.assertRaises(FileExistsError):
            ws.create("lesson.py", "replacement")
        second = ws.create("second.py", "second")
        with self.assertRaises(FileExistsError):
            ws.rename("second.py", "lesson.py", second["revision"])
        for script in [original, second]:
            self.assertEqual(ws.read(script["name"]), script)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_create_at_utf8_filename_limit(self):
        ws = self.workspace
        name = "猫" * 84 + ".py"
        original = ws.create(name, "pass")
        with self.assertRaises(FileExistsError):
            ws.create(name, "replacement")
        self.assertEqual(ws.read(name), original)

    def test_utf8_bom_is_not_passed_to_compile(self):
        path = self.root / "bom.py"
        path.write_bytes("print(1)".encode("utf-8-sig"))
        script = self.workspace.read(path.name)
        self.assertEqual(script["source"], "print(1)")
        compile(script["source"], path.name, "exec")
        self.workspace.rename(path.name, "new.py", script["revision"])
        self.assertEqual((self.root / "new.py").read_bytes(), "print(1)".encode("utf-8-sig"))

    def test_invalid_text_and_byte_limit(self):
        ws = self.workspace
        name = "size.py"
        limit = "π" * (MAX_SCRIPT_BYTES // 2)
        original = ws.create(name, limit)
        self.assertEqual(ws.read(name), original)
        for source in [limit + "!", "bad\0", "\ud800", None]:
            with self.assertRaises(ValueError):
                ws.create("bad.py", source)
            with self.assertRaises(ValueError):
                ws.save(name, source, original["revision"])
        self.assertEqual(ws.read(name), original)
        self.assertEqual(len(list(self.root.iterdir())), 1)
        for data in [b"\xff", b"\0", b"a" * (MAX_SCRIPT_BYTES + 1)]:
            (self.root / name).write_bytes(data)
            with self.assertRaises(ValueError):
                ws.read(name)

    def test_change_with_same_size_and_timestamp_rejects_stale_requests(self):
        ws = self.workspace
        path = self.root / "work.py"
        original = ws.create(path.name, "old")
        before = path.stat()
        path.write_text("new", encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        for revision in [original["revision"], "", None]:
            with self.assertRaises(ConflictError):
                ws.save(path.name, "lost", revision)
            with self.assertRaises(ConflictError):
                ws.rename(path.name, "other.py", revision)
            with self.assertRaises(ConflictError):
                ws.delete(path.name, revision)
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"new")
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            ws.save(path.name, "lost", original["revision"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_simultaneous_edits_allow_one_save_per_revision(self):
        ws = self.workspace
        original = ws.create("main.py")

        def edit(source):
            try:
                return ws.save("main.py", source, original["revision"])
            except ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            saved = list(pool.map(edit, ["one", "two", "three", "four"]))
        self.assertEqual([result for result in saved if result], [ws.read("main.py")])

    def test_failed_flush_or_replace_preserves_original_and_cleans_temp(self):
        ws = self.workspace
        original = ws.create("work.py", "first")
        for operation in ["fsync", "replace"]:
            with patch(f"whiplet.workspace.os.{operation}", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    ws.save("work.py", "second", original["revision"])
            self.assertEqual(ws.read("work.py"), original)
            self.assertEqual(list(self.root.iterdir()), [self.root / "work.py"])

    def test_low_disk_space_preserves_original_and_reports_how_to_recover(self):
        ws = self.workspace
        original = ws.create("work.py", "first")
        with patch("whiplet.workspace.os.fstatvfs") as space:
            space.return_value.f_bavail = 1
            space.return_value.f_frsize = 4096
            with self.assertRaisesRegex(OSError, "Free up some space") as caught:
                ws.save("work.py", "π" * 2049, original["revision"])
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertEqual(ws.read("work.py"), original)
        self.assertEqual(list(self.root.iterdir()), [self.root / "work.py"])

    def test_symlinks_are_never_followed_or_overwritten(self):
        ws = self.workspace
        outside = self.base / "outside.py"
        outside.write_text("trusted", encoding="utf-8")
        rev = ws.create("original.py", "trusted")["revision"]
        link = self.root / "link.py"
        self.symlink(link, outside)
        text_link = self.root / "link.csv"
        self.symlink(text_link, outside)
        self.assertEqual([entry["name"] for entry in ws.list()], ["original.py"])
        self.assertRaisesRegex(ValueError, "Symbolic links", ws.check_file, text_link.name)
        self.assertRaisesRegex(OSError, "Symbolic links", ws.read, text_link.name)
        self.assertRaises(OSError, ws.save, text_link.name, "bad", rev)
        self.assertRaises(FileExistsError, ws.create, text_link.name)
        self.assertTrue(text_link.is_symlink())
        self.assertRaises(ValueError, ws.check_file, link.name)
        self.assertRaises(OSError, ws.read, link.name)
        self.assertRaises(OSError, ws.read_bytes, link.name)
        self.assertRaises(OSError, ws.save, link.name, "bad", rev)
        self.assertRaises(OSError, ws.delete, link.name, rev)
        self.assertRaises(OSError, ws.rename, link.name, "moved.py", rev)
        self.assertRaises(FileExistsError, ws.rename, "original.py", link.name, rev)
        self.assertRaises(FileExistsError, ws.create, link.name, "bad")
        self.assertRaises(FileExistsError, ws.create_exclusive, link.name, "bad")
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_bytes(), b"trusted")

    def test_swapping_root_for_symlink_does_not_redirect_writes(self):
        self.root.rmdir()
        self.symlink(self.root, self.base, directory=True)
        with self.assertRaises(ValueError):
            Workspace(self.root)
        with self.assertRaises(OSError):
            self.workspace.create("outside.py")
        self.assertFalse((self.base / "outside.py").exists())

    def test_existing_folder_required_for_external_workspace(self):
        missing = self.base / "not here"
        with self.assertRaises(FileNotFoundError):
            Workspace(missing, create=False)
        self.assertFalse(missing.exists())
        ws = Workspace(self.root, create=False)
        self.assertEqual(ws.root, self.root)
        (self.root / "plain.py").touch()
        with self.assertRaises(NotADirectoryError):
            Workspace(self.root / "plain.py", create=False)
        with self.assertRaises(NotADirectoryError):
            ws.at("plain.py")
        with self.assertRaises(FileNotFoundError):
            ws.at("missing")

    def test_folder_paths_are_strict_root_relative_names(self):
        self.assertEqual(folder_parts(""), ())
        self.assertEqual(folder_parts("Note 1/π/猫"), ("Note 1", "π", "猫"))
        validate_folder_name("π" * 127 + "x")
        for invalid in (
            "",
            ".",
            "..",
            ".hidden",
            "/",
            "a/b",
            r"a\b",
            "x:",
            "trail ",
            " space",
            "one\ntwo",
            "file\0name",
            "trick\u202e",
            "π" * 128,
            None,
        ):
            with self.subTest(invalid=invalid):
                self.assertRaises(ValueError, validate_folder_name, invalid)
                self.assertRaises(ValueError, self.workspace.mkdir, invalid)
        for folder in ("/abc", "a/", "a//b", "a/../b", "a/.", "a/.secret", r"a\b", None):
            with self.subTest(folder=folder):
                self.assertRaises(ValueError, folder_parts, folder)
                self.assertRaises(ValueError, self.workspace.at, folder)
        self.assertEqual(self.workspace.list(), [])

    def test_nested_views_share_one_root_but_isolate_files(self):
        ws = self.workspace
        ws.mkdir("Class")
        ws.mkdir("Elsewhere")
        first = ws.at("Class")
        first.mkdir("Week 1")
        nested = first.at("Class/Week 1")
        self.assertEqual(nested.root, self.root / "Class/Week 1")
        self.assertEqual(nested.at("").root, self.root)
        self.assertEqual(nested.at("Elsewhere").root, self.root / "Elsewhere")
        original = ws.create("main.py", "root")
        lesson = nested.create("main.py", "nested")
        self.assertEqual(lesson, ws.at("Class/Week 1").read("main.py"))
        with self.assertRaises(FileExistsError):
            nested.create("main.py", "new")
        with self.assertRaises(ConflictError):
            nested.save("main.py", "wrong", original["revision"])
        changed = nested.save("main.py", "right", lesson["revision"])
        nested.rename("main.py", "next.py", changed["revision"])
        self.assertEqual(nested.check_file("next.py"), nested.root / "next.py")
        self.assertEqual(nested.read("next.py")["source"], "right")
        self.assertEqual(ws.read("main.py"), original)
        self.assertFalse((first.root / "next.py").exists())

    def test_exclusive_folder_creation_never_replaces_files(self):
        ws = self.workspace
        ws.mkdir("same")
        with self.assertRaises(FileExistsError):
            ws.mkdir("same")
        original = ws.create("kept.py", "ok")
        with self.assertRaises(FileExistsError):
            ws.mkdir("kept.py")
        self.assertEqual(ws.read("kept.py"), original)

    def test_replaced_workspace_root_is_not_a_valid_view(self):
        self.root.rename(self.base / "old")
        self.root.mkdir()
        with self.assertRaises(ConflictError):
            self.workspace.create("wrong.py")
        self.assertFalse((self.root / "wrong.py").exists())

    def test_nested_symlinks_are_excluded_and_existing_views_revalidate_every_component(self):
        ws = self.workspace
        (self.root / "a/b/c").mkdir(parents=True)
        existing = ws.at("a/b/c")
        original = existing.create("protected.py", "pass")
        other = self.base / "outside"
        (other / "c").mkdir(parents=True)
        outside = other / "c/protected.py"
        outside.write_bytes(b"pass")
        (self.root / "a/b").rename(self.root / "a/old")
        self.symlink(self.root / "a/b", other, directory=True)
        self.assertEqual([entry["name"] for entry in ws.at("a").list()], ["old"])
        for folder in ["a/b", "a/b/c"]:
            self.assertRaises(OSError, ws.at, folder)
        self.assertRaises(OSError, existing.list)
        self.assertRaises(OSError, existing.mkdir, "bad")
        self.assertRaises(OSError, existing.create, "bad.py")
        self.assertRaises(OSError, existing.create_exclusive, "bad.py")
        self.assertRaises(OSError, existing.check_file, "protected.py")
        self.assertRaises(OSError, existing.read, "protected.py")
        self.assertRaises(OSError, existing.read_bytes, "protected.py")
        self.assertRaises(OSError, existing.save, "protected.py", "bad", original["revision"])
        self.assertRaises(OSError, existing.delete, "protected.py", original["revision"])
        self.assertEqual(list((other / "c").iterdir()), [outside])
        self.assertEqual(outside.read_bytes(), b"pass")

    def test_switching_a_parent_during_walk_does_not_redirect_child_open(self):
        ws = self.workspace
        (self.root / "parent/child").mkdir(parents=True)
        view = ws.at("parent/child")
        other = self.base / "outside"
        (other / "child").mkdir(parents=True)
        self.symlink(self.root / "redirect", other, directory=True)
        original_open = os.open

        def swap_on_child(path, *args, **kwargs):
            if path == "child":
                (self.root / "parent").rename(self.root / "moved")
                (self.root / "redirect").rename(self.root / "parent")
            return original_open(path, *args, **kwargs)

        with patch("whiplet.workspace.os.open", side_effect=swap_on_child):
            view.create("here.py")
        self.assertTrue((self.root / "moved/child/here.py").is_file())
        self.assertFalse((other / "child/here.py").exists())

    def test_check_file_uses_metadata_only(self):
        ws = self.workspace
        path = self.root / "offline.py"
        path.write_bytes(b"\xff")
        with patch(
            "whiplet.workspace.os.fdopen", side_effect=AssertionError("opened contents")
        ):
            self.assertEqual(ws.check_file(path.name), path)
        ws.mkdir("folder.py")
        self.assertRaises(ValueError, ws.check_file, "folder.py")
        self.assertRaises(ValueError, ws.check_file, "../offline.py")
        self.assertRaises(FileNotFoundError, ws.check_file, "gone.py")

    def test_read_bytes_preserves_validated_original_in_nested_view(self):
        self.workspace.mkdir("Files")
        view = self.workspace.at("Files")
        path = view.root / "sample.py"
        original = BOM_UTF8 + b"# Original\r\n"
        path.write_bytes(original)
        self.assertEqual(view.read_bytes(path.name), original)
        self.assertRaises(ValueError, view.read_bytes, "../sample.py")
        for data in [b"\x00", b"\xff", b" " * (MAX_SCRIPT_BYTES + 1)]:
            path.write_bytes(data)
            self.assertRaises(ValueError, view.read_bytes, path.name)

    def test_provider_create_exclusive_needs_no_links(self):
        ws = self.workspace
        with patch("whiplet.workspace.os.link", side_effect=AssertionError("hard link")):
            created = ws.create_exclusive("unique.py", "π = 3.14")
            self.assertRaises(FileExistsError, ws.create_exclusive, "unique.py", "other")
        self.assertEqual(ws.read("unique.py"), created)
        self.assertRaises(ValueError, ws.create_exclusive, "../bad.py")
        self.assertRaises(ValueError, ws.create_exclusive, "bad.py", "\0")
        self.assertEqual(list(self.root.iterdir()), [self.root / "unique.py"])

    def test_failed_exclusive_write_cleans_only_its_own_file(self):
        ws = self.workspace
        path = self.root / "draft.py"
        for operation in ["fdopen", "fsync"]:
            with patch(f"whiplet.workspace.os.{operation}", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    ws.create_exclusive(path.name)
            self.assertFalse(path.exists())

        def replace_and_fail(fd):
            path.unlink()
            path.write_bytes(b"external")
            raise OSError("provider failed")

        with patch("whiplet.workspace.os.fsync", side_effect=replace_and_fail):
            with self.assertRaisesRegex(OSError, "provider failed"):
                ws.create_exclusive(path.name, "my draft")
        self.assertEqual(path.read_bytes(), b"external")

    def test_swapping_staged_file_cannot_publish_the_replacement(self):
        ws = self.workspace
        existing = ws.create("draft.py", "original")

        def replace_temp(_fd):
            staged = next(self.root.glob(".whiplet-*"))
            staged.unlink()
            staged.write_bytes(b"external")

        with patch("whiplet.workspace.os.fsync", side_effect=replace_temp):
            with self.assertRaises(ConflictError):
                ws.save("draft.py", "revised", existing["revision"])
        self.assertEqual(ws.read("draft.py"), existing)
        self.assertEqual(next(self.root.glob(".whiplet-*")).read_bytes(), b"external")

    def test_save_preserves_permissions_bom_and_line_endings(self):
        ws = self.workspace
        path = self.root / "tool.py"
        original = BOM_UTF8 + b"# tool\r\nprint(1)\r\n"
        path.write_bytes(original)
        path.chmod(0o751)
        script = ws.read(path.name)
        self.assertEqual(script, decode_script(path.name, original))
        updated = ws.save(path.name, "# tool\nprint(2)\n", script["revision"])
        self.assertEqual(path.read_bytes(), original.replace(b"1", b"2"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o751)
        self.assertEqual(ws.read(path.name), updated)
        path.write_bytes(path.read_bytes().removeprefix(BOM_UTF8))
        with self.assertRaises(ConflictError):
            ws.save(path.name, "# tool", updated["revision"])

    def test_save_rechecks_after_writing_the_staged_file(self):
        ws = self.workspace
        path = self.root / "work.py"
        original = ws.create(path.name, "before")
        for mutation in [
            lambda _fd: path.chmod(0o750),
            lambda _fd: path.write_bytes(b"new on disk"),
        ]:
            with patch("whiplet.workspace.os.fsync", side_effect=mutation):
                with self.assertRaises(ConflictError):
                    ws.save(path.name, "replacement", original["revision"])
            self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"new on disk")
        self.assertEqual(path.stat().st_mode & 0o777, 0o750)


class EncodingTests(unittest.TestCase):
    def test_conversion_retains_styles_and_trailing_newline_choice(self):
        for ending in [b"\r\n", b"\n", b"\r"]:
            for prefix in [BOM_UTF8, b""]:
                with self.subTest(ending=ending, prefix=prefix):
                    original = prefix + b"old" + ending
                    self.assertEqual(
                        encode_source("a\nb", original), prefix + b"a" + ending + b"b"
                    )
                    self.assertEqual(
                        encode_source("a\r\nb\n", original),
                        prefix + b"a" + ending + b"b" + ending,
                    )
        mixed = BOM_UTF8 + b"a\r\nb\nc\rd"
        self.assertEqual(encode_source("a\nb\nc\nd", mixed), mixed)
        self.assertEqual(encode_source("x\ny\nz\nw\n", mixed), BOM_UTF8 + b"x\r\ny\nz\rw\r\n")
        self.assertEqual(encode_source("a\r\nb"), b"a\r\nb")

    def test_helpers_check_the_actual_encoded_size_and_contents(self):
        for original in [BOM_UTF8, b"a\r\n"]:
            with self.assertRaises(ValueError):
                encode_source("a" * (MAX_SCRIPT_BYTES - 1) + "\n", original)
        for invalid in [b"\0", b"\xff", b" " * (MAX_SCRIPT_BYTES + 1), None]:
            self.assertRaises(ValueError, decode_script, "one.py", invalid)
        self.assertRaises(ValueError, decode_script, "../bad.py", b"hello")
        unix = decode_script("one.py", b"pass\n")
        windows = decode_script("one.py", b"pass\r\n")
        self.assertNotEqual(unix["revision"], windows["revision"])
