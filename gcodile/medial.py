"""The medial axis of a region: the lines whose points are equally far from two parts of the outline.

A V-bit that runs along them, deeper where the outline is further away, cuts the region's walls on both sides
at once. The lines come from the Voronoi diagram of the outline's segments (pyvoronoi, Boost.Polygon): straight
where two edges or two corners face each other, a parabola between a corner and an edge. Every point carries
its exact distance to the outline, computed from the two outline parts and not from the diagram.

With the optional native extension installed, `medial_paths_from_rings` runs the same walk in Rust (kernel
`medial_paths`, crate `gcodile-vcarve`, with boostvoronoi, a Rust port of Boost.Polygon's Voronoi; ADR 0016), and
pyvoronoi is not imported. `GCODILE_NATIVE=0` or `GCODILE_NATIVE_DISABLE=medial_paths` keeps it in Python.
Otherwise pyvoronoi is loaded on first use by V-carve and V-inlay (and raises EngineMissing if unavailable).
`backends()` names the engines in use, for the setup sheet and `package.Result.backends`.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from . import _native
from .model import cancel as cancels
from .model.geometry import Polygon2D, Region, Ring2D
from .problems import InputError, Unsupported

SCALE = 100_000        # diagram units per mm (the outline is rounded to 0.01 um)
INT_LIMIT = 2 ** 30    # Boost Voronoi takes 32-bit integers; keep a factor of two in hand

GEOMETRY_BACKEND = "shapely/GEOS"
NATIVE_VORONOI = "boostvoronoi (gcodile-vcarve)"
PYTHON_VORONOI = "pyvoronoi"


def backends() -> dict[str, str]:
    """The engines V-carve and V-inlay use right now (ADR 0016): the geometry library and the Voronoi diagram."""
    native = _native.kernel("medial_paths") is not None
    return {"geometry": GEOMETRY_BACKEND, "voronoi": NATIVE_VORONOI if native else PYTHON_VORONOI}


class EngineMissing(Unsupported, RuntimeError):
    """pyvoronoi is not installed."""


@dataclass
class MedialPath:
    """One line of the medial axis. `xy` (n, 2) are its points in order, `rho` (n,) their distance to the
    outline. Between two points the true line and its distance differ from the straight line by at most the
    `xy_error` asked for. `a` and `b` number the junctions at its ends (lines that meet share the number)."""
    xy: np.ndarray
    rho: np.ndarray
    a: int
    b: int


def _engine():
    try:
        import pyvoronoi
    except ImportError as e:   # pragma: no cover - exercised by a test that hides the module
        raise EngineMissing("pyvoronoi is not installed") from e
    return pyvoronoi


def polygons(g: BaseGeometry) -> list[Polygon]:
    """Non-empty Polygon parts of a shapely geometry."""
    if isinstance(g, Polygon):
        return [] if g.is_empty else [g]
    return [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon) and not p.is_empty]


def _ring_from_coords(coords) -> Ring2D:
    pts = [(float(p[0]), float(p[1])) for p in coords]
    if len(pts) > 1 and pts[-1] == pts[0]:
        pts.pop()
    return Ring2D(tuple(pts))


def _region_from_shapely(polys: list[Polygon]) -> Region:
    return Region(tuple(
        Polygon2D(
            outer=_ring_from_coords(poly.exterior.coords),
            holes=tuple(_ring_from_coords(hole.coords) for hole in poly.interiors),
        )
        for poly in polys
    ))


def _closed_ring_array(ring: Ring2D) -> np.ndarray:
    pts = np.asarray(ring.points, dtype=float)
    if pts.size == 0:
        return np.zeros((0, 2), dtype=float)
    if pts.ndim != 2 or pts.shape[1] < 2:
        raise InputError("the outline ring must contain 2D (x, y) points")
    pts = pts[:, :2]
    if len(pts) == 1 or not np.array_equal(pts[0], pts[-1]):
        pts = np.vstack([pts, pts[0:1]])
    return pts


def _dist_seg(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Distance of points p (n, 2) to the segment a-b."""
    v = b - a
    u = np.clip(((p - a) @ v) / (v @ v), 0.0, 1.0)
    return np.hypot(*(p - (a + u[:, None] * v)).T)


def _refine(f, u0: float, u1: float, tol: float, depth: int = 0) -> list[float]:
    """Parameters between u0 and u1 (u1 included) so that straight lines between the points f(u) stay within
    tol of f: sideways error plus distance error. f(u) -> (x, y, rho)."""
    p0, p1 = f(u0), f(u1)

    def off(w: float) -> float:
        q = f(u0 + w * (u1 - u0))
        dx, dy, dr = (q[k] - ((1 - w) * p0[k] + w * p1[k]) for k in range(3))
        return math.hypot(dx, dy) + abs(dr)

    # a parabola is furthest from its chord in the middle; the look off-centre is for the other curves
    if depth >= 20 or (off(0.5) <= tol and off(0.25) <= tol and off(0.75) <= tol):
        return [u1]
    um = (u0 + u1) / 2
    return _refine(f, u0, um, tol, depth + 1) + _refine(f, um, u1, tol, depth + 1)


