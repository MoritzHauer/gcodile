"""gcodile host kit: run the gcodile engine from a host application's add-on (protocol v3).

One file, Python 3.8 or later, standard library only. Copy it into your add-on (Inkscape, FreeCAD, Blender, ...)
next to your own code; do not install it. It never imports gcodile: the engine always runs as its own process.
Contract: docs/architecture/target/protocol-v3.md and adapters.md ("The shared adapter contract"); guide for add-on
authors: docs/hostkit.md.

    import gcodile_host as gh

    engine = gh.find_engine()                         # $GCODILE, gcodile.conf, PATH (or python=... for -m gcodile)
    info = engine.hello({"name": "my-addon", "version": "1.0"})
    try:
        res = engine.call("job.package", job, out_dir="/path/out", on_progress=print, cancel=flag)
    except gh.Refused as e:
        show(e.findings)                              # the design cannot be made; nothing of it is left to run
    except gh.Cancelled:
        pass                                          # nothing was made

    with engine.session() as s:                       # one process for many requests (`gcodile engine serve`)
        s.hello({"name": "my-addon", "version": "1.0"})
        req = s.request("job.plan", job, on_progress=print)
        req.cancel()                                  # `$/cancel`; req.result() raises Cancelled

Process handling, once for every host and system:
- the engine runs without a shell and without a console window (Windows), in its own process group (POSIX) or in a
  Job Object that ends its children with it (Windows), with UTF-8 for its pipes;
- its output is read on reader threads, never with `select` on pipes (which Windows does not have);
- cancel is cooperative first (closing stdin in one-shot mode, `$/cancel` in a session); only after a grace period
  is the engine ended by force, with every process it started;
- after a forced end or a crash during `job.package` (`pair.package`), the kit calls `job.clear` (`pair.clear`) with
  the same out_dir, so the engine decides which files were that job's and none of them is left to run by mistake.

Callbacks (`on_progress`) run on a reader thread: hand the data to your GUI thread the way your toolkit wants.
"""
from __future__ import annotations

import contextlib
import ctypes
import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict

__all__ = [
    "PROTOCOL", "BadRequest", "Cancel", "Cancelled", "Ended", "Engine", "EngineFault", "EngineNotFound",
    "GcodileError", "Incompatible", "Refused", "Request", "Session", "find_engine", "findings_by_shape", "supports",
]

KIT_VERSION = "1"
PROTOCOL = 3                # the protocol version this kit speaks
GRACE = 5.0                 # s: how long a cancelled engine gets to stop by itself before it is ended by force
DRAIN = 5.0                 # s: how long the pipes may stay open after the engine ended (a child left behind)
HELLO_TIMEOUT = 60.0        # s: hello and clear calls; a first start of a cold Python install can take a while
PROGRESS_PREFIX = "gcodile-progress "   # a progress line on the stderr of `engine call`
PACKAGE_CLEAR = {"job.package": "job.clear", "pair.package": "pair.clear"}

# JSON-RPC error codes and `engine call` exit codes (protocol-v3.md "Error model")
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND = -32700, -32600, -32601
INVALID_PARAMS, INTERNAL_ERROR, REQUEST_CANCELLED = -32602, -32603, -32800
EXIT_OK, EXIT_REFUSED, EXIT_BAD_REQUEST, EXIT_FAULT, EXIT_CANCELLED = 0, 1, 2, 3, 4

# Windows process creation flags and Job Object values (winbase.h, winnt.h); plain numbers, so this file imports on
# every system and the Windows paths can be tested anywhere
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

Progress = Callable[[Dict[str, Any]], None]


# ---------------------------------------------------------------- errors

class GcodileError(Exception):
    """Every error this kit raises."""


class EngineNotFound(GcodileError):
    """No gcodile engine could be found or started."""


class Incompatible(GcodileError):
    """The engine and this add-on share no protocol version: one of them must be updated."""


