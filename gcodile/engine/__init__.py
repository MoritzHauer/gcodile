"""Protocol v3 on the Python engine (phase 2): the method registry, the call context and the error model.

`docs/architecture/target/protocol-v3.md` is the contract. This package is the one place that knows JSON-RPC;
the transports (`gcodile engine call`, `gcodile engine serve`) and the method families (engine, library, settings,
job, gcode, pair) are modules of it that register their handlers here:

    @method("job.validate")
    def validate(params: dict, ctx: Context) -> dict: ...

A handler takes the request's params (a dict, already parsed) and a `Context`, and returns the result (a dict that
is JSON as it is). It refuses a design by returning a result with `"ok": false` (a refusal is a result, not an
error), raises `BadRequest` for a message that is not valid v3, and lets `Cancelled` (`gcodile.model.cancel`)
propagate when `ctx.cancel` is set. Anything else that escapes is an engine fault.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..model.cancel import NEVER, CancelToken

PROTOCOL = 3

# JSON-RPC error codes and the `gcodile engine call` exit codes of protocol-v3.md "Error model"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602   # "bad request": not a valid v3 message (schema, version, units)
INTERNAL_ERROR = -32603   # "engine fault": a bug
REQUEST_CANCELLED = -32800

EXIT_OK, EXIT_REFUSED, EXIT_BAD_REQUEST, EXIT_FAULT, EXIT_CANCELLED = 0, 1, 2, 3, 4


class BadRequest(Exception):
    """Not a valid v3 message. `findings` (plain dicts as in a result) say what is wrong, when there is more to say."""

    code = INVALID_PARAMS

    def __init__(self, message: str, findings: list[dict] | None = None, code: int | None = None):
        super().__init__(message)
        self.findings = findings or []
        if code is not None:
            self.code = code


Progress = Callable[..., None]
"""`ctx.progress(step, cutter=None, fraction=None)`: told what the call does now; changes nothing it makes."""


def _silent(step: str, cutter: str | None = None, fraction: float | None = None) -> None:
    return None


@dataclass
class Context:
    """What a handler gets besides its params: where to write (`--out`), how to report progress, the cancel token."""

    out_dir: Path | None = None
    progress: Progress = _silent
    cancel: CancelToken = NEVER
    client: dict = field(default_factory=dict)   # engine.hello's `client` in a session, else empty


Handler = Callable[[dict, Context], dict]

METHODS: dict[str, Handler] = {}


def method(name: str) -> Callable[[Handler], Handler]:
    """Register a handler under its v3 method name (`family.verb`). A name is registered once."""
    def register(fn: Handler) -> Handler:
        if name in METHODS:
            raise RuntimeError(f"engine method {name!r} registered twice")
        METHODS[name] = fn
        return fn
    return register
