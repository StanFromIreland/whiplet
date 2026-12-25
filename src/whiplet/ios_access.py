"""Access a Files selection for one session. Coordinate all provider I/O on a worker."""

import logging
import os
import stat
from collections.abc import Callable
from contextlib import contextmanager
from ctypes import byref
from pathlib import Path
from threading import Lock

from rubicon.objc import (
    Block,
    NSObject,
    ObjCClass,
    ObjCInstance,
    ObjCProtocol,
    objc_id,
    objc_method,
    objc_property,
    py_from_ns,
)
from rubicon.objc.runtime import autoreleasepool
from toga_iOS.libs import NSURL, NSData

from .workspace import (
    MAX_SCRIPT_BYTES,
    ConflictError,
    Workspace,
    decode_script,
    validate_file_name,
)

NSFileCoordinator = ObjCClass("NSFileCoordinator")
NSOperationQueue = ObjCClass("NSOperationQueue")
NSDataWritingAtomic = 1
NSURLBookmarkCreationMinimalBookmark = 1 << 9


class WhipletFilePresenter(NSObject, protocols=[ObjCProtocol("NSFilePresenter")]):
    presentedItemURL = objc_property()
    presentedItemOperationQueue = objc_property()
    owner = objc_property(object, weak=True)
    moved = objc_property(bool)

    @objc_method
    def presentedItemDidChange(self) -> None:
        owner = self.owner
        if owner is not None:
            owner._notify()

    @objc_method
    def presentedItemDidMoveToURL_(self, url) -> None:
        # Never silently start editing an unrelated item at the previous location.
        self.moved = True
        self.presentedItemURL = url
        self.presentedItemDidChange()

    @objc_method
    def presentedSubitemDidAppearAtURL_(self, url) -> None:
        self.presentedItemDidChange()

    @objc_method
    def presentedSubitemDidChangeAtURL_(self, url) -> None:
        self.presentedItemDidChange()

    @objc_method
    def presentedSubitemAtURL_didMoveToURL_(self, old_url, new_url) -> None:
        self.presentedItemDidChange()


# Suspended apps must not leave file presenters registered. Never hold this
# lock while waiting for an iCloud download or invoking a caller's operation.
_lock = Lock()
_foreground = True
_presenters = set()


def foreground(active: bool) -> None:
    global _foreground
    with _lock:
        if active == _foreground:
            return
        _foreground = active
        for presenter in _presenters:
            if active:
                NSFileCoordinator.addFilePresenter(presenter)
            else:
                NSFileCoordinator.removeFilePresenter(presenter)


def _error(error, fallback: str) -> OSError:
    native = ObjCInstance(error)
    return OSError(str(native.localizedDescription) if native is not None else fallback)


def _coordinate(url, presenter, operation, write):
    # A coordinator belongs to one thread. Use the accessor's URL, which may
    # differ from the requested URL. Python exceptions must not escape a C block.
    coordinator = NSFileCoordinator.alloc().initWithFilePresenter(presenter)
    coordinate = (
        coordinator.coordinateWritingItemAtURL
        if write
        else coordinator.coordinateReadingItemAtURL
    )
    result = []
    failure = None

    def access(pointer):
        nonlocal failure
        try:
            if presenter.moved:
                raise ConflictError("This item moved. Reopen it in Files.")
            result.append(operation(ObjCInstance(pointer)))
        except BaseException as exc:
            failure = exc

    error = objc_id()
    coordinate(url, options=0, error=byref(error), byAccessor=Block(access, None, objc_id))
    if failure is not None:
        raise failure
    if not result or error.value:
        raise _error(error, "Files could not provide this item. Open it again.")
    return result[0]