class Refused(GcodileError):
    """The design cannot be made safely. `result` is the engine's full answer, `findings` say why (each may carry the
    host's `shape_id`). A refused `job.package` leaves only its result and failure previews."""

    def __init__(self, result: dict):
        self.result = result
        self.findings = list(result.get("findings") or [])
        errors = [f.get("text", "") for f in self.findings if f.get("severity") == "error"]
        super().__init__("; ".join(errors) or "refused")


class BadRequest(GcodileError):
    """Not a valid v3 message for this engine (schema, version, unknown method): usually gcodile or the add-on needs
    an update. `code` is the JSON-RPC error code."""

    def __init__(self, message: str, code: int = INVALID_PARAMS, findings: list | None = None):
        super().__init__(message)
        self.code = code
        self.findings = list(findings or [])


class _Cleared:
    """What the kit's `job.clear` / `pair.clear` after a forced end or a crash came to."""

    cleared: dict | None = None              # its answer (`removed` names the files), when it ran
    clear_error: BaseException | None = None  # why it failed, when it did


class EngineFault(GcodileError, _Cleared):
    """A gcodile bug. `trace_id` and `log` (the file with the traceback) belong in the bug report."""

    def __init__(self, message: str, trace_id: str = "", log: str = ""):
        super().__init__(message)
        self.trace_id = trace_id
        self.log = log


class Cancelled(GcodileError):
    """The host cancelled and the engine stopped by itself; nothing of the job was made. `timed_out`: the cancel came
    from the call's timeout."""

    def __init__(self, message: str = "cancelled", timed_out: bool = False):
        super().__init__(message)
        self.timed_out = timed_out


class Ended(GcodileError, _Cleared):
    """The engine process ended without an answer: ended by force after a cancel (`forced`), or it crashed.
    `returncode` and the tail of its error output (`stderr`) say how."""

    def __init__(self, message: str, returncode: int | None = None, stderr: str = "", forced: bool = False,
                 timed_out: bool = False):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr
        self.forced = forced
        self.timed_out = timed_out


# ---------------------------------------------------------------- cancel

class Cancel:
    """A cancel flag for one call, set from any thread (a Cancel button). `cancel()` asks the engine to stop by
    itself and ends it by force after the grace period; `kill()` ends it by force now."""

    def __init__(self) -> None:
        self._asked = threading.Event()
        self._forced = threading.Event()

    def cancel(self) -> None:
        self._asked.set()

    def kill(self) -> None:
        self._forced.set()
        self._asked.set()

    @property
    def cancelled(self) -> bool:
        return self._asked.is_set()

    @property
    def forced(self) -> bool:
        return self._forced.is_set()


# ---------------------------------------------------------------- results

def findings_by_shape(result: dict) -> dict[str | None, list[dict]]:
    """The findings of a result (or of a Refused's `result`) per `shape_id`; those of the whole job under None."""
    out: dict[str | None, list[dict]] = {}
    for f in result.get("findings") or []:
        out.setdefault(f.get("shape_id"), []).append(f)
    return out


def supports(info: dict, document: str, version: int) -> bool:
    """Whether the engine of this `engine.hello` answer reads `document` ("job", "pair", "settings") `version`.
    Write the lowest version that holds your content."""
    docs = info.get("documents")
    if isinstance(docs, dict):
        return version in (docs.get(document) or [])
    return document == "job" and version in (info.get("reads") or [])   # an engine from before protocol v3


# ---------------------------------------------------------------- processes

def _windows() -> bool:
    return os.name == "nt"


