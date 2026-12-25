"""One nonblocking worker for the persistent shell and disposable file runs."""

import io
import queue
import sys
import threading
import traceback
from pathlib import Path

from ._session import Command, Session
from .workspace import validate_name

# Limit both large writes and scripts alternating single characters on each stream.
_OUTPUT_LIMIT = 128 * 1024
_CHUNK_LIMIT = 1024
_CHUNK_SIZE = 4096
_TRACEBACK_HALF = 8192


class _Output(io.TextIOBase):
    encoding = "utf-8"

    def __init__(self, kernel: "Kernel", channel: str):
        self.kernel = kernel
        self.channel = channel
        self.host = getattr(sys, channel)

    def writable(self):
        return True

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("write() argument must be a string")
        # A str subclass can run arbitrary Python on indexing or len(). Never
        # allow callbacks from student code under the UI's event queue lock.
        text = str.__str__(text)
        if threading.current_thread() is not self.kernel._worker:
            # Keep diagnostics from the UI thread out of the student's shell.
            return self.host.write(text) if self.host is not None else len(text)
        if self.closed:
            raise ValueError("I/O operation on closed file")
        self.kernel._write(self.channel, text)
        return len(text)


class _Input(io.TextIOBase):
    encoding = "utf-8"

    def __init__(self, kernel: "Kernel"):
        self.kernel = kernel
        self.pending = ""
        self.eof = False

    def readable(self):
        return True

    def readline(self, size=-1):
        if self.closed:
            raise ValueError("I/O operation on closed file")
        if not size or self.eof:
            return ""
        if not self.pending:
            reply = self.kernel._read_line()
            if reply is None:
                self.eof = True
                return ""
            self.pending = reply + "\n"
        count = self.pending.index("\n") + 1
        if size > 0:
            count = min(count, size)
        result, self.pending = self.pending[:count], self.pending[count:]
        return result

    def read(self, size=-1):
        parts = []
        while size and (part := self.readline(size)):
            parts.append(part)
            if size > 0:
                size -= len(part)
        return "".join(parts)