def _straight(va: np.ndarray, vb: np.ndarray, site: tuple) -> Callable[[float], tuple[float, float, float]]:
    """A straight line of the diagram from va to vb: u in 0..1 -> (x, y, distance to the outline part)."""
    def f(u: float) -> tuple[float, float, float]:
        p = va + u * (vb - va)
        rho = np.hypot(*(p - site[0])) if site[1] is None else _dist_seg(p[None, :], site[0], site[1])[0]
        return float(p[0]), float(p[1]), float(rho)
    return f


def _parabola(va: np.ndarray, vb: np.ndarray, focus: np.ndarray,
              seg: tuple) -> Callable[[float], tuple[float, float, float]] | None:
    """The line between a corner (`focus`) and an edge (`seg`): a parabola, by its place along the edge."""
    d = seg[1] - seg[0]
    d = d / np.hypot(*d)
    n = np.array([-d[1], d[0]])
    dist = float((focus - seg[0]) @ n)
    if abs(dist) < 1e-12:
        return None
    if dist < 0:
        n, dist = -n, -dist
    sf = float((focus - seg[0]) @ d)
    sa, sb = float((va - seg[0]) @ d), float((vb - seg[0]) @ d)

    def f(u: float) -> tuple[float, float, float]:
        s = sa + u * (sb - sa)
        rho = (s - sf) ** 2 / (2 * dist) + dist / 2
        p = seg[0] + s * d + rho * n
        return float(p[0]), float(p[1]), float(rho)
    return f


def medial_paths_from_rings(region: Region, xy_error: float = 0.0001,
                            max_rho: float | None = None) -> list[MedialPath]:
    """The medial axis lines inside plain-data `region` (`gcodile.model.geometry.Region`).

    `xy_error`: how far a line and its distance together may be off between two points. With `max_rho`, lines
    that are further than that from the outline over their whole length are left out.

    Raises EngineMissing without pyvoronoi (and without the native kernel) and InputError for a region the
    diagram cannot hold: too large, or an outline that crosses or touches itself once it is rounded to the
    diagram's grid. The native kernel gives the same lines within float noise (ADR 0016) and names the place
    of a crossing instead of GEOS' reason.
    """
    if not region.polygons:
        return []
    raw_polys: list[list[np.ndarray]] = []
    all_rings: list[np.ndarray] = []
    for poly in region.polygons:
        rings = [_closed_ring_array(poly.outer), *(_closed_ring_array(h) for h in poly.holes)]
        if any(len(r) < 4 for r in rings):
            raise InputError("the outline has a part too small for the medial axis (under 0.00001 mm)")
        raw_polys.append(rings)
        all_rings.extend(rings)
    native = _native.kernel("medial_paths")
    cancels.check()
    if native is not None:
        try:   # one native call: it cannot be cancelled inside, so the token is checked before and after it
            raw = native([(rings[0], rings[1:]) for rings in raw_polys], float(xy_error),
                         None if max_rho is None else float(max_rho))
        except ValueError as err:
            raise InputError(str(err)) from None
        cancels.check()
        return [MedialPath(np.asarray(xy, dtype=float).reshape(-1, 2), np.asarray(rho, dtype=float), int(a), int(b))
                for xy, rho, a, b in raw]
    pyvoronoi = _engine()
    stacked = np.vstack(all_rings)
    x0, y0 = float(stacked[:, 0].min()), float(stacked[:, 1].min())
    x1, y1 = float(stacked[:, 0].max()), float(stacked[:, 1].max())
    origin = np.array([(x0 + x1) / 2, (y0 + y1) / 2])     # work near zero: full integer range for the outline
    if max(x1 - x0, y1 - y0) / 2 * SCALE >= INT_LIMIT:
        raise InputError(f"the region is too large for the medial axis: {max(x1 - x0, y1 - y0):.0f} mm "
                         f"(limit {2 * INT_LIMIT / SCALE:.0f} mm)")
    # the outline as the diagram will see it: on its grid, without repeated points
    rounded = []
    for raw_rings in raw_polys:
        rings_rounded = []
        for raw_pts in raw_rings:
            pts = np.round((raw_pts - origin) * SCALE) / SCALE
            pts = pts[np.concatenate([[True], np.any(pts[1:] != pts[:-1], axis=1)])]
            if len(pts) < 4:
                raise InputError("the outline has a part too small for the medial axis (under 0.00001 mm)")
            rings_rounded.append(pts)
        rounded.append(shapely.Polygon(rings_rounded[0], rings_rounded[1:]))
    shapely_region = shapely.MultiPolygon(rounded)
    if not shapely_region.is_valid:
        raise InputError(f"the outline crosses or touches itself: {shapely.is_valid_reason(shapely_region)}")
    pv = pyvoronoi.Pyvoronoi(SCALE)
    for spoly in rounded:
        for ring in [spoly.exterior, *spoly.interiors]:
            pts = np.asarray(ring.coords)
            for a, b in zip(pts[:-1], pts[1:]):
                pv.AddSegment([[float(a[0]), float(a[1])], [float(b[0]), float(b[1])]])
    pv.Construct()
    cancels.check()
    edges, cells = pv.GetEdges(), pv.GetCells()
    vertices = np.array([[v.X, v.Y] for v in pv.GetVertices()], dtype=float).reshape(-1, 2)
    shapely.prepare(shapely_region)

    def site(cell):
        if cell.contains_point:
            return np.array(pv.RetrievePoint(cell), dtype=float) / SCALE, None
        s = np.array(pv.RetrieveSegment(cell), dtype=float) / SCALE
        return s[0], s[1]

    out: list[MedialPath] = []
    for i, e in enumerate(edges):
        if i % 1024 == 0:
            cancels.check()
        if not e.is_primary or e.start < 0 or e.end < 0 or i > e.twin:
            continue
        va, vb = vertices[e.start], vertices[e.end]
        if np.hypot(*(vb - va)) < 1e-9:
            continue
        s1, s2 = site(cells[e.cell]), site(cells[edges[e.twin].cell])
        both_edges = s1[1] is not None and s2[1] is not None
        if e.is_linear:
            f = _straight(va, vb, s1)
        else:
            curve = _parabola(va, vb, *((s1[0], s2) if s1[1] is None else (s2[0], s1)))
            if curve is None:
                continue
            f = curve
        # two edges facing each other: the distance changes evenly along the line
        us = [1.0] if e.is_linear and both_edges else _refine(f, 0.0, 1.0, xy_error)
        pts = np.array([f(0.0), *(f(u) for u in us)])
        # the ends are the diagram's junctions exactly, so that lines meet
        pts[0, :2], pts[-1, :2] = va, vb
        # inside or outside: a line never crosses the outline, so every point between its ends must agree
        look = np.array([f(u)[:2] for u in (0.25, 0.5, 0.75)])
        inside = shapely.contains_xy(shapely_region, look[:, 0], look[:, 1])
        if inside.any() != inside.all():
            where = look[1] + origin
            raise InputError(f"the medial axis is not clear near X{where[0]:.3f} Y{where[1]:.3f}")
        if not inside.all():
            continue
        if max_rho is not None and pts[:, 2].min() > max_rho:
            continue
        out.append(MedialPath(pts[:, :2] + origin, np.maximum(pts[:, 2], 0.0), int(e.start), int(e.end)))
    return out


