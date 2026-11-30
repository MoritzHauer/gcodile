"""Part geometry as shapely polygons in machine coordinates (mm, Y points to the back).

Everything downstream (operations, SVG export) works on shapely geometry, so new
shapes - or shapes imported from SVG/DXF later - plug in without changes elsewhere.
"""
from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.geometry.base import BaseGeometry

from .problems import InputError

if TYPE_CHECKING:
    from matplotlib.path import Path as MplPath


def cubic_bezier(p0, p1, p2, p3, step: float = 0.25) -> np.ndarray:
    """Sample a cubic Bezier curve with roughly `step` mm between points."""
    pts = np.array([p0, p1, p2, p3], dtype=float)
    n = max(8, int(np.ceil(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)) / step)))
    t = np.linspace(0, 1, n)[:, None]
    s = 1 - t
    # products, not `**`: numpy's power for exponents other than 2 runs an AVX-512 routine on CPUs that have it,
    # which rounds differently from the one on other CPUs, and the outline (so the G-code) would follow the CPU
    return s * s * s * pts[0] + 3 * s * s * t * pts[1] + 3 * s * t * t * pts[2] + t * t * t * pts[3]


def fit(geom: BaseGeometry, width: float | None = None, origin=(0.0, 0.0)) -> BaseGeometry:
    """Scale uniformly to `width` (mm) and move the bounding box corner to `origin`."""
    minx, miny, maxx, _ = geom.bounds
    if width is not None:
        f = width / (maxx - minx)
        geom = affinity.scale(geom, f, f, origin=(minx, miny))
        minx, miny, *_ = geom.bounds
    return affinity.translate(geom, origin[0] - minx, origin[1] - miny)


def heart(width: float = 75.0) -> Polygon:
    """Classic heart with a sharp notch on top and a point at the front (low Y)."""
    # Control points drawn in a 90 x 82 SVG box (Y down).
    segments = [
        ((45, 20), (45, 8), (30, 1), (18, 4)),
        ((18, 4), (6, 7), (1, 20), (5, 32)),
        ((5, 32), (9, 45), (30, 60), (45, 77)),
        ((45, 77), (60, 60), (81, 45), (85, 32)),
        ((85, 32), (89, 20), (84, 7), (72, 4)),
        ((72, 4), (60, 1), (45, 8), (45, 20)),
    ]
    pts = np.vstack([cubic_bezier(*s)[:-1] for s in segments])
    pts[:, 1] *= -1  # SVG Y down -> machine Y up
    heart = fit(Polygon(pts), width=width)
    assert isinstance(heart, Polygon)  # moved and scaled, still one polygon
    return heart


SMALL_PARTS = 31.7  # mm, diameter of the small-parts cylinder (EN 71-1, 16 CFR 1501): what fits it is a choking hazard


def min_width(geom: BaseGeometry) -> float:
    """The narrowest width of a shape: the smallest gap between two parallel lines that enclose it (mm).

    A flat piece whose narrowest width is above SMALL_PARTS cannot enter the small-parts cylinder in any
    position: seen along any direction, it still shows that width across.
    """
    hull = geom.convex_hull
    if not isinstance(hull, Polygon):
        return 0.0
    pts = np.array(hull.exterior.coords)[:-1]
    best = np.inf
    for a, b in zip(pts, np.roll(pts, -1, axis=0)):  # the narrowest direction is square to a hull edge
        e = b - a
        n = np.array([-e[1], e[0]]) / np.hypot(*e)
        best = min(best, float(np.max(np.abs((pts - a) @ n))))
    return best


def soften(geom: BaseGeometry, r: float) -> BaseGeometry:
    """Round every corner, inside and outside, to at least radius `r` (mm).

    Also removes webs and slits thinner than 2 r. Use it for edges children touch and to keep
    shapes within what a cutter of radius <= r can follow.
    """
    return geom.buffer(r, quad_segs=16).buffer(-2 * r, quad_segs=16).buffer(r, quad_segs=16)


