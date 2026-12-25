"""Remember one Files directory. Run bookmark resolution and coordination on a worker."""

import os
import stat
from ctypes import byref, c_bool
from pathlib import Path
from tempfile import NamedTemporaryFile

from rubicon.objc import objc_id
from rubicon.objc.runtime import autoreleasepool
from toga_iOS.libs import NSURL, NSData

from .ios_access import FileSelection, _error

NSURLBookmarkResolutionWithoutUI = 1 << 8
NSURLBookmarkResolutionWithoutImplicitStartAccessing = 1 << 15
_MAX_BOOKMARK_BYTES = 1024 * 1024
_UNAVAILABLE = "The saved folder is unavailable. Choose it again in Files."


def _open(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


class FolderBookmarks:
    """Keep only an opaque NSURL bookmark in the private app configuration directory."""

    def __init__(self, config: Path):
        self.path = config / "folder.bookmark"

    def save(self, selection: FileSelection) -> None:
        data = selection.bookmark()
        if not data or len(data) > _MAX_BOOKMARK_BYTES:
            raise ValueError("Files could not create a bookmark for this folder.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, delete_on_close=False) as temp:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            Path(temp.name).replace(self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)

    def load(self) -> FileSelection | None:
        """Restore access to a directory, without opening any of its documents."""
        try:
            with open(self.path, "rb", opener=_open) as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError(_UNAVAILABLE)
                data = stream.read(_MAX_BOOKMARK_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise OSError(_UNAVAILABLE) from exc
        if not data or len(data) > _MAX_BOOKMARK_BYTES:
            raise ValueError(_UNAVAILABLE)

        with autoreleasepool():
            stale = c_bool()
            error = objc_id()
            # FileSelection owns the explicit start/stop pair on the resolved URL.
            url = NSURL.URLByResolvingBookmarkData(
                NSData.dataWithBytes(data, length=len(data)),
                options=(
                    NSURLBookmarkResolutionWithoutUI
                    | NSURLBookmarkResolutionWithoutImplicitStartAccessing
                ),
                relativeToURL=None,
                bookmarkDataIsStale=byref(stale),
                error=byref(error),
            )
            if url is None:
                raise _error(error, _UNAVAILABLE)
            selection = FileSelection(url, folder=True)
            try:
                # Resolving a bookmark does not guarantee directory access.
                # Both paths coordinate and verify the restored directory.
                if stale.value:
                    self.save(selection)
                else:
                    selection.coordinate(selection.path, lambda _: None)
            except BaseException as exc:
                selection.close()
                if isinstance(exc, (ValueError, OSError)):
                    raise OSError(_UNAVAILABLE) from exc
                raise
            return selection