def _spawn_options(windows: bool | None = None) -> dict:
    """Popen options: its own process group (POSIX) or a new process group without a console window (Windows)."""
    if windows if windows is not None else _windows():
        return {"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW}
    return {"start_new_session": True}


class _JobObject:
    """A Windows Job Object that ends every process in it when it is terminated or its last handle closes (also when
    the host dies). `kernel32` is for tests; by default the real one."""

    def __init__(self, kernel32: Any = None):
        self.k = kernel32 if kernel32 is not None else _kernel32()
        self.handle = self.k.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("CreateJobObjectW failed")
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.k.SetInformationJobObject(self.handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                                              ctypes.byref(info), ctypes.sizeof(info)):
            self.close()
            raise OSError("SetInformationJobObject failed")

    def assign(self, process_handle: int) -> None:
        if not self.k.AssignProcessToJobObject(self.handle, process_handle):
            raise OSError("AssignProcessToJobObject failed")

    def terminate(self) -> None:
        if self.handle:
            self.k.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            self.k.CloseHandle(self.handle)
            self.handle = None


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                      "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimitInformation), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle, dword, boolean, ptr = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = handle, [ptr, ctypes.c_wchar_p]
    k.SetInformationJobObject.restype = boolean
    k.SetInformationJobObject.argtypes = [handle, ctypes.c_int, ptr, dword]
    k.AssignProcessToJobObject.restype, k.AssignProcessToJobObject.argtypes = boolean, [handle, handle]
    k.TerminateJobObject.restype, k.TerminateJobObject.argtypes = boolean, [handle, ctypes.c_uint]
    k.CloseHandle.restype, k.CloseHandle.argtypes = boolean, [handle]
    return k


class _Process:
    """The engine process: started without a shell, its pipes binary, read on threads; `end()` ends it and its
    children by force."""

    def __init__(self, cmd: list[str], env: dict[str, str], cwd: str | None, windows: bool | None = None,
                 popen: Callable[..., Any] = subprocess.Popen, job_object: Callable[[], Any] = _JobObject):
        self.windows = _windows() if windows is None else windows
        try:
            self.proc = popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                              cwd=cwd, bufsize=0, close_fds=True, **_spawn_options(self.windows))
        except OSError as e:
            raise EngineNotFound(f"cannot start the gcodile engine {cmd[0]!r}: {e}") from e
        self.job = None
        self.job_lock = threading.Lock()   # `end` (the caller's thread) and `reap` (the waiter) both touch `job`
        if self.windows:   # the engine may start a worker pool only later, so assigning after the start is in time
            try:
                self.job = job_object()
                self.job.assign(int(self.proc._handle))
            except (OSError, AttributeError, ValueError):
                if self.job is not None:
                    self.job.close()
                self.job = None   # nested jobs are refused before Windows 8: then only the engine itself is ended
        self.forced = False
        self.stderr_tail: list[str] = []

    def close_stdin(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            if self.proc.stdin is not None:
                self.proc.stdin.close()

    def end(self) -> None:
        """End the engine and every process it started, now."""
        self.forced = True
        self._end_tree()

    def _end_tree(self) -> None:
        if self.windows:
            with self.job_lock:
                if self.job is not None:
                    self.job.terminate()
                    return
            with contextlib.suppress(OSError):
                self.proc.kill()
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)   # its own session: pgid == pid
            except OSError:
                with contextlib.suppress(OSError):
                    self.proc.kill()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def reap(self, readers: list[threading.Thread]) -> int:
        """Wait for the engine to end and for the readers to reach the end of its pipes, then close everything.
        A child the engine left behind (a crash) would keep the pipes open: it is ended after a few seconds."""
        code = int(self.proc.wait())
        with self.job_lock:
            if self.job is not None:
                self.job.close()   # kill-on-close: what the engine left behind ends here (Windows)
                self.job = None
        for t in readers:
            t.join(DRAIN)
            if t.is_alive():
                if not self.windows:
                    self._end_tree()   # the group outlives its leader while a member runs, so its id is still ours
                t.join(DRAIN)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        return code

    def keep_stderr(self, line: str) -> None:
        self.stderr_tail.append(line)
        del self.stderr_tail[:-40]

    @property
    def stderr(self) -> str:
        return "\n".join(self.stderr_tail)


