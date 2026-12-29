"""The cooperative cancel token in the long loops (protocol v3 "Progress and cancel", `gcodile/model/cancel.py`).

A token set from the progress callback stops the build before its next step; a token set from another thread stops
it inside the loop that runs; `NEVER` changes nothing the build makes.
"""
from __future__ import annotations

import gzip
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest
from shapely.geometry import Point, box

from gcodile import gcode, parallel
from gcodile.check import checked
from gcodile.config import Stock, load_machine, load_tools
from gcodile.inlay_model import read_inlay
from gcodile.inlay_package import make_inlay_package
from gcodile.job import Job, build_job, resolved
from gcodile.model import JobSpec, from_dict
from gcodile.model import cancel as cancels
from gcodile.model.cancel import NEVER, Cancelled, CancelToken
from gcodile.nest import Part, nest
from gcodile.ops import Pocket, Profile, Tabs, Trace
from gcodile.plan import make_plan
from gcodile.vcarve import VCarve

ROOT = Path(__file__).resolve().parents[1]
MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
CUTS: dict = dict(stepdown=2.5, feed=800, plunge=300)


def _recorder():
    spec = importlib.util.spec_from_file_location("record_goldens_cancel", ROOT / "scripts" / "record_goldens.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def golden_job(case: str) -> Job:
    spec = from_dict(JobSpec, json.loads((ROOT / "tests" / "golden" / case / "input.json").read_text()))
    return _recorder().job_from_spec(spec)


def pocket_job() -> Job:
    outline = box(2, 2, 38, 28)
    return Job("pocket", MACHINE, Stock(40, 30, 3, "multiplex"), parts=[outline], operations=[
        Pocket(box(5, 5, 20, 20).difference(Point(12, 12).buffer(3)), "flat-4mm-2f", 1.5, label="pocket"),
        Trace([[(25, 5), (34, 14), (25, 24)]], "flat-2mm-2f", 0.5, label="trace"),
        Profile(outline, "flat-4mm-2f", 3.8, side="outside", tabs=Tabs(2), label="outline", **CUTS)])


def vcarve_job() -> Job:
    letter = box(5, 5, 25, 11).union(box(5, 5, 10, 20)).difference(Point(7.5, 7.5).buffer(1))
    return Job("carve", MACHINE, Stock(30, 25, 6, "multiplex"),
               operations=[VCarve(letter, "v-60deg-1f", 1.5, clearing=("flat-4mm-2f",), ridge=0.3)])


def sheet_job() -> Job:
    """The first sheet load of a nested plan: placed parts, each with its own operations."""
    t = 4.0
    hole = Point(25, 20).buffer(8)
    shape = box(0, 0, 50, 40).difference(hole)
    ops = lambda: [Profile(hole, "flat-4mm-2f", t + 0.8, side="inside", tabs=Tabs(2),
                           label="hole", **CUTS),
                   Profile(box(0, 0, 50, 40), "flat-4mm-2f", t + 0.8, side="outside", tabs=Tabs(3),
                           label="outline", **CUTS)]
    parts = [Part(f"p{i}", "multiplex", t, shape, ops(), 4.0) for i in range(3)]
    [ld] = make_plan("sheet", MACHINE, parts, TOOLS, board=(200, 120), margin=10).loads
    return ld.job


@pytest.fixture
def no_pictures(monkeypatch):
    """The previews are drawn with matplotlib, most of a small build's time, and hold no loop of their own."""
    monkeypatch.setattr("gcodile.job.sim.render", lambda prog, stock, heights, extent, path, *a, **k: Path(path).touch())


def steps_of(job: Job, out: Path) -> list[str]:
    steps: list[str] = []
    build_job(job, out, view3d=False, progress=lambda step, _cutter: steps.append(step))
    return steps


def nc_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob("*.nc")) if folder.exists() else []


