"""Exact curves to polylines, and outlines to regions: the core's reading of a job v3 operation's `segments`.

A host sends a shape as subpaths of segments (protocol-v3.md "How v3 generalizes job.json v2"). Each subpath is a
list whose first item is its start point and every further item a segment to its `to` point:

    [{"to": [x, y]},                                   start (the first item: a move)
     {"to": [x, y]},                                   a straight line
     {"to": [x, y], "bulge": b},                       an arc, endpoint-anchored: b = tan(angle / 4), > 0 counter-clockwise
     {"to": [x, y], "c1": [x, y], "c2": [x, y]}]       a cubic Bezier with its two control points

Curves are flattened to straight pieces at most `tolerance` from the curve; a subpath whose end lies within `close`
of its start is closed. The defaults are the Inkscape extension's (`FLAT`, `CLOSE` in `inkscape/gcodile_common.py`),
and so is the rule that groups rings into a region (`region_of`): the largest ring is the outline, the others are
its holes, and a ring outside the outline means the shape holds several separate shapes. Plain data and the standard
library only, so a Rust port reads the same.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

TOLERANCE = 0.05   # mm: a curve becomes straight pieces at most this far from it
CLOSE = 0.01       # mm: a subpath whose end is this close to its start counts as closed
PRECISION = 4      # decimals kept of every point (0.1 µm), as the extension writes them

Point = tuple[float, float]


class SegmentError(ValueError):
    """A segment that is not one of the three shapes above (the message says which item)."""


def _point(v: object, where: str) -> Point:
    if (not isinstance(v, (list, tuple)) or len(v) != 2
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in v)):
        raise SegmentError(f"{where} must be a point [x, y] of two finite numbers")
    return float(v[0]), float(v[1])


MAX_ARC_POINTS = 100_000   # one arc at most; a full turn of 1 m radius at 1 µm takes about 2200


def _arc(a: Point, b: Point, bulge: float, tol: float) -> list[Point]:
    """The points after `a` of the arc from `a` to `b` whose bulge is tan(angle / 4)."""
    chord = math.dist(a, b)
    if abs(bulge) < 1e-12 or chord < 1e-12:
        return [b]
    theta = 4 * math.atan(bulge)                    # signed sweep angle
    r = chord / (2 * abs(math.sin(theta / 2)))
    # the centre: from the chord's midpoint along its left normal by (chord / 2) / tan(theta / 2), which is on the
    # left for a counter-clockwise arc under a half turn and on the right past it (and mirrored for clockwise)
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    ux, uy = (b[0] - a[0]) / chord, (b[1] - a[1]) / chord
    off = (chord / 2) / math.tan(theta / 2)
    cx, cy = mx - uy * off, my + ux * off
    if tol >= r:
        step = math.pi / 2
    elif tol / r > 1e-6:
        step = 2 * math.acos(1 - tol / r)
    else:   # 1 - tol / r loses its digits here (and is 1.0 below 1e-16): the same angle, without the cancellation
        step = 4 * math.asin(math.sqrt(tol / (2 * r)))
    n = max(1, math.ceil(abs(theta) / step))
    if n > MAX_ARC_POINTS:
        raise SegmentError(f"an arc of radius {r:g} mm would need {n} points at tolerance {tol:g} mm; "
                           "give a larger tolerance")
    a0 = math.atan2(a[1] - cy, a[0] - cx)
    pts = [(cx + r * math.cos(a0 + theta * i / n), cy + r * math.sin(a0 + theta * i / n)) for i in range(1, n)]
    return [*pts, b]


def _cubic(p0: Point, p1: Point, p2: Point, p3: Point, tol: float, depth: int = 0) -> list[Point]:
    """The points after `p0` of the cubic Bezier, split until both control points lie within `tol` of the chord
    (the curve stays inside its control polygon, so it is then within `tol` of the straight piece)."""
    def off(p: Point) -> float:
        dx, dy = p3[0] - p0[0], p3[1] - p0[1]
        n = math.hypot(dx, dy)
        if n < 1e-12:
            return math.dist(p, p0)
        return abs(dx * (p[1] - p0[1]) - dy * (p[0] - p0[0])) / n
    if depth >= 16 or max(off(p1), off(p2)) <= tol:
        return [p3]
    mid = lambda a, b: ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    a, b, c = mid(p0, p1), mid(p1, p2), mid(p2, p3)
    d, e = mid(a, b), mid(b, c)
    m = mid(d, e)
    return _cubic(p0, a, d, m, tol, depth + 1) + _cubic(m, e, c, p3, tol, depth + 1)


def flatten(subpath: Sequence[object], tolerance: float = TOLERANCE, where: str = "subpath") -> list[Point]:
    """The polyline of one subpath (unrounded), its start point first."""
    if not isinstance(subpath, (list, tuple)) or not subpath:
        raise SegmentError(f"{where} must be a non-empty list of segments")
    pts: list[Point] = []
    for i, seg in enumerate(subpath):
        at = f"{where} item {i}"
        if not isinstance(seg, dict) or "to" not in seg:
            raise SegmentError(f"{at} must be an object with a 'to' point")
        to = _point(seg["to"], f"{at} 'to'")
        if i == 0:
            pts.append(to)
            continue
        if "bulge" in seg:
            b = seg["bulge"]
            if not isinstance(b, (int, float)) or isinstance(b, bool) or not math.isfinite(b):
                raise SegmentError(f"{at} 'bulge' must be a finite number")
            pts += _arc(pts[-1], to, float(b), tolerance)
        elif "c1" in seg or "c2" in seg:
            pts += _cubic(pts[-1], _point(seg.get("c1"), f"{at} 'c1'"), _point(seg.get("c2"), f"{at} 'c2'"), to,
                          tolerance)
        else:
            pts.append(to)
    return pts


def rings(subpaths: Sequence[object], tolerance: float = TOLERANCE, close: float = CLOSE,
          precision: int = PRECISION) -> list[tuple[list[Point], bool]]:
    """Every subpath as (points, closed), rounded like the extension's `rings_mm`: repeated points dropped, a closed
    ring without its repeated end point, subpaths of fewer than two points left out."""
    if not isinstance(subpaths, (list, tuple)):
        raise SegmentError("segments must be a list of subpaths")
    out = []
    for k, sub in enumerate(subpaths):
        pts: list[Point] = []
        for x, y in flatten(sub, tolerance, f"subpath {k}"):
            p = (round(x, precision), round(y, precision))
            if not pts or p != pts[-1]:
                pts.append(p)
        if len(pts) < 2:
            continue
        closed = math.dist(pts[0], pts[-1]) <= close
        if closed:
            pts = pts[:-1]
        out.append((pts, closed))
    return out


def area(pts: Sequence[Point]) -> float:
    """Signed area (counter-clockwise positive)."""
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, [*pts[1:], *pts[:1]]))


def inside(pt: Point, ring: Sequence[Point]) -> bool:
    """Whether `pt` lies inside `ring` (even-odd crossing test)."""
    x, y, hit = pt[0], pt[1], False
    for (x1, y1), (x2, y2) in zip(ring, [*ring[1:], *ring[:1]]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


@dataclass
class Region:
    """A closed shape's rings grouped as the extension groups them: the largest is the outline."""
    outer: list[Point]
    holes: list[list[Point]] = field(default_factory=list)
    open: bool = False          # some ring is not closed
    separate: bool = False      # a ring lies outside the outline: several separate shapes in one


def region_of(found: list[tuple[list[Point], bool]]) -> Region | None:
    """The outline-and-holes reading of rings (cut out, cut hole, pocket), None when there is none."""
    if not found:
        return None
    ordered = sorted(found, key=lambda r: -abs(area(r[0])))
    outer = ordered[0][0]
    holes = [pts for pts, _ in ordered[1:]]
    return Region(outer, holes, open=not all(c for _, c in found),
                  separate=any(not inside(h[0], outer) for h in holes))
