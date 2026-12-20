"""Cutter passes shared by V-carving (vcarve.py) and the V-inlay planner (inlay.py): the moves of one tool,
rows across a floor, and ladders (passes of rising depth that carry on from one another without lifting)."""
from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import shapely
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .medial import polygons
from .model import cancel as cancels
from .ops import RETRACT
from .toolpath import Move

LINK = 10.0             # mm: longest feed move at depth between two floor rows
NEAR = 1.0              # mm: a corner's ladder pass carries on from the one above only this close to its end


# ---------------------------------------------------------------- moves

class Cutting:
    """Collects the moves of one tool. Rapids only above the stock: over to a start at safe height, down to
    RETRACT above the top, then a plunge at the plunge feed."""

    def __init__(self, safe_z: float, feed: float, plunge: float):
        self.safe_z, self.feed, self.plunge = safe_z, feed, plunge
        self.moves: list[Move] = []
        self.pos: tuple[float, float, float] | None = None
        self.descent = 0.0     # mm fed downwards at the plunge feed through space that is already cut

    def lift(self) -> None:
        if self.pos is not None and self.pos[2] < self.safe_z:
            self.moves.append(Move(self.pos[0], self.pos[1], self.safe_z))
            self.pos = (self.pos[0], self.pos[1], self.safe_z)

    def enter(self, x: float, y: float, z: float, cut_to: float = 0.0) -> None:
        """Go to (x, y, z) from above. `cut_to` = the height the stock is already cut down to here."""
        self.lift()
        self.moves += [Move(x, y, self.safe_z), Move(x, y, RETRACT), Move(x, y, z, self.plunge)]
        self.descent += max(0.0, -max(cut_to, z))
        self.pos = (x, y, z)

    def to(self, x: float, y: float, z: float) -> None:
        """Feed in a straight line. Going down, the feed is lowered until the bit sinks no faster than the
        plunge feed."""
        assert self.pos is not None
        dx, dy, dz = x - self.pos[0], y - self.pos[1], z - self.pos[2]
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length < 1e-9:
            return
        feed = self.feed
        if dz < 0 and -dz * feed > self.plunge * length:
            # below 1 um sideways the G-code (3 decimals) shows a plain plunge: give it the plunge feed
            feed = max(1.0, math.floor(self.plunge * length / -dz)) if dx * dx + dy * dy > 1e-6 else self.plunge
        self.moves.append(Move(x, y, z, feed))
        self.pos = (x, y, z)

    def along(self, pts) -> None:
        for p in pts:
            self.to(float(p[0]), float(p[1]), float(p[2]))

    def at(self, x: float, y: float, tol: float = 1e-9) -> bool:
        return self.pos is not None and abs(self.pos[0] - x) <= tol and abs(self.pos[1] - y) <= tol


# ---------------------------------------------------------------- lines

def polylines(g: BaseGeometry) -> list[np.ndarray]:
    """The lines of a geometry as point arrays (n, 2), pieces that touch joined."""
    if g.is_empty:
        return []
    if g.geom_type in ("MultiLineString", "GeometryCollection"):
        parts = [p for p in getattr(g, "geoms", []) if p.geom_type in ("LineString", "LinearRing") and not p.is_empty]
        g = shapely.line_merge(shapely.MultiLineString([list(p.coords) for p in parts])) if parts else g
    lines = [g] if g.geom_type in ("LineString", "LinearRing") else [
        p for p in getattr(g, "geoms", []) if p.geom_type in ("LineString", "LinearRing")]
    return [np.asarray(ln.coords)[:, :2] for ln in lines if ln.length > 1e-7]


def rings(g: BaseGeometry) -> list[np.ndarray]:
    return [np.asarray(r.coords)[:, :2] for p in polygons(g) for r in [p.exterior, *p.interiors]]


def link(a, b) -> BaseGeometry:
    return LineString([a, b]) if math.dist(a, b) > 1e-12 else Point(a)


# ---------------------------------------------------------------- ladders

Chain = list[tuple[float, np.ndarray]]      # passes cut one after the other without lifting: (depth, points)


def join_lines(parts: list[np.ndarray], clear: Callable[[BaseGeometry], bool], closed: list[bool]) -> list[np.ndarray]:
    """Lines of one depth joined into as few as possible: the nearest next, over a straight move where
    `clear` allows it. A closed line may be entered anywhere."""
    todo = list(range(len(parts)))
    out: list[np.ndarray] = []
    while todo:
        if len(todo) % 64 == 0:
            cancels.check()
        if out:
            here = out[-1][-1]
            best = (NEAR, -1, 0)
            for i in todo:
                p = parts[i]
                ks = range(len(p) - 1) if closed[i] else (0, len(p) - 1)
                d = np.hypot(*(p[list(ks)] - here).T)
                j = int(np.argmin(d))
                if d[j] < best[0]:
                    best = (float(d[j]), i, list(ks)[j])
            _, i, k = best
            if i >= 0:
                p = parts[i]
                p = np.vstack([p[k:-1], p[:k + 1]]) if closed[i] else (p[::-1] if k else p)
                if clear(link(here, p[0])):
                    out[-1] = np.vstack([out[-1], p])
                    todo.remove(i)
                    continue
        out.append(parts[todo.pop(0)])
    return out