@pytest.mark.parametrize("make", [pocket_job, vcarve_job, sheet_job], ids=["pocket", "vcarve", "sheet"])
def test_cancel_from_progress_stops_before_the_next_step(make, tmp_path, no_pictures):
    full = steps_of(make(), tmp_path / "full")
    assert nc_files(tmp_path / "full")
    for n in range(len(full)):
        token = CancelToken()
        seen: list[str] = []

        def progress(step: str, _cutter: str | None, n: int = n, token: CancelToken = token,
                     seen: list[str] = seen) -> None:
            seen.append(step)
            if len(seen) == n + 1:
                token.cancel()

        out = tmp_path / f"cancel{n}"
        with pytest.raises(Cancelled):
            build_job(make(), out, view3d=False, progress=progress, cancel=token)
        assert seen == full[:n + 1], f"a step ran after the cancel at step {n}"
        assert nc_files(out) == [], "a cancelled build leaves no G-code file of its job"
        assert not (out / "SETUP.md").exists()


class CancelAtCheck(CancelToken):
    """A token that sets itself at its k-th check: a cancel that arrives inside a long loop."""

    __slots__ = ("at", "calls")

    def __init__(self, at: int) -> None:
        super().__init__()
        self.at, self.calls = at, 0

    def check(self) -> None:
        self.calls += 1
        if self.calls == self.at:
            self.cancel()
        super().check()


