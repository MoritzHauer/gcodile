"""Speed budgets and accuracy guards (architecture review, section 9). Not part of the default `pytest` run.

    .venv/bin/python -m pytest -m bench bench -rs                # everything (nightly in CI): B1-B7 and G1, ~10 min
    .venv/bin/python -m pytest -m "bench and cheap" bench -rs    # the cheap deterministic part (every push in CI)

Time budgets are seconds on the baseline's machine. They are scaled by this machine's calibration against the
baseline's (a fixed numeric workload, `bench.cases.calibrate`), and only ever loosened by it, never tightened:
a slower or busier machine gets more time. A budget is today's measurement plus about 25-30 %; where the
review's example budget is tighter than that, the review's number is kept as a comment: the target to ratchet
down to once the speed fixes land.

Noise is handled in the measurement, not in the limit:
- the import time is the best of 5 fresh interpreter runs (`bench.cases.import_time`); over the budget, it is
  measured once more (5 runs again) and the better result counts;
- every other time budget (B1 and B2 without clearing wall, B6 engine) that fails is measured once more, in a
  fresh process, and the better of the two runs counts.

Accuracy guards fail when a value gets worse than the committed baseline (bench/baseline.json) by more than
the stated tolerance. Getting better never fails; update the baseline then (bench/README.md).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from bench import cases
from bench import run as bench_run
from bench.compare import BASELINE

pytestmark = pytest.mark.bench

BASE: dict[str, Any] = json.loads(BASELINE.read_text(encoding="utf-8"))

# seconds (or lines) on the baseline's machine; the review's example in the comment where it is tighter
# (baseline machine since 2026-12-08: Intel Core i5-6200U, calibration 0.354 s; the one before, a Ryzen 7 PRO 4750U
# at 0.239 s, was x1.48 faster, so a budget carried over is the old one times 1.48)
BUDGET_B1_WALL = 5.0              # measured 2.13 s; the review's 5 s
BUDGET_B2_PLAIN_WALL = 20.7       # measured 16.6 s (14.0 s on the old machine, x1.48); review target: 30 s
BUDGET_B2_LINES = 57_000          # measured 44.9 k; review target: 90 k lines
BUDGET_IMPORT_MAIN = 0.6          # measured 0.341 s; the review's 600 ms
BUDGET_B6_ENGINE = 3.0            # review: 3 s (measured 1.25 s on the old machine; skipped on the new one: no inkex)

# (case, guard, absolute tolerance, relative tolerance): fails when new > baseline + max(abs, rel * |baseline|)
GUARDS: list[tuple[str, str, float, float]] = [
    *[(c, k, a, r) for c in ("G1", "B2-plain", "B2-clear") for k, a, r in (
        ("wall_rms", 0.005, 0.10),          # mm, RMS of the V walls against the ideal
        ("max_gouge", 0.02, 0.0),           # mm, deepest cut below the ideal surface
        ("max_left", 0.05, 0.05),           # mm, most material left above it
        ("floor_uncut_mm2", 1.0, 0.02),     # floor left uncut
        ("outside_cut_mm2", 0.5, 0.0),      # cut outside the drawing
        ("area_symdiff_mm2", 1.0, 0.10),    # carved area against the drawing
        ("parts_lost", 0, 0.0),
        ("worst_bite", 0.05, 0.0),          # mm, the V-bit's deepest cut at once (checker)
    )],
    ("G1", "errors", 0, 0.0),
    ("B3", "fit.max_overlap", 0.01, 0.0),   # mm, plug and pocket overlapping
    ("B3", "fit.max_bound", 0.02, 0.0),
    ("B3", "fit.outline_change", 0.02, 0.0),
    ("B7", "worst_bite", 0.05, 0.0),
    ("B7", "errors", 0, 0.0),
]
CHEAP_GUARD_CASES = ("G1",)


def _get(rec: dict[str, Any], key: str) -> Any:
    v: Any = rec
    for part in key.split("."):
        v = v.get(part) if isinstance(v, dict) else None
    return v


def _value(rec: dict[str, Any], key: str) -> Any:
    g = rec.get("guards") or {}
    return _get(g, key) if _get(g, key) is not None else _get(rec, key)


def _guard(case: str, key: str, tol: float, rel: float, rec: dict[str, Any]) -> None:
    base = _value(BASE["cases"][case], key)
    new = _value(rec, key)
    if base is None:
        pytest.skip(f"{case} {key}: not in the baseline")
    assert new is not None, f"{case} {key}: missing from the results"
    limit = base + max(tol, rel * abs(base))
    assert new <= limit + 1e-12, f"{case} {key} got worse: {new} > baseline {base} + tolerance ({limit:g})"


@pytest.fixture(scope="session")
def scale() -> float:
    s = cases.calibrate() / BASE["calibration"]
    return max(1.0, s)


def _write(rec: dict[str, Any], name: str) -> Path:
    out = Path(os.environ.get("BENCH_RESULTS", bench_run.RESULTS))
    out.mkdir(parents=True, exist_ok=True)
    p = out / name
    p.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    return p


@pytest.fixture(scope="session")
def full() -> dict[str, Any]:
    """B1-B7 and G1 once each (BENCH_REPEAT to repeat), as `python -m bench.run`; the results file is written to
    bench/results/ (BENCH_RESULTS) for CI to keep."""
    rec = bench_run.run(list(bench_run.ORDER), int(os.environ.get("BENCH_REPEAT", "1")), 1800, log=lambda *_: None)
    _write(rec, f"{rec['sha']}.json")
    return rec


@pytest.fixture(scope="session")
def cheap() -> dict[str, dict[str, Any]]:
    return {c: bench_run.run_case(c, 900) for c in ("B1", *CHEAP_GUARD_CASES)}


def _ok(rec: dict[str, Any]) -> dict[str, Any]:
    assert not rec.get("failed"), f"{rec.get('id')} failed:\n{rec.get('stderr', '')[-2000:]}"
    return rec


# ---------------------------------------------------------------- every push: deterministic, a minute or two

@pytest.mark.cheap
def test_b1_output(cheap):
    r, b = _ok(cheap["B1"]), BASE["cases"]["B1"]
    assert r["errors"] == 0
    assert r["files"] == 1      # heart.nc: a one-part job builds no sheet layout without --sheet
    assert r["lines"] <= b["lines"] * 1.10, f"B1 lines {r['lines']} > baseline {b['lines']} + 10 %"
    assert r["minutes"] <= b["minutes"] * 1.10, f"B1 minutes {r['minutes']} > baseline {b['minutes']} + 10 %"


@pytest.mark.cheap
def test_b2_lines():
    """B2's V-bit file (generation only, as `gcodile build` writes it) within the line budget."""
    from gcodile.job import toolpaths_of
    from gcodile.post import to_gcode
    job = cases.b2_job(False)
    tps, _ = toolpaths_of(job)
    lines = to_gcode(job, tps).count("\n")
    assert lines <= BUDGET_B2_LINES, f"B2 V-carving: {lines} lines > budget {BUDGET_B2_LINES}"


