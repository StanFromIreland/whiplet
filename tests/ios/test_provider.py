"""Exercise real Foundation file coordination in the iOS app's temporary container."""

import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from whiplet.workspace import ConflictError, decode_script

if sys.platform == "ios":
    from toga_iOS.libs import NSURL

    from whiplet.ios_access import FileSelection
    from whiplet.ios_bookmarks import FolderBookmarks
    from whiplet.ios_files import picker_types


@unittest.skipUnless(sys.platform == "ios", "Needs iOS Foundation and UniformTypeIdentifiers")
class IOSProviderTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.worker = self.enterContext(ThreadPoolExecutor(max_workers=1))

    def selection(self, path: Path, folder=False):
        url = NSURL.fileURLWithPath(str(path), isDirectory=folder)
        selection = FileSelection(url, folder=folder)
        self.addCleanup(selection.close)
        return selection

    def test_single_file_save_and_external_conflict(self):
        original = self.root / "café.py"
        original.write_bytes(b"print(1)\n")
        grant = self.selection(original)
        path = grant.path
        data = self.worker.submit(grant.read, path).result()
        self.assertEqual(data, original.read_bytes())
        revision = decode_script(path.name, data)["revision"]
        self.worker.submit(grant.write, path, b"print(2)\n", revision).result()
        self.assertEqual(original.read_bytes(), b"print(2)\n")
        with self.assertRaises(ConflictError):
            self.worker.submit(grant.write, path, b"stale", revision).result()
        grant.close()
        self.assertEqual(original.read_bytes(), b"print(2)\n")

    def test_folder_coordination_and_child_save(self):
        grant = self.selection(self.root, folder=True)
        folder = grant.path

        def create(root):
            (root / "scripts").mkdir()
            (root / "scripts" / "empty.py").touch()

        self.worker.submit(grant.coordinate, folder, create, write=True).result()
        child = folder / "scripts" / "empty.py"
        self.assertEqual(self.worker.submit(grant.read, child).result(), b"")
        revision = decode_script(child.name, b"")["revision"]
        self.worker.submit(grant.write, child, b"x = 1", revision).result()
        self.assertEqual(self.worker.submit(grant.read, child).result(), b"x = 1")
        self.worker.submit(grant.close).result()

    def test_native_picker_types_without_presenting_a_sheet(self):
        script, text = picker_types(False)
        self.assertEqual(str(script.identifier), "public.python-script")
        self.assertEqual(str(script.preferredFilenameExtension), "py")
        self.assertEqual(str(text.identifier), "public.text")
        (folder,) = picker_types(True)
        self.assertEqual(str(folder.identifier), "public.folder")

    def test_presenter_selector_dispatch_and_detach(self):
        # Exercise Rubicon's weak owner and the actual Objective-C selectors
        # synchronously, without relying on iCloud or notification timing.
        grant = self.selection(self.root, folder=True)
        self.worker.submit(grant.coordinate, grant.path, lambda _: None).result()
        changes = []
        grant.watch(lambda: changes.append(True))
        presenter = grant._presenter
        child = NSURL.fileURLWithPath(str(grant.path / "one.txt"), isDirectory=False)
        moved = NSURL.fileURLWithPath(str(grant.path / "two.txt"), isDirectory=False)
        presenter.presentedSubitemDidAppearAtURL_(child)
        presenter.presentedSubitemDidChangeAtURL_(child)
        presenter.presentedSubitemAtURL_didMoveToURL_(child, moved)
        self.assertEqual(len(changes), 3)
        grant.watch(None)
        presenter.presentedItemDidChange()
        self.assertEqual(len(changes), 3)

    def test_native_directory_bookmark_round_trip_and_text_save(self):
        store = FolderBookmarks(self.root / "Config")
        folder = self.root / "Folder"
        folder.mkdir()
        (folder / "notes.txt").write_bytes(b"before")
        grant = self.selection(folder, folder=True)
        self.worker.submit(store.save, grant).result()
        grant.close()
        restored = self.worker.submit(store.load).result()
        self.addCleanup(restored.close)
        self.assertTrue(restored.folder)
        child = restored.path / "notes.txt"
        data = self.worker.submit(restored.read, child).result()
        self.assertEqual(data, b"before")
        revision = decode_script(child.name, data)["revision"]
        self.worker.submit(restored.write, child, b"after", revision).result()
        self.assertEqual(self.worker.submit(restored.read, child).result(), b"after")
        restored.close()
        self.worker.submit(store.clear).result()
        self.assertIsNone(self.worker.submit(store.load).result())
