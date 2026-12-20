"""Test-only methods, registered only when `GCODILE_ENGINE_TEST_METHODS=1` (`transport.load_methods`).

They let the transport tests reach the error classes no real method should: an engine fault and a slow request that
only a cancel ends. A shipped host never sets the variable.
"""
from __future__ import annotations

import time

from . import Context, method


@method("test.fault")
def fault(params: dict, ctx: Context) -> dict:
    raise RuntimeError("a deliberate fault for the tests")


@method("test.slow")
def slow(params: dict, ctx: Context) -> dict:
    """Loop until cancelled (or `seconds`, default 30, have passed), telling progress on the first step."""
    end = time.monotonic() + float(params.get("seconds", 30))
    ctx.progress("Waiting", None, 0.0)
    while time.monotonic() < end:
        ctx.cancel.check()
        time.sleep(0.01)
    return {"ok": True}


@method("test.refuse")
def refuse(params: dict, ctx: Context) -> dict:
    return {"ok": False, "findings": [{"severity": "error", "code": "job.input", "text": "refused for the test"}]}