@pytest.mark.cheap
@pytest.mark.parametrize(("case", "key", "tol", "rel"), [g for g in GUARDS if g[0] in CHEAP_GUARD_CASES],
                         ids=lambda v: str(v))
def test_cheap_guard(cheap, case, key, tol, rel):
    _guard(case, key, tol, rel, _ok(cheap[case]))


# ---------------------------------------------------------------- nightly: the full run

def test_import_main(scale):
    limit = BUDGET_IMPORT_MAIN * scale
    ts = [cases.import_time()]
    if ts[0] > limit:
        ts.append(cases.import_time())
    assert min(ts) <= limit, f"import gcodile.__main__ {ts} s > {limit:.3f} s"


def _wall(full: dict[str, Any], case: str, limit: float, key: str = "wall") -> tuple[float, list[float]]:
    """The case's time `key` from the full run; over the limit, one more run in a fresh process, the better counts."""
    walls = [_ok(full["cases"][case])[key]]
    if walls[0] is None or walls[0] > limit:
        walls.append(_ok(bench_run.run_case(case, 1800))[key])
    known = [w for w in walls if w is not None]
    assert known, f"{case} {key}: not measured"
    return min(known), walls


def test_b1_wall(full, scale):
    limit = BUDGET_B1_WALL * scale
    w, walls = _wall(full, "B1", limit)
    assert w <= limit, f"B1 {walls} s > {limit:.1f} s"


def test_b2_plain_wall(full, scale):
    assert _ok(full["cases"]["B2-plain"])["lines"] <= BUDGET_B2_LINES
    limit = BUDGET_B2_PLAIN_WALL * scale
    w, walls = _wall(full, "B2-plain", limit)
    assert w <= limit, f"B2 without clearing {walls} s > {limit:.1f} s"


def test_b6_engine(full, scale):
    r = _ok(full["cases"]["B6"])
    if r.get("skipped"):
        pytest.skip(f"B6: {r['skipped']}")
    assert r["returncode"] == 0, r.get("stderr")
    limit = BUDGET_B6_ENGINE * scale
    e, es = _wall(full, "B6", limit, "engine_seconds")
    assert e <= limit, f"B6 engine {es} s > {limit:.2f} s"


@pytest.mark.parametrize(("case", "key", "tol", "rel"), GUARDS, ids=lambda v: str(v))
def test_guard(full, case, key, tol, rel):
    _guard(case, key, tol, rel, _ok(full["cases"][case]))


def test_b3_fit(full):
    r, b = _ok(full["cases"]["B3"]), BASE["cases"]["B3"]
    assert r["ok"], r.get("problems")
    assert abs(r["fit"]["insertion"] - b["fit"]["insertion"]) <= 0.05
    for new, old in zip(r["fit"]["floor_gap"], b["fit"]["floor_gap"]):
        assert abs(new - old) <= 0.05, f"B3 floor gap {r['fit']['floor_gap']} against baseline {b['fit']['floor_gap']}"


def test_every_case_ran(full):
    failed = {c: r.get("stderr", "")[-500:] for c, r in full["cases"].items() if r.get("failed")}
    assert not failed, failed
