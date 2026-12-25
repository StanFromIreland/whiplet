"""UTF-8 text files and folders under one trusted workspace root.

Directory traversal uses file descriptors. Revisions detect external edits
visible at the time of the check. They cannot exclude a writer racing the
final filesystem operation. Use file coordination for external providers.
"""

import errno
import hashlib
import os
import re
import secrets
import stat
import threading
from codecs import BOM_UTF8
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

MAX_SCRIPT_BYTES = 512 * 1024
MAX_NAME_BYTES = 255
_BREAK = re.compile(rb"\r\n?|\n")
# Allow tabs, newlines and form feeds (valid in Python source).
_BINARY = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")


class Script(TypedDict):
    name: str
    source: str
    revision: str


class ScriptInfo(TypedDict):
    name: str
    size: int
    modified: float
    folder: NotRequired[bool]


class ConflictError(ValueError):
    """A user is editing an older version of the file on disk."""


def validate_file_name(name: str) -> None:
    """A visible leaf name, including extensionless files like Makefile."""
    if (
        not isinstance(name, str)
        or not name
        or name.startswith(".")
        or name.strip() != name
        or not name.isprintable()
        or any(c in name for c in "/\\:")
    ):
        raise ValueError("Use a visible name without path separators.")
    if len(name.encode()) > MAX_NAME_BYTES:
        raise ValueError("Choose a shorter name (255 UTF-8 bytes at most).")


def validate_name(name: str) -> None:
    """Only Python scripts can be run."""
    validate_file_name(name)
    if not name.endswith(".py"):
        raise ValueError("Use a filename ending in .py.")


def validate_folder_name(name: str) -> None:
    """A single visible directory name. Nested paths must use folder_parts()."""
    validate_file_name(name)


def folder_parts(folder: str) -> tuple[str, ...]:
    """Parse a root-relative folder, rejecting rather than normalizing traversal."""
    if not isinstance(folder, str):
        raise ValueError("Expected a folder path.")
    parts = tuple(folder.split("/")) if folder else ()
    for part in parts:
        validate_folder_name(part)
    return parts


def _check_text(data: bytes) -> None:
    if not isinstance(data, bytes):
        raise ValueError("Expected UTF-8 text.")
    if len(data) > MAX_SCRIPT_BYTES:
        raise ValueError("Whiplet can edit files up to 512 KiB.")
    if _BINARY.search(data):
        raise ValueError("This file contains binary data. Whiplet can only edit UTF-8 text.")


def decode_script(name: str, data: bytes) -> Script:
    """Keep revisions sensitive to BOM and line endings, even if the editor isn't."""
    validate_file_name(name)
    _check_text(data)
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Whiplet can only edit UTF-8 text files.") from None
    return {
        "name": name,
        "source": source,
        "revision": hashlib.sha256(data).hexdigest(),
    }


def encode_source(source: str, original: bytes = b"") -> bytes:
    """Restore the file's line endings after the editor's LF normalization."""
    if not isinstance(source, str):
        raise ValueError("Expected UTF-8 text.")
    try:
        data = source.encode()
    except UnicodeEncodeError:
        raise ValueError("The text contains invalid Unicode characters.") from None
    if first := _BREAK.search(original):
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        ending = first.group()
        rest = original.replace(ending, b"")
        if _BREAK.search(rest):
            # For mixed files, retain each line's terminator by position.
            endings = (m.group() for m in _BREAK.finditer(original))
            data = _BREAK.sub(lambda _: next(endings, ending), data)
        elif ending != b"\n":
            data = data.replace(b"\n", ending)
    if original.startswith(BOM_UTF8):
        data = BOM_UTF8 + data
    _check_text(data)
    return data


@dataclass(frozen=True)
class _Snapshot:
    script: Script
    data: bytes
    mode: int


def _read(directory: int, name: str) -> _Snapshot:
    validate_file_name(name)
    # O_NONBLOCK prevents a FIFO from hanging the UI.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=directory)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            raise OSError(exc.errno, "Symbolic links cannot be opened.", name) from None
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Choose a regular file.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_SCRIPT_BYTES + 1)
    finally:
        os.close(fd)
    return _Snapshot(decode_script(name, data), data, info.st_mode & 0o777)


def _checked(directory: int, name: str, revision: str) -> _Snapshot:
    snapshot = _read(directory, name)
    if revision != snapshot.script["revision"]:
        raise ConflictError(f"{name} changed on disk. Save a copy or reopen it.")
    return snapshot


@contextmanager
def _new_file(
    directory: int, data: bytes, *, target: str | None = None, mode: int | None = None
) -> Iterator[str]:
    """Stage an atomic write, or create a named file on a coordinated provider."""
    space = os.fstatvfs(directory)
    if space.f_bavail * space.f_frsize < len(data):
        raise OSError(errno.ENOSPC, "Free up some space on this device before saving.")
    name = target or f".whiplet-{secrets.token_hex(12)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW

    def still_ours(fd: int) -> bool:
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        return os.path.samestat(current, os.fstat(fd))

    with ExitStack() as stack:
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        stack.callback(os.close, fd)
        cleanup = True
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
            if mode is not None:
                os.fchmod(fd, mode)
            os.fsync(fd)
            if not still_ours(fd):
                raise ConflictError("The file changed while saving. Try again.")
            yield name
            cleanup = target is None
        finally:
            # A provider may have replaced our file while we were writing.
            if cleanup:
                with suppress(FileNotFoundError):
                    if still_ours(fd):
                        os.unlink(name, dir_fd=directory)


