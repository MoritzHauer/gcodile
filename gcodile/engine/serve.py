"""`gcodile engine serve [--out dir]`: protocol v3 sessions, JSON-RPC 2.0 framed as one JSON object per line.

- Each request runs in its own worker thread with its own `CancelToken`; answers may come in any order.
- `$/cancel {"id": <request id>}` sets that request's token; the request answers error -32800.
- `$/progress {"token": <request id>, "step", "cutter", "seconds", "fraction"?}` notifications go to the host.
- `engine.hello` keeps the host's `client`; `engine.shutdown` answers, waits for the running requests and ends the
  session (exit 0). EOF on stdin ends it too, but cancels the running requests first (the host is gone).
- A line that is no JSON answers -32700, a message that is no request -32600, both with `"id": null` when the id
  cannot be read. Notifications (no `id`) never get an answer; apart from `$/cancel` they are ignored.
- `out_dir`: `--out`, or the request member `"out_dir"` beside `method` and `params` (a gcodile extension).
- stdout carries only messages, one write per line under a lock; logs and tracebacks never go there.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import IO, Any

from ..model.cancel import CancelToken
from . import INVALID_REQUEST, PARSE_ERROR, Context
from .transport import dispatch, dumps, error, load_methods, loads

CANCEL = "$/cancel"
PROGRESS = "$/progress"
SHUTDOWN = "engine.shutdown"
HELLO = "engine.hello"


def _is_id(rid: Any) -> bool:
    """A JSON-RPC id this engine takes: a string, an integer or null (never a list or object: unhashable)."""
    return rid is None or isinstance(rid, str) or (isinstance(rid, int) and not isinstance(rid, bool))


class Session:
    def __init__(self, out: IO[str], out_dir: Path | None = None) -> None:
        self.out = out
        self.out_dir = out_dir
        self.client: dict = {}
        self.lock = threading.Lock()   # one writer at a time on stdout
        self.running: dict[Any, tuple[CancelToken, threading.Thread]] = {}
        self.state = threading.Lock()  # guards `running`

    # ---------------------------------------------------------------- writing

    def send(self, msg: dict) -> None:
        line = dumps({"jsonrpc": "2.0", **msg}) + "\n"
        with self.lock:
            try:
                self.out.write(line)
                self.out.flush()
            except (OSError, ValueError):   # the host closed our stdout: nothing left to tell
                pass

    def answer_error(self, rid: Any, err: dict) -> None:
        self.send({"id": rid, "error": err})

    def progress(self, rid: Any):
        start = time.monotonic()

        def tell(step: str, cutter: str | None = None, fraction: float | None = None) -> None:
            params: dict = {"token": rid, "step": step, "cutter": cutter, "seconds": round(time.monotonic() - start, 1)}
            if fraction is not None:
                params["fraction"] = max(0.0, min(1.0, float(fraction)))
            self.send({"method": PROGRESS, "params": params})
        return tell

    # ---------------------------------------------------------------- requests

    def _run(self, rid: Any, method: str, params: Any, ctx: Context) -> None:
        msg: dict | None = None
        try:
            outcome = dispatch(method, params, ctx)
            if outcome.error is not None:
                msg = {"id": rid, "error": outcome.error}
            else:
                if method == HELLO and isinstance(params, dict) and isinstance(params.get("client"), dict):
                    self.client = params["client"]
                msg = {"id": rid, "result": outcome.result}
        finally:
            # answer and free the id under one lock: a client may reuse the id as soon as it reads the answer
            with self.state:
                if msg is not None:
                    self.send(msg)
                self.running.pop(rid, None)

    def start(self, rid: Any, method: str, params: Any, out_dir: Path | None) -> None:
        token = CancelToken()
        ctx = Context(out_dir=out_dir or self.out_dir, progress=self.progress(rid), cancel=token, client=self.client)
        t = threading.Thread(target=self._run, args=(rid, method, params, ctx), name=f"gcodile-request-{rid}",
                             daemon=True)
        with self.state:
            if rid in self.running:
                busy = True
            else:
                busy = False
                self.running[rid] = (token, t)
        if busy:
            self.answer_error(rid, error(INVALID_REQUEST, f"request id {rid!r} is still running"))
            return
        t.start()

    def cancel(self, rid: Any) -> None:
        with self.state:
            entry = self.running.get(rid)
        if entry is not None:
            entry[0].cancel()

    def wait(self, cancel: bool) -> None:
        with self.state:
            entries = list(self.running.values())
        if cancel:
            for token, _ in entries:
                token.cancel()
        for _, t in entries:
            t.join()

    # ---------------------------------------------------------------- one line

    def handle(self, raw: bytes) -> bool:
        """Handle one line; False once the session should end (after `engine.shutdown`)."""
        if not raw.strip():
            return True
        try:
            msg = loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            self.answer_error(None, error(PARSE_ERROR, f"not JSON: {e}"))
            return True
        if not isinstance(msg, dict):
            self.answer_error(None, error(INVALID_REQUEST, "a message is one JSON object (batches are not supported)"))
            return True
        has_id = "id" in msg
        rid = msg.get("id")
        if has_id and not _is_id(rid):
            self.answer_error(None, error(INVALID_REQUEST, "id must be a string, an integer or null"))
            return True
        method = msg.get("method")
        if msg.get("jsonrpc") != "2.0" or not isinstance(method, str) or \
                ("params" in msg and not isinstance(msg["params"], (dict, list))):
            if has_id:
                self.answer_error(rid, error(INVALID_REQUEST, 'not a JSON-RPC 2.0 request: needs "jsonrpc": "2.0", '
                                                              'a "method" string and params as an object'))
            return True
        if not has_id:   # a notification
            params = msg.get("params")
            if method == CANCEL and isinstance(params, dict) and _is_id(params.get("id")):
                self.cancel(params["id"])
            return True
        out_dir = msg.get("out_dir")
        if out_dir is not None and not isinstance(out_dir, str):
            self.answer_error(rid, error(INVALID_REQUEST, "out_dir must be a folder path as text"))
            return True
        self.start(rid, method, msg.get("params"), Path(out_dir) if out_dir else None)
        return method != SHUTDOWN


def main(out_dir: Path | None = None, stdin: IO[bytes] | None = None, stdout: IO[str] | None = None) -> int:
    load_methods()
    src = stdin or sys.stdin.buffer
    session = Session(stdout or sys.stdout, out_dir)
    ended_by_host = True
    for raw in iter(src.readline, b""):
        if not session.handle(raw):
            ended_by_host = False
            break
    session.wait(cancel=ended_by_host)
    return 0
