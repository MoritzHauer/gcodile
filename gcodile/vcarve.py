"""V-carving: a V-bit follows the medial axis of a region, deeper where the region is wider.

The walls it leaves slope at the bit's angle and meet the region's outline at `reference_z` (the stock top
for a plain carving). Where the region is wider than the bit reaches at `max_depth`, the bit runs along the
outline at that depth instead (the cap contour), and the floor inside it is cleared (`VCarve.plan`): flat end mills,
largest first, each only where it fits and the ones before could not reach, then the V-bit itself in rows close
enough to leave no ridge higher than `ridge`, and in inside corners passes that rise toward the corner.

Depth per pass: the whole final path is cut several times, each time `stepdown` deeper and never below its
final depth. A pass therefore only ever retraces the pass before it, lower by one step, and removes at most
one stepdown anywhere. Each connected part of the path is cut as one closed walk per level, without lifting:
branches are run out and back, and the next level starts with a plunge where the walk ended.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cmp_to_key
from typing import TYPE_CHECKING

import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString, MultiPoint, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import _native
from .medial import clip, medial_paths, polygons
from .model import cancel as cancels
from .model.inlay_budget import ARC, MEDIAL_ERROR, QUAD, SIMPLIFY
from .model.vprofile import DEPTH_RESERVE, MIN_BASE_FLOOR, VProfile
from .ops import TIE, Pocket, _cmp_left_top, _left_top
from .passes import Cutting, cut_chains, cut_rows, hatch, ladder, polylines, serpentine
from .problems import Finding, InputError
from .toolpath import Move, Toolpath

if TYPE_CHECKING:
    from .job import Job

OUTLINE = 0.02       # mm the outline may move inward before the medial axis is built (`simplify_outline`)
JOIN = 0.02          # mm: a medial line that ends this close to the cap contour is joined to it
RIDGE = 0.05         # mm: highest ridge the V-bit's floor rows leave, by default
UNCUT = 0.05         # mm: floor material higher than this above the floor counts as uncut
LADDER = 0.01        # mm of depth between two passes that rise toward an inside corner
REACH_QUAD = 16      # segments per quarter circle of `reached`: only for the uncut floor note, never the moves;
                     # its chords fall 0.0012 mm per mm of radius short (under 0.005 mm up to an 8 mm end mill),
                     # so the note counts a little more uncut floor, never less
WALL_GAP = 0.01      # mm the clearing end mills keep from the V-bit's wall at the floor
SPECK = 0.005        # mm: pieces of floor thinner than twice this are rounding, not material
THIN_LONG = 1.0      # mm: an uncut stroke shorter than this (a sharp corner's very tip) is not worth a warning
ARC16 = 1 - math.cos(math.pi / 64)          # the same for the end mills' offsets (16 segments a quarter)


# ---------------------------------------------------------------- moves

def simplify(moves: list[Move], tan: float, tol: float = SIMPLIFY) -> list[Move]:
    """Leave out points of straight or nearly straight runs of feed moves. A point may go when the path
    without it stays within `tol` mm of height: sideways that is tol * tan, as a V wall turns a sideways
    error into a height error. Of points whose errors are within TIE of the largest, the first is kept, so an
    ULP of difference upstream (a platform's libm `hypot`, BLAS) does not pick another point (ADR 0016).

    Uses the native kernel `simplify` when `_gcodile_native` provides it (same result, `gcodile-vcarve`); a tan that
    is not finite and positive always takes the Python path, so its edge-case behaviour and errors stay Python's
    (a tan of 0 with feed moves raises ZeroDivisionError, a negative or infinite one runs as Python computes it)."""
    fn = _native.kernel("simplify") if moves and 0 < tan < math.inf else None
    cancels.check()
    if fn is not None:
        kept = fn([(m.x, m.y, m.z, m.feed) for m in moves], float(tan), float(tol))
        cancels.check()
        return [moves[k] for k in kept]
    out: list[Move] = []
    i = runs = 0
    while i < len(moves):
        m = moves[i]
        if m.feed is None or not out:
            out.append(m)
            i += 1
            continue
        j = i + 1
        while j < len(moves) and moves[j].feed == m.feed:
            j += 1
        run = [out[-1], *moves[i:j]]
        runs += 1
        if runs % 64 == 0:
            cancels.check()
        a = np.array([(q.x / tan, q.y / tan, q.z) for q in run])
        keep = {0, len(a) - 1}
        stack = [(0, len(a) - 1)]
        while stack:
            lo, hi = stack.pop()
            if hi - lo < 2:
                continue
            delta = a[hi] - a[lo]
            den = float(delta @ delta)
            u = np.clip((a[lo + 1:hi] - a[lo]) @ delta / den, 0, 1) if den > 0 else np.zeros(hi - lo - 1)
            err = np.linalg.norm(a[lo + 1:hi] - (a[lo] + u[:, None] * delta), axis=1)
            k = int(np.argmax(err))
            if err[k] > tol:
                k = int(np.argmax(err >= err[k] - TIE)) + lo + 1
                keep.add(k)
                stack += [(lo, k), (k, hi)]
        out += [run[k] for k in sorted(keep) if k > 0]
        i = j
    return out


# ---------------------------------------------------------------- walks

def closed_walk(edges: list[tuple[int, int]], start: int) -> list[tuple[int, bool]]:
    """A walk from `start` back to `start` over every edge of a connected graph: (edge number, forwards).
    Edges that lead to a dead end are walked out and back; an edge of a loop is walked once where possible."""
    nodes = {n for e in edges for n in e}
    if not edges or start not in nodes:
        return []
    adj: dict[int, list[tuple[int, int]]] = {n: [] for n in nodes}
    for i, (a, b) in enumerate(edges):
        adj[a].append((i, b))
        adj[b].append((i, a))
    # spanning tree from the start
    parent: dict[int, tuple[int, int] | None] = {start: None}
    order = [start]
    for n in order:
        for i, other in adj[n]:
            if other not in parent:
                parent[other] = (i, n)
                order.append(other)
    # make every junction even: a junction with an odd number of ways gets its tree edge twice
    degree = {n: 0 for n in nodes}
    for a, b in edges:
        degree[a] += 1
        degree[b] += 1
    copies = [1] * len(edges)
    for n in reversed(order):
        link = parent[n]
        if link is not None and degree[n] % 2:
            copies[link[0]] += 1
            degree[n] += 1
            degree[link[1]] += 1
    # Hierholzer: follow unused edges until stuck, splice the detours in
    left = list(copies)
    nxt = {n: 0 for n in nodes}
    stack: list[tuple[int, tuple[int, bool] | None]] = [(start, None)]
    walk: list[tuple[int, bool]] = []
    while stack:
        n, came = stack[-1]
        while nxt[n] < len(adj[n]) and left[adj[n][nxt[n]][0]] == 0:
            nxt[n] += 1
        if nxt[n] == len(adj[n]):
            stack.pop()
            if came is not None:
                walk.append(came)
            continue
        i, other = adj[n][nxt[n]]
        left[i] -= 1
        a, b = edges[i]
        forwards = (a == n and b == other) if a != b else True
        stack.append((other, (i, forwards)))
    walk.reverse()
    return walk


def _components(edges: list[tuple[int, int]]) -> list[list[int]]:
    """Edge numbers grouped by connected part."""
    root: dict[int, int] = {}

    def find(n: int) -> int:
        while root.setdefault(n, n) != n:
            root[n] = root[root[n]]
            n = root[n]
        return n

    for a, b in edges:
        root[find(a)] = find(b)
    groups: dict[int, list[int]] = {}
    for i, (a, _) in enumerate(edges):
        groups.setdefault(find(a), []).append(i)
    return list(groups.values())


def _split_z(pts: np.ndarray, levels: tuple[float, ...]) -> np.ndarray:
    """The polyline (n, 3) with extra points where its height crosses one of `levels`."""
    out = [pts[0]]
    for p, q in zip(pts[:-1], pts[1:]):
        us = sorted((lv - p[2]) / (q[2] - p[2]) for lv in levels if (p[2] - lv) * (q[2] - lv) < 0)
        out += [p + u * (q - p) for u in us if 1e-12 < u < 1 - 1e-12]
        out.append(q)
    return np.array(out)


def cut_in_levels(c: Cutting, lines: list[np.ndarray], stepdown: float, tan: float, cut_to: float = 0.0) -> None:
    """Cut 3D polylines (final heights, ends that touch are joined) level by level as closed walks.

    `cut_to` only matters for the count of descents through cut space."""
    if not lines:
        return
    deepest = min(float(ln[:, 2].min()) for ln in lines)
    levels = max(1, math.ceil(-deepest / stepdown - 1e-9))
    key: dict[tuple[float, float], int] = {}
    node = lambda p: key.setdefault((float(p[0]), float(p[1])), len(key))
    final = [(node(ln[0]), node(ln[-1])) for ln in lines]
    xy = {v: k for k, v in key.items()}
    groups = _components(final)
    # nearest part next, starting from the tool's position (or the front left)
    here = np.array(c.pos[:2] if c.pos else (0.0, 0.0))
    todo = list(range(len(groups)))
    while todo:
        gaps = [min(float(np.hypot(*(lines[i][[0, -1], :2] - here).T).min()) for i in groups[g]) for g in todo]
        g = todo[int(np.argmin(gaps))]
        todo.remove(g)
        for level in range(1, levels + 1):
            cancels.check()
            above, floor = -(level - 1) * stepdown, -level * stepdown
            # the stretches that are deeper than the level before, as edges between their end points
            sub: list[np.ndarray] = []
            for i in groups[g]:
                pts = _split_z(lines[i], (above, floor))
                deep = (pts[:-1, 2] + pts[1:, 2]) / 2 < above - 1e-9
                k = 0
                while k < len(deep):
                    if not deep[k]:
                        k += 1
                        continue
                    j = k
                    while j < len(deep) and deep[j]:
                        j += 1
                    sub.append(pts[k:j + 1])
                    k = j
            if not sub:
                break
            sub_edges = [(node(s[0]), node(s[-1])) for s in sub]
            xy = {v: k for k, v in key.items()}
            zmin: dict[int, float] = {}
            for s, (a, b) in zip(sub, sub_edges):
                zmin[a] = min(zmin.get(a, 0.0), float(s[0, 2]))
                zmin[b] = min(zmin.get(b, 0.0), float(s[-1, 2]))
            parts = _components(sub_edges)
            while parts:
                # carry on where the tool stands if that part goes deeper, else the nearest part
                stay = [p for p in parts if c.pos and any(c.at(*xy[n]) for i in p for n in sub_edges[i])]
                part = stay[0] if stay else min(parts, key=lambda p: min(
                    math.dist(xy[n], c.pos[:2] if c.pos else here) for i in p for n in sub_edges[i]))
                parts.remove(part)
                ends = sorted({n for i in part for n in sub_edges[i]}, key=lambda n: xy[n])
                here_node = next((n for n in ends if c.at(*xy[n])), None) if stay else None
                start = here_node if here_node is not None else _deepest_left_top(ends, zmin, xy)
                z0 = max(zmin[start], floor)
                if here_node is not None and c.pos is not None and c.pos[2] <= 0:
                    c.to(xy[start][0], xy[start][1], z0)      # plunge in place to the next level
                else:
                    c.enter(xy[start][0], xy[start][1], z0, above if level > 1 else cut_to)
                local = {n: k for k, n in enumerate(ends)}
                for i, forwards in closed_walk([(local[a], local[b]) for a, b in (sub_edges[i] for i in part)],
                                               local[start]):
                    pts = sub[part[i]] if forwards else sub[part[i]][::-1]
                    c.along(np.column_stack([pts[:, :2], np.maximum(pts[:, 2], floor)])[1:])
        if c.pos is not None:
            here = np.array(c.pos[:2])
    c.lift()


def _deepest_left_top(ends: list[int], zmin: dict[int, float], xy: dict[int, tuple[float, float]]) -> int:
    """Where a walk starts: the deepest end, the left-top one of ends within TIE of that depth (`ops.py`'s rule).
    A rule of the geometry alone; `ends` come sorted by position, so even points within TIE pick one."""
    low = min(zmin[n] for n in ends)
    deep = [n for n in ends if zmin[n] <= low + TIE]
    return deep[_left_top(np.array([xy[n] for n in deep]))]


# ---------------------------------------------------------------- the operation

def simplify_outline(region: BaseGeometry, tol: float | None = None) -> BaseGeometry:
    """The region with fewer outline points for the medial axis: a noisy or finely sampled outline (a scan,
    a font curve) otherwise gives a medial branch per bump, and the bit follows every one of them.

    Each part is simplified by tol/2, shrunk by as much as the simplified outline reaches out of the drawn one
    (at most 0.4 tol) and cut back to the drawn part, so its outline only ever moves inward, and never by more
    than `tol` (checked: an acute tip moves back more than the shrink itself): the carving cuts nothing outside
    the drawing. Where simplifying only cuts across convex arcs (a groove's round end), nothing is shrunk and
    the straight walls stay exact; a shrink would make the whole V shallower by shrink / tan(angle / 2).
    A part that comes out with another shape (split, lost, a hole closed or joined to another, an outline point
    more than `tol` away) is kept as it was, and so is a part simplifying leaves unchanged. Parts never come
    closer to each other, so gaps stay open.
    Returns `region` itself when no part changed."""
    tol = OUTLINE if tol is None else tol
    out: list[Polygon] = []
    changed = False
    for poly in polygons(region):
        s = poly.simplify(tol / 2, preserve_topology=True)
        if isinstance(s, Polygon) and not s.equals_exact(poly, 0):
            shrink = min(_reach_out(poly, s), 0.4 * tol)
            s = (s.buffer(-shrink, quad_segs=2) if shrink > 1e-9 else s).intersection(poly)
            if isinstance(s, Polygon) and _same_part(poly, s, tol):
                out.append(s)
                changed = True
                continue
        out.append(poly)
    if not changed:
        return region
    return out[0] if len(out) == 1 else MultiPolygon(out)


def _reach_out(poly: Polygon, s: Polygon) -> float:
    """How far the simplified `s` reaches out of `poly`: it keeps outline points of `poly`, so it is outside
    only where it bridges a dent, as far as the dent's points lie inside it."""
    own = np.asarray(shapely.points(shapely.get_coordinates(poly.boundary)))
    inside = own[shapely.contains(s, own)]
    return float(np.max(shapely.distance(inside, s.boundary))) if len(inside) else 0.0


def _same_part(poly: Polygon, s: BaseGeometry, tol: float) -> bool:
    """Whether `s` is `poly` with its outline moved inward by at most `tol` and nothing else changed."""
    if not isinstance(s, Polygon) or s.is_empty or not s.is_valid or len(s.interiors) != len(poly.interiors):
        return False
    if not poly.buffer(1e-9, quad_segs=2).covers(s):
        return False
    own = shapely.points(shapely.get_coordinates(poly.boundary))
    if float(np.max(shapely.distance(own, s.boundary))) > tol + 1e-9:
        return False
    # every hole is still there, with its own outline nearby
    return all(any(s_hole.distance(hole) <= tol + 1e-9 and Polygon(s_hole).buffer(1e-9, quad_segs=2).covers(Polygon(hole))
                   for s_hole in s.interiors) for hole in poly.interiors)


def cap_region(region: BaseGeometry, profile: VProfile, max_depth: float, reference_z: float = 0.0) -> BaseGeometry:
    """Where the bit's centre can be at `max_depth` without touching a wall."""
    return region.buffer(-(profile.r0 + (max_depth + reference_z) * profile.tan), quad_segs=QUAD)


def canonical(region: BaseGeometry) -> BaseGeometry:
    """`region`'s parts and rings in an order of the geometry alone, so the order GEOS or a drawing gives them in
    never reaches the toolpath: every outline clockwise and every hole counter-clockwise, each ring from its
    left-top point, the parts by their outline's left-top point and each part's holes by theirs (`ops.py`'s
    left-top rule, values within TIE equal; ties keep the given order)."""
    def ring(coords, clockwise: bool) -> np.ndarray:
        pts = np.asarray(coords)[:-1, :2]
        x, y = pts[:, 0], pts[:, 1]
        ccw = float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)) > 0
        if ccw == clockwise:
            pts = pts[::-1]
        k = _left_top(pts)
        return np.vstack([pts[k:], pts[:k + 1]])

    # a ring starts at its left-top point, so the first point orders it
    def cmp_start(a: np.ndarray, b: np.ndarray) -> int:
        return _cmp_left_top((float(a[0, 0]), float(a[0, 1])), (float(b[0, 0]), float(b[0, 1])))

    by_start = cmp_to_key(cmp_start)
    parts = [(ring(p.exterior.coords, True), sorted((ring(h.coords, False) for h in p.interiors), key=by_start))
             for p in polygons(region)]
    parts.sort(key=lambda part: by_start(part[0]))
    out = [Polygon(outline, holes) for outline, holes in parts]
    return Polygon() if not out else out[0] if len(out) == 1 else MultiPolygon(out)


def carve_lines(region: BaseGeometry, profile: VProfile, max_depth: float, reference_z: float = 0.0,
                xy_error: float | None = None) -> list[np.ndarray]:
    """The final path of a V-carving as 3D polylines: the medial lines where the bit is above `max_depth`,
    and the cap contours at `max_depth`. Lines that meet share their end point exactly.

    The medial lines come from the simplified outline (`simplify_outline`), the cap contours from the drawn one:
    the floor and the walls next to it are cut exactly as drawn (and as the floor clearing plans them), and a
    medial line that ends up to OUTLINE short of its cap contour is joined to it at full depth. The simplified
    outline and the cap go in `canonical` order, so the order GEOS gives their rings in does not reach the lines."""
    t, r0 = profile.tan, profile.r0
    xy_error = MEDIAL_ERROR * t if xy_error is None else xy_error
    cap = r0 + (max_depth + reference_z) * t
    lo = max(0.0, r0 + reference_z * t)               # the bit is at the stock top here: nothing to cut above
    cancels.check()
    simple = simplify_outline(region)
    cancels.check()
    reach = JOIN if simple is region else JOIN + OUTLINE
    lines: list[np.ndarray] = []
    loose: list[tuple[int, int]] = []                 # (line, 0 or -1): ends on the cap contour
    for n, path in enumerate(medial_paths(canonical(simple), xy_error, max_rho=cap)):
        if n % 256 == 0:
            cancels.check()
        for xy, rho, _, _ in clip(path, lo, cap):
            z = np.minimum(0.0, reference_z - (rho - r0) / t)
            if z.min() > -1e-9:
                continue
            lines.append(np.column_stack([xy, z]))
            loose += [(len(lines) - 1, k) for k in (0, -1) if abs(rho[k] - cap) < 1e-9]
    rings = [np.asarray(r.coords)[:, :2] for p in polygons(canonical(cap_region(region, profile, max_depth, reference_z)))
             for r in [p.exterior, *p.interiors]]
    rings = [r[np.concatenate([[True], np.hypot(*np.diff(r, axis=0).T) > 1e-9])] for r in rings]
    cuts: list[list[tuple[float, np.ndarray]]] = [[] for _ in rings]      # (place along the ring, point)
    for i, k in loose:
        p = lines[i][k, :2]
        best = (reach, -1, 0.0, p)
        for n, ring in enumerate(rings):
            a, b = ring[:-1], ring[1:]
            v = b - a
            u = np.clip(np.einsum("ij,ij->i", p - a, v) / np.einsum("ij,ij->i", v, v), 0, 1)
            q = a + u[:, None] * v
            d = np.hypot(*(q - p).T)
            j = int(np.argmin(d))
            if d[j] < best[0]:
                # a corner of the ring within reach is the junction itself
                uj = 0.0 if np.hypot(*(a[j] - p)) < 1e-6 else 1.0 if np.hypot(*(b[j] - p)) < 1e-6 else float(u[j])
                best = (float(d[j]), n, j + uj, a[j] + uj * v[j])
        if best[1] < 0:
            continue
        _, n, place, q = best
        cuts[n].append((place, q))
        end = np.array([q[0], q[1], -max_depth])
        if np.hypot(*(q - p)) > 0:
            lines[i] = np.vstack([end, lines[i]]) if k == 0 else np.vstack([lines[i], end])
    for ring, at in zip(rings, cuts):
        if len(ring) < 4:
            continue
        z = np.full(len(ring), -max_depth)
        if not at:
            lines.append(np.column_stack([ring, z]))
            continue
        # split the ring at its junctions; a junction between two corners becomes a point of the ring
        places = sorted({round(p, 12) % (len(ring) - 1): q for p, q in at}.items())
        pts: list[tuple[float, np.ndarray]] = [(float(k), ring[k]) for k in range(len(ring) - 1)]
        pts += [(p, q) for p, q in places if p != int(p)]
        pts.sort(key=lambda e: e[0])
        order = [e[0] for e in pts]
        coords = np.array([e[1] for e in pts])
        marks = [order.index(p) for p, _ in places]
        for m0, m1 in zip(marks, [*marks[1:], marks[0] + len(coords)]):
            idx = np.arange(m0, m1 + 1) % len(coords)
            lines.append(np.column_stack([coords[idx], np.full(len(idx), -max_depth)]))
    return lines


def _opened(g: BaseGeometry, r: float = SPECK) -> BaseGeometry:
    """The geometry without pieces and slivers thinner than 2 r."""
    return unary_union(polygons(g.buffer(-r, quad_segs=16).buffer(r, quad_segs=16)))


def floor_swept(moves: list[Move], depth: float, radius: float) -> BaseGeometry:
    """Where a flat cutter of `radius` has reached the floor at `depth` (mm below the top, positive)."""
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    pts: list[tuple[float, float]] = []
    for a, b in zip(moves[:-1], moves[1:]):
        if b.feed is not None and max(a.z, b.z) <= -depth + 1e-4:
            if math.hypot(b.x - a.x, b.y - a.y) > 1e-9:
                segs.append(((a.x, a.y), (b.x, b.y)))
            else:
                pts.append((b.x, b.y))
    parts = [MultiLineString(segs).buffer(radius, quad_segs=16)] if segs else []
    parts += [MultiPoint(pts).buffer(radius, quad_segs=16)] if pts else []
    return unary_union(parts) if parts else Polygon()


def reached(moves: list[Move], z: float, r0: float, tan: float = 0.0) -> BaseGeometry:
    """Where the feed moves of a cutter cut down to height `z` or lower. The cutter is r0 wide at its tip and
    widens by `tan` per mm above it (0 for a flat end mill). A move that crosses z counts in short pieces, each
    with the radius at its upper end.

    The pieces are grouped by radius; each group is merged into as few lines as it holds (a row of moves is
    one line) and buffered once, so the round joins are built per line, not per piece."""
    groups: dict[float, set[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for i, (a, b) in enumerate(zip(moves[:-1], moves[1:])):
        if i % 8192 == 0:
            cancels.check()
        if b.feed is None or min(a.z, b.z) > z + 1e-9:
            continue
        p, q = np.array([a.x, a.y, a.z]), np.array([b.x, b.y, b.z])
        if max(p[2], q[2]) > z + 1e-9:      # crosses z: only the part below it
            u = (z - p[2]) / (q[2] - p[2])
            p, q = (p + u * (q - p), q) if p[2] > z else (p, p + u * (q - p))
        n = max(1, math.ceil(abs(q[2] - p[2]) / LADDER))
        for k in range(n):
            a3, b3 = p + (q - p) * k / n, p + (q - p) * (k + 1) / n
            r = math.floor((r0 + (z - max(a3[2], b3[2])) * tan) * 1e5) / 1e5
            s, e = (float(a3[0]), float(a3[1])), (float(b3[0]), float(b3[1]))
            groups.setdefault(r, set()).add((s, e) if s <= e else (e, s))   # a piece cut twice counts once
    parts = []
    for r, group in groups.items():
        cancels.check()
        segs = sorted(group)                # not the set's order: it follows the hash of floats
        lines = [sg for sg in segs if math.dist(*sg) > 1e-9]
        dots = [sg[0] for sg in segs if math.dist(*sg) <= 1e-9]
        if lines:
            parts.append(shapely.line_merge(MultiLineString(lines)).buffer(r, quad_segs=REACH_QUAD))
        if dots:
            parts.append(MultiPoint(dots).buffer(r, quad_segs=REACH_QUAD))
    return unary_union(parts) if parts else Polygon()


def _open_paths(region: BaseGeometry, label: str) -> Finding | None:
    """A warning for the open paths in `region`: a V-carving only carves areas and leaves them out."""
    def parts(g: BaseGeometry) -> list[BaseGeometry]:
        return [q for p in g.geoms for q in parts(p)] if hasattr(g, "geoms") else [g]
    lines = [g for g in parts(region) if g.geom_type in ("LineString", "LinearRing") and not g.is_empty]
    if not lines:
        return None
    n = len(lines)
    spots = ", ".join(f"X{g.coords[0][0]:.1f} Y{g.coords[0][1]:.1f}" for g in lines[:3])
    more = f" and {n - 3} more" if n > 3 else ""
    return Finding("WARNING", f"{label}: {n} open path{'s' if n > 1 else ''} cannot be V-carved and "
                   f"{'are' if n > 1 else 'is'} left out (starting at {spots}{more}). Close "
                   f"{'them' if n > 1 else 'it'}, or V-engrave {'them' if n > 1 else 'it'} with a groove width "
                   "(VEngrave).", "build.vcarve.open_path", float(n))


@dataclass
class CarvePlan:
    """A V-carving with its floor clearing: one toolpath per cutter in cutting order (end mills largest first,
    the V-bit last), notes for the setup sheet, the floor left more than UNCUT mm high, and the floor the V-bit's
    flat tip cannot reach at all (left out of `uncut`)."""
    toolpaths: list[Toolpath]
    notes: list[str]
    uncut: BaseGeometry
    unreachable: BaseGeometry


@dataclass
class VCarve:
    """Carve `region` with a V-bit: sloping walls that meet the region's outline at `reference_z`, down to
    `max_depth` at most.

    Where the region is wider than the bit reaches at `max_depth`, the floor is cleared at that depth
    (`clear_floor`, on by default). `clearing` lists flat end mills by id, largest first. Each works only where
    the larger ones before it left floor it fits into (every position of it that touches such floor, so it overlaps
    their floor by up to its diameter), and keeps WALL_GAP off the V-bit's walls.
    The V-bit comes last and cleans what no end mill reached (the whole floor without end mills) in rows close
    enough that no ridge between two rows stands higher than `ridge` mm, worked out from the bit's real shape
    (with a flat tip, rows that overlap within the flat leave no ridge at all). Inside corners its flat tip reaches
    by rising toward the corner get passes that do just that, LADDER mm apart in depth. Every cutter cuts no more
    than its stepdown at once: the end mills in levels, the V-bit's floor rows first in coarse rows cut level by
    level, then the fine rows: straight to depth where coarse rows, the cap contour or an end mill left no more
    than a stepdown, in levels near the strips they missed.

    Each cutter is one toolpath and so one file (`plan`); a job that holds a VCarve builds them in that order.
    The setup sheet notes how much floor is left more than UNCUT mm high and where; inside corners the flat tip
    cannot reach are named apart, not counted. Without `clearing`, `generate` gives the V-bit's toolpath alone.
    """
    region: BaseGeometry
    tool: str
    max_depth: float                # mm below the stock top (positive): the deepest position of the tip
    reference_z: float = 0.0        # the height where the cut is exactly as wide as the region (<= 0)
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "V carving"
    clearing: tuple[str, ...] = ()  # flat end mills that clear the floor, largest first
    ridge: float = RIDGE            # mm: highest ridge the V-bit's floor rows may leave
    clear_floor: bool = True        # False: the V-bit only cuts the walls and the cap contour, as before

    def generate(self, job: Job) -> Toolpath:
        if self.clearing:
            raise InputError(f"{self.label}: a V-carving with clearing end mills makes one toolpath per cutter; "
                             "use plan()")
        return self.plan(job).toolpaths[-1]

    def plan(self, job: Job) -> CarvePlan:
        tool = job.tool(self.tool)
        profile = VProfile.from_tool(tool)
        preset = tool.preset(job.preset)
        if self.max_depth > profile.usable_depth + 1e-9:
            raise InputError(f"{tool.id} cuts {profile.usable_depth:.2f} mm deep at most, not {self.max_depth:g} mm")
        if self.reference_z > 0 or -self.reference_z > self.max_depth:
            raise InputError("reference_z must lie between the stock top and max_depth")
        if self.ridge <= 0:
            raise InputError(f"{self.label}: ridge must be above 0 mm")
        mills = [job.tool(i) for i in self.clearing]
        for m in mills:
            if m.type != "flat":
                raise InputError(f"{self.label}: {m.id} is not a flat end mill and cannot clear the floor")
        if any(a.diameter <= b.diameter for a, b in zip(mills, mills[1:])):
            raise InputError(f"{self.label}: list the clearing end mills largest first, each smaller than the one "
                             f"before ({', '.join(self.clearing)})")
        if mills and not self.clear_floor:
            raise InputError(f"{self.label}: clearing end mills need clear_floor")
        t, r0, depth, ref = profile.tan, profile.r0, self.max_depth, self.reference_z
        stepdown = self.stepdown or preset.stepdown
        cap = cap_region(self.region, profile, depth, ref)
        floor = self.region.buffer(-(depth + ref) * t, quad_segs=QUAD)       # the floor the walls leave
        clear = self.clear_floor and not floor.is_empty
        notes: list[str] = []
        toolpaths: list[Toolpath] = []
        swept: BaseGeometry = Polygon()          # floor the end mills have cleared
        for m in mills if clear else []:
            cancels.check()
            tp = self._mill(job, m, swept)
            if tp is None:
                notes.append(f"{self.label}: {m.id} has no floor left it fits into, so it does not clear this one.")
                continue
            toolpaths.append(tp)
            swept = swept.union(floor_swept(tp.moves, depth, m.radius))

        c = Cutting(job.machine.as_mill().safe_z, self.feed or preset.feed, self.plunge or preset.plunge)
        cut_in_levels(c, carve_lines(self.region, profile, depth, ref), stepdown, t)
        cancels.check()
        if clear:
            self._floor_rows(c, profile, cap, swept, stepdown)
            if r0 > 0:
                self._corners(c, profile, cap, floor)
        found = [f for f in (_open_paths(self.region, self.label), self._thin(profile)) if f is not None]
        cancels.check()
        toolpaths.append(Toolpath(tool.id, self.rpm or preset.rpm, simplify(c.moves, t), self.label, found))
        if not any(m.feed is not None and m.z < -1e-9 for tp in toolpaths for m in tp.moves):
            why = (" ".join(f.text.removeprefix(f"{self.label}: ") for f in found)
                   or "The region has no part the bit can enter (no area, or narrower than its flat tip).")
            raise InputError(f"{self.label}: nothing to cut with {tool.id}, so no file is made. {why}",
                             code="build.vcarve.empty")
        if not clear:
            return CarvePlan(toolpaths, notes, Polygon(), Polygon())

        # what the floor still holds after all cutters, measured on their moves
        z = -depth + UNCUT
        cancels.check()
        done = [reached(tp.moves, z, job.tool(tp.tool_id).radius) for tp in toolpaths[:-1]]
        done.append(reached(toolpaths[-1].moves, z, r0, t))
        lowest = self.region.buffer(-((depth - UNCUT + ref) * t + r0), quad_segs=QUAD).buffer(r0, quad_segs=QUAD)
        unreachable = _opened(floor.difference(lowest)) if r0 > 0 else Polygon()
        cancels.check()
        uncut = _opened(floor.difference(unary_union(done)).difference(unreachable))
        cancels.check()
        notes.append(self._uncut_note(uncut, unreachable, profile))
        return CarvePlan(toolpaths, notes, uncut, unreachable)

    def _mill(self, job: Job, mill, swept: BaseGeometry) -> Toolpath | None:
        """Rest clearing with one end mill: the floor it fits into that is still uncut, at the V-carving's depth."""
        profile = VProfile.from_tool(job.tool(self.tool))
        r = mill.radius
        inset = (self.max_depth + self.reference_z) * profile.tan
        room = self.region.buffer(-(inset + WALL_GAP + 2 * r * ARC16 + inset * ARC), quad_segs=QUAD)
        left = _opened(room.difference(swept))
        centres = room.buffer(-r, quad_segs=16).intersection(left.buffer(r, quad_segs=16))
        if centres.area < 1e-6:
            return None
        shape = unary_union([p for p in polygons(centres.buffer(r, quad_segs=16).intersection(room))
                             if not p.buffer(-r, quad_segs=16).is_empty])
        if shape.is_empty:
            return None
        return Pocket(shape, mill.id, self.max_depth, open_edges=False,
                      label=f"{self.label}: floor clearing").generate(job)

    def _floor_rows(self, c: Cutting, profile: VProfile, cap: BaseGeometry, swept: BaseGeometry,
                    stepdown: float) -> None:
        """The V-bit's rows over the floor no end mill reached, its tip centre inside the cap."""
        t, r0 = profile.tan, profile.r0
        reach = r0 + self.ridge * t            # half the row spacing: the cap contour cleans this far in, too
        left = _opened(cap.difference(swept).difference(cap.boundary.buffer(reach, quad_segs=QUAD)))
        if left.is_empty:
            return
        rest = left.buffer(reach, quad_segs=QUAD).intersection(cap)
        here = c.pos[:2] if c.pos else (0.0, 0.0)
        within = r0 + t * stepdown             # a pass at depth leaves no more than a stepdown this far off it
        # coarse rows only where the cap contour (cut level by level) and the end mills leave more than that
        high = _opened(rest.difference(cap.boundary.buffer(within, quad_segs=QUAD)).difference(swept))
        zone = high.buffer(within, quad_segs=QUAD).intersection(rest) if not high.is_empty else Polygon()
        coarse = serpentine(hatch(zone, 2 * within), zone, here)
        cut_rows(c, coarse, self.max_depth, stepdown, swept)
        if stepdown <= self.ridge:
            return
        cancels.check()
        # The fine rows go straight to depth only where a coarse row, the cap contour or an end mill has left no
        # more than a stepdown. Near the spots they missed (along the edges, between row ends) they go in levels.
        lines = [cap.boundary, *(LineString(p[:, :2]) for p in coarse if len(p) > 1)]
        done = unary_union(lines).buffer(within, quad_segs=QUAD).union(swept)
        cancels.check()
        missed = _opened(rest.difference(done))
        cancels.check()
        near = missed.buffer(within, quad_segs=QUAD).intersection(rest) if not missed.is_empty else Polygon()
        stepped: list[np.ndarray] = []
        straight: list[np.ndarray] = []
        for row in hatch(rest, 2 * reach):
            line = LineString(row)
            stepped += polylines(line.intersection(near)) if not near.is_empty else []
            straight += polylines(line.difference(near)) if not near.is_empty else [row]
        here = c.pos[:2] if c.pos else here
        cut_rows(c, serpentine(stepped, near, here), self.max_depth, stepdown, swept)
        here = c.pos[:2] if c.pos else here
        cut_rows(c, serpentine(straight, rest, here), self.max_depth, None, cap)

    def _corners(self, c: Cutting, profile: VProfile, cap: BaseGeometry, floor: BaseGeometry) -> None:
        """Inside corners of the floor the flat tip misses at full depth: contours of the cap at rising depths,
        each touching the walls exactly, the deepest LADDER above the floor."""
        t, r0, depth, ref = profile.tan, profile.r0, self.max_depth, self.reference_z
        zone = _opened(floor.difference(cap.buffer(r0, quad_segs=QUAD)))
        if zone.is_empty:
            return
        near = zone.buffer(r0, quad_segs=QUAD)
        steps = math.ceil(r0 / t / LADDER - 1e-9)
        depths = [d for d in (depth - k * LADDER for k in range(steps, 0, -1)) if d > -ref + 1e-9]
        rooms = [self.region.buffer(-((d + ref) * t + r0), quad_segs=QUAD) for d in depths]
        levels = [polylines(room.boundary.intersection(near)) for room in rooms]
        allowed = [room.buffer(1e-6) for room in rooms]
        chains = ladder(depths, levels, lambda k, move: allowed[k].covers(move))
        cut_chains(c, chains, c.pos[:2] if c.pos else (0.0, 0.0))

    def _thin(self, profile: VProfile) -> Finding | None:
        """Strokes the bit leaves uncut: narrower than its flat tip where it enters the stock, so its centre
        line never gets below the stock top (`carve_lines` starts there). Corner tips are not counted."""
        lo = profile.r0 + self.reference_z * profile.tan
        if lo <= 0:
            return None
        area = unary_union(polygons(self.region))
        missed = _opened(area.difference(area.buffer(-lo, quad_segs=16).buffer(lo, quad_segs=16)))
        strokes = []
        for p in polygons(missed):
            width = 2 * shapely.maximum_inscribed_circle(p, tolerance=SPECK).length
            if p.area / max(width, SPECK) >= THIN_LONG:
                strokes.append((p.area / max(width, SPECK), width, p.representative_point()))
        if not strokes:
            return None
        strokes.sort(key=lambda s: -s[0])
        spots = ", ".join(f"X{at.x:.1f} Y{at.y:.1f} (at most {w:.2f} mm wide)" for _, w, at in strokes[:3])
        more = f" and {len(strokes) - 3} more" if len(strokes) > 3 else ""
        n = len(strokes)
        return Finding("WARNING", f"{self.label}: {n} stroke{'s' if n > 1 else ''} narrower than the "
                       f"{2 * lo:.2f} mm flat tip of {profile.tool_id} {'are' if n > 1 else 'is'} not cut: "
                       f"{spots}{more}. Draw {'them' if n > 1 else 'it'} wider or use a V-bit with a smaller tip.",
                       "build.vcarve.thin_skipped", float(n))

    def _uncut_note(self, uncut: BaseGeometry, unreachable: BaseGeometry, profile: VProfile) -> str:
        pieces = sorted(polygons(uncut), key=lambda p: -p.area)
        if pieces:
            spots = ", ".join(f"X{p.representative_point().x:.1f} Y{p.representative_point().y:.1f} "
                              f"({p.area:.2f} mm²)" for p in pieces[:3])
            more = f" and {len(pieces) - 3} more" if len(pieces) > 3 else ""
            text = (f"{self.label}: {uncut.area:.2f} mm² of floor stays more than {UNCUT:g} mm above the "
                    f"{self.max_depth:g} mm floor, in {len(pieces)} spot{'s' if len(pieces) > 1 else ''}: {spots}{more}.")
        else:
            text = f"{self.label}: the floor at {self.max_depth:g} mm is cleared to within {UNCUT:g} mm."
        if not unreachable.is_empty:
            text += (f" Not counted: {unreachable.area:.2f} mm² in inside corners the V-bit's {2 * profile.r0:g} mm "
                     f"flat tip cannot reach.")
        return text


@dataclass
class VEngrave:
    """Plain V-carving (signs, letters): the V-bit alone carves `shape` completely, each place as deep as the
    shape is wide there (`VProfile.depth_for_width`), with walls at the bit's angle that meet the outline at
    the stock top. Nothing is left for a second tool.

    `shape`: closed shapes (polygons, e.g. `shapes.text`) are carved as drawn; open lines (e.g.
    `shapes.stroke_text`) become grooves `width` mm wide at the top, `depth_for_width(width)` deep.
    `max_depth`: the deepest the tip may go; default what the bit cuts (less a reserve) and what the stock
    allows (at least 1 mm left below). A shape wider than the bit carves at that depth is refused, with the
    widest place named: use smaller or thinner letters, a wider bit, or `VCarve` plus a pocket for the floor."""
    shape: BaseGeometry
    tool: str
    width: float | None = None          # mm: top width of the groove along open lines (required for lines)
    max_depth: float | None = None      # mm below the stock top (positive)
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "V engraving"

    def region(self) -> BaseGeometry:
        """The area carved at the stock top: the closed shapes, and the open lines widened to `width`."""
        parts = list(getattr(self.shape, "geoms", [self.shape]))
        polys = [g for g in parts if g.geom_type in ("Polygon", "MultiPolygon") and not g.is_empty]
        lines = [g for g in parts if g.geom_type in ("LineString", "MultiLineString", "LinearRing") and not g.is_empty]
        if len(polys) + len(lines) < len([g for g in parts if not g.is_empty]):
            raise InputError(f"{self.label}: only polygons and lines can be V-carved")
        if lines:
            if self.width is None or self.width <= 0:
                raise InputError(f"{self.label}: open lines need a groove width")
            polys.append(unary_union(lines).buffer(self.width / 2, quad_segs=QUAD))
        return unary_union(polys) if polys else shapely.Polygon()

    def depth_limit(self, profile: VProfile, thickness: float) -> float:
        """The deepest the tip may go: `max_depth`, or what the bit and the stock allow."""
        limit = min(profile.usable_depth - DEPTH_RESERVE, thickness - MIN_BASE_FLOOR)
        if self.max_depth is None:
            return limit
        if self.max_depth > limit + 1e-9:
            raise InputError(f"{self.label}: {profile.tool_id} on {thickness:g} mm stock may go "
                             f"{limit:.2f} mm deep at most, not {self.max_depth:g} mm")
        return self.max_depth

    def generate(self, job: Job) -> Toolpath:
        profile = VProfile.from_tool(job.tool(self.tool))
        depth = self.depth_limit(profile, job.stock.thickness)
        region = self.region()
        if self.width is not None and self.width <= profile.tip + 1e-9:
            raise InputError(f"{self.label}: a {self.width:g} mm groove is not wider than the "
                             f"{profile.tip:g} mm flat tip of {profile.tool_id}")
        floor = cap_region(region, profile, depth)
        if floor.area > 1e-6:
            widest = max(polygons(region), key=lambda p: shapely.maximum_inscribed_circle(p).length)
            centre = shapely.maximum_inscribed_circle(widest)
            x, y = centre.coords[0]
            raise InputError(
                f"{self.label}: {2 * centre.length:.2f} mm wide near X{x:.1f} Y{y:.1f}; {profile.tool_id} "
                f"carves {2 * profile.radius_at_depth(depth):.2f} mm wide at {depth:.2f} mm. Use smaller or "
                f"thinner letters, a wider bit, or VCarve with a pocket for the floor")
        return VCarve(region, self.tool, depth, 0.0, self.stepdown, self.feed, self.plunge, self.rpm,
                      self.label, clear_floor=False).generate(job)
