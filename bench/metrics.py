"""The shared metric: one judge for the `.nc` files of any engine.

- Parse with gcodile's parser, arcs split at 0.02 mm (bench only: `fine_arcs`).
- Sweep the real cutter over the files with `gcodile.sweep`.
- Compare with an ideal surface that depends on no engine: z = -min(d / tan(half angle), max depth) inside the
  drawing, with d the Shapely distance to its outline, and z = 0 outside.

Quality (mm, mm2): wall RMS, max gouge, max material left, floor area left uncut, area cut outside the drawing,
parts lost (deepest cut under 50 % of the part's ideal depth). Efficiency: bytes, lines, arcs, cut and rapid
length, entries into the stock, estimated machine minutes (gcodile's planner, shapeoko-3-xxl: ESTIMATE values,
but the same for every engine). The checker's verdict and worst bite come with it.
"""
from __future__ import annotations

import contextlib
import functools
import math
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

ARC_STEP = 0.02       # mm per piece of a G2/G3 arc
CUT_TOL = 0.05        # mm: a cell counts as cut outside / floor as uncut beyond this
LOST = 0.5            # a part whose deepest cut is under this share of its ideal depth is lost
MACHINE = "shapeoko-3-xxl"


@contextlib.contextmanager
def fine_arcs(step: float = ARC_STEP) -> Iterator[None]:
    """Parse arcs in `step` mm pieces instead of the parser's default, for this block only."""
    from gcodile import gcode
    orig = gcode._arc
    gcode._arc = functools.partial(orig, step=step)  # type: ignore[assignment]
    try:
        yield
    finally:
        gcode._arc = orig  # type: ignore[assignment]


def parse(path: Path):
    from gcodile import gcode
    with fine_arcs():
        return gcode.parse(path.read_text(encoding="ascii", errors="replace"))


ARC = re.compile(rb"^\s*(?:N\d+\s*)?G0?[23](?!\d)", re.M)


def efficiency(paths: list[Path], progs: list | None = None) -> dict[str, Any]:
    """Size and motion of a set of files, summed."""
    from gcodile import check
    from gcodile.config import load_machine
    machine = load_machine(MACHINE)
    progs = progs if progs is not None else [parse(p) for p in paths]
    out: dict[str, Any] = {"files": len(paths), "bytes": 0, "lines": 0, "arcs": 0, "cut_m": 0.0, "rapid_m": 0.0,
                           "entries": 0, "minutes": 0.0}
    for path, prog in zip(paths, progs):
        raw = path.read_bytes()
        out["bytes"] += len(raw)
        out["lines"] += raw.count(b"\n")
        out["arcs"] += len(ARC.findall(raw))
        for s in prog.segments:
            length = math.dist(s.start, s.end)
            if s.rapid:
                out["rapid_m"] += length / 1000
            else:
                out["cut_m"] += length / 1000
            if not s.rapid and s.start[2] >= -1e-6 > s.end[2]:
                out["entries"] += 1
        out["minutes"] += check.estimate_minutes(prog, machine)
    for k in ("cut_m", "rapid_m"):
        out[k] = round(out[k], 3)
    out["minutes"] = round(out["minutes"], 2)
    return out


def grid(region: BaseGeometry, stock: tuple[float, float, float], cell: float, pad: float = 2.0):
    """Cell centres covering the drawing plus `pad`, clipped to the stock."""
    x0, y0, x1, y1 = region.bounds
    x0, y0 = max(0.0, x0 - pad), max(0.0, y0 - pad)
    x1, y1 = min(stock[0], x1 + pad), min(stock[1], y1 + pad)
    nx, ny = max(1, math.ceil((x1 - x0) / cell)), max(1, math.ceil((y1 - y0) / cell))
    return x0, y0, nx, ny


def _distances(boundary: BaseGeometry, xs: np.ndarray, ys: np.ndarray, chunk: int = 200_000) -> np.ndarray:
    """Distance of every point to the outline, in threads (Shapely releases the GIL): exact, unlike a distance
    transform on the grid, whose half-cell error would be larger than the walls' error being measured."""
    import os
    from concurrent.futures import ThreadPoolExecutor
    shapely.prepare(boundary)
    out = np.empty(len(xs))

    def part(k: int) -> None:
        sl = slice(k, k + chunk)
        out[sl] = shapely.distance(boundary, shapely.points(xs[sl], ys[sl]))
    with ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) // 2))) as ex:
        list(ex.map(part, range(0, len(xs), chunk)))
    return out


def ideal_surface(region: BaseGeometry, angle: float, max_depth: float, x0: float, y0: float, cell: float,
                  nx: int, ny: int) -> tuple[np.ndarray, np.ndarray]:
    """(inside mask, ideal heights) [j, i] at the cell centres."""
    xs = x0 + (np.arange(nx) + 0.5) * cell
    ys = y0 + (np.arange(ny) + 0.5) * cell
    gx, gy = np.meshgrid(xs, ys)
    shapely.prepare(region)
    inside = np.asarray(shapely.contains_xy(region, gx, gy), dtype=bool)
    d = np.zeros_like(gx)
    d[inside] = _distances(region.boundary, gx[inside], gy[inside])
    t = math.tan(math.radians(angle / 2))
    return inside, np.where(inside, -np.minimum(d / t, max_depth), 0.0)


