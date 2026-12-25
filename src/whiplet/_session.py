"""Python semantics for one shell session or a single file execution.

This is a convenience layer around a shared interpreter, not a sandbox.
"""

import ast
import builtins
import codeop
import importlib
import keyword
import linecache
import os
import sys
import threading
import traceback
from contextlib import contextmanager
from dataclasses import dataclass
from heapq import nsmallest
from importlib.machinery import NamespaceLoader
from pathlib import Path
from types import ModuleType

# cwd, stdio and the import table are process-global, even across sessions.
_INTERPRETER = threading.Lock()
_MISSING = object()
_BRIDGE_FILE = str(Path(__file__).with_name("kernel.py"))
_HISTORY_COMMANDS = 64
_HISTORY_CHARS = 512 * 1024
_HISTORY_LINES = 16_384
_NAME_LIMIT = 120


def _help(*args):
    """Provide built-in help() even when Python starts without site.py."""
    import pydoc

    pydoc.help(*args)


def _completion_names(namespace):
    """Offer public identifiers without reading values or calling user code."""
    names = (
        name
        for name in namespace
        if type(name) is str
        and len(name) <= _NAME_LIMIT
        and not name.startswith("_")
        and name.isidentifier()
        and not keyword.iskeyword(name)
    )
    return nsmallest(100, names)


def _restore(table, key, saved):
    if saved is _MISSING:
        table.pop(key, None)
    else:
        table[key] = saved


@dataclass(frozen=True)
class Command:
    source: str | None  # None means start over
    filename: str | None = None  # None means a shell submission
    args: tuple[str, ...] = ()
    directory: Path | None = None
    script_path: Path | None = None


