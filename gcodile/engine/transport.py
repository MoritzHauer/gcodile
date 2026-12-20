"""What both stdio transports share: loading the method families, running one request, and the error answers.

`dispatch` runs one handler and sorts what comes out into the classes of protocol-v3.md "Error model": a result
(ok or refused), a bad request, an engine fault (with a `trace_id` and the traceback in a log file) or a cancel.
`gcodile engine call` (`call.py`) turns that into stdout and an exit code; `gcodile engine serve` (`serve.py`) into
a JSON-RPC answer.
"""
from __future__ import annotations

import importlib
import json
import os
import tempfile
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..model import cancel as cancels
from ..model.cancel import Cancelled
from ..model.errors import InputError
from . import (
    INTERNAL_ERROR,
    METHOD_NOT_FOUND,
    METHODS,
    REQUEST_CANCELLED,
    BadRequest,
    Context,
)
from .results import from_model

# The modules that register methods (`@method`): the one place a method family is wired in. A module of this list
# that this build does not have (a family still on its way, a slim build) is skipped; any other import error is not.
METHOD_MODULES = ("hello", "settings_methods", "library", "gcode_methods", "pair", "job")

TEST_METHODS_ENV = "GCODILE_ENGINE_TEST_METHODS"   # "1": also register the test-only methods (`testing.py`)
LOG_DIR_ENV = "GCODILE_ENGINE_LOG_DIR"             # where an engine fault's traceback goes (default: the temp dir)


def load_methods() -> dict:
    """Import every method family once, so its handlers are registered; returns the registry."""
    for name in METHOD_MODULES:
        full = f"{__package__}.{name}"
        try:
            importlib.import_module(full)
        except ModuleNotFoundError as e:
            if e.name != full:   # the module is there but something it imports is not: a broken install, say so
                raise
    if os.environ.get(TEST_METHODS_ENV) == "1":
        importlib.import_module(f"{__package__}.testing")
    return METHODS


@dataclass
class Outcome:
    """What one request came to: `result` (a dict) for ok and refused, else `error` (a JSON-RPC error object)."""

    result: dict | None = None
    error: dict | None = None

    @property
    def refused(self) -> bool:
        return self.result is not None and self.result.get("ok") is False


def error(code: int, message: str, data: dict | None = None) -> dict:
    out: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        out["data"] = data
    return out


def bad_request(e: BadRequest) -> dict:
    return error(e.code, str(e), {"findings": e.findings})


def cancelled() -> dict:
    return error(REQUEST_CANCELLED, "cancelled")


def log_dir() -> Path:
    return Path(os.environ.get(LOG_DIR_ENV) or Path(tempfile.gettempdir()) / "gcodile")


def fault(method: str, exc: BaseException) -> dict:
    """An engine fault: the traceback goes to a log file named by a fresh `trace_id`; the answer names both."""
    trace_id = uuid.uuid4().hex[:16]
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    where = log_dir() / f"engine-{trace_id}.log"
    try:
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(f"gcodile engine fault {trace_id} in {method} at {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                         f"{text}", encoding="utf-8")
        log = str(where)
    except OSError:   # no log folder: the traceback still must not be lost
        log = ""
    told = f"the traceback is in {log}" if log else f"the traceback could not be written: {text}"
    return error(INTERNAL_ERROR, f"engine fault in {method} ({type(exc).__name__}: {exc}); this is a gcodile bug, "
                                 f"{told}", {"trace_id": trace_id, "log": log})


def dispatch(method: str, params: Any, ctx: Context) -> Outcome:
    """Run one request. Never raises (apart from KeyboardInterrupt and SystemExit)."""
    handler = METHODS.get(method)
    if handler is None:
        return Outcome(error=error(METHOD_NOT_FOUND, f"unknown method {method!r} (this engine has: "
                                                    f"{', '.join(sorted(METHODS))})"))
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return Outcome(error=bad_request(BadRequest(f"{method}: params must be a JSON object, not "
                                                    f"{type(params).__name__}")))
    try:
        with cancels.using(ctx.cancel):   # every handler's long loops see the request's token (`cancels.check()`)
            out = handler(params, ctx)
    except BadRequest as e:
        return Outcome(error=bad_request(e))
    except Cancelled:
        return Outcome(error=cancelled())
    except InputError as e:   # input the services refuse, escaping a handler: not a bug, the message says why
        return Outcome(error=bad_request(BadRequest(str(e), [from_model(e.finding(), "job.input")])))
    except Exception as e:
        return Outcome(error=fault(method, e))
    if not isinstance(out, dict):
        return Outcome(error=fault(method, TypeError(f"{method} answered {type(out).__name__}, not an object")))
    try:
        dumps(out)   # a value JSON cannot carry (NaN, an object) is the engine's bug: answer a fault, never no answer
    except (TypeError, ValueError) as e:
        return Outcome(error=fault(method, e))
    return Outcome(result=out)


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON (RFC 8259 has no NaN or Infinity)")


def loads(text: str) -> Any:
    """Strict JSON: `NaN`, `Infinity` and `-Infinity`, which Python's reader takes, are refused."""
    return json.loads(text, parse_constant=_no_constant)


def dumps(obj: Any) -> str:
    """Compact JSON on one line, ASCII only (no raw newline can end up inside a message)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
