"""A small, explicit command surface shared by iOS and the desktop test harness."""

import builtins
import keyword
import platform
import secrets
import shlex
import textwrap
import threading
from collections.abc import Callable
from pathlib import Path

from .kernel import Kernel
from .locations import Bookmarks, External, Selection
from .preferences import Preferences
from .workspace import ConflictError, Workspace

SHELL_NAMES = sorted(
    {
        *keyword.kwlist,
        *keyword.softkwlist,
        "help",
        "exit",
        "quit",
        *(key for key in vars(builtins) if not key.startswith("_")),
    }
)


class Controller:
    def __init__(
        self,
        root: Path,
        config: Path,
        share: Callable[[Path], None] | None = None,
        pick: Callable[[bool], None] | None = None,
        *,
        bookmarks: Bookmarks | None = None,
        project: bool = False,
    ):
        self.files = Workspace(root, create=not project)
        self.bookmarks = bookmarks
        self.project_root = (self.files.root.name or "/") if project else None
        self._changed_location = None
        self.prefs = Preferences(config)
        self.share = share
        self.pick = pick
        self.external: External | None = None
        self._closed = False
        self._retiring: Selection | None = None
        self._offers: dict[str, Selection] = {}
        self._notifications = []
        self._lock = threading.Lock()
        self.kernel = Kernel(self.files.root)

    def offer(self, selection: Selection) -> None:
        """Queue a picker or Files URL even if WebKit has not started yet."""
        token = secrets.token_hex(16)
        with self._lock:
            if not self._closed:
                self._offers[token] = selection
                self._notifications.append({"type": "files", "token": token})
                return
        selection.close()

    def picker_finished(self, error: str | None = None) -> None:
        with self._lock:
            if not self._closed:
                self._notifications.append({"type": "files", "error": error})

    def _take(self, token: str):
        with self._lock:
            return self._offers.pop(token, None)

    def _switch(self, external: External | None, *, restart=False):
        with self._lock:
            if self._closed:
                raise RuntimeError("The editor closed.")
            previous = self.external
            if restart and previous and self.kernel.busy:
                # A WebKit restart may interrupt input(). Retain the old grant
                # until Python has finished using its working directory.
                self._retiring = previous.selection
                previous = None
            elif external and not external.single:
                self.kernel.use_project_directory(external.path)
            elif previous or external:
                self.kernel.use_local_directory()
            self.external = external
        if previous:
            previous.selection.close()

    def _release_idle(self):
        with self._lock:
            if self._retiring is None or self.kernel.busy:
                return
            self.kernel.use_local_directory()
            selection, self._retiring = self._retiring, None
        selection.close()

    def _changed(self, location_id: str) -> None:
        # NSFilePresenter calls back on its own queue. Coalesce bursts for
        # the next bridge exchange. Never read or write inside the callback.
        with self._lock:
            if self.external and self.external.id == location_id:
                self._changed_location = location_id

    def _forget(self, result: dict) -> None:
        if self.bookmarks:
            try:
                self.bookmarks.clear()
            except (OSError, ValueError):
                result["warning"] = "Could not forget the previous folder. It may reopen."

    def _attach(self, selection: Selection, *, restoring=False) -> dict:
        try:
            if selection.copy_only:
                raise ValueError(
                    "Files offered a copy. Use Open file or Open folder to edit the original."
                )
            if self.kernel.busy:
                raise RuntimeError(
                    "Stop the running script before opening a location in Files."
                )
            if restoring and not selection.folder:
                raise ValueError("The saved folder is no longer available.")
            location = External(selection)
            directory = location.at("")
            document = directory.read(location.path.name) if location.single else None
            files = directory.list()
            identifier = location.id
            selection.watch(lambda: self._changed(identifier))
            self._switch(location)
        except Exception:
            selection.close()
            raise

        result = {"location": location.describe(), "document": document, "files": files}
        if self.bookmarks and not restoring:
            if location.single:
                self._forget(result)
            else:
                try:
                    self.bookmarks.save(selection)
                except (OSError, ValueError):
                    result["warning"] = "Folder opened. Select it again next time."
                    self._forget(result)
        return result

    def _start_location(self) -> dict:
        # A document handed to us during launch takes priority. Do not mount
        # an unrelated project while opening the user's requested file.
        with self._lock:
            pending = any(not item.copy_only for item in self._offers.values())
        if self.bookmarks and not pending and not self.kernel.busy:
            try:
                folder = self.bookmarks.load()
                if folder is not None:
                    return self._attach(folder, restoring=True)
            except (OSError, ValueError):
                result = self._resume()
                result["warning"] = "Folder unavailable. Use Open folder to reconnect."
                self._forget(result)
                return result
        return self._resume()

    def _select(self, document: dict | None, folder: str = "", *, local=False) -> dict:
        result = {"document": document}
        if folder:
            result["folder"] = folder
        location = None if local else self.external
        if location:
            result["location"] = location.describe()
        try:
            result["files"] = (location or self.files).at(folder).list()
        except (OSError, ValueError):
            # A listing error must not make the user repeat a successful write.
            result["files"] = []
            result["warning"] = "Could not list this folder. Try Refresh."
        if location:
            return result
        name = document["name"] if document else None
        last = f"{folder}/{name}" if name and folder else name
        try:
            self.prefs.write(last, self.prefs.settings)
        except OSError:
            result["warning"] = "Could not remember the last file."
        return result

    def _resume(self, folder: str | None = None) -> dict:
        # Only a local relative path is persisted. Revalidate it like UI input.
        if folder is None:
            folder, _, name = (self.prefs.last or "").rpartition("/")
            if name:
                try:
                    document = self.files.at(folder).read(name)
                    return self._select(document, folder, local=True)
                except (OSError, ValueError):
                    pass
            folder = ""
        directory = self.files.at(folder)
        for entry in directory.list():
            if entry.get("folder") or not entry["name"].endswith(".py"):
                continue
            try:
                document = directory.read(entry["name"])
            except (OSError, ValueError):
                continue
            return self._select(document, folder, local=True)
        return self._select(None, folder, local=True)

    def _document_command(self, action: str, data: dict):
        location = self.external
        if data.get("location", "") != (location.id if location else ""):
            raise ValueError("The folder changed. Reopen this file.")
        if action in ("home", "localCopy"):
            if location and self.kernel.busy:
                raise RuntimeError("Stop the running script before closing this location.")
            if action == "localCopy":
                copy = self.files.create(data["name"], data["source"])
                result = self._select(copy, local=True)
            else:
                result = self._resume()
            self._switch(None)
            self._forget(result)
            return result

        folder = data.get("folder", "")
        directory = (location or self.files).at(folder)
        if action == "list":
            return directory.list()
        if action == "mkdir":
            directory.mkdir(data["name"])
            return None
        name = data["name"]
        if action == "open":
            return self._select(directory.read(name), folder)
        if action == "recheck":
            document = directory.read(name)
            return document if document["revision"] != data["revision"] else None
        if action == "create":
            return self._select(directory.create(name, data.get("source", "")), folder)
        if action == "save":
            saved = directory.save(name, data["source"], data["revision"])
            return {"revision": saved["revision"]}
        if action in ("share", "run"):
            script = directory.read(name)
            if script["revision"] != data["revision"]:
                raise ConflictError(f"{name} changed on disk. Save a copy or reopen it.")
            path = directory.check_file(name)
            if action == "share":
                if self.share is None:
                    raise ValueError("Sharing is available in the iOS app.")
                self.share(path)
                return None
            command = data.get("args", "")
            if not isinstance(command, str):
                raise ValueError("Script arguments must be text.")
            single = location and location.single
            self.kernel.run(
                name,
                script["source"],
                shlex.split(command),
                directory=None if single else directory.root,
                script_path=path if single else None,
            )
            return None
        if location:
            raise ValueError("Use Files to manage external files.")
        if action == "rename":
            return self._select(
                directory.rename(name, data["newName"], data["revision"]), folder
            )
        if action == "delete":
            directory.delete(name, data["revision"])
            return self._resume(folder)
        raise ValueError("Unknown file command.")

    def dispatch(self, action: str, data: dict):
        """Handle trusted UI commands. No arbitrary attribute lookup or code evaluation."""
        self._release_idle()
        match action:
            case "start":
                self.kernel.interrupt()
                self._switch(None, restart=True)
                return {
                    "busy": self.kernel.busy,
                    **self._start_location(),
                    "projectRoot": self.project_root,
                    "settings": self.prefs.settings,
                    "names": SHELL_NAMES,
                    "python": platform.python_version(),
                    "nativeShare": self.share is not None,
                    "nativeFiles": self.pick is not None,
                }
            case "pick":
                if not self.pick or type(data.get("folder")) is not bool:
                    raise ValueError("Use the iOS app to open a location in Files.")
                if self.kernel.busy:
                    raise RuntimeError("Stop the running script before opening Files.")
                self.pick(data["folder"])
            case "attach":
                selection = self._take(data["token"])
                if selection is None:
                    raise ValueError("This selection expired. Open it again in Files.")
                return self._attach(selection)
            case "dismiss":
                selection = self._take(data["token"])
                if selection:
                    selection.close()
            case "settings":
                self.prefs.write(self.prefs.last, data)
            case (
                "list"
                | "open"
                | "recheck"
                | "create"
                | "save"
                | "mkdir"
                | "delete"
                | "rename"
                | "run"
                | "share"
                | "home"
                | "localCopy"
            ):
                return self._document_command(action, data)
            case "licenses":
                assets = Path(__file__).parent / "assets"
                return "\n\n".join(
                    (assets / name).read_text("utf-8")
                    for name in ("LICENSE.txt", "native-licenses.txt", "editor-licenses.txt")
                )
            case "check":
                try:
                    compile(data["source"], data["name"], "exec", dont_inherit=True)
                except SyntaxError as exc:
                    return {"line": exc.lineno, "error": exc.msg}
                return {"line": None, "error": None}
            case "submit":
                self.kernel.submit(data["source"])
            case "selection":
                self.kernel.submit(textwrap.dedent(data["source"]).rstrip() + "\n")
            case "reply":
                self.kernel.reply(data["text"])
            case "stop":
                if "continuation" in data and type(data["continuation"]) is not bool:
                    raise ValueError("Expected a boolean continuation flag.")
                self.kernel.interrupt(continuation=data.get("continuation"))
            case "reset":
                self.kernel.reset()
            case _:
                raise ValueError("Unknown command.")
        return None

    def respond(self, requests: list[dict]) -> dict:
        replies = []
        for request in requests:
            if not isinstance(request, dict) or type(request.get("id")) is not int:
                continue
            reply = {"id": request["id"]}
            try:
                if not isinstance(request.get("data"), dict):
                    raise ValueError("Expected a command payload.")
                reply["result"] = self.dispatch(request["action"], request["data"])
            except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                reply["error"] = str(exc) or type(exc).__name__
                if isinstance(exc, (ConflictError, FileNotFoundError)):
                    reply["conflict"] = True
            replies.append(reply)
        self._release_idle()
        events = self.kernel.poll()
        with self._lock:
            events.extend(self._notifications)
            self._notifications.clear()
            if self._changed_location:
                if self.external and self._changed_location == self.external.id:
                    events.append({"type": "files", "changed": self._changed_location})
                self._changed_location = None
        return {"replies": replies, "events": events}

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            external, self.external = self.external, None
            retiring, self._retiring = self._retiring, None
            pending, self._offers = self._offers, {}
            self._notifications.clear()
        self.kernel.close()
        if external:
            external.selection.close()
        if retiring:
            retiring.close()
        for selection in pending.values():
            selection.close()
