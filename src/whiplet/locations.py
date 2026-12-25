"""One active Files selection. The WebView never supplies absolute paths."""

import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .workspace import (
    ConflictError,
    Script,
    Workspace,
    decode_script,
    encode_source,
    folder_parts,
    validate_file_name,
)


class Selection(Protocol):
    """The native URL owns access. All provider I/O runs off the UIKit thread."""

    path: Path
    folder: bool
    copy_only: bool

    def watch(self, callback: Callable[[], None] | None) -> None: ...
    def close(self) -> None: ...
    def read(self, path: Path) -> bytes: ...
    def write(self, path: Path, data: bytes, revision: str) -> None: ...
    def coordinate(self, path: Path, operation: Callable, *, write: bool = False): ...


class Bookmarks(Protocol):
    """The native store holds a folder reference, never a project copy."""

    def load(self) -> Selection | None: ...
    def save(self, selection: Selection) -> None: ...
    def clear(self) -> None: ...


class External:
    """A picked directory tree or one file, never the picked file's parent."""

    def __init__(self, selection: Selection):
        self.selection = selection
        self.id = secrets.token_hex(16)
        self.single = not selection.folder
        self.path = selection.path
        if not self.path.is_absolute() or ".." in self.path.parts or self.path.is_symlink():
            raise ValueError("Choose a regular file or folder in Files.")
        if self.single:
            validate_file_name(self.path.name)
        else:
            self.tree = Workspace(self.path, create=False)

    def describe(self) -> dict:
        return {"id": self.id, "label": self.path.name, "single": self.single}

    def at(self, folder: str):
        if self.single and folder != "":
            raise ValueError("Open a folder in Files to browse other files.")
        return ProviderDirectory(self, folder)


class ProviderDirectory:
    def __init__(self, location: External, folder: str):
        self.location = location
        self.selection = location.selection
        self.folder = folder
        self.root = location.path.joinpath(*folder_parts(folder))

    def _directory(self, operation, *, write=False):
        if self.location.single:
            raise ValueError("Open a folder in Files to add files or folders.")
        # Validate before requesting coordination, then pin the directory anew
        # inside the accessor. A provider can move an item while we wait.
        self.location.tree.at(self.folder)

        def access(path):
            if path != self.root:
                raise ConflictError("This folder moved. Open it again in Files.")
            return operation(self.location.tree.at(self.folder))

        return self.selection.coordinate(self.root, access, write=write)

    def list(self) -> list:
        if self.location.single:
            return [{"name": self.location.path.name}]
        return self._directory(lambda directory: directory.list())

    def mkdir(self, name: str) -> None:
        self._directory(lambda directory: directory.mkdir(name), write=True)

    def create(self, name: str, source: str = "") -> Script:
        return self._directory(
            lambda directory: directory.create_exclusive(name, source), write=True
        )

    def check_file(self, name: str) -> Path:
        validate_file_name(name)
        if self.location.single:
            if name != self.location.path.name:
                raise ValueError("Only the selected file is available.")
            return self.location.path
        return self.location.tree.at(self.folder).check_file(name)

    def read(self, name: str) -> Script:
        path = self.check_file(name)
        return decode_script(name, self.selection.read(path))

    def save(self, name: str, source: str, revision: str) -> Script:
        path = self.check_file(name)
        original = self.selection.read(path)
        if decode_script(name, original)["revision"] != revision:
            raise ConflictError(f"{name} changed in Files. Save a copy or reopen it.")
        data = encode_source(source, original)
        # Recheck inside the coordinated write as another app may have edited
        # the file since the read, even if its size and timestamp are unchanged.
        self.selection.write(path, data, revision)
        return decode_script(name, data)
