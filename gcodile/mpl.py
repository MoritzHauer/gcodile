"""matplotlib is loaded by the code that draws, on first use, so that `import gcodile` stays fast.

Every renderer calls `agg()` before it imports `matplotlib.pyplot`: pictures are files, never windows.
"""
from __future__ import annotations

_done = False


def agg() -> None:
    """Select matplotlib's Agg backend, once per process (it was selected on import before)."""
    global _done
    if not _done:
        import matplotlib

        matplotlib.use("Agg")
        _done = True
