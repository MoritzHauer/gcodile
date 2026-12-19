"""Arc output (`post.fit_arcs`): G2/G3 instead of runs of short lines, off by default."""
import functools
import importlib.util
import re
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from shapely import affinity

from gcodile import Job, Stock, gcode, sweep
from gcodile.check import check
from gcodile.config import load_machine
from gcodile.job import build, resolved, toolpaths_of
from gcodile.ops import prepare_pockets
from gcodile.post import ARC_TOL, fit_arcs, to_gcode
from gcodile.shapes import text
from gcodile.toolpath import Move, Toolpath
from gcodile.vcarve import VCarve

ROOT = Path(__file__).resolve().parent.parent
MACHINE = load_machine("shapeoko-3-xxl")
FINE = 0.01   # mm: arcs parsed in pieces this long, so the comparison sees the arc itself
SLACK = 1e-3  # mm: what writing the coordinates to 3 decimals may add


def heart_job():
    spec = importlib.util.spec_from_file_location("heart", ROOT / "projects/heart/job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return resolved(mod.job())


def fine(code: str) -> gcode.Program:
    orig = gcode._arc
    gcode._arc = functools.partial(orig, step=FINE)  # type: ignore[assignment]
    try:
        return gcode.parse(code)
    finally:
        gcode._arc = orig  # type: ignore[assignment]


def _poly(segs) -> np.ndarray:
    return np.array([segs[0].start] + [s.end for s in segs], dtype=float)


def _far(p: np.ndarray, q: np.ndarray) -> float:
    """How far the points p get from the polyline q at most (3D)."""
    a, d = q[:-1], q[1:] - q[:-1]
    t = np.clip(((p[:, None] - a[None]) * d[None]).sum(2) / np.maximum((d * d).sum(1), 1e-30)[None], 0, 1)
    return float(np.sqrt(((p[:, None] - (a[None] + t[..., None] * d[None])) ** 2).sum(2)).min(1).max())


def deviation(lines: str, arcs: str) -> tuple[float, int]:
    """Walk both files side by side: every G2/G3 of `arcs` against the run of lines in `lines` it replaced, both
    ways round. The rest must be the same moves. Returns the largest distance and the number of arcs."""
    def groups(prog):
        out: dict[int, list] = {}
        for s in prog.segments:
            out.setdefault(s.line, []).append(s)
        return [v for _, v in sorted(out.items())]
    lp, ap = groups(fine(lines)), groups(fine(arcs))
    is_arc = {no for no, t in enumerate(arcs.splitlines(), 1) if t.startswith(("G2 ", "G3 "))}
    near = lambda grp, end: np.abs(np.array(grp[-1].end) - end).max() < SLACK + 1e-4
    k, worst, n = 0, 0.0, 0
    for g in ap:
        end, run = np.array(g[-1].end), list[gcode.Segment]()
        while not run or not near(run, end):
            run += lp[k]
            k += 1
        if g[0].line in is_arc:
            while k < len(lp) and near(lp[k], end):  # a last tiny line the arc took along
                run += lp[k]
                k += 1
            worst, n = max(worst, _far(_poly(g), _poly(run)), _far(_poly(run), _poly(g))), n + 1
        else:
            assert len(run) == 1 and np.allclose(run[0].start, g[0].start, atol=SLACK + 1e-4)
    assert k == len(lp)
    return worst, n


def swept_difference(lines: str, arcs: str, tool, stock: Stock, cell: float = 0.1) -> float:
    """Largest height difference of the surfaces the two files leave (exact sweep at the cell centres)."""
    x0, y0, x1, y1 = stock.bounds
    nx, ny = int((x1 - x0) / cell), int((y1 - y0) / cell)
    h = [sweep.surface(sweep.cuts(fine(t), tool), x0, y0, cell, nx, ny) for t in (lines, arcs)]
    return float(np.abs(h[0] - h[1]).max())


def verdict(code: str, job: Job, tool) -> dict:
    found = check(gcode.parse(code), job.machine, job.stock, tool, tool.presets.get(job.preset))
    return {level: sorted(re.sub(r"line \d+", "line N", f.text) for f in found if f.level == level)
            for level in ("ERROR", "WARNING")}


def circle_job(z_end: float = -0.3, n: int = 720, tool: str = "v-60deg-1f") -> Job:
    """One circle (r 20 mm) of n straight pieces around (50, 50); Z goes from -0.3 to `z_end` along it."""
    t = np.linspace(0, 2 * np.pi, n + 1)
    z = np.linspace(-0.3, z_end, n + 1)
    moves = [Move(70, 50, 5), Move(70, 50, -0.3, 50)]
    moves += [Move(50 + 20 * np.cos(a), 50 + 20 * np.sin(a), zz, 180) for a, zz in zip(t[1:], z[1:])]
    moves += [Move(moves[-1].x, moves[-1].y, 5)]
    return resolved(Job("circle", MACHINE, Stock(100, 100, 12, material="multiplex"),
               operations=[_Fixed(Toolpath(tool, 18000, moves, "circle"))]))


class _Fixed:
    def __init__(self, tp: Toolpath):
        self.tp = tp

    def generate(self, job):
        return self.tp


def _both(job: Job) -> tuple[str, str, Toolpath]:
    tps, _ = toolpaths_of(prepare_pockets(job))
    return to_gcode(job, tps), to_gcode(job, tps, arcs=True), tps[0]


@pytest.mark.parametrize("z_end", [-0.3, -0.5])  # flat, and a helix down by 0.2 mm
def test_circle_as_arcs_passes_the_checker_and_matches_the_lines(z_end):
    job = circle_job(z_end)
    lines, arcs, tp = _both(job)
    tool = job.tool(tp.tool_id)
    assert arcs.count("\n") < 30 < 700 < lines.count("\n")
    assert "\nG3 " in arcs and "\nG2 " not in arcs  # this circle runs counter-clockwise
    dev, n = deviation(lines, arcs)
    assert n >= 4 and dev <= ARC_TOL + SLACK
    assert verdict(arcs, job, tool) == verdict(lines, job, tool) == {"ERROR": [], "WARNING": []}
    inv_t = 1 / np.tan(np.radians(tool.angle / 2))  # a V-bit's surface moves this much per mm sideways
    assert swept_difference(lines, arcs, tool, job.stock) <= (ARC_TOL + SLACK) * inv_t


def test_lettering_as_arcs_passes_the_checker_and_matches_the_lines():
    region = affinity.translate(text("Go", 12), 10, 10)
    job = resolved(Job("go", MACHINE, Stock(40, 32, 12, material="multiplex"),
              [VCarve(region, "v-60deg-1f", 1.5, clear_floor=False)]))
    lines, arcs, tp = _both(job)
    tool = job.tool(tp.tool_id)
    assert len(arcs) < 0.7 * len(lines)
    dev, n = deviation(lines, arcs)
    assert n > 20 and dev <= ARC_TOL + SLACK
    found = {c: verdict(c, job, tool) for c in (lines, arcs)}
    assert found[arcs] == found[lines] and not found[arcs]["ERROR"]
    inv_t = 1 / np.tan(np.radians(tool.angle / 2))
    assert swept_difference(lines, arcs, tool, job.stock) <= (ARC_TOL + SLACK) * inv_t


def test_without_arcs_the_gcode_is_as_before():
    """Off by default, and then byte for byte the committed example (written before arcs existed)."""
    job = prepare_pockets(heart_job())
    assert not job.arcs
    tps, _ = toolpaths_of(job)
    assert to_gcode(job, tps) == (ROOT / "projects/heart/out/heart.nc").read_text(encoding="ascii")
    assert to_gcode(job, tps, arcs=False) == to_gcode(job, tps)


def test_only_runs_on_an_arc_become_arcs():
    coarse = circle_job(n=12)  # a 12-gon: its sides bulge 0.68 mm from the circle
    lines, arcs, _ = _both(coarse)
    assert arcs == lines
    wavy = circle_job()
    tp = wavy.operations[0].tp
    tp.moves[2:-1] = [replace(m, z=-0.3 - 0.05 * (k % 2)) for k, m in enumerate(tp.moves[2:-1])]  # Z zigzags
    lines, arcs, _ = _both(wavy)
    assert arcs == lines
    # rapids and moves at another feed break a run
    moves = [Move(0, 0, -1, 100)] + [Move(20 * np.cos(a) - 20, 20 * np.sin(a), -1, 180 if k % 3 else 200)
                                     for k, a in enumerate(np.linspace(0, 1, 40)[1:])]
    assert all(isinstance(m, Move) for m in fit_arcs(Move(0, 0, 5), moves))


def test_arcs_need_a_controller_that_runs_them():
    job = circle_job()
    tps, _ = toolpaths_of(job)
    no_arcs = replace(job, machine=replace(MACHINE, mill=replace(MACHINE.as_mill(), arcs=False)))
    with pytest.raises(ValueError, match="G2/G3"):
        to_gcode(no_arcs, tps, arcs=True)
    assert to_gcode(no_arcs, tps) == to_gcode(job, tps)  # lines still work


def test_build_with_arcs(tmp_path):
    job = replace(heart_job(), arcs=True)
    [out] = build(job, tmp_path)
    code = out.nc.read_text(encoding="ascii")
    assert "\nG2 " in code or "\nG3 " in code
    assert not [f for f in out.findings if f.level in ("ERROR", "WARNING")]
    assert "## Arcs" in (tmp_path / "SETUP.md").read_text(encoding="utf-8")
