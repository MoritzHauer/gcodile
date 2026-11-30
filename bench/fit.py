"""The shared inlay fit: how far a plug goes into its pocket, judged from the two boards' `.nc` files alone.

1. Sweep the pocket files on the base board and the plug files on the plug board (`gcodile.sweep`, real cutters).
2. Turn the plug over: mirror it left to right about `mirror_x` and upside down, its carved face now facing down.
3. Push it in until it first touches the pocket: the insertion E.

Heights are mm with 0 = the board's top. With the pocket's surface P and the plug's surface Q (both <= 0), the
plug's underside after turning is L(x, y) = -Q(mirror_x - x, y), and after pushing in L - E. First contact:
E = min(L - P) over the grid; the gap left is L - E - P >= 0.

Reported: E, the contact point, the gap on the pocket floor (min..max), the gap on the walls (median, p90) and the
top seam: open pocket at the board's top that the plug does not fill, as an area and as a mean width along the
drawing's outline. Engine-independent, like `bench.metrics`.

`keep` is the piece of the plug board that goes in, for an engine that leaves the plug in its blank (gcarve cuts
a margin rectangle round the plug and leaves the rest of the board standing: the user saws the plug free along
it). Outside `keep` there is no plug. gcodile cuts its plug free itself (`keep` None).
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from shapely.geometry.base import BaseGeometry

from bench.metrics import grid, parse

FLOOR_TOL = 0.05     # mm above the deepest pocket floor that still counts as floor
OPEN = 0.02          # mm: a pocket cell deeper than this is open at the top


def fit(pocket: list[tuple[Path, Any]], plug: list[tuple[Path, Any]], mirror_x: float, region: BaseGeometry,
        stock: tuple[float, float, float], cell: float = 0.02, pad: float = 3.0,
        keep: BaseGeometry | None = None) -> dict[str, Any]:
    import shapely

    from gcodile import sweep
    x0, y0, nx, ny = grid(region, stock, cell, pad)

    def surface(files: list[tuple[Path, Any]], mirror: float | None) -> np.ndarray:
        c = sweep.join([sweep.cuts(parse(p), t, mirror_x=mirror) for p, t in files])
        return sweep.surface(c, x0, y0, cell, nx, ny) if len(c) else np.zeros((ny, nx))

    p = surface(pocket, None)
    under = -surface(plug, mirror_x)            # the turned plug's underside, before pushing in
    if keep is not None:
        xs = x0 + (np.arange(nx) + 0.5) * cell
        ys = y0 + (np.arange(ny) + 0.5) * cell
        gx, gy = np.meshgrid(xs, ys)
        under = np.where(shapely.contains_xy(keep, gx, gy), under, np.inf)
    d = under - p
    k = int(np.argmin(d))
    e = float(d.flat[k])
    gap = d - e
    j, i = divmod(k, nx)
    floor = p <= p.min() + FLOOR_TOL
    walls = (p < -OPEN) & ~floor
    seam = (p < -OPEN) & (under - e > OPEN)     # open at the top, the plug not up to the top there
    gap = np.where(np.isfinite(gap), gap, np.nan)
    a = cell * cell
    length = region.boundary.length or math.nan
    out: dict[str, Any] = {
        "cell": cell,
        "insertion": round(e, 4),
        "contact": [round(x0 + (i + 0.5) * cell, 2), round(y0 + (j + 0.5) * cell, 2), round(float(p[j, i]), 3)],
        "pocket_depth": round(float(-p.min()), 4),
        "floor_gap": ([round(float(np.nanmin(gap[floor])), 4), round(float(np.nanmax(gap[floor])), 4)]
                      if floor.any() else None),
        "wall_gap_p50": round(float(np.nanmedian(gap[walls])), 4) if walls.any() else None,
        "wall_gap_p90": round(float(np.nanpercentile(gap[walls], 90)), 4) if walls.any() else None,
        "seam_mm2": round(float(seam.sum() * a), 2),
        "seam_width": round(float(seam.sum() * a / length), 4),
    }
    return out