def _link(directory: int, source: str, target: str) -> None:
    # link() atomically fails if the destination already exists, even a symlink.
    try:
        os.link(
            source, target, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False
        )
    except FileExistsError:
        raise FileExistsError(f"{target} already exists. Choose another filename.") from None


class Workspace:
    """One view of a directory tree. All views share the same operation lock."""

    def __init__(self, root: Path, *, create: bool = True):
        self._base = Path(root).absolute()
        if create:
            self._base.mkdir(parents=True, exist_ok=True)
        self._identity = self._base.lstat()
        if stat.S_ISLNK(self._identity.st_mode):
            raise ValueError("The workspace folder cannot be a symbolic link.")
        if not stat.S_ISDIR(self._identity.st_mode):
            raise NotADirectoryError(str(self._base))
        self._parts: tuple[str, ...] = ()
        self._lock = threading.Lock()

    @property
    def root(self) -> Path:
        return self._base.joinpath(*self._parts)

    def at(self, folder: str = "") -> "Workspace":
        """Select an existing path relative to the original workspace root."""
        view = copy(self)
        view._parts = folder_parts(folder)
        with view._directory():
            return view

    @contextmanager
    def _directory(self) -> Iterator[int]:
        # Reopen every component on each operation. O_NOFOLLOW only protects
        # the last component of each individual open() call.
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with self._lock:
            fd = os.open(self._base, flags)
            try:
                if not os.path.samestat(self._identity, os.fstat(fd)):
                    raise ConflictError("The workspace folder changed. Reopen it.")
                for part in self._parts:
                    child = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = child
                yield fd
            finally:
                os.close(fd)

    def mkdir(self, name: str) -> None:
        validate_folder_name(name)
        with self._directory() as directory:
            os.mkdir(name, mode=0o700, dir_fd=directory)

    def list(self) -> list[ScriptInfo]:
        """List visible regular files without reading or downloading their contents."""
        entries: list[ScriptInfo] = []
        with self._directory() as directory, os.scandir(directory) as children:
            for child in children:
                try:
                    validate_file_name(child.name)
                    info = child.stat(follow_symlinks=False)
                except (ValueError, FileNotFoundError):
                    continue
                entry = ScriptInfo(name=child.name, size=info.st_size, modified=info.st_mtime)
                if stat.S_ISDIR(info.st_mode):
                    entry["folder"] = True
                elif not stat.S_ISREG(info.st_mode):
                    continue
                entries.append(entry)
        return sorted(
            entries, key=lambda e: (not e.get("folder"), e["name"].casefold(), e["name"])
        )

    def check_file(self, name: str) -> Path:
        """Check metadata only, for callers coordinating a subsequent open."""
        validate_file_name(name)
        with self._directory() as directory:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("Symbolic links cannot be opened.")
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Choose a regular file.")
            return self.root / name

    def read(self, name: str) -> Script:
        with self._directory() as directory:
            return _read(directory, name).script

    def read_bytes(self, name: str) -> bytes:
        """Return the validated file's exact bytes, including any UTF-8 BOM."""
        with self._directory() as directory:
            return _read(directory, name).data

    def create(self, name: str, source: str = "") -> Script:
        validate_file_name(name)
        data = encode_source(source)
        with self._directory() as directory, _new_file(directory, data) as temp:
            _link(directory, temp, name)
            return decode_script(name, data)

    def create_exclusive(self, name: str, source: str = "") -> Script:
        """Create under provider coordination on filesystems without hard links."""
        validate_file_name(name)
        data = encode_source(source)
        with self._directory() as directory, _new_file(directory, data, target=name):
            return decode_script(name, data)

    def save(self, name: str, source: str, revision: str) -> Script:
        with self._directory() as directory:
            original = _checked(directory, name, revision)
            data = encode_source(source, original.data)
            with _new_file(directory, data, mode=original.mode) as temp:
                # A provider may have delivered another edit while fsync was running.
                latest = _checked(directory, name, revision)
                if latest.mode != original.mode:
                    raise ConflictError(f"{name} permissions changed. Reopen it.")
                os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        return decode_script(name, data)

    def rename(self, name: str, new_name: str, revision: str) -> Script:
        validate_file_name(new_name)
        with self._directory() as directory:
            script = _checked(directory, name, revision).script
            if name != new_name:
                _link(directory, name, new_name)
                os.unlink(name, dir_fd=directory)
                script["name"] = new_name
            return script

    def delete(self, name: str, revision: str) -> None:
        with self._directory() as directory:
            _checked(directory, name, revision)
            os.unlink(name, dir_fd=directory)