def _read_file(url) -> bytes:
    # A single file grant does not imply access to its parent directory.
    fd = os.open(str(url.path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Choose a regular file.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(MAX_SCRIPT_BYTES + 1)
    finally:
        os.close(fd)


class FileSelection:
    """Retain the original NSURL and balance its scope after the final user releases it."""

    def __init__(self, url, *, folder: bool, copy_only: bool = False):
        self.path = Path(str(url.path))
        if str(url.scheme) != "file" or not self.path.is_absolute() or ".." in self.path.parts:
            raise ValueError("Choose a local or provider-backed item in Files.")
        if not folder:
            validate_file_name(self.path.name)
        self.folder = folder
        self.copy_only = copy_only
        self._url = url
        self._tree = None
        self._presenter = None
        self._changed = None
        self._users = 0
        self._closed = False
        # Sandbox URLs may already be readable without an additional grant.
        self._scoped = url.startAccessingSecurityScopedResource()

    def watch(self, callback: Callable[[], None] | None) -> None:
        """Receive changes on the presenter queue after the first coordinated access."""
        with _lock:
            if not self._closed:
                self._changed = callback

    def _notify(self):
        # Never perform file I/O or wait for the UI on the presenter queue.
        callback = self._changed
        if callback is not None:
            try:
                callback()
            except Exception:
                logging.getLogger(__name__).exception("Could not notify the Files view")

    def _release(self):
        if self._closed and not self._users and self._scoped:
            self._scoped = False
            self._url.stopAccessingSecurityScopedResource()

    def close(self) -> None:
        """May be called from either thread, even while a provider is responding."""
        with autoreleasepool(), _lock:
            if self._closed:
                return
            self._closed = True
            self._changed = None
            try:
                if self._presenter is not None:
                    _presenters.remove(self._presenter)
                    if _foreground:
                        NSFileCoordinator.removeFilePresenter(self._presenter)
            finally:
                self._release()

    @contextmanager
    def _access(self):
        with _lock:
            if self._closed:
                raise ValueError("This selection has closed. Open it again in Files.")
            if self._presenter is None:
                presenter = WhipletFilePresenter.alloc().init()
                presenter.owner = self
                presenter.presentedItemURL = self._url
                queue = NSOperationQueue.alloc().init()
                queue.maxConcurrentOperationCount = 1
                presenter.presentedItemOperationQueue = queue
                if _foreground:
                    NSFileCoordinator.addFilePresenter(presenter)
                _presenters.add(presenter)
                self._presenter = presenter
            self._users += 1
        try:
            yield self._presenter
        finally:
            with _lock:
                self._users -= 1
                self._release()

    def _directory(self, path: Path):
        # Called on the worker. Pin the granted root and reopen each child with
        # O_NOFOLLOW, including after any wait for a file provider.
        if self._tree is None:
            self._tree = Workspace(self.path, create=False)
        relative = path.relative_to(self.path)
        return self._tree.at("/".join(relative.parts))

    def _perform(self, path: Path, operation, *, write=False, directory=False):
        if write and self.copy_only:
            raise PermissionError("This item was shared as a copy. Save a local copy instead.")
        if path != self.path and (not self.folder or not path.is_relative_to(self.path)):
            raise ValueError("Choose an item inside the selected folder.")
        if ".." in path.parts:
            raise ValueError("Invalid path in Files.")
        with autoreleasepool(), self._access() as presenter:
            parent = path if directory else path.parent
            before = self._directory(parent).root.lstat() if self.folder else None
            if path.is_symlink():
                raise ValueError("Choose an item that is not a symbolic link.")

            def checked(actual):
                if str(actual.scheme) != "file" or Path(str(actual.path)) != path:
                    raise ConflictError("Files moved this item. Open it again.")
                if before is not None:
                    after = self._directory(parent).root.lstat()
                    if not os.path.samestat(before, after):
                        raise ConflictError("This folder changed. Open it again in Files.")
                return operation(actual)

            url = (
                self._url
                if path == self.path
                else NSURL.fileURLWithPath(str(path), isDirectory=directory)
            )
            return _coordinate(url, presenter, checked, write)

    def coordinate[T](self, path: Path, operation: Callable[[Path], T], *, write=False) -> T:
        if not self.folder:
            raise ValueError("Open a folder in Files first.")
        return self._perform(
            path, lambda url: operation(Path(str(url.path))), write=write, directory=True
        )

    def bookmark(self) -> bytes:
        """Request a minimal bookmark from the originally granted, scoped directory URL."""
        if not self.folder or self.copy_only:
            raise ValueError("Choose a folder in Files to remember it.")

        def create(_):
            error = objc_id()
            data = self._url.bookmarkDataWithOptions(
                NSURLBookmarkCreationMinimalBookmark,
                includingResourceValuesForKeys=None,
                relativeToURL=None,
                error=byref(error),
            )
            if data is None:
                raise _error(error, "Could not remember this folder. Open it again in Files.")
            return py_from_ns(data)

        return self.coordinate(self.path, create)

    def _read(self, url) -> bytes:
        if self.folder:
            path = Path(str(url.path))
            return self._directory(path.parent).read_bytes(path.name)
        return _read_file(url)

    def read(self, path: Path) -> bytes:
        validate_file_name(path.name)
        data = self._perform(path, self._read)
        if not self.folder:
            # Folder reads already check the size and encoding via Workspace.
            decode_script(path.name, data)
        return data

    def write(self, path: Path, data: bytes, revision: str) -> None:
        decode_script(path.name, data)

        def save(url):
            if decode_script(path.name, self._read(url))["revision"] != revision:
                raise ConflictError(f"{path.name} changed in Files. Save a copy or reopen it.")
            # NSData can publish an atomic save with just this document grant.
            error = objc_id()
            payload = NSData.dataWithBytes(data, length=len(data))
            if not payload.writeToURL(url, options=NSDataWritingAtomic, error=byref(error)):
                raise _error(error, "Could not save this file in Files.")

        self._perform(path, save, write=True)
