"""The cooperative cancel token (protocol v3, `docs/architecture/target/protocol-v3.md#progress-and-cancel`).

Plain data with no dependencies, so every layer can take one: a host (or `gcodile engine serve` on `$/cancel`) sets
it, and the long loops (offset levels, the medial walk, the sweep, the build's steps) call `check()` between steps.
WebAssembly has no signals, so cooperative cancel is the one kind that works on every transport.

How the token reaches the loops: the entry points (`job.build_job`, `package.package`,
`inlay_package.make_inlay_package`, `check.checked`, ...) take `cancel: CancelToken = NEVER` and run under
`using(cancel)`, which makes it the current token of this thread (a `ContextVar`). The loops below them call the
module-level `check()`, so no operation's `generate(job)`, no geometry helper and no verifier function needs a new
parameter, and a `Job` (which crosses process boundaries in `gcodile.parallel`) carries no thread-bound object.
`using(NEVER)` keeps the token of an outer scope: an entry point called inside another one stays cancellable.
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class Cancelled(Exception):
    """Raised by `CancelToken.check()` once the token is set. Not an input error: nothing is wrong with the job."""


class CancelToken:
    """Set once, from any thread; checked often. `NEVER` is a token nobody can set, for callers that cannot cancel."""

    __slots__ = ("_event", "_frozen")

    def __init__(self, frozen: bool = False) -> None:
        self._event = threading.Event()
        self._frozen = frozen

    def cancel(self) -> None:
        if self._frozen:
            raise RuntimeError("CancelToken.NEVER cannot be cancelled")
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        """Raise `Cancelled` if the token is set. Cheap: call it between the steps of every long loop."""
        if self._event.is_set():
            raise Cancelled("cancelled")


NEVER = CancelToken(frozen=True)


_CURRENT: ContextVar[CancelToken] = ContextVar("gcodile_cancel", default=NEVER)


def current() -> CancelToken:
    """The token of the innermost `using` scope of this thread, `NEVER` outside of one."""
    return _CURRENT.get()


def check() -> None:
    """Raise `Cancelled` if the current token is set. For the long loops: between steps, not per point."""
    _CURRENT.get().check()


@contextmanager
def using(token: CancelToken) -> Iterator[CancelToken]:
    """Make `token` the current one for the block (and check it on entry). `NEVER` keeps the outer token."""
    if token is NEVER:
        outer = _CURRENT.get()
        outer.check()
        yield outer
        return
    reset = _CURRENT.set(token)
    try:
        token.check()
        yield token
    finally:
        _CURRENT.reset(reset)