def _thread(target: Callable[..., None], *args: Any, name: str) -> threading.Thread:
    t = threading.Thread(target=target, args=args, name=name, daemon=True)
    t.start()
    return t


def _tell(on_progress: Progress | None, data: Any) -> None:
    if on_progress is not None and isinstance(data, dict):
        # a broken callback must not stop the reader: the engine would block on a full pipe
        with contextlib.suppress(Exception):
            on_progress(data)


# ---------------------------------------------------------------- finding the engine

def _engine_env(env: dict[str, str] | None) -> dict[str, str]:
    """The engine's environment. By default the host's without PYTHONPATH: a host's PYTHONPATH (Inkscape's holds its
    extensions folder) can shadow the engine's own packages. UTF-8 for the engine's pipes either way."""
    base = dict(env) if env is not None else {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    base.setdefault("PYTHONIOENCODING", "utf-8")
    base.setdefault("PYTHONUTF8", "1")
    return base


def _conf_path(conf: str | None) -> str | None:
    if conf is not None:
        return conf
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "gcodile.conf")
    except NameError:
        return None


def _read_conf(path: str | None) -> str | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip() and not line.lstrip().startswith("#"):
                    return line.strip()
    except OSError:
        return None
    return None


def find_engine(path: str | None = None, python: str | None = None, conf: str | None = None,
                env: dict[str, str] | None = None, cwd: str | None = None) -> Engine:
    """The gcodile engine, looked for in this order (ADR 0002's order, plus a Python fallback):
    1. `path`, the add-on's own setting;
    2. the environment variable GCODILE;
    3. the first line of `conf` (default: `gcodile.conf` next to this file, written by an install script);
    4. `gcodile` on the PATH;
    5. `python -m gcodile` with the interpreter `python` (one that has gcodile installed).
    `env`: the engine's whole environment (default: the host's without PYTHONPATH). Raises EngineNotFound."""
    looked = []
    for where, prog in (("the add-on setting", path), ("$GCODILE", os.environ.get("GCODILE")),
                        ("gcodile.conf", _read_conf(_conf_path(conf)))):
        if prog:
            found = shutil.which(prog) or (prog if os.path.isfile(prog) else None)
            if found is None:
                raise EngineNotFound(f"the gcodile engine from {where} does not exist: {prog}")
            return Engine([found], env=env, cwd=cwd)
        looked.append(where)
    found = shutil.which("gcodile")
    if found:
        return Engine([found], env=env, cwd=cwd)
    looked.append("gcodile on the PATH")
    if python:
        return Engine([python, "-m", "gcodile"], env=env, cwd=cwd)
    raise EngineNotFound("gcodile was not found (looked at " + ", ".join(looked) + "). Install gcodile, or set "
                         "GCODILE to the gcodile program.")


# ---------------------------------------------------------------- the engine