def medial_paths(region: BaseGeometry, xy_error: float = 0.0001, max_rho: float | None = None) -> list[MedialPath]:
    """The medial axis lines inside `region` (polygons with holes). `xy_error`: how far a line and its
    distance together may be off between two points. With `max_rho`, lines that are further than that from
    the outline over their whole length are left out.

    Raises EngineMissing without pyvoronoi and ValueError for a region the diagram cannot hold: too large,
    or an outline that crosses or touches itself once it is rounded to the diagram's grid.
    """
    polys = polygons(region)
    if not polys:
        return []
    return medial_paths_from_rings(_region_from_shapely(polys), xy_error=xy_error, max_rho=max_rho)


def clip(path: MedialPath, lo: float, hi: float) -> list[tuple[np.ndarray, np.ndarray, bool, bool]]:
    """The parts of a line where lo <= rho <= hi, cut exactly at the crossings (rho is taken as changing
    evenly between two points). Each part: (xy, rho, starts at the line's start, ends at the line's end)."""
    xy, rho = path.xy, path.rho
    parts: list[tuple[np.ndarray, np.ndarray, bool, bool]] = []
    cur_xy: list[np.ndarray] = []
    cur_rho: list[float] = []
    first = False

    def close(at_end: bool) -> None:
        nonlocal cur_xy, cur_rho, first
        if len(cur_xy) > 1 and math.fsum(np.hypot(*np.diff(np.array(cur_xy), axis=0).T)) > 1e-9:
            parts.append((np.array(cur_xy), np.array(cur_rho), first, at_end))
        cur_xy, cur_rho, first = [], [], False

    for k in range(len(rho) - 1):
        r0, r1 = float(rho[k]), float(rho[k + 1])
        # the stretch [ua, ub] of this segment that lies between lo and hi
        if r1 == r0:
            ua, ub = (0.0, 1.0) if lo <= r0 <= hi else (1.0, 0.0)
        else:
            u_lo, u_hi = (lo - r0) / (r1 - r0), (hi - r0) / (r1 - r0)
            ua, ub = max(0.0, min(u_lo, u_hi)), min(1.0, max(u_lo, u_hi))
        if ub - ua <= 1e-12:
            close(False)
            continue
        at = lambda u, k=k, r0=r0, r1=r1: (xy[k] + u * (xy[k + 1] - xy[k]), r0 + u * (r1 - r0))
        if ua > 0.0 or not cur_xy:
            close(False)
            p, r = at(ua)
            cur_xy, cur_rho, first = [p], [r], k == 0 and ua == 0.0
        p, r = at(ub)
        cur_xy.append(p)
        cur_rho.append(r)
        if ub < 1.0:
            close(False)
    close(True)
    return parts
