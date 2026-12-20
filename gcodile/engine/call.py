"""`gcodile engine call <method> [--params file] [--out dir]`: protocol v3 one-shot over stdio.

The params come from the file, or else from stdin (blank stdin is `{}`). The answer is one JSON object on stdout:
the result, or `{"error": {...}}`. Progress goes to stderr as today's `gcodile-progress {...}` lines. Exit codes are
protocol-v3.md "Error model": 0 ok, 1 refused (a result with `"ok": false`), 2 bad request, 3 engine fault,
4 cancelled.

Cancel: with `--params`, stdin is free, and a thread watches it. When the host closes it (EOF), `ctx.cancel` is set
and the method stops at its next check. Only a pipe or a socket is watched: a terminal or /dev/null as stdin
(a host that never meant to cancel) is not an EOF that cancels.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import IO

from ..model.cancel import CancelToken
from . import (
    EXIT_BAD_REQUEST,
    EXIT_CANCELLED,
    EXIT_FAULT,
    EXIT_OK,
    EXIT_REFUSED,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    REQUEST_CANCELLED,
    Context,
    Progress,
)
from .transport import dispatch, dumps, error, load_methods, loads

PROGRESS = "gcodile-progress "   # as `package.PROGRESS`: the prefix the extensions look for


def progress_lines(stream: IO[str] | None = None) -> Progress:
    """`ctx.progress` as `package.reporter` writes it, plus `fraction` when the method gives one."""
    start = time.monotonic()
    lock = threading.Lock()

    def tell(step: str, cutter: str | None = None, fraction: float | None = None) -> None:
        line: dict = {"step": step, "cutter": cutter, "seconds": round(time.monotonic() - start, 1)}
        if fraction is not None:
            line["fraction"] = max(0.0, min(1.0, float(fraction)))
        out = stream or sys.stderr
        with lock:
            out.write(PROGRESS + json.dumps(line) + "\n")
            out.flush()
    return tell


def _watchable(fd: int) -> bool:
    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def watch_stdin(token: CancelToken, stream: IO[bytes] | None = None) -> threading.Thread | None:
    """Set `token` when stdin reaches EOF (the host closed it). Whatever the host writes there is ignored."""
    src = stream or sys.stdin.buffer
    try:
        fd = src.fileno()
    except (OSError, ValueError, AttributeError):
        return None
    if not _watchable(fd):
        return None

    def run() -> None:
        try:
            while os.read(fd, 65536):
                pass
        except OSError:
            pass
        token.cancel()
    t = threading.Thread(target=run, name="gcodile-stdin-watch", daemon=True)
    t.start()
    return t


EXIT_FOR_ERROR = {PARSE_ERROR: EXIT_BAD_REQUEST, METHOD_NOT_FOUND: EXIT_BAD_REQUEST, INVALID_PARAMS: EXIT_BAD_REQUEST,
                  INTERNAL_ERROR: EXIT_FAULT, REQUEST_CANCELLED: EXIT_CANCELLED}


def _read_params(params_file: Path | None) -> object:
    text = params_file.read_text(encoding="utf-8") if params_file is not None else sys.stdin.buffer.read().decode("utf-8")
    return loads(text) if text.strip() else {}


def main(method: str, params_file: Path | None = None, out_dir: Path | None = None) -> int:
    load_methods()
    try:
        params = _read_params(params_file)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        where = str(params_file) if params_file is not None else "stdin"
        print(dumps({"error": error(PARSE_ERROR, f"cannot read the params from {where}: {e}")}))
        return EXIT_BAD_REQUEST
    token = CancelToken()
    if params_file is not None:
        watch_stdin(token)
    ctx = Context(out_dir=out_dir, progress=progress_lines(), cancel=token)
    outcome = dispatch(method, params, ctx)
    if outcome.error is not None:
        print(dumps({"error": outcome.error}))
        return EXIT_FOR_ERROR.get(outcome.error["code"], EXIT_BAD_REQUEST)
    print(dumps(outcome.result))
    return EXIT_REFUSED if outcome.refused else EXIT_OK
