"""V-carving: a V-bit follows the medial axis of a region, deeper where the region is wider.

The walls it leaves slope at the bit's angle and meet the region's outline at `reference_z` (the stock top
for a plain carving). Where the region is wider than the bit reaches at `max_depth`, the bit runs along the
outline at that depth instead (the cap contour) and leaves the floor between to another operation.

Depth per pass: the whole final path is cut several times, each time `stepdown` deeper and never below its
final depth. A pass therefore only ever retraces the pass before it, lower by one step, and removes at most
one stepdown anywhere. Each connected part of the path is cut as one closed walk per level, without lifting:
branches are run out and back, and the next level starts with a plunge where the walk ended.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from shapely.geometry.base import BaseGeometry

from .inlay_model import VProfile
from .medial import _polygons, clip, medial_paths
from .ops import RETRACT
from .toolpath import Move, Toolpath

if TYPE_CHECKING:
    from .job import Job

QUAD = 64            # segments per quarter circle of the offsets (cap contours, sections)
SIMPLIFY = 0.0001    # mm of height: points that change the cut by less are left out
MEDIAL_ERROR = 0.0003   # mm of height the medial lines may be off between two points
JOIN = 0.02          # mm: a medial line that ends this close to the cap contour is joined to it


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
            feed = max(1.0, math.floor(self.plunge * length / -dz)) if dx * dx + dy * dy > 1e-18 else self.plunge
        self.moves.append(Move(x, y, z, feed))
        self.pos = (x, y, z)

    def along(self, pts) -> None:
        for p in pts:
            self.to(float(p[0]), float(p[1]), float(p[2]))

    def at(self, x: float, y: float, tol: float = 1e-9) -> bool:
        return self.pos is not None and abs(self.pos[0] - x) <= tol and abs(self.pos[1] - y) <= tol


def simplify(moves: list[Move], tan: float, tol: float = SIMPLIFY) -> list[Move]:
    """Leave out points of straight or nearly straight runs of feed moves. A point may go when the path
    without it stays within `tol` mm of height: sideways that is tol * tan, as a V wall turns a sideways
    error into a height error."""
    out: list[Move] = []
    i = 0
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
                k += lo + 1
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
                ends = {n for i in part for n in sub_edges[i]}
                here_node = next((n for n in ends if c.at(*xy[n])), None) if stay else None
                start = here_node if here_node is not None else min(ends, key=lambda n: zmin[n])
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


# ---------------------------------------------------------------- the operation

def cap_region(region: BaseGeometry, profile: VProfile, max_depth: float, reference_z: float = 0.0) -> BaseGeometry:
    """Where the bit's centre can be at `max_depth` without touching a wall."""
    return region.buffer(-(profile.r0 + (max_depth + reference_z) * profile.tan), quad_segs=QUAD)


def carve_lines(region: BaseGeometry, profile: VProfile, max_depth: float, reference_z: float = 0.0,
                xy_error: float | None = None) -> list[np.ndarray]:
    """The final path of a V-carving as 3D polylines: the medial lines where the bit is above `max_depth`,
    and the cap contours at `max_depth`. Lines that meet share their end point exactly."""
    t, r0 = profile.tan, profile.r0
    xy_error = MEDIAL_ERROR * t if xy_error is None else xy_error
    cap = r0 + (max_depth + reference_z) * t
    lo = max(0.0, r0 + reference_z * t)               # the bit is at the stock top here: nothing to cut above
    lines: list[np.ndarray] = []
    loose: list[tuple[int, int]] = []                 # (line, 0 or -1): ends on the cap contour
    for path in medial_paths(region, xy_error, max_rho=cap):
        for xy, rho, _, _ in clip(path, lo, cap):
            z = np.minimum(0.0, reference_z - (rho - r0) / t)
            if z.min() > -1e-9:
                continue
            lines.append(np.column_stack([xy, z]))
            loose += [(len(lines) - 1, k) for k in (0, -1) if abs(rho[k] - cap) < 1e-9]
    rings = [np.asarray(r.coords)[:, :2] for p in _polygons(cap_region(region, profile, max_depth, reference_z))
             for r in [p.exterior, *p.interiors]]
    rings = [r[np.concatenate([[True], np.hypot(*np.diff(r, axis=0).T) > 1e-9])] for r in rings]
    cuts: list[list[tuple[float, np.ndarray]]] = [[] for _ in rings]      # (place along the ring, point)
    for i, k in loose:
        p = lines[i][k, :2]
        best = (JOIN, -1, 0.0, p)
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


@dataclass
class VCarve:
    """Carve `region` with a V-bit: sloping walls that meet the region's outline at `reference_z`, down to
    `max_depth` at most. The floor of wide parts is not cleared here (see the cap contour above)."""
    region: BaseGeometry
    tool: str
    max_depth: float                # mm below the stock top (positive): the deepest position of the tip
    reference_z: float = 0.0        # the height where the cut is exactly as wide as the region (<= 0)
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "V carving"

    def generate(self, job: Job) -> Toolpath:
        tool = job.tool(self.tool)
        profile = VProfile.from_tool(tool)
        preset = tool.preset(job.stock.preset)
        if self.max_depth > profile.usable_depth + 1e-9:
            raise ValueError(f"{tool.id} cuts {profile.usable_depth:.2f} mm deep at most, not {self.max_depth:g} mm")
        if self.reference_z > 0 or -self.reference_z > self.max_depth:
            raise ValueError("reference_z must lie between the stock top and max_depth")
        c = Cutting(job.machine.as_mill().safe_z, self.feed or preset.feed, self.plunge or preset.plunge)
        lines = carve_lines(self.region, profile, self.max_depth, self.reference_z)
        cut_in_levels(c, lines, self.stepdown or preset.stepdown, profile.tan)
        return Toolpath(tool.id, self.rpm or preset.rpm, simplify(c.moves, profile.tan), self.label)