@pytest.mark.parametrize("make", [pocket_job, vcarve_job, sheet_job], ids=["pocket", "vcarve", "sheet"])
def test_long_loops_check_the_token_and_not_too_often(make, tmp_path, no_pictures):
    counter = CancelAtCheck(at=0)    # never sets itself: counts the checks of a whole build
    build_job(make(), tmp_path / "count", view3d=False, cancel=counter)
    total = counter.calls
    assert 20 < total < 5000, total  # between the steps, not per point
    for k in (2, total // 3, total // 2, total - 1):
        token = CancelAtCheck(at=k)
        with pytest.raises(Cancelled):
            build_job(make(), tmp_path / f"at{k}", view3d=False, cancel=token)
        assert token.calls == k, "Cancelled comes at the very check that saw the token set"
        assert nc_files(tmp_path / f"at{k}") == []


def test_an_unset_token_changes_no_byte(tmp_path):
    """The golden pocket case built with a live token nobody sets: the same files as recorded (with NEVER, the
    default, every other build test and the golden tests run)."""
    case = ROOT / "tests" / "golden" / "pocket-and-trace"
    built = build_job(golden_job("pocket-and-trace"), tmp_path, view3d=False, cancel=CancelToken())
    assert len(built.outputs) == 2
    for o in built.outputs:
        n, tool = o.nc.stem.split("_")[-2:]
        assert o.nc.read_bytes() == gzip.decompress((case / f"expected_{int(n):02}_{tool}.nc.gz").read_bytes())


def test_checker_stops_on_a_cancelled_token(tmp_path, no_pictures):
    built = build_job(pocket_job(), tmp_path, view3d=False)
    o = built.outputs[0]
    prog = gcode.parse(o.nc.read_text())
    preset = o.tool.preset("wood")
    found, _ = checked(prog, MACHINE, Stock(40, 30, 3, "multiplex"), o.tool, preset)
    assert found
    token = CancelToken()
    token.cancel()
    with pytest.raises(Cancelled):
        checked(prog, MACHINE, Stock(40, 30, 3, "multiplex"), o.tool, preset, cancel=token)
    mid = CancelAtCheck(at=2)        # set inside the checker's own steps (the depth per pass)
    with pytest.raises(Cancelled):
        checked(prog, MACHINE, Stock(40, 30, 3, "multiplex"), o.tool, preset, cancel=mid)


def test_nest_and_parallel_stop_on_a_cancelled_token(tmp_path, monkeypatch):
    token = CancelToken()
    token.cancel()
    parts = [Part(f"p{i}", "multiplex", 4.0, box(0, 0, 50, 40), [], 4.0) for i in range(3)]
    with pytest.raises(Cancelled):
        nest(parts, (200, 120), cancel=token)
    monkeypatch.setenv("GCODILE_WORKERS", "1")     # in this process: each build runs under the token
    pending = parallel.start([(pocket_job(), tmp_path / "a", False), (pocket_job(), tmp_path / "b", False)],
                             cancel=token)
    with pytest.raises(Cancelled):
        pending.results()
    assert nc_files(tmp_path / "a") == nc_files(tmp_path / "b") == []
    caught = parallel.start([(pocket_job(), tmp_path / "c", False)], catch=(Exception,), cancel=token)
    with pytest.raises(Cancelled):   # a cancel is not a failed task that comes back in its place
        caught.results()


def test_inner_entry_points_keep_the_outer_token():
    token = CancelToken()
    with cancels.using(token):
        assert cancels.current() is token
        with cancels.using(NEVER):
            assert cancels.current() is token
        token.cancel()
        with pytest.raises(Cancelled):
            cancels.check()
    assert cancels.current() is NEVER


def test_cancelled_inlay_pair_leaves_nothing(tmp_path):
    from test_inlay_package import data
    out = tmp_path / "out"
    token = CancelAtCheck(at=40)    # well inside the planning
    with pytest.raises(Cancelled):
        make_inlay_package(read_inlay(data()), out, cancel=token)
    assert sorted(p.name for p in out.iterdir()) == []


def test_cancelled_vcarve_stops_soon(tmp_path):
    """A cancel from another thread, as `$/cancel` sets it, stops a V-carve build within a bounded time."""
    token = CancelToken()
    at = {}
    timer = threading.Timer(0.3, lambda: (at.setdefault("t", time.perf_counter()), token.cancel()))
    timer.start()
    with pytest.raises(Cancelled):
        build_job(resolved(vcarve_job()), tmp_path, view3d=False, cancel=token)
    stopped = time.perf_counter()
    timer.join()
    assert stopped - at["t"] < 1.0
    assert nc_files(tmp_path) == []


@pytest.mark.parametrize("step,after", [("Planning", 1.0), ("Planning", 4.0), ("Checking file 2", 1.0)])
def test_cancelled_bench_vcarve_stops_within_a_bounded_time(step, after, tmp_path):
    """The bench's b2-vcarve-clear (11 to 20 s in Python), cancelled while it plans and while it checks the V-bit's
    file: `after` seconds into the step, so that a fast machine is not done before the cancel. The bound is the
    longest step that cannot be interrupted, not the checks: in pure Python that is one GEOS call over the whole
    floor (`_floor_rows`, `reached`) or one matplotlib preview, about 1.5 s on an idle machine (2026-12-20); twice
    the budget leaves room for a loaded one."""
    token = CancelToken()
    at = {}
    timer = threading.Timer(after, lambda: (at.setdefault("t", time.perf_counter()), token.cancel()))

    def progress(name: str, _cutter: str | None) -> None:
        if name.startswith(step):
            timer.start()

    with pytest.raises(Cancelled):
        build_job(golden_job("b2-vcarve-clear"), tmp_path, view3d=False, progress=progress, cancel=token)
    stopped = time.perf_counter()
    timer.join()
    assert stopped - at["t"] < 3.0, f"stopped {stopped - at['t']:.2f} s after the cancel"
    assert nc_files(tmp_path) == []


def test_a_cancel_drops_the_work_of_the_worker_processes(tmp_path, monkeypatch):
    """With workers: results() stops waiting once the token is set, and the builds not yet started are cancelled."""
    monkeypatch.setenv("GCODILE_WORKERS", "2")
    token = CancelToken()
    pending = parallel.start([(pocket_job(), tmp_path / f"w{i}", False) for i in range(6)], cancel=token)
    token.cancel()
    t0 = time.perf_counter()
    with pytest.raises(Cancelled):
        pending.results()
    assert time.perf_counter() - t0 < 1.0
    assert pending.futures is not None and any(f.cancelled() for f in pending.futures)
    with pytest.raises(Cancelled):   # a set token submits nothing
        parallel.start([(pocket_job(), tmp_path / "late", False)], cancel=token)