class Session:
    def __init__(self, root: Path, command: Command = Command(None)):
        self.root = root
        self._reset(command)

    def _reset(self, command: Command):
        self.main = ModuleType("__main__")
        self.directory = command.directory or self.root
        self.return_to_root = False
        # A shell can retain functions imported before changing folders. Keep
        # their source paths for Stop without retaining a grant or file handle.
        self._module_files = set()
        self.script = None
        self.args = command.args
        if command.filename:
            self.script = str(command.script_path or self.directory / command.filename)
            self.main.__file__ = self.script
        self.main.__builtins__ = vars(builtins).copy()
        # Embedded CPython can skip site.py, which normally defines both.
        self.main.__builtins__.update(quit=sys.exit, exit=sys.exit)
        self.main.__builtins__.setdefault("help", _help)
        self.pending = ""
        self.compiler = codeop.CommandCompiler()
        self.imports = {}
        self.sources = {}
        self.number = 0

    def _use_root(self):
        self.return_to_root = False
        self.directory = self.root
        self.imports.clear()

    def _display(self, value):
        if value is not None:
            print(repr(value))
            self.main._ = value

    @contextmanager
    def _environment(self, stdin, stdout, stderr):
        """Install the student's __main__, directory, streams and local imports."""
        cwd = os.getcwd()
        old_main = sys.modules.get("__main__", _MISSING)
        old_names = set(sys.modules)
        old_cache = {key: linecache.cache.get(key, _MISSING) for key in self.sources}
        settings = {
            "argv": [self.script or "", *self.args],
            "path": [str(self.directory), *sys.path],
            "stdin": stdin,
            "stdout": stdout,
            "stderr": stderr,
            "displayhook": self._display,
            "dont_write_bytecode": True,
        }
        original = {key: getattr(sys, key) for key in settings}
        try:
            os.chdir(self.directory)
            vars(sys).update(settings)
            sys.modules["__main__"] = self.main
            try:
                sys.modules.update(self.imports)
                importlib.invalidate_caches()
                linecache.cache.update(self.sources)
                yield
            finally:
                self._collect_imports(set(sys.modules) - old_names)
                if self.script is None:
                    # Preserve explicit chdir() in the REPL. File sessions
                    # never transfer their working directory to the shell.
                    self.directory = Path.cwd()
        finally:
            vars(sys).update(original)
            _restore(sys.modules, "__main__", old_main)
            for key, saved in old_cache.items():
                _restore(linecache.cache, key, saved)
            os.chdir(cwd)

    def _collect_imports(self, new_names):
        """Retain project modules between shell commands only."""
        # Namespace packages have no __file__ but hold references to local
        # children. Inspect their search paths before restoring sys.path or
        # removing any parents, as CPython computes these paths on demand.
        local = []
        for name in new_names:
            module = sys.modules.get(name)
            if type(module) is not ModuleType:
                continue
            attrs = vars(module)
            if type(attrs.get("__loader__")) is NamespaceLoader:
                paths = attrs.get("__path__", ())
            else:
                paths = (attrs.get("__file__"),)
            for path in paths:
                # A nested file can add its project root to sys.path. Retire
                # those imports too, even when they are outside the script's
                # immediate directory.
                if isinstance(path, str) and (
                    Path(path).is_relative_to(self.directory)
                    or Path(path).is_relative_to(self.root)
                    or path in self._module_files
                ):
                    local.append(name)
                    if not self.script:
                        self._module_files.add(path)
                    break
        self.imports = {name: sys.modules.pop(name) for name in local}

    def _compile_shell(self, source, filename):
        try:
            return self.compiler(source, filename, "single")
        except SyntaxError:
            if "\n" not in source:
                raise
        # A paste may contain several statements. Validate the entire block
        # before executing any of it, retaining __future__ and expression echo.
        code = self.compiler(source, filename, "exec")
        if code is None:
            return None
        flags = code.co_flags
        tree = compile(source, filename, "exec", flags | ast.PyCF_ONLY_AST, dont_inherit=True)
        return compile(ast.Interactive(tree.body), filename, "single", flags, dont_inherit=True)

    def _report(self, exc, running, report_error):
        line = None
        if isinstance(exc, SyntaxError) and self.script and exc.filename == self.script:
            line = exc.lineno
        if isinstance(exc, SystemExit) and exc.code in (None, 0):
            return True, None
        tb = exc.__traceback__ if running else None
        error = traceback.TracebackException(type(exc), exc, tb)
        if line and Path(self.script).parent == self.directory:
            error.filename = Path(self.script).name
        error.stack[:] = [
            frame for frame in error.stack if frame.filename not in (__file__, _BRIDGE_FILE)
        ]
        for frame in error.stack:
            if frame.filename == self.script:
                line = frame.lineno
            if Path(frame.filename).is_relative_to(self.directory):
                frame.filename = str(Path(frame.filename).relative_to(self.directory))
        report_error(error.format())
        return False, line

    def _trim_history(self):
        # A long paste of short lines consumes many more bytes as a list of
        # Python strings than as text. Bound both costs.
        commands, chars, lines = _HISTORY_COMMANDS, _HISTORY_CHARS, _HISTORY_LINES
        for label in reversed(tuple(self.sources)):
            size, _, rows, _ = self.sources[label]
            if not commands or size > chars or len(rows) > lines:
                del self.sources[label]
            else:
                commands -= 1
                chars -= size
                lines -= len(rows)

    def execute(self, command: Command, *, stdin, stdout, stderr, cancelled, report_error):
        with _INTERPRETER:
            source, filename = command.source, command.filename
            if source is None:
                self._reset(command)
                return dict(ok=True, more=False, names=[], line=None)
            if self.return_to_root:
                self._use_root()
            source, self.pending = self.pending + source, ""
            if filename:
                label = self.script
            else:
                self.number += 1
                label = f"<shell {self.number}>"
            # Tracebacks and inspect.getsource should reflect the executed
            # snapshot, even after edits. Keep only recent shell submissions.
            self.sources[label] = (len(source), None, source.splitlines(True), label)
            ok, line = True, None
            running = False
            try:
                with self._environment(stdin, stdout, stderr), self._interruptible(cancelled):
                    try:
                        if filename:
                            code = compile(source, label, "exec", dont_inherit=True)
                        else:
                            code = self._compile_shell(source, label)
                        if code is None:
                            self.pending = source + "\n"
                            del self.sources[label]
                        else:
                            running = True
                            exec(code, vars(self.main))
                    except BaseException as exc:
                        ok, line = self._report(exc, running, report_error)
            except OSError as exc:
                # A vanished project must never redirect shell writes to a
                # different folder. Leave it selected until an explicit switch.
                report_error(traceback.format_exception_only(exc))
                ok, line = False, None
            if filename:
                return dict(ok=ok, more=False, line=line, names=[])
            self._trim_history()
            return dict(
                ok=ok,
                more=bool(self.pending),
                line=line,
                names=_completion_names(vars(self.main)),
            )

    @contextmanager
    def _interruptible(self, cancelled):
        # Exception formatting may itself execute student code via __str__.
        folders = (str(self.directory) + os.sep, str(self.root) + os.sep)
        namespace = vars(self.main)

        def check(frame, event, arg):
            # Interrupt only student code. In particular don't raise in the
            # middle of a lock acquisition or while waiting on stdin.
            if event == "call" and frame.f_globals is not namespace:
                filename = frame.f_code.co_filename
                # exec(source, {}) uses a separate namespace. Only follow
                # generated frames called directly from traced student code.
                dynamic = (
                    filename == "<string>"
                    and frame.f_back is not None
                    and frame.f_back.f_trace is check
                )
                if (
                    not dynamic
                    and filename not in self._module_files
                    and not filename.startswith(folders)
                ):
                    return None
            if event in ("call", "line") and cancelled():
                raise KeyboardInterrupt
            return check

        previous = sys.gettrace()
        try:
            sys.settrace(check)
            yield
        finally:
            sys.settrace(previous)
            # The trace callback returns itself and thus closes over itself.
            # Break that cycle so an idle worker needn't wait for cyclic GC
            # to release an otherwise unreferenced file session.
            check = None
