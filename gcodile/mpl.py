"""matplotlib is loaded by the code that draws, on first use, so that `import gcodile` stays fast.

Every renderer calls `agg()` before it imports `matplotlib.pyplot`: pictures are files, never windows.
`pyplot` keeps global state (the figure manager, Agg and FreeType caches) and is not thread-safe, while an
`engine serve` session runs its requests on threads: every function that uses `pyplot` is `@locked` (or holds
`LOCK`), so two requests never draw at once. The lock is reentrant: a locked renderer may call another.
"""
from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import TypeVar

F = TypeVar("F", bound=Callable)

LOCK = threading.RLock()
_done = False


def locked(fn: F) -> F:
    """Run `fn` holding `LOCK` (for the functions that use `matplotlib.pyplot`)."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with LOCK:
            return fn(*args, **kwargs)
    return run  # type: ignore[return-value]


def agg() -> None:
    """Select matplotlib's Agg backend, once per process (it was selected on import before)."""
    global _done
    if not _done:
        import matplotlib

        matplotlib.use("Agg")
        _done = True