def quality(files: list[tuple[Path, Any]], region: BaseGeometry | None, stock: tuple[float, float, float],
            vtool: Any, max_depth: float, cell: float = 0.02) -> dict[str, Any]:
    """Sweep every file with its cutter (in order, on one stock) and compare with the ideal V-carving."""
    from gcodile import sweep
    if region is None or region.is_empty:
        return {"quality": None}
    assert vtool.angle is not None
    x0, y0, nx, ny = grid(region, stock, cell)
    cuts = sweep.join([sweep.cuts(parse(p), t) for p, t in files])
    h = sweep.surface(cuts, x0, y0, cell, nx, ny) if len(cuts) else np.zeros((ny, nx))
    inside, ideal = ideal_surface(region, vtool.angle, max_depth, x0, y0, cell, nx, ny)
    err = h - ideal                           # > 0: material left, < 0: cut too deep
    floor = inside & (ideal <= -max_depth + 1e-9)
    wall = inside & ~floor
    a = cell * cell
    parts = list(getattr(region, "geoms", [region]))
    lost = 0
    for part in parts:
        if part.area < 4 * a:
            continue
        m, _ = ideal_surface(part, vtool.angle, max_depth, x0, y0, cell, nx, ny)
        if not m.any():
            continue
        want = -ideal[m].min()
        got = -h[m].min()
        if got < LOST * want:
            lost += 1
    return {
        "cell": cell,
        "wall_rms": round(float(np.sqrt(np.mean(err[wall] ** 2))) if wall.any() else 0.0, 4),
        "max_gouge": round(max(0.0, float(-err[inside].min())) if inside.any() else 0.0, 4),
        "max_left": round(max(0.0, float(err[inside].max())) if inside.any() else 0.0, 4),
        "floor_mm2": round(float(floor.sum() * a), 2),
        "floor_uncut_mm2": round(float((floor & (h > -max_depth + CUT_TOL)).sum() * a), 2),
        "outside_cut_mm2": round(float((~inside & (h < -CUT_TOL)).sum() * a), 2),
        # the carved area against the drawing (the review's first guard): cut outside plus inside left uncut
        "area_symdiff_mm2": round(float(((h < -CUT_TOL) != inside).sum() * a), 2),
        "parts": len(parts),
        "parts_lost": lost,
    }


# the text of another program's report (`bench/cases.py`); gcodile's own findings carry the number in `value`
BITE = re.compile(r"(?:removes|cut per pass|cuts) ([0-9.]+) mm")
# the findings whose `value` is the deepest bite of the file (ADR 0015: read the value, never the wording)
BITE_CODES = frozenset({"check.cut.too_deep", "check.info.vbit_cut_depth", "check.info.cut_depth"})


def bite_of(findings: list) -> float | None:
    """The worst bite a checker run reports: the `value` of `check.cut.too_deep`, `check.info.vbit_cut_depth` or
    `check.info.cut_depth`. Only the value counts, so the Rust checker's wording cannot change it (ADR 0015)."""
    from gcodile.model.findings import canonical_code
    vals = [float(f.value) for f in findings if canonical_code(f.code) in BITE_CODES and f.value is not None]
    return max(vals) if vals else None


def bite_of_text(text: str) -> float | None:
    vals = [float(v) for v in BITE.findall(text)]
    return max(vals) if vals else None


def worst_bite(outputs: list) -> float | None:
    """Worst bite over a gcodile build's outputs (the V-bit's, measured on the stock the earlier files left)."""
    vals = [b for o in outputs if o.tool.type == "vbit" and (b := bite_of(o.findings)) is not None]
    return max(vals) if vals else None


def checker(files: list[tuple[Path, Any]], stock: tuple[float, float, float], progs: list | None = None,
            material: str = "wood") -> dict[str, Any]:
    """gcodile's checker on every file, each on the stock the files before it left."""
    from gcodile import check
    from gcodile.config import Stock, load_machine, load_materials
    machine = load_machine(MACHINE)
    st = Stock(*stock, material=material)
    progs = progs if progs is not None else [parse(p) for p, _ in files]
    errors, warnings, codes, bites = 0, 0, set(), []
    texts = []
    for n, ((_path, tool), prog) in enumerate(zip(files, progs)):
        before = [(progs[k], files[k][1]) for k in range(n)]
        found = check.check(prog, machine, st, tool, tool.presets.get(st.resolve_preset(load_materials())), before=before)
        errors += sum(f.level == "ERROR" for f in found)
        warnings += sum(f.level == "WARNING" for f in found)
        texts += [f.text for f in found if f.level == "ERROR"]
        codes |= {f.code for f in found if f.code}
        b = bite_of(found)
        if b is not None and tool.type == "vbit":
            bites.append(b)
    return {"errors": errors, "warnings": warnings, "verdict": "ERROR" if errors else "OK",
            "worst_bite": max(bites) if bites else None, "error_texts": sorted(set(texts))[:5]}


def evaluate(files: list[tuple[Path, Any]], region: BaseGeometry | None, stock: tuple[float, float, float],
             vtool: Any, max_depth: float, cell: float = 0.02) -> dict[str, Any]:
    """Every metric for one engine's files on one case."""
    progs = [parse(p) for p, _ in files]
    return {**efficiency([p for p, _ in files], progs), **quality(files, region, stock, vtool, max_depth, cell),
            "check": checker(files, stock, progs)}
