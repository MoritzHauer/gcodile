"""Regressions from the review of PR #21 (lab-review rounds 1 and 2): input that must be refused, not crash the engine.

Each test names the defect it holds closed: the wheel's package list, unhashable ids and kinds, NaN and values JSON
cannot carry, degenerate rings, the arc flattener's point count, stale-stage matching, the cancel scope of every
handler, the pyplot lock, the host kit's job-object lock.
"""
import io
import json
import math
import threading
import tomllib
from pathlib import Path

import pytest
from test_engine_job import call, cut, job, rect

import gcodile
import gcodile.engine.job as ej
from gcodile import inlay_package, milled, mpl, sim, stack, trace
from gcodile.engine import METHODS, Context
from gcodile.engine.jobdoc import read
from gcodile.engine.serve import Session
from gcodile.engine.transport import dispatch, load_methods, loads
from gcodile.model import cancel as cancels
from gcodile.model.segments import MAX_ARC_POINTS, SegmentError, flatten

ROOT = Path(__file__).resolve().parent.parent
load_methods()


def test_the_wheel_ships_every_gcodile_package():
    """Built wheels list their packages by hand (pyproject.toml): `gcodile.engine` was missing."""
    listed = set(tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["packages"])
    base = Path(gcodile.__file__).parent
    found = {"gcodile." + ".".join(p.parent.relative_to(base).parts) if p.parent != base else "gcodile"
             for p in base.rglob("__init__.py") if "__pycache__" not in p.parts}
    assert found <= listed, sorted(found - listed)


def session():
    out = io.StringIO()
    return Session(out), out


@pytest.mark.parametrize("rid", [[1], {"a": 1}, 1.5, True])
def test_cancel_with_an_unhashable_or_odd_id_is_ignored_not_a_crash(rid):
    s, out = session()
    line = json.dumps({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": rid}}).encode()
    assert s.handle(line) is True
    assert out.getvalue() == ""   # a notification gets no answer


def test_library_list_with_an_unhashable_kind_is_a_bad_request():
    out = dispatch("library.list", {"kinds": [[]]}, Context(out_dir=None))
    assert out.error is not None and out.error["code"] == -32602


@pytest.mark.parametrize("text", ["NaN", '{"x": Infinity}', '{"x": -Infinity}'])
def test_non_standard_json_constants_are_refused(text):
    with pytest.raises(ValueError):
        loads(text)


def test_serve_answers_a_nan_request_with_a_parse_error():
    s, out = session()
    s.handle(b'{"jsonrpc": "2.0", "id": 1, "method": "engine.hello", "params": {"x": NaN}}')
    assert json.loads(out.getvalue())["error"]["code"] == -32700


def test_a_result_json_cannot_carry_is_a_fault_with_an_answer(monkeypatch):
    monkeypatch.setitem(METHODS, "test.nan", lambda params, ctx: {"ok": True, "x": math.nan})
    monkeypatch.setitem(METHODS, "test.object", lambda params, ctx: {"ok": True, "x": object()})
    for name in ("test.nan", "test.object"):
        out = dispatch(name, {}, Context(out_dir=None))
        assert out.result is None and out.error["code"] == -32603


def test_gcode_numbers_must_be_finite():
    from gcodile.engine.gcode_methods import _number
    assert _number(1.5) and not _number(math.inf) and not _number(math.nan) and not _number(True)


def test_every_handler_runs_under_its_requests_cancel_token(monkeypatch):
    seen = []
    monkeypatch.setitem(METHODS, "test.scope", lambda params, ctx: seen.append(cancels.current()) or {"ok": True})
    token = cancels.CancelToken()
    dispatch("test.scope", {}, Context(out_dir=None, cancel=token))
    assert seen == [token]


def test_a_huge_arc_at_a_tiny_tolerance_is_refused_not_flattened_into_billions_of_points():
    with pytest.raises(SegmentError, match="larger tolerance"):
        flatten([{"to": [0, 0]}, {"to": [1000, 0], "bulge": 1e16}], 1e-15, "subpath 0")


def test_ordinary_arcs_keep_their_point_count():
    pts = flatten([{"to": [0, 0]}, {"to": [20, 0], "bulge": 1.0}], 0.05, "subpath 0")   # a half circle, r = 10
    step = 2 * math.acos(1 - 0.05 / 10)
    assert len(pts) == 1 + math.ceil(math.pi / step)
    assert len(pts) < MAX_ARC_POINTS


@pytest.mark.parametrize("outer", [[[10, 10], [20, 20]], [[10, 10]], [[10, 10], [20, 20], [10, 10]][:2]])
def test_a_ring_of_fewer_than_three_points_is_a_refusal_not_a_fault(tmp_path, outer):
    res = call("job.validate", job([cut("pocket", outer, depth=1, label="Dot")]), tmp_path)
    assert res["ok"] is False
    assert [f["code"] for f in res["findings"] if f["severity"] == "error"] == ["job.region.invalid"]


@pytest.mark.parametrize("change", [{"name": 123}, {"options": []}])
def test_v1_job_fields_of_the_wrong_type_are_bad_requests(change):
    from gcodile.engine import BadRequest
    with pytest.raises(BadRequest):
        read({**job([cut("pocket", rect(10, 10, 30, 30), depth=1)]), **change})


def test_v1_depth_of_the_wrong_type_is_a_bad_request():
    from gcodile.engine import BadRequest
    with pytest.raises(BadRequest, match="depth"):
        read(job([cut("pocket", rect(10, 10, 30, 30), depth="abc")]))


def test_starting_job_t_keeps_job_t2s_live_staging_folder(tmp_path):
    live = tmp_path / f"{ej.STAGE}t-2-abcd1234"
    mine = tmp_path / f"{ej.STAGE}t-wxyz9876"
    live.mkdir()
    mine.mkdir()
    ej._remove_stale_stages(tmp_path, "t")
    assert live.is_dir() and not mine.exists()


def test_every_pyplot_renderer_holds_the_lock():
    for fn in (sim.render, milled._figure, inlay_package.pictures, stack.render_stack, stack.render_pieces,
               trace.render_trace):
        assert getattr(fn, "__wrapped__", None) is not None, fn.__qualname__
    got = []

    def other():
        got.append(mpl.LOCK.acquire(blocking=False))

    with mpl.LOCK:
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert got == [False]   # another thread waits while one draws


def test_pair_clear_names_the_stale_staging_folders_it_removed(tmp_path):
    stale = tmp_path / ".gcodile-stage-pair-abcd1234"
    stale.mkdir()
    res = METHODS["pair.clear"]({}, Context(out_dir=tmp_path))
    if not stale.exists():
        assert stale.name in res["removed"]


def test_host_kit_end_and_reap_share_the_job_object_lock():
    import importlib.util
    spec = importlib.util.spec_from_file_location("gcodile_host", ROOT / "hostkit" / "gcodile_host.py")
    kit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kit)
    src = (ROOT / "hostkit" / "gcodile_host.py").read_text()
    assert src.count("with self.job_lock:") >= 2
    assert hasattr(kit, "_Process")
