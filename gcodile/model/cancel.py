"""The cooperative cancel token (protocol v3, `docs/architecture/target/protocol-v3.md#progress-and-cancel`).

Plain data with no dependencies, so every layer can take one: a host (or `gcodile engine serve` on `$/cancel`) sets
it, and the long loops (offset levels, the medial walk, the sweep, the build's steps) call `check()` between steps.
WebAssembly has no signals, so cooperative cancel is the one kind that works on every transport.
"""
from __future__ import annotations

import threading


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