class Engine:
    """One gcodile engine program. `command` is how to start it, e.g. ["/usr/bin/gcodile"] or
    [python, "-m", "gcodile"]; the kit adds `engine call ...` or `engine serve`."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None,
                 grace: float = GRACE):
        self.command = list(command)
        self.env = _engine_env(env)
        self.cwd = cwd
        self.grace = grace
        self.info: dict | None = None   # the last hello answer

    # ------------------------------------------------------------ hello

    def hello(self, client: dict | None = None, protocols: list[int] | None = None,
              timeout: float = HELLO_TIMEOUT) -> dict:
        """`engine.hello`: the engine's versions and capabilities. Raises Incompatible when the engine is too old for
        this add-on or speaks no protocol version it does."""
        params = _hello_params(client, protocols)
        try:
            info = self.call("engine.hello", params, timeout=timeout)
        except BadRequest as e:
            if e.code == METHOD_NOT_FOUND:
                raise Incompatible(_too_old("it has no engine.hello")) from e
            raise Incompatible(f"{e} Update gcodile or this add-on.") from e
        except Ended as e:   # an engine from before protocol v3 has no `engine call`
            raise Incompatible(_too_old(f"it does not know `engine call` ({_last(e.stderr) or e})")) from e
        self.info = _checked_hello(info, params["protocols"])
        return self.info

    # ------------------------------------------------------------ one-shot

    def call(self, method: str, params: dict | None = None, out_dir: str | None = None,
             on_progress: Progress | None = None, cancel: Cancel | None = None,
             timeout: float | None = None, grace: float | None = None) -> dict:
        """Run one request as `gcodile engine call` and return its result.

        `out_dir`: where a method that writes files writes them. `on_progress(dict)` gets each progress step
        (`step`, `cutter`, `seconds`, `fraction`?), on a reader thread. `cancel`: a Cancel to stop the call from
        another thread. `timeout` (s): then the call is cancelled as by `cancel.cancel()`. `grace` (s): how long a
        cancelled engine gets before it is ended by force (default: the engine's).

        Raises Refused (with the result), BadRequest, EngineFault, Cancelled or Ended. After Ended or EngineFault in
        `job.package` / `pair.package`, the kit has already called `job.clear` / `pair.clear` on `out_dir`."""
        try:
            return self._call_once(method, params, out_dir, on_progress, cancel, timeout, grace)
        except (Ended, EngineFault) as e:
            if method in PACKAGE_CLEAR and out_dir is not None:
                self._clear_after(e, PACKAGE_CLEAR[method], params, out_dir)
            raise

    def _call_once(self, method: str, params: dict | None, out_dir: str | None,
                   on_progress: Progress | None, cancel: Cancel | None, timeout: float | None,
                   grace: float | None) -> dict:
        fd, params_file = tempfile.mkstemp(prefix="gcodile-params-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(params if params is not None else {}, f, ensure_ascii=True, allow_nan=False)
            cmd = [*self.command, "engine", "call", method, "--params", params_file]
            if out_dir is not None:
                cmd += ["--out", os.path.abspath(out_dir)]
            proc = _Process(cmd, self.env, self.cwd)
            out: list[bytes] = []
            readers = [_thread(lambda: out.append(proc.proc.stdout.read()), name="gcodile-stdout"),
                       _thread(_read_progress, proc, on_progress, name="gcodile-stderr")]
            try:
                timed_out = self._watch(proc, cancel, timeout, self.grace if grace is None else grace)
            except BaseException:   # interrupted (KeyboardInterrupt, the add-on's own error): never leave it running
                proc.end()
                proc.reap(readers)
                raise
            code = proc.reap(readers)
        finally:
            with contextlib.suppress(OSError):
                os.remove(params_file)
        return _one_shot_answer(method, code, b"".join(out).decode("utf-8", "replace"), proc, timed_out)

    def _watch(self, proc: _Process, cancel: Cancel | None, timeout: float | None, grace: float) -> bool:
        """Wait for the engine; on a cancel (or the timeout) close its stdin, and end it by force after `grace`
        seconds or at once on `cancel.kill()`. True when the timeout was what cancelled it."""
        deadline = None if timeout is None else time.monotonic() + timeout
        stop_by: float | None = None
        timed_out = False
        while proc.alive():
            now = time.monotonic()
            if stop_by is None:
                if deadline is not None and now >= deadline:
                    timed_out = True
                if timed_out or (cancel is not None and cancel.cancelled):
                    proc.close_stdin()   # cooperative: the engine sees EOF and stops at its next check
                    stop_by = now + grace
            if (stop_by is not None and now >= stop_by) or (cancel is not None and cancel.forced):
                proc.end()
                break
            time.sleep(0.02)
        return timed_out

    def _clear_after(self, error: Any, clear: str, params: dict | None, out_dir: str) -> None:
        try:
            error.cleared = self._call_once(clear, params if clear == "job.clear" else {}, out_dir, None, None,
                                            HELLO_TIMEOUT, None)
        except GcodileError as e:
            error.clear_error = e

    # ------------------------------------------------------------ session

    def session(self, out_dir: str | None = None) -> Session:
        """A `gcodile engine serve` session (start it with `with engine.session() as s:`)."""
        return Session(self, out_dir)


def _hello_params(client: dict | None, protocols: list[int] | None) -> dict:
    client = dict(client or {})
    client.setdefault("name", "gcodile-host-kit")
    client.setdefault("kit", KIT_VERSION)
    return {"client": client, "protocols": list(protocols or [PROTOCOL])}


def _checked_hello(info: dict, wanted: list[int]) -> dict:
    common = [p for p in info.get("protocols") or [] if p in wanted]
    if info.get("protocol") != "gcodile" or not common:
        raise Incompatible(f"the engine speaks protocol {info.get('protocols')}, this add-on {wanted}. Update gcodile "
                           "or this add-on.")
    return info


def _too_old(why: str) -> str:
    return f"This gcodile is too old for this add-on ({why}): update gcodile and try again."


def _last(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1].strip() if lines else ""


def _read_progress(proc: _Process, on_progress: Progress | None) -> None:
    for raw in iter(proc.proc.stderr.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line.startswith(PROGRESS_PREFIX):
            try:
                data = json.loads(line[len(PROGRESS_PREFIX):])
            except ValueError:
                continue
            _tell(on_progress, data)
        elif line.strip():
            proc.keep_stderr(line)


def _one_shot_answer(method: str, code: int, stdout: str, proc: _Process, timed_out: bool) -> dict:
    if proc.forced:
        raise Ended(f"{method}: the engine was ended by force", code, proc.stderr, forced=True, timed_out=timed_out)
    try:
        answer = json.loads(stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        answer = None
    if not isinstance(answer, dict) or code not in (EXIT_OK, EXIT_REFUSED, EXIT_BAD_REQUEST, EXIT_FAULT,
                                                    EXIT_CANCELLED):
        raise Ended(f"{method}: the engine ended without an answer (exit code {code})"
                    + (f": {_last(proc.stderr)}" if proc.stderr else ""), code, proc.stderr, timed_out=timed_out)
    if "error" in answer:
        _raise_error(answer["error"], timed_out)
    if code == EXIT_REFUSED or answer.get("ok") is False:
        raise Refused(answer)
    return answer


def _raise_error(err: Any, timed_out: bool = False) -> None:
    raise _error_of(err, timed_out)


def _error_of(err: Any, timed_out: bool = False) -> GcodileError:
    """The kit's exception for a JSON-RPC error object."""
    err = err if isinstance(err, dict) else {}
    code, message = err.get("code"), str(err.get("message") or "error")
    data = err.get("data") if isinstance(err.get("data"), dict) else {}
    if code == REQUEST_CANCELLED:
        return Cancelled(message, timed_out=timed_out)
    if code == INTERNAL_ERROR:
        return EngineFault(message, str(data.get("trace_id") or ""), str(data.get("log") or ""))
    return BadRequest(message, code if isinstance(code, int) else INVALID_PARAMS, data.get("findings"))


# ---------------------------------------------------------------- session

class Request:
    """One request in a Session. `result()` waits for it and returns its result or raises as `Engine.call` does."""

    def __init__(self, session: Session, rid: int, method: str, params: dict | None, out_dir: str | None,
                 on_progress: Progress | None):
        self.session, self.id, self.method, self.params = session, rid, method, params
        self.out_dir, self.on_progress = out_dir, on_progress
        self._done = threading.Event()
        self._answer: dict | None = None
        self._error: GcodileError | None = None
        self.timed_out = False

    def done(self) -> bool:
        return self._done.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def cancel(self) -> None:
        """Ask the engine to stop this request (`$/cancel`); `result()` then raises Cancelled."""
        self.session.cancel(self.id)

    def result(self, timeout: float | None = None) -> dict:
        if not self._done.wait(timeout):
            raise TimeoutError(f"{self.method}: no answer within {timeout} s")
        if self._error is not None:
            raise self._error
        answer = self._answer or {}
        if "error" in answer:
            _raise_error(answer["error"], self.timed_out)
        res = answer.get("result")
        if not isinstance(res, dict):
            raise EngineFault(f"{self.method}: the engine answered no result object")
        if res.get("ok") is False:
            raise Refused(res)
        return res

    def _finish(self, answer: dict | None = None, error: GcodileError | None = None) -> None:
        if not self._done.is_set():
            self._answer, self._error = answer, error
            self._done.set()


class Session:
    """A `gcodile engine serve` process: many requests on one engine, answered in any order, with `$/progress` and
    `$/cancel`. `close()` (or leaving the `with` block) ends it: EOF on its stdin, which cancels running requests,
    then a forced end after the grace period."""

    def __init__(self, engine: Engine, out_dir: str | None = None):
        self.engine = engine
        self.out_dir = os.path.abspath(out_dir) if out_dir is not None else None
        cmd = [*engine.command, "engine", "serve"]
        if self.out_dir is not None:
            cmd += ["--out", self.out_dir]
        self.proc = _Process(cmd, engine.env, engine.cwd)
        self.info: dict | None = None
        self._ids = itertools.count(1)
        self._lock = threading.Lock()        # guards _pending and _ended
        self._write = threading.Lock()       # one writer on the engine's stdin
        self._pending: dict[int, Request] = {}
        self._ended = False
        self._closed = threading.Event()
        readers = [_thread(self._read_stderr, name="gcodile-serve-stderr"),
                   _thread(self._read, name="gcodile-serve-reader")]
        self._waiter = _thread(self._wait, readers, name="gcodile-serve-wait")

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------ requests

    def request(self, method: str, params: dict | None = None, out_dir: str | None = None,
                on_progress: Progress | None = None) -> Request:
        """Send one request; returns at once. `out_dir` for a method that writes files (else the session's)."""
        rid = next(self._ids)
        req = Request(self, rid, method, params, os.path.abspath(out_dir) if out_dir is not None else None,
                      on_progress)
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method,
                               "params": params if params is not None else {}}
        if req.out_dir is not None:
            msg["out_dir"] = req.out_dir
        with self._lock:
            ended = self._ended
            if not ended:
                self._pending[rid] = req
        if ended or not self._send(msg):
            with self._lock:
                self._pending.pop(rid, None)
            req._finish(error=Ended(f"{method}: the engine session has ended", self.proc.proc.returncode,
                                    self.proc.stderr))
        return req

    def call(self, method: str, params: dict | None = None, out_dir: str | None = None,
             on_progress: Progress | None = None, cancel: Cancel | None = None,
             timeout: float | None = None, grace: float | None = None) -> dict:
        """Send one request and wait for its result, as `Engine.call` does. A cancel sends `$/cancel`; an engine that
        does not answer within the grace period is ended by force, and the session with it."""
        req = self.request(method, params, out_dir, on_progress)
        deadline = None if timeout is None else time.monotonic() + timeout
        stop_by: float | None = None
        grace = self.engine.grace if grace is None else grace
        while not req.wait(0.02):
            now = time.monotonic()
            if stop_by is None:
                if deadline is not None and now >= deadline:
                    req.timed_out = True
                if req.timed_out or (cancel is not None and cancel.cancelled):
                    req.cancel()
                    stop_by = now + grace
            if (stop_by is not None and now >= stop_by) or (cancel is not None and cancel.forced):
                self.kill()
                req.wait()
        return req.result()

    def hello(self, client: dict | None = None, protocols: list[int] | None = None,
              timeout: float = HELLO_TIMEOUT) -> dict:
        params = _hello_params(client, protocols)
        try:
            info = self.call("engine.hello", params, timeout=timeout)
        except BadRequest as e:
            raise Incompatible(f"{e} Update gcodile or this add-on.") from e
        except Ended as e:
            raise Incompatible(_too_old(f"it does not know `engine serve` ({_last(e.stderr) or e})")) from e
        self.info = _checked_hello(info, params["protocols"])
        return self.info

    def cancel(self, rid: int) -> None:
        self._send({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": rid}})

    # ------------------------------------------------------------ ending

    def shutdown(self, timeout: float | None = None) -> None:
        """`engine.shutdown`: the engine lets running requests finish, answers, and ends; then close()."""
        with contextlib.suppress(GcodileError, TimeoutError):
            self.request("engine.shutdown").result(timeout)
        self.close()

    def close(self, grace: float | None = None) -> None:
        """EOF on the engine's stdin (it cancels its running requests and ends); ended by force after `grace` s."""
        self.proc.close_stdin()
        if not self._closed.wait(self.engine.grace if grace is None else grace):
            self.kill()
        self._closed.wait()

    def kill(self) -> None:
        """End the engine and every process it started, now. Running requests raise Ended."""
        self.proc.end()

    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    # ------------------------------------------------------------ reading

    def _send(self, msg: dict) -> bool:
        line = (json.dumps(msg, ensure_ascii=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
        with self._write:
            try:
                stdin = self.proc.proc.stdin
                stdin.write(line)
                stdin.flush()
                return True
            except (OSError, ValueError, AttributeError):
                return False

    def _read_stderr(self) -> None:
        for raw in iter(self.proc.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.strip():
                self.proc.keep_stderr(line)

    def _read(self) -> None:
        for raw in iter(self.proc.proc.stdout.readline, b""):
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                self._dispatch(msg)

    def _wait(self, readers: list[threading.Thread]) -> None:
        """Once the engine has ended and every answer it sent is read: end the requests still waiting."""
        try:
            code = self.proc.reap(readers)
            self._end_pending(code)
        finally:
            self._closed.set()

    def _dispatch(self, msg: dict) -> None:
        if msg.get("method") == "$/progress":
            params = msg.get("params")
            token = params.get("token") if isinstance(params, dict) else None
            with self._lock:
                req = self._pending.get(token) if isinstance(token, int) else None
            if req is not None:
                _tell(req.on_progress, params)
            return
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._lock:
                req = self._pending.pop(msg["id"], None) if isinstance(msg["id"], int) else None
            if req is None:
                return
            if req.method in PACKAGE_CLEAR and _error_code(msg) == INTERNAL_ERROR:
                # an engine fault in job.package / pair.package: clear its out_dir, as after a crash (the reader
                # waits for that short one-shot call; the session's other answers queue in the pipe meanwhile)
                fault = _error_of(msg["error"])
                out_dir = req.out_dir or self.out_dir
                if out_dir is not None:
                    self.engine._clear_after(fault, PACKAGE_CLEAR[req.method], req.params, out_dir)
                req._finish(error=fault)
            else:
                req._finish(answer=msg)

    def _end_pending(self, code: int) -> None:
        with self._lock:
            self._ended = True
            left = list(self._pending.values())
            self._pending.clear()
        for req in left:
            err = Ended(f"{req.method}: the engine session ended without an answer (exit code {code})", code,
                        self.proc.stderr, forced=self.proc.forced, timed_out=req.timed_out)
            out_dir = req.out_dir or self.out_dir
            if req.method in PACKAGE_CLEAR and out_dir is not None:
                self.engine._clear_after(err, PACKAGE_CLEAR[req.method], req.params, out_dir)
            req._finish(error=err)


def _error_code(msg: dict) -> Any:
    err = msg.get("error")
    return err.get("code") if isinstance(err, dict) else None


if __name__ == "__main__":   # a quick look: python gcodile_host.py [gcodile program]
    eng = find_engine(sys.argv[1] if len(sys.argv) > 1 else None)
    print(json.dumps(eng.hello(), indent=1)[:2000])