class Kernel:
    """One serialized worker. The UI owns calls to poll(), never the worker.

    Every accepted command ends with exactly one 'done' event. Between commands
    the shell retains its own namespace and directory. Never block waiting
    for completion because input() can require another trip through the UI.
    """

    def __init__(self, root: Path):
        self._local = root.resolve(strict=True)
        self._session = Session(self._local)
        self._state = threading.Condition()
        self._commands = queue.SimpleQueue()
        self._cancel = threading.Event()
        self._closed = False
        self._busy = False
        self._file_pending = False
        self._waiting = False
        self._reply = None
        self._events = []
        self._worker = threading.Thread(target=self._serve, name="Whiplet", daemon=True)
        self._worker.start()

    @property
    def busy(self) -> bool:
        with self._state:
            return self._busy

    def submit(self, source: str) -> None:
        """Submit one line, an empty line to end a suite, or a pasted block."""
        if not isinstance(source, str):
            raise ValueError("Expected Python source")
        self._start(Command(source))

    def run(
        self,
        filename: str,
        source: str,
        args: list[str] | None = None,
        *,
        directory: Path | None = None,
        script_path: Path | None = None,
    ) -> None:
        """Execute a snapshot in a fresh session without touching shell state.

        The controller supplies trusted absolute paths and retains any required
        access. A single file never adds its parent to the import path or cwd.
        """
        validate_name(filename)
        if directory is not None and script_path is not None:
            raise ValueError("Choose either a script directory or an individual file.")
        for path in (directory, script_path):
            if path is not None and (
                not isinstance(path, Path)
                or not path.is_absolute()
                or ".." in path.parts
                or "\0" in str(path)
            ):
                raise ValueError("Expected an absolute path.")
        if script_path is not None and script_path.name != filename:
            raise ValueError("The selected file's name does not match the script.")
        if not isinstance(source, str):
            raise ValueError("Expected Python source")
        if args is not None and (
            not isinstance(args, list) or not all(isinstance(arg, str) for arg in args)
        ):
            raise ValueError("Expected a list of argument strings")
        self._start(Command(source, filename, tuple(args or ()), directory, script_path))

    def use_project_directory(self, directory: Path) -> None:
        """Set the root for the next prompt and Reset without running any code."""
        if not directory.is_absolute() or ".." in directory.parts:
            raise ValueError("Expected an absolute project folder.")
        with self._state:
            self._require_idle()
            # Drop imported modules only on the worker, outside the UI lock.
            # Releasing the last reference can run student code.
            self._session.root = directory
            self._session.return_to_root = True

    def use_local_directory(self) -> None:
        """Return the idle shell to local storage without losing its variables."""
        self.use_project_directory(self._local)

    def reset(self) -> None:
        """Discard the current namespace, imports and unfinished input."""
        self._start(Command(None))

    def _require_idle(self):
        if self._closed:
            raise RuntimeError("The session is closed")
        if self._busy:
            raise RuntimeError("Python is busy")

    def _start(self, command):
        with self._state:
            self._require_idle()
            self._busy = True
            self._file_pending = command.filename is not None
            self._cancel.clear()
            self._remaining = _OUTPUT_LIMIT
            self._chunks = 0
            self._commands.put(command)

    def poll(self) -> list[dict]:
        """Drain all available events, in order, without waiting."""
        with self._state:
            events, self._events = self._events, []
            if not self._busy:
                self._file_pending = False
            return events

    def interrupt(self, *, continuation: bool | None = None) -> None:
        """Stop an active command or cancel a pending shell continuation.

        A UI request targets the state it observed. An untargeted interrupt
        from the host can act on either state.
        """
        with self._state:
            if self._busy:
                if continuation is not True:
                    self._cancel.set()
                    self._state.notify_all()
            elif continuation is True or (continuation is None and not self._file_pending):
                # Until the UI has drained a completed file run, a late Stop
                # still targets that file, not a suspended shell continuation.
                self._session.pending = ""
                # The UI may not have drained the completed submission yet.
                if self._events and self._events[-1].get("more"):
                    self._events[-1]["more"] = False

    def reply(self, text: str | None) -> None:
        """Supply one line to stdin. None is EOF."""
        if text is not None and not isinstance(text, str):
            raise ValueError("Expected a line of input or EOF")
        with self._state:
            if not self._waiting or self._cancel.is_set():
                raise RuntimeError("Python is not waiting for input")
            self._reply = text
            self._waiting = False
            self._state.notify_all()

    def close(self) -> None:
        """Stop accepting commands. Native calls may outlast this request."""
        with self._state:
            if self._closed:
                return
            self._closed = True
            self.interrupt()
            self._commands.put(None)
        if threading.current_thread() is not self._worker:
            self._worker.join(timeout=0.25)

    def _read_line(self):
        with self._state:
            if threading.current_thread() is not self._worker:
                raise RuntimeError("Only the Python worker can request input")
            self._waiting = True
            self._events.append({"type": "input"})
            try:
                self._state.wait_for(lambda: not self._waiting or self._cancel.is_set())
                if self._cancel.is_set():
                    raise KeyboardInterrupt
                return self._reply
            finally:
                self._waiting = False
                self._reply = None

    def _write(self, channel, text):
        if not text:
            return
        with self._state:
            if not self._busy or self._remaining < 0:
                return
            part = text[: self._remaining]
            self._remaining -= len(text)
            last = self._events[-1] if self._events else None
            if part and last and last["type"] == channel and len(last["text"]) < _CHUNK_SIZE:
                last["text"] += part
            elif part and self._chunks < _CHUNK_LIMIT:
                self._events.append({"type": channel, "text": part})
                self._chunks += 1
            else:
                self._remaining = -1
            if self._remaining < 0:
                self._events.append({"type": "stderr", "text": "\n[Output truncated]\n"})

    def _report_error(self, parts):
        # A noisy script can exhaust normal stdout/stderr before failing.
        # Reserve a separate, bounded diagnostic with both stack and message.
        head = tail = ""
        length = 0
        for part in parts:
            length += len(part)
            head += part[: _TRACEBACK_HALF - len(head)]
            tail = (tail + part[-_TRACEBACK_HALF:])[-_TRACEBACK_HALF:]
        if length > 2 * _TRACEBACK_HALF:
            text = head + "\n[Traceback truncated]\n" + tail
        else:
            text = head[: length - len(tail)] + tail
        with self._state:
            self._events.append({"type": "stderr", "text": text})

    def _execute(self, command: Command):
        # Use a short-lived frame so no file namespace is held by the worker
        # while it waits on the queue. The shell session never changes hands.
        session = self._session
        if command.filename:
            root = self._local if command.script_path else session.root
            session = Session(root, command)
        return session.execute(
            command,
            stdin=_Input(self),
            stdout=_Output(self, "stdout"),
            stderr=_Output(self, "stderr"),
            cancelled=self._cancel.is_set,
            report_error=self._report_error,
        )

    def _serve(self):
        for command in iter(self._commands.get, None):
            try:
                result = self._execute(command)
            except BaseException as exc:
                # A failure in the host adapter must never strand a busy UI.
                self._report_error(traceback.format_exception(exc))
                result = dict(ok=False, more=False, names=[], line=None)
            del command  # Release the source snapshot before waiting for more work.
            with self._state:
                # An incomplete command never enters exec(), so the trace
                # hook cannot see a Stop request made during compilation.
                if self._cancel.is_set() and result["more"]:
                    self._session.pending = ""
                    result.update(ok=False, more=False)
                    self._events.append({"type": "stderr", "text": "KeyboardInterrupt\n"})
                self._events.append({"type": "done", **result})
                self._busy = False
