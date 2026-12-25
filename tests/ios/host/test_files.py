"""Exercise Whiplet's native adapters with fake UIKit selectors and real script data."""

import ctypes
import os
import sys
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from whiplet.workspace import MAX_SCRIPT_BYTES, ConflictError, decode_script

ROOT = Path(__file__).resolve().parents[3]


class Native:
    """Small Rubicon stand-in. Production code supplies all delegate methods."""

    def __init_subclass__(cls, **kwargs):
        pass

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self


def url(path, scoped=True):
    return SimpleNamespace(
        path=str(path),
        scheme="file",
        startAccessingSecurityScopedResource=Mock(return_value=scoped),
        stopAccessingSecurityScopedResource=Mock(),
        bookmarkDataWithOptions=Mock(return_value=b"opaque\x00bookmark"),
    )


def load(name):
    spec = spec_from_file_location(f"whiplet.{name}", ROOT / f"src/whiplet/{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IOSFilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "π example.py"
        self.path.write_bytes(b"\xef\xbb\xbfprint(1)\r\n")
        self.revision = decode_script(self.path.name, self.path.read_bytes())["revision"]
        self.coordinator = Mock()
        self.coordinator.alloc.return_value.initWithFilePresenter.return_value = (
            self.coordinator
        )
        self.read = self.coordinator.coordinateReadingItemAtURL
        self.write = self.coordinator.coordinateWritingItemAtURL
        self.read.side_effect = self.access
        self.write.side_effect = self.access
        self.picker = Mock()
        picker_class = Mock()
        picker_class.alloc.return_value.initForOpeningContentTypes.return_value = self.picker
        self.open_picker = picker_class.alloc.return_value.initForOpeningContentTypes
        classes = {
            "NSFileCoordinator": self.coordinator,
            "NSOperationQueue": Native,
            "UIDocumentPickerViewController": picker_class,
        }
        self.send_super = Mock()
        self.nsdata = Mock()
        self.resolve = Mock()
        self.backend = SimpleNamespace(PythonSceneDelegate=Native)
        modules = {
            "rubicon.objc": SimpleNamespace(
                Block=lambda action, *args: action,
                NSObject=Native,
                ObjCInstance=lambda p: None if isinstance(p, ctypes.c_void_p) else p,
                ObjCClass=classes.__getitem__,
                ObjCProtocol=str,
                objc_const=lambda library, symbol: symbol,
                objc_id=ctypes.c_void_p,
                objc_method=lambda method: method,
                objc_property=lambda *args, **kwargs: None,
                py_from_ns=lambda obj: obj,
                send_super=self.send_super,
            ),
            "rubicon.objc.runtime": SimpleNamespace(
                autoreleasepool=nullcontext, load_library=Mock()
            ),
            "toga_iOS": SimpleNamespace(app=self.backend),
            "toga_iOS.app": self.backend,
            "toga_iOS.libs": SimpleNamespace(
                NSData=self.nsdata,
                NSURL=SimpleNamespace(
                    fileURLWithPath=lambda path, **kwargs: url(path),
                    URLByResolvingBookmarkData=self.resolve,
                ),
            ),
        }
        # Do not replace real modules for any other tests in this process.
        with patch.dict(sys.modules, modules):
            self.access_module = load("ios_access")
            sys.modules["whiplet.ios_access"] = self.access_module
            self.files = load("ios_files")
            bookmarks = load("ios_bookmarks")
            self.store = bookmarks.FolderBookmarks(self.root / "Config")
        self.presenter = Mock(presentedViewController=None)
        self.opened, self.cancelled, self.failed = Mock(), Mock(), Mock()

    def connect(self):
        return self.files.IOSFiles(self.presenter, self.opened, self.cancelled, self.failed)

    @staticmethod
    def access(item, *, options, error, byAccessor):
        byAccessor(item)

    def select(self, path=None, *, folder=False, scoped=True, copy_only=False):
        self.item = url(path or self.path, scoped)
        selection = self.files.FileSelection(self.item, folder=folder, copy_only=copy_only)
        self.addCleanup(selection.close)
        return selection

    def test_editor_registration_uses_the_system_python_type(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        info = project["tool"]["briefcase"]["app"]["whiplet"]["iOS"]["info"]
        self.assertTrue(info["LSSupportsOpeningDocumentsInPlace"])
        self.assertTrue(info["UIFileSharingEnabled"])
        self.assertEqual(
            [
                (doc["CFBundleTypeRole"], doc["LSItemContentTypes"])
                for doc in info["CFBundleDocumentTypes"]
            ],
            [("Editor", ["public.python-script"])],
        )

    def test_cold_and_warm_scene_paths_and_copy_only_attachments(self):
        self.files.install_scene_delegate()
        scene = self.backend.PythonSceneDelegate()
        item = url(self.path)
        options = SimpleNamespace(openInPlace=True)
        contexts = SimpleNamespace(allObjects=[SimpleNamespace(URL=item, options=options)])
        scene.scene_willConnectToSession_options_(
            None, None, SimpleNamespace(URLContexts=contexts)
        )
        self.assertEqual(
            self.send_super.call_args.args[2], "scene:willConnectToSession:options:"
        )
        self.opened.assert_not_called()
        self.connect()
        first = self.opened.call_args.args[0]
        self.assertEqual(first.path, self.path)
        self.assertFalse(first.copy_only)
        first.close()
        options.openInPlace = False
        scene.scene_openURLContexts_(None, contexts)
        second = self.opened.call_args.args[0]
        self.assertTrue(second.copy_only)
        self.assertEqual(second.read(self.path), self.path.read_bytes())
        with self.assertRaises(PermissionError):
            second.write(self.path, b"wrong", self.revision)
        self.write.assert_not_called()
        second.close()
        self.assertEqual(item.stopAccessingSecurityScopedResource.call_count, 2)

    def test_open_files_and_folders_in_place_and_cancel(self):
        files = self.connect()
        for folder, identifiers in (
            (False, ["UTTypePythonScript", "UTTypeText"]),
            (True, ["UTTypeFolder"]),
        ):
            files.pick(folder=folder)
            self.open_picker.assert_called_with(identifiers, asCopy=False)
            self.presenter.presentViewController.assert_called_with(
                self.picker, animated=True, completion=None
            )
            self.assertFalse(self.picker.allowsMultipleSelection)
            chosen = url(self.root if folder else self.root / "notes.txt")
            self.picker.delegate.documentPicker_didPickDocumentsAtURLs_(self.picker, [chosen])
            selection = self.opened.call_args.args[0]
            self.assertIs(selection.folder, folder)
            self.assertFalse(selection.copy_only)
            selection.close()
        self.picker.delegate.documentPickerWasCancelled_(self.picker)
        self.cancelled.assert_called_once_with()
        self.presenter.presentedViewController = self.picker
        with self.assertRaises(RuntimeError):
            files.pick()

    def test_reject_bad_open_requests_and_release_failed_handoffs(self):
        files = self.connect()
        remote = url(self.path)
        remote.scheme = "https"
        for invalid in [remote, url("relative.py"), url(self.root / ".hidden")]:
            files.receive(invalid)
            invalid.startAccessingSecurityScopedResource.assert_not_called()
        self.assertEqual(self.failed.call_count, 3)
        self.opened.assert_not_called()
        self.opened.side_effect = ValueError("editor unavailable")
        item = url(self.path)
        files.receive(item)
        self.failed.assert_called_with("editor unavailable")
        item.stopAccessingSecurityScopedResource.assert_called_once_with()

    def test_single_file_read_and_atomic_write_need_no_parent_grant(self):
        selection = self.select()
        with patch.object(os, "open", wraps=os.open) as opened:
            self.assertEqual(selection.read(self.path), self.path.read_bytes())
            selection.write(self.path, b"print(2)", self.revision)
            for call in opened.call_args_list:
                self.assertEqual(Path(call.args[0]), self.path)
                self.assertTrue(call.args[1] & os.O_NOFOLLOW)
        self.assertIs(self.read.call_args.args[0], self.item)
        self.assertIs(self.write.call_args.args[0], self.item)
        self.nsdata.dataWithBytes.assert_called_once_with(b"print(2)", length=8)
        write = self.nsdata.dataWithBytes.return_value.writeToURL
        self.assertIs(write.call_args.args[0], self.item)
        self.assertEqual(write.call_args.kwargs["options"], 1)
        with self.assertRaises(ValueError):
            selection.read(self.root / "another.py")
        with self.assertRaises(ValueError):
            selection.coordinate(self.root, list)

    def test_text_files_are_editable_directly_and_through_a_directory(self):
        path = self.root / "notes.txt"
        data = "Last café\n".encode()
        path.write_bytes(data)
        revision = decode_script(path.name, data)["revision"]
        for grant in (self.select(path), self.select(self.root, folder=True)):
            self.assertEqual(grant.read(path), data)
            grant.write(path, b"updated", revision)
            with self.assertRaises(ValueError):
                grant.write(path, b"binary\x00file", revision)
        self.assertEqual(self.write.call_count, 2)

    def test_external_change_inside_writer_rejects_stale_revision(self):
        selection = self.select()

        def changed(item, **args):
            self.path.write_bytes(b"\xef\xbb\xbfprint(3)\r\n")
            self.access(item, **args)

        self.write.side_effect = changed
        with self.assertRaises(ConflictError):
            selection.write(self.path, b"print(2)", self.revision)
        self.nsdata.dataWithBytes.assert_not_called()
        self.assertIn(b"print(3)", self.path.read_bytes())

    def test_coordinator_and_native_save_failures_are_reported(self):
        selection = self.select()
        self.read.side_effect = None
        with self.assertRaisesRegex(OSError, "could not provide"):
            selection.read(self.path)
        self.nsdata.dataWithBytes.return_value.writeToURL.return_value = False
        with self.assertRaisesRegex(OSError, "Could not save"):
            selection.write(self.path, b"new", self.revision)

    def test_folder_child_coordination_returns_operation_result(self):
        selection = self.select(self.root, folder=True)
        self.assertEqual(selection.read(self.path), self.path.read_bytes())
        operation = Mock(return_value=123)
        self.assertEqual(selection.coordinate(self.root, operation, write=True), 123)
        operation.assert_called_once_with(self.root)
        with self.assertRaises(ValueError):
            selection.read(self.root / ".." / "outside.py")
        with self.assertRaises(ValueError):
            selection.coordinate(self.root.parent, operation)

    def test_provider_redirect_never_changes_the_granted_target(self):
        elsewhere = self.root / "other.py"
        elsewhere.write_bytes(self.path.read_bytes())
        self.read.side_effect = self.write.side_effect = lambda _, **kw: self.access(
            url(elsewhere), **kw
        )
        for selection in (self.select(), self.select(self.root, folder=True)):
            with self.assertRaises(ConflictError):
                selection.read(self.path)
            with self.assertRaises(ConflictError):
                selection.write(self.path, b"wrong", self.revision)
        self.nsdata.dataWithBytes.assert_not_called()

    def test_folder_swapped_during_coordination_blocks_reads_and_writes(self):
        selection = self.select(self.root, folder=True)
        sub = self.root / "sub"
        sub.mkdir()
        target = sub / self.path.name
        target.write_bytes(self.path.read_bytes())
        original = self.root / "original"

        def swap(item, **args):
            sub.rename(original)
            try:
                sub.symlink_to(self.root, target_is_directory=True)
                self.access(item, **args)
            finally:
                sub.unlink()
                original.rename(sub)

        self.read.side_effect = self.write.side_effect = swap
        with self.assertRaises(OSError):
            selection.read(target)
        with self.assertRaises(OSError):
            selection.write(target, b"wrong", self.revision)
        self.nsdata.dataWithBytes.assert_not_called()

    def test_nonregular_symlink_binary_and_oversized_files_are_rejected(self):
        selection = self.select(self.root, folder=True)
        link = self.root / "link.py"
        link.symlink_to(self.path)
        directory = self.root / "folder.py"
        directory.mkdir()
        oversized = self.root / "big.py"
        oversized.write_bytes(b"x" * (MAX_SCRIPT_BYTES + 1))
        binary = self.root / "notes.bin"
        binary.write_bytes(b"\x00")
        for path in (directory, link, oversized, binary):
            for grant in (selection, self.select(path)):
                with self.subTest(path=path, folder=grant.folder):
                    with self.assertRaises((ValueError, OSError)):
                        grant.read(path)
                    with self.assertRaises((ValueError, OSError)):
                        grant.write(path, b"", self.revision)
        self.nsdata.dataWithBytes.assert_not_called()

    def test_presenter_background_foreground_move_and_balanced_close(self):
        selection = self.select()
        selection.read(self.path)
        add = self.coordinator.addFilePresenter
        remove = self.coordinator.removeFilePresenter
        presenter = add.call_args.args[0]
        self.assertEqual(presenter.presentedItemOperationQueue.maxConcurrentOperationCount, 1)
        scene = self.files.WhipletSceneDelegate()
        scene.sceneDidEnterBackground_(None)
        scene.sceneDidEnterBackground_(None)
        remove.assert_called_once_with(presenter)
        scene.sceneWillEnterForeground_(None)
        self.assertEqual(add.call_count, 2)
        presenter.presentedItemDidMoveToURL_(url(self.root / "new.py"))
        with self.assertRaises(ConflictError):
            selection.read(self.path)
        selection.close()
        selection.close()
        self.assertEqual(remove.call_count, 2)
        self.item.stopAccessingSecurityScopedResource.assert_called_once_with()
        with self.assertRaises(ValueError):
            selection.read(self.path)

    def test_presenter_notifies_for_directory_changes_until_detached_or_closed(self):
        selection = self.select(self.root, folder=True)
        refresh = Mock()
        selection.watch(refresh)
        selection.read(self.path)
        presenter = self.coordinator.addFilePresenter.call_args.args[0]
        item = url(self.path)
        presenter.presentedItemDidChange()
        presenter.presentedSubitemDidAppearAtURL_(item)
        presenter.presentedSubitemDidChangeAtURL_(item)
        presenter.presentedSubitemAtURL_didMoveToURL_(item, url(self.root / "new.py"))
        self.assertEqual(refresh.call_count, 4)
        refresh.assert_called_with()
        selection.watch(None)
        presenter.presentedItemDidChange()
        self.assertEqual(refresh.call_count, 4)
        selection.watch(refresh)
        presenter.presentedItemDidMoveToURL_(url(self.root / "moved"))
        selection.close()
        presenter.presentedItemDidChange()
        self.assertEqual(refresh.call_count, 5)

    def test_bookmark_round_trip_saves_only_opaque_data_and_opens_no_documents(self):
        self.assertIsNone(self.store.load())
        selection = self.select(self.root, folder=True)
        self.store.save(selection)
        create = self.item.bookmarkDataWithOptions
        self.assertEqual(create.call_args.args, (1 << 9,))
        self.assertIsNone(create.call_args.kwargs["includingResourceValuesForKeys"])
        self.assertIsNone(create.call_args.kwargs["relativeToURL"])
        self.assertEqual(self.store.path.read_bytes(), create.return_value)
        self.assertEqual(self.store.path.stat().st_mode & 0o077, 0)
        selection.close()

        self.resolve.return_value = resolved = url(self.root)
        grant = self.store.load()
        self.addCleanup(grant.close)
        self.assertTrue(grant.folder)
        self.assertEqual(grant.path, self.root)
        self.assertFalse(grant.copy_only)
        self.nsdata.dataWithBytes.assert_called_once_with(
            create.return_value, length=len(create.return_value)
        )
        self.assertEqual(self.resolve.call_args.kwargs["options"], (1 << 8) | (1 << 15))
        self.assertIsNone(self.resolve.call_args.kwargs["relativeToURL"])
        resolved.bookmarkDataWithOptions.assert_not_called()
        self.assertTrue(
            all(call.args[0].path == str(self.root) for call in self.read.call_args_list)
        )
        grant.close()
        resolved.stopAccessingSecurityScopedResource.assert_called_once_with()
        self.store.clear()
        self.store.clear()
        self.assertIsNone(self.store.load())

    def test_bookmarks_reject_document_copy_closed_and_failed_grants(self):
        for invalid in (self.select(), self.select(self.root, folder=True, copy_only=True)):
            with self.assertRaises(ValueError):
                self.store.save(invalid)
            self.item.bookmarkDataWithOptions.assert_not_called()
        grant = self.select(self.root, folder=True)
        self.item.bookmarkDataWithOptions.return_value = None
        with self.assertRaisesRegex(OSError, "remember"):
            self.store.save(grant)
        grant.close()
        with self.assertRaisesRegex(ValueError, "closed"):
            self.store.save(grant)
        self.assertIsNone(self.store.load())

    def test_stale_bookmark_renewal_is_atomic_and_releases_on_failure(self):
        self.store.save(self.select(self.root, folder=True))
        before = self.store.path.read_bytes()
        resolved = url(self.root)
        resolved.bookmarkDataWithOptions.return_value = b"renewed"

        def stale(_, *, bookmarkDataIsStale, **kwargs):
            ctypes.cast(bookmarkDataIsStale, ctypes.POINTER(ctypes.c_bool))[0] = True
            return resolved

        self.resolve.side_effect = stale
        with patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "unavailable"):
                self.store.load()
        resolved.stopAccessingSecurityScopedResource.assert_called_once_with()
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.store.path.parent.iterdir()), [self.store.path])
        grant = self.store.load()
        grant.close()
        self.assertEqual(self.store.path.read_bytes(), b"renewed")
        self.assertEqual(resolved.stopAccessingSecurityScopedResource.call_count, 2)

    def test_unavailable_or_revoked_bookmark_never_leaves_a_scope_open(self):
        self.store.save(self.select(self.root, folder=True))
        self.resolve.return_value = None
        with self.assertRaisesRegex(OSError, "unavailable"):
            self.store.load()
        for path in (self.path, self.root / "missing", self.root):
            self.resolve.return_value = resolved = url(path)
            self.read.side_effect = None  # The provider refused access.
            with self.assertRaisesRegex(OSError, "unavailable"):
                self.store.load()
            resolved.stopAccessingSecurityScopedResource.assert_called_once_with()

    def test_invalid_bookmark_files_do_not_reach_foundation(self):
        self.store.path.parent.mkdir()
        for invalid in (b"", b"x" * (1024 * 1024 + 1)):
            self.store.path.write_bytes(invalid)
            with self.assertRaises(ValueError):
                self.store.load()
        self.store.clear()
        self.store.path.symlink_to(self.path)
        with self.assertRaises(OSError):
            self.store.load()
        self.resolve.assert_not_called()

    def test_already_accessible_local_file_does_not_issue_unbalanced_stop(self):
        selection = self.select(scoped=False)
        self.assertEqual(selection.read(self.path), self.path.read_bytes())
        selection.close()
        self.item.stopAccessingSecurityScopedResource.assert_not_called()

    def test_close_defers_release_until_provider_finishes(self):
        selection = self.select()
        ready = Event()
        resume = Event()

        def slow(item, **args):
            ready.set()
            resume.wait(2)
            self.access(item, **args)

        self.read.side_effect = slow
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(selection.read, self.path)
            self.assertTrue(ready.wait(1))
            selection.close()
            self.item.stopAccessingSecurityScopedResource.assert_not_called()
            resume.set()
            self.assertEqual(future.result(timeout=2), self.path.read_bytes())
        self.item.stopAccessingSecurityScopedResource.assert_called_once_with()