def text(s: str, height: float, font: str | None = None, step: float = 0.1) -> BaseGeometry:
    """Text as polygons: capital letters `height` mm tall, baseline at Y0, starting at X0.

    `font` is the path to a .ttf/.otf file; default is DejaVu Sans Bold, which ships with
    matplotlib and is therefore always there. Counters (o, a, e) become holes.
    """
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath

    prop = FontProperties(fname=font) if font else FontProperties(family="DejaVu Sans", weight="bold")
    cap = TextPath((0, 0), "H", size=1, prop=prop).get_extents().height
    path = TextPath((0, 0), s, size=height / cap, prop=prop)
    geom: BaseGeometry = Polygon()
    for ring in _flatten(path, step):
        if len(ring) > 2:
            geom = geom.symmetric_difference(Polygon(ring).buffer(0))  # even-odd fill
    if geom.is_empty:
        raise InputError(f"text {s!r} has no outline")
    return geom


def _flatten(path: MplPath, step: float) -> list[np.ndarray]:
    """Closed rings of a matplotlib path, Bezier curves sampled every ~`step` mm."""
    from matplotlib.path import Path as MplPath

    rings: list[np.ndarray] = []
    cur: list[np.ndarray] = []
    for verts, code in path.iter_segments(curves=True, simplify=False):
        pts = np.asarray(verts, dtype=float).reshape(-1, 2)
        if code == MplPath.MOVETO:
            if len(cur) > 2:
                rings.append(np.array(cur))
            cur = [pts[0]]
        elif code == MplPath.LINETO:
            cur.append(pts[0])
        elif code == MplPath.CURVE3:  # quadratic -> cubic with the same shape
            p0, c, p1 = cur[-1], pts[0], pts[1]
            cur.extend(cubic_bezier(p0, p0 + 2 / 3 * (c - p0), p1 + 2 / 3 * (c - p1), p1, step)[1:])
        elif code == MplPath.CURVE4:
            cur.extend(cubic_bezier(cur[-1], pts[0], pts[1], pts[2], step)[1:])
        elif code == MplPath.CLOSEPOLY:
            if len(cur) > 2:
                rings.append(np.array(cur))
            cur = []
    if len(cur) > 2:
        rings.append(np.array(cur))
    return rings


def stroke_text(s: str, height: float, font: str) -> MultiLineString:
    """Single-stroke text as lines (a Hershey .jhf font): capital letters `height` mm tall, baseline at Y0,
    starting at X0. For a groove the width of the cutter, or a laser line; nothing to fill."""
    glyphs = _jhf(font)
    scale = height / 21.0  # Hershey roman: capitals span 21 units
    lines, x = [], 0.0
    for ch in s:
        left, right, strokes = glyphs.get(ord(ch), glyphs[ord("?")])
        lines += [LineString([((x + px - left) * scale, -py * scale) for px, py in st]) for st in strokes]
        x += right - left
    if not lines:
        raise InputError(f"text {s!r} has no strokes")
    return MultiLineString(lines)


@lru_cache(maxsize=4)
def _jhf(path: str) -> dict[int, tuple[int, int, list[list[tuple[int, int]]]]]:
    """A .jhf font: char code -> (left, right, strokes); glyphs are in ASCII order from the space.
    Coordinates are letters, value = letter - 'R' (Y down, baseline at 9); " R" lifts the pen."""
    records, cur, want = [], "", 0
    with open(path, encoding="ascii") as fh:
        raws = fh.read().splitlines()
    for raw in raws:
        if not cur:
            cur, want = raw, 8 + 2 * int(raw[5:8])
        else:
            cur += raw
        if len(cur) >= want:
            records.append(cur[:want])
            cur = ""
    out = {}
    for code, rec in enumerate(records, start=32):
        left, right = ord(rec[8]) - 82, ord(rec[9]) - 82
        strokes: list[list[tuple[int, int]]] = []
        st: list[tuple[int, int]] = []
        for i in range(10, len(rec), 2):
            if rec[i:i + 2] == " R":
                strokes, st = [*strokes, st] if len(st) > 1 else strokes, []
            else:
                st.append((ord(rec[i]) - 82, ord(rec[i + 1]) - 82 - 9))
        if len(st) > 1:
            strokes.append(st)
        out[code] = (left, right, strokes)
    return out

