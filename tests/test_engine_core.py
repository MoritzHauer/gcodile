"""Protocol v3 core: the cancel token and the method registry (`gcodile/model/cancel.py`, `gcodile/engine`)."""
import threading

import pytest

from gcodile import engine
from gcodile.model.cancel import NEVER, Cancelled, CancelToken


def test_cancel_token_is_set_once_from_any_thread_and_check_raises():
    t = CancelToken()
    t.check()
    assert not t.cancelled
    threading.Thread(target=t.cancel).start()
    for _ in range(1000):
        if t.cancelled:
            break
        threading.Event().wait(0.001)
    assert t.cancelled
    with pytest.raises(Cancelled):
        t.check()


def test_never_cannot_be_cancelled():
    with pytest.raises(RuntimeError):
        NEVER.cancel()
    NEVER.check()


def test_a_method_is_registered_once():
    name = "test.echo"
    try:
        engine.method(name)(lambda params, ctx: params)
        assert engine.METHODS[name]({"a": 1}, engine.Context()) == {"a": 1}
        with pytest.raises(RuntimeError, match="twice"):
            engine.method(name)(lambda params, ctx: params)
    finally:
        engine.METHODS.pop(name, None)


def test_bad_request_carries_findings_and_the_invalid_params_code():
    e = engine.BadRequest("version 9 is not read", [{"severity": "error", "code": "job.input", "text": "x"}])
    assert e.code == engine.INVALID_PARAMS == -32602 and e.findings[0]["code"] == "job.input"
    assert engine.Context().progress("step") is None