def ladder(depths: list[float], levels: list[list[np.ndarray]],
            clear: Callable[[int, BaseGeometry], bool], near: float = NEAR) -> list[Chain]:
    """Passes of rising depth as chains. A pass carries on from the end of a pass one level above when it
    starts within `near` of it and the straight move between them, made at the upper level, is clear there
    (`clear(level, move)`)."""
    chains: list[Chain] = []
    above: list[int] = []
    for k, parts in enumerate(levels):
        cancels.check()
        here: list[int] = []
        for pts in parts:
            best: tuple[float, int, bool] | None = None
            for ci in above:
                if ci in here:
                    continue
                end = chains[ci][-1][1][-1]
                d0, d1 = math.dist(end, pts[0]), math.dist(end, pts[-1])
                if min(d0, d1) <= near and (best is None or min(d0, d1) < best[0]):
                    best = (min(d0, d1), ci, d1 < d0)
            if best is not None:
                _, ci, flip = best
                q = pts[::-1] if flip else pts
                if clear(k - 1, link(chains[ci][-1][1][-1], q[0])):
                    chains[ci].append((depths[k], q))
                    here.append(ci)
                    continue
            chains.append([(depths[k], pts)])
            here.append(len(chains) - 1)
        above = here
    return chains


# ---------------------------------------------------------------- floors

def hatch(region: BaseGeometry, spacing: float) -> list[np.ndarray]:
    """Rows across a region, `spacing` apart, from its front edge."""
    if region.is_empty:
        return []
    x0, y0, x1, y1 = region.bounds
    rows: list[np.ndarray] = []
    cancels.check()
    for y in np.arange(y0, y1 + spacing, spacing):
        rows += polylines(LineString([(x0 - 1, y), (x1 + 1, y)]).intersection(region))
    return rows


def serpentine(rows: list[np.ndarray], region: BaseGeometry, start: tuple[float, float]) -> list[np.ndarray]:
    """Rows joined into paths, the nearest row end next. Two rows are joined by a straight move at depth only
    where that move stays inside the region that is being cleared."""
    if not rows:
        return []
    reach = region.buffer(1e-6)
    shapely.prepare(reach)
    ends = np.array([[r[0], r[-1]] for r in rows])
    left = np.ones(len(rows), dtype=bool)
    here = np.array(start, dtype=float)
    paths: list[list[np.ndarray]] = []
    while left.any():
        idx = np.flatnonzero(left)
        if len(idx) % 64 == 0:
            cancels.check()
        d = np.hypot(*(ends[idx] - here).transpose(2, 0, 1))
        j = int(np.argmin(d))
        i, k = int(idx[j // 2]), j % 2
        row = rows[i][::-1] if k else rows[i]
        gap = float(d.flat[j])
        if paths and gap <= LINK and reach.covers(link(here, row[0])):
            paths[-1].append(row)
        else:
            paths.append([row])
        left[i] = False
        here = row[-1]
    return [np.vstack(p) for p in paths]


def cut_rows(c: Cutting, paths: list[np.ndarray], depth: float, stepdown: float | None, cut: BaseGeometry) -> None:
    """Cut paths at `depth`. With a stepdown each path is cut back and forth, one stepdown deeper each way,
    without lifting: the same line at every level, so no pass meets more than one stepdown of material."""
    for pts in paths:
        cancels.check()
        levels = max(1, math.ceil(depth / stepdown - 1e-9)) if stepdown else 1
        for level in range(1, levels + 1):
            z = -min(level * stepdown, depth) if stepdown else -depth
            if level == 1:
                c.enter(pts[0][0], pts[0][1], z, -depth if cut.covers(Point(pts[0])) else 0.0)
            else:
                c.to(pts[0][0], pts[0][1], z)
            c.along(np.column_stack([pts[1:], np.full(len(pts) - 1, z)]))
            pts = pts[::-1]
    c.lift()


def cut_chains(c: Cutting, chains: list[Chain], start: tuple[float, float]) -> None:
    """Cut ladder chains, the nearest next. Inside a chain: over to the next pass at the level of the last,
    then straight down to its own."""
    todo = list(chains)
    here = start
    while todo:
        cancels.check()
        chain = todo.pop(int(np.argmin([math.dist(here, ch[0][1][0]) for ch in todo])))
        for n, (depth, pts) in enumerate(chain):
            x, y = float(pts[0][0]), float(pts[0][1])
            if n == 0:
                c.enter(x, y, -depth, -depth)
            else:
                assert c.pos is not None
                c.to(x, y, c.pos[2])
                c.to(x, y, -depth)
            c.along(np.column_stack([pts[1:], np.full(len(pts) - 1, -depth)]))
        here = (float(chain[-1][1][-1][0]), float(chain[-1][1][-1][1]))
    c.lift()


def wide(floor: BaseGeometry, radius: float) -> BaseGeometry:
    """The parts of a floor the flat cutter fits into."""
    return unary_union([p for p in polygons(floor) if not p.buffer(-radius, quad_segs=16).is_empty])
