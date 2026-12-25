"""File provider and bookmark doubles shared with the browser tests."""

import threading
from pathlib import Path

from whiplet.workspace import ConflictError, decode_script


class DiskSelection:
    """A test provider that grants just one file or directory tree."""

    def __init__(self, path: Path, *, copy_only=False):
        self.path = path
        self.folder = path.is_dir()
        self.closed = False
        self.copy_only = copy_only
        self.revoked = False
        self.accesses = []
        self.callback = None

    def watch(self, callback):
        self.callback = callback

    def close(self):
        if self.closed:
            raise AssertionError("Closed the grant twice")
        self.closed = True
        self.callback = None

    def coordinate(self, path, operation, *, write=False):
        if self.closed:
            raise AssertionError("Used a closed grant")
        if path != self.path and (not self.folder or not path.is_relative_to(self.path)):
            raise AssertionError("Requested access outside the grant")
        if self.revoked or (self.copy_only and write):
            raise PermissionError("Access revoked")
        self.accesses.append((path, write, threading.get_ident()))
        return operation(path)

    def read(self, path):
        return self.coordinate(path, Path.read_bytes)

    def write(self, path, data, revision):
        def save(url):
            if decode_script(url.name, url.read_bytes())["revision"] != revision:
                raise ConflictError("File changed before write")
            url.write_bytes(data)

        self.coordinate(path, save, write=True)


class MemoryBookmarks:
    """Keep only a folder reference across controller lifetimes, like a native store."""

    def __init__(self):
        self.path = None
        self.restored = []

    def load(self):
        if self.path is None:
            return None
        grant = DiskSelection(self.path)
        self.restored.append(grant)
        return grant

    def save(self, selection):
        if selection.closed or selection.copy_only or not selection.folder:
            raise AssertionError("Only an active folder can be remembered")
        self.path = selection.path

    def clear(self):
        self.path = None
