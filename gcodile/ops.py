"""Machining operations. Each operation turns geometry + tool into a Toolpath.

New operation types (Pocket, Drill, VCarve, Relief, ...) only need a
`generate(job) -> Toolpath` method; everything after that is shared. An operation that needs
several cutters (VCarve with clearing end mills) also has `plan(job)`, whose `toolpaths` (in
cutting order, one per cutter) and `notes` the build uses instead (`job.toolpaths_of`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from functools import cmp_to_key
from typing import TYPE_CHECKING

import numpy as np
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from .model import cancel as cancels
from .problems import InputError
from .toolpath import Move, Toolpath

if TYPE_CHECKING:
    from .job import Job

RETRACT = 1.0  # mm above stock top where rapids stop and feed moves begin
SEAM = 1e-4     # mm: hairline gaps between a pocket and its relief are closed (Pocket.cutting_shape)
# How a tooth meets the wall that stays, for a spindle that turns clockwise (M3). conventional: it starts at zero
# thickness and leaves thick; outside contours run counter-clockwise, pocket walls clockwise. climb: the reverse.
DIRECTIONS = ("conventional", "climb")
TIE = 1e-9      # mm: distances and coordinates this close count as equal in Pocket's canonical order


@dataclass
class Tabs:
    """Holding tabs: small bridges left at the bottom so the part does not break loose."""
    count: int = 4
    width: float = 6.0   # mm, width of the remaining material bridge
    height: float = 1.5  # mm, measured from the stock bottom


def _climbs(op: Profile | Pocket) -> bool:
    if op.direction not in DIRECTIONS:
        raise InputError(f"{op.label}: direction {' or '.join(DIRECTIONS)}, not {op.direction!r}")
    return op.direction == "climb"


@dataclass
class Profile:
    """Cut along a contour, outside/inside/on the line, in several depth passes.

    The cut starts on the ring's left-most point, the top-most of ties: a rule of the geometry alone, not of
    the vertex order GEOS returns, so `gcodile-ops` starts at the same point.
    """
    shape: Polygon
    tool: str
    depth: float                 # mm below stock top (positive)
    side: str = "outside"        # "outside" | "inside" | "on"
    direction: str = "conventional"   # DIRECTIONS
    stepdown: float | None = None   # max. depth per pass, spread evenly
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    tabs: Tabs | None = None
    ramp_length: float = 10.0    # mm along the path per depth step; 0 = straight plunge
    label: str = "profile"

    def generate(self, job: Job) -> Toolpath:
        tool = job.tool(self.tool)
        preset = tool.preset(job.preset)
        stepdown = self.stepdown or preset.stepdown
        feed = self.feed or preset.feed
        plunge = self.plunge or preset.plunge

        pts = _densify(self._ring(tool.radius), 0.5)
        seg = np.linalg.norm(np.diff(np.vstack([pts, pts[:1]]), axis=0), axis=1)
        s = np.concatenate([[0.0], np.cumsum(seg)[:-1]])  # arc length at each point
        length = float(seg.sum())
        ramp = min(self.ramp_length, length / 2)

        tab_top = -job.stock.thickness + self.tabs.height if self.tabs else None
        tab_half = (self.tabs.width + tool.diameter) / 2 if self.tabs else 0.0
        tab_centers = ((np.arange(self.tabs.count) + 0.5) * length / self.tabs.count
                       if self.tabs else np.array([]))

        def lift_for_tabs(z: np.ndarray, at: np.ndarray) -> np.ndarray:
            if tab_top is None:
                return z
            d = np.abs(at[:, None] - tab_centers[None, :])
            in_tab = (np.minimum(d, length - d) < tab_half).any(axis=1)
            return np.where(in_tab, np.maximum(z, tab_top), z)

        # stepdown is a maximum: spread the depth evenly, no thin last pass
        n_passes = int(np.ceil(self.depth / stepdown - 1e-9))
        levels = [self.depth * (i + 1) / n_passes for i in range(n_passes)]
        n = len(pts)
        idx = 0  # index of the point where the current pass starts
        moves = [Move.at(pts[0], job.machine.as_mill().safe_z), Move.at(pts[0], RETRACT), Move.at(pts[0], 0.0, plunge)]
        z_prev = 0.0
        for level in levels:
            cancels.check()
            z_pass = -float(level)
            order = (idx + np.arange(n)) % n
            s_loc = (s[order] - s[idx]) % length
            k = max(1, int(np.searchsorted(s_loc, ramp, side="right")))
            # one full lap, back to the start, then repeat the ramp section at full depth
            seq = np.concatenate([order, [idx], order[1:k]])
            s_seq = np.concatenate([s_loc, [length], length + s_loc[1:k]])
            if ramp > 0:
                z = np.where(s_seq < ramp, z_prev + (z_pass - z_prev) * s_seq / ramp, z_pass)
            else:
                z = np.full(len(seq), z_pass)
            z = lift_for_tabs(z, s[seq])
            for i, zz in zip(seq, z):
                last = moves[-1]
                x, y, zz = float(pts[i][0]), float(pts[i][1]), float(zz)
                if (x, y, zz) != (last.x, last.y, last.z):
                    moves.append(Move(x, y, zz, plunge if zz < last.z - 1e-6 else feed))
            idx, z_prev = int(order[k - 1]), z_pass
        moves.append(Move(moves[-1].x, moves[-1].y, job.machine.as_mill().safe_z))
        return Toolpath(tool.id, self.rpm or preset.rpm, _simplify(moves), self.label)

    def _ring(self, r: float) -> np.ndarray:
        offset = {"outside": r, "inside": -r, "on": 0.0}[self.side]
        geom = self.shape.buffer(offset, quad_segs=16) if offset else self.shape
        if geom.is_empty or geom.geom_type != "Polygon":
            raise InputError(f"{self.label}: contour is too small for the tool or falls apart")
        ring = geom.exterior
        want_ccw = (self.side != "inside") != _climbs(self)
        coords = np.array(ring.coords)[:-1]
        if ring.is_ccw != want_ccw:
            coords = coords[::-1]
        # start on the left-most point, the top-most of ties: away from the heart's notch and point
        return np.roll(coords, -int(np.lexsort((-coords[:, 1], coords[:, 0]))[0]), axis=0)


@dataclass
class Pocket:
    """Clear an area to a depth. Holes in the shape are islands and stay standing.

    Offset strategy: rings parallel to the wall, innermost first, each ring `stepover` x tool
    diameter further out, the wall last. Walls run clockwise and islands counter-clockwise (conventional), or
    the reverse with `direction="climb"`. Every depth level is entered with a ramp along its first ring.
    `shape` is the finished pocket boundary, never a tool centre line. Builds can extend
    machining into a later through-cut's kerf or beyond the stock edge (prepare_pockets).
    Other sharp inside corners stay uncut. Feed links lift `link_clearance` above the
    current floor; safe-height rapids still use the machine profile.

    The cut order is canonical, a rule of the geometry alone, not of the vertex or component order GEOS returns,
    so it stays the same across GEOS versions and `gcodile-ops` can follow it. Values within `TIE` count as equal.
    - Regions are taken left-top first (by each one's left-most, top-most point); the first move goes to that
      point of the first region, and a later region is the nearest one, the left-top first of equally near ones.
    - Each ring is read from its left-most, top-most point in its cutting direction; it is entered at the first
      point in that order that is nearest the tool.
    - The next ring is the nearest one; of equally near rings, the one whose entry point is left-top first, and of
      rings that share that entry point, the one whose own left-top point comes first.
    """
    shape: BaseGeometry          # Polygon or MultiPolygon
    tool: str
    depth: float                 # mm below stock top (positive)
    stepover: float = 0.4        # fraction of the tool diameter
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    ramp_length: float = 10.0
    label: str = "pocket"
    direction: str = "conventional"   # DIRECTIONS
    link_clearance: float = 0.2   # mm above the current floor between rings; 0 restores floor links
    open_edges: bool = True
    clearance: BaseGeometry | None = field(default=None, repr=False)  # derived by prepare_pockets
    setting: str = ""             # the param() that sets `depth`: links this pocket to its control in the app
    label_at: tuple[float, float] | None = None  # where its depth label sits; None = on its own floor

    def __post_init__(self):
        # intersections and differences can return a collection with stray lines and points
        if not isinstance(self.shape, (Polygon, MultiPolygon)):
            self.shape = unary_union(_polygons(self.shape))

    def cutting_shape(self) -> BaseGeometry:
        if self.clearance is None:
            return self.shape
        # The seam between drawing and relief can leave a hairline hole or gap, which the inward
        # buffer would mill around like an island. Close it (0.1 µm; wider closings already reshape thin tips).
        return self.shape.union(self.clearance).buffer(SEAM, join_style="mitre").buffer(-SEAM, join_style="mitre")

    def generate(self, job: Job) -> Toolpath:
        tool = job.tool(self.tool)
        preset = tool.preset(job.preset)
        stepdown = self.stepdown or preset.stepdown
        feed = self.feed or preset.feed
        plunge = self.plunge or preset.plunge
        safe = job.machine.as_mill().safe_z
        if not 0 < self.stepover <= 0.5:
            raise InputError(f"{self.label}: stepover {self.stepover} outside 0..0.5 of the tool diameter")
        if not 0 <= self.link_clearance <= safe:
            raise InputError(f"{self.label}: link clearance must be between 0 and safe Z ({safe:g} mm)")

        turn = 1.0 if _climbs(self) else -1.0  # orient(): 1 = walls counter-clockwise, islands clockwise
        shape = self.cutting_shape()
        area = shape.buffer(-tool.radius, quad_segs=16)  # where the tool centre may go
        if area.is_empty:
            raise InputError(f"{self.label}: no part of the pocket is wide enough for {tool.id}")
        regions: list[Polygon] = [orient(p, sign=turn) for p in getattr(area, "geoms", [area]) if p.area >= 1e-9]
        regions.sort(key=cmp_to_key(_cmp_regions))  # left-top first, not in GEOS's order
        rings: list[list[tuple[int, np.ndarray]]] = [[] for _ in regions]  # per region: (offset no, points)
        k = 0
        while True:
            cancels.check()   # an offset level
            g = shape.buffer(-(tool.radius + k * self.stepover * tool.diameter), quad_segs=16)
            if g.is_empty:
                break
            for poly in getattr(g, "geoms", [g]):
                if poly.is_empty or poly.area < 1e-9:  # degenerate buffer leftovers
                    continue
                poly = orient(poly, sign=turn)
                inner = poly.representative_point()
                home = min(range(len(regions)), key=lambda i: regions[i].distance(inner))
                for ring in (poly.exterior, *poly.interiors):
                    pts = _densify(np.array(ring.coords)[:-1], 0.5)
                    rings[home].append((k, np.roll(pts, -_left_top(pts), axis=0)))
            k += 1

        n_passes = int(np.ceil(self.depth / stepdown - 1e-9))
        levels = [-self.depth * (i + 1) / n_passes for i in range(n_passes)]
        moves = [Move.at(_left_top_point(np.array(regions[0].exterior.coords)[:-1]), safe)]
        here = np.array([moves[0].x, moves[0].y])
        todo = list(range(len(regions)))
        while todo:  # one region at a time, all depths, nearest region next
            ri = todo[_first_nearest(np.array([regions[i].exterior.distance(Point(here)) for i in todo]))]
            todo.remove(ri)
            reach = regions[ri].buffer(1e-3)
            inside = False  # tool in the material (False = above the stock)
            for z_top, z in zip([0.0, *levels[:-1]], levels):
                cancels.check()
                entered = False  # this depth level has been ramped into
                for kk in sorted({k for k, _ in rings[ri]}, reverse=True):  # innermost first
                    cancels.check()
                    group = [p for k, p in rings[ri] if k == kk]
                    while group:
                        entry = [_first_nearest(np.linalg.norm(p - here, axis=1)) for p in group]
                        gap = np.array([np.linalg.norm(p[e] - here) for p, e in zip(group, entry)])
                        near = np.flatnonzero(gap <= gap.min() + TIE)
                        j = int(near[_left_top(np.array([group[i][entry[i]] for i in near]))])
                        same = [int(i) for i in near if _cmp_left_top(tuple(group[i][entry[i]]),
                                                                     tuple(group[j][entry[j]])) == 0]
                        if len(same) > 1:  # rings that meet at the entry point: the one that starts left-top first
                            j = same[_left_top(np.array([group[i][0] for i in same]))]
                        pts = np.roll(group.pop(j), -entry[j], axis=0)
                        link = LineString([here, pts[0]]) if np.any(here != pts[0]) else Point(here)
                        if inside and not reach.covers(link):
                            moves.append(Move.at(here, safe))
                            inside = False
                        if not inside:
                            moves += [Move.at(pts[0], safe), Move.at(pts[0], RETRACT), Move.at(pts[0], z_top, plunge)]
                            inside, entered = True, False
                        else:
                            floor = moves[-1].z
                            if self.link_clearance and np.linalg.norm(pts[0] - here) > 1e-6:
                                # A feed link may cross uncleared material, so do not turn it into
                                # a rapid. The surrounding laps finish the small lifted strip.
                                moves += [Move.at(here, floor + self.link_clearance, plunge),
                                          Move.at(pts[0], floor + self.link_clearance, feed),
                                          Move.at(pts[0], floor, plunge)]
                            else:
                                moves.append(Move.at(pts[0], floor, feed))
                        if entered:
                            moves += _lap(pts, z, z, 0.0, feed, plunge)
                        else:
                            moves += _lap(pts, moves[-1].z, z, self.ramp_length, feed, plunge)
                            entered = True
                        here = np.array([moves[-1].x, moves[-1].y])
            moves.append(Move.at(here, safe))
        return Toolpath(tool.id, self.rpm or preset.rpm, _simplify(moves), self.label)


def prepare_pockets(job: Job) -> Job:
    """Derive relief from actual later kerfs, in sheet coordinates, before generating paths.

    Only later through-profiles with the same tool qualify: grouping files by tool cannot
    reorder these. Tabs are protected conservatively by disallowing the entire kerf below
    their top. Final solids, including parts nested in holes, always take precedence.
    The returned job keeps the drawn shapes unchanged for SVGs and simulation comparisons.
    """
    drawn = [op.as_drawn() if hasattr(op, "as_drawn") else op for op in job.operations]
    if not any(isinstance(op, Pocket) for op in drawn):
        return job
    stock = box(*job.stock.bounds)
    cuts = [(i, op) for i, op in enumerate(drawn)
            if isinstance(op, Profile) and op.depth >= job.stock.thickness and op.side != "on"]
    outers = [op.shape for _, op in cuts if op.side == "outside"]
    holes = [op.shape for _, op in cuts if op.side == "inside"]
    solids = [outer.difference(unary_union([h for h in holes if outer.covers(h)]))
              for outer in outers or [stock]]
    solid = unary_union(solids)
    kerfs = {}
    operations = []
    for i, (original, op) in enumerate(zip(job.operations, drawn)):
        if not isinstance(op, Pocket):
            operations.append(original)
            continue
        r = job.tool(op.tool).radius
        nearby = op.shape.buffer(2 * r)
        free = [nearby.difference(stock)] if op.open_edges else []
        for j, cut in cuts if op.open_edges else ():
            tab_depth = job.stock.thickness - cut.tabs.height if cut.tabs else cut.depth
            if j <= i or cut.tool != op.tool or op.depth > tab_depth:
                continue
            if not nearby.intersects(cut.shape.boundary):
                continue
            if j not in kerfs:
                radius = job.tool(cut.tool).radius
                pts = cut._ring(radius)
                kerfs[j] = LineString(np.vstack([pts, pts[:1]])).buffer(radius, quad_segs=16)
            free.append(kerfs[j])
        clearance = unary_union(free).intersection(nearby).difference(solid)
        # Do not machine disconnected waste merely because it is nearby. Overlay operations can leave
        # stray lines and points next to the areas; a collection would break the inward buffers.
        area = op.shape.union(clearance)
        area = unary_union([p for p in _polygons(area) if p.intersects(op.shape)])
        clearance = unary_union(_polygons(area.difference(op.shape)))
        if hasattr(original, "as_drawn"):
            # Placed generates in its original coordinates, then rotates/translates moves.
            local = original.at.unplace(clearance)
            operations.append(replace(original, op=replace(original.op, clearance=local)))
        else:
            operations.append(replace(op, clearance=clearance))
    return replace(job, operations=operations)


def _polygons(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in getattr(g, "geoms", []) for p in _polygons(part)]


@dataclass
class Trace:
    """Follow lines with the tool centre to a depth: single-stroke text, engraved lines. The groove is as wide as
    the cutter. An open line is cut back and forth, one depth pass each way, without lifting; a closed one
    (first point = last point) lap after lap. Nearest line next.

    The cut order is canonical, a rule of the geometry alone, not of the order or direction the lines come in (a
    plate's strokes come from GEOS, which nodes them and splits them at every crossing), so `gcodile-ops` can follow
    it. Values within `TIE` count as equal, as in Pocket.
    - A closed line runs counter-clockwise (as a conventional Profile on the line) from its left-most, top-most point;
      an open line is entered at its nearer end, the left-top one of equally near ends.
    - The first move goes to the left-top one of these entry points (both ends of every open line, the start of
      every closed one); the next line is the nearest one, of equally near lines the one entered left-top first,
      and of lines entered at the same point the one whose first step goes left-top first.
    """
    lines: list                  # LineStrings or point lists, mm
    tool: str
    depth: float                 # mm below stock top (positive)
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "trace"

    def generate(self, job: Job) -> Toolpath:
        tool = job.tool(self.tool)
        preset = tool.preset(job.preset)
        stepdown = self.stepdown or preset.stepdown
        feed = self.feed or preset.feed
        plunge = self.plunge or preset.plunge
        safe = job.machine.as_mill().safe_z
        todo = [_trace_line(np.array(getattr(ln, "coords", ln), dtype=float)) for ln in self.lines]
        todo = [p for p in todo if len(p) >= 2]
        if not todo:
            raise InputError(f"{self.label}: no line to follow")
        n_passes = int(np.ceil(self.depth / stepdown - 1e-9))
        levels = [-self.depth * (i + 1) / n_passes for i in range(n_passes)]
        ends = np.array([q for p in todo for q in (p[0], p[-1])])
        here = ends[_left_top(ends)]
        moves = [Move.at(here, safe)]
        while todo:
            cancels.check()
            # each line entered at its nearer end, the left-top one of equally near ends (a closed line at its start)
            d = np.linalg.norm(np.array([(p[0], p[-1]) for p in todo]) - here, axis=2)
            todo = [p[::-1] if dd[1] < dd[0] - TIE or (dd[1] <= dd[0] + TIE and _cmp_left_top(tuple(p[-1]),
                                                                                             tuple(p[0])) < 0)
                    else p for p, dd in zip(todo, d)]
            # the nearest line; of equally near ones the one entered left-top first, then the one going left-top first
            gap = np.linalg.norm(np.array([p[0] for p in todo]) - here, axis=1)
            near = np.flatnonzero(gap <= gap.min() + TIE)
            j = int(near[_left_top(np.array([todo[i][0] for i in near]))])
            same = [int(i) for i in near if _cmp_left_top(tuple(todo[i][0]), tuple(todo[j][0])) == 0]
            if len(same) > 1:
                j = same[_left_top(np.array([todo[i][1] for i in same]))]
            pts = todo.pop(j)
            closed = np.allclose(pts[0], pts[-1])
            moves += [Move.at(pts[0], safe), Move.at(pts[0], RETRACT), Move.at(pts[0], 0.0, plunge)]
            for z in levels:
                moves.append(Move.at(pts[0], z, plunge))
                moves += [Move(float(x), float(y), z, feed) for x, y in pts[1:]]
                if not closed:
                    pts = pts[::-1]
            here = np.array([moves[-1].x, moves[-1].y])
            moves.append(Move.at(here, safe))
        return Toolpath(tool.id, self.rpm or preset.rpm, _simplify(moves), self.label)


def _left_top(pts: np.ndarray) -> int:
    """The index of the left-most point, the top-most of those within TIE of it; of points within TIE of that one
    in y as well, the first."""
    near = np.flatnonzero(pts[:, 0] <= pts[:, 0].min() + TIE)
    return int(near[np.flatnonzero(pts[near, 1] >= pts[near, 1].max() - TIE)[0]])


def _left_top_point(pts: np.ndarray) -> tuple[float, float]:
    x, y = pts[_left_top(pts)]
    return float(x), float(y)


def _cmp_left_top(a: tuple[float, float], b: tuple[float, float]) -> int:
    """Order two points left-most first, then top-most first; within TIE they are equal."""
    if abs(a[0] - b[0]) > TIE:
        return -1 if a[0] < b[0] else 1
    if abs(a[1] - b[1]) > TIE:
        return -1 if a[1] > b[1] else 1
    return 0


def _cmp_regions(a: Polygon, b: Polygon) -> int:
    return _cmp_left_top(_left_top_point(np.array(a.exterior.coords)[:-1]),
                         _left_top_point(np.array(b.exterior.coords)[:-1]))


def _first_nearest(d: np.ndarray) -> int:
    """The first index whose distance is within TIE of the smallest."""
    return int(np.flatnonzero(d <= d.min() + TIE)[0])


def _trace_line(pts: np.ndarray) -> np.ndarray:
    """A line to trace, densified: an open one as given, a closed one (ends within np.allclose) as a ring run
    counter-clockwise from its left-top point and closed exactly on it."""
    if len(pts) < 2 or not np.allclose(pts[0], pts[-1]):
        return _densify_open(pts, 0.5)
    ring = pts[:-1]
    area = 0.0  # twice the signed area, summed in order (gcodile-ops sums it the same way)
    for (ax, ay), (bx, by) in zip(ring.tolist(), np.roll(ring, -1, axis=0).tolist()):
        area += ax * by - bx * ay
    if area < 0:
        ring = ring[::-1]
    ring = _densify(ring, 0.5)
    ring = np.roll(ring, -_left_top(ring), axis=0)
    return np.vstack([ring, ring[:1]])


def _densify_open(pts: np.ndarray, max_step: float) -> np.ndarray:
    out = [pts[:1]]
    for a, b in zip(pts[:-1], pts[1:]):
        n = max(1, int(np.ceil(np.linalg.norm(b - a) / max_step)))
        out.append(a + (b - a) * np.arange(1, n + 1)[:, None] / n)
    return np.vstack(out)


def _lap(pts: np.ndarray, z_from: float, z_to: float, ramp_length: float,
         feed: float, plunge: float) -> list[Move]:
    """One closed lap from pts[0], ramping from z_from to z_to over the first `ramp_length` mm.
    After a ramp the ramp section is cut again at full depth, so the lap ends at the ramp end."""
    closed = np.vstack([pts, pts[:1]])
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(closed, axis=0), axis=1))])
    length = s[-1]
    ramp = min(ramp_length, length / 2) if z_to < z_from - 1e-9 else 0.0
    seq, s_seq = closed, s
    if ramp > 0:
        k = max(1, int(np.searchsorted(s, ramp, side="right")))
        seq = np.vstack([closed, pts[1:k]])
        s_seq = np.concatenate([s, length + s[1:k]])
        z = np.where(s_seq < ramp, z_from + (z_to - z_from) * s_seq / ramp, z_to)
    else:
        z = np.full(len(seq), z_to)
    moves, last_z = [], z_from
    for (x, y), zz in zip(seq, z):
        zz = float(zz)
        moves.append(Move(float(x), float(y), zz, plunge if zz < last_z - 1e-6 else feed))
        last_z = zz
    return moves


def _densify(pts: np.ndarray, max_step: float) -> np.ndarray:
    out = []
    for a, b in zip(pts, np.roll(pts, -1, axis=0)):
        n = max(1, int(np.ceil(np.linalg.norm(b - a) / max_step)))
        out.append(a + (b - a) * np.arange(n)[:, None] / n)
    return np.vstack(out)


def _simplify(moves: list[Move], tol: float = 1e-3) -> list[Move]:
    """Drop feed moves that lie on a straight line between their neighbours."""
    out = moves[:2]
    for m in moves[2:]:
        a, b = out[-2], out[-1]
        if not (a.rapid or b.rapid or m.rapid) and a.feed == b.feed == m.feed:
            # plain floats: numpy is slow on 3-vectors, and this runs for every move
            ux, uy, uz = b.x - a.x, b.y - a.y, b.z - a.z          # q - p
            vx, vy, vz = m.x - a.x, m.y - a.y, m.z - a.z          # r - p
            cross = math.hypot(uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
            ahead = ux * (m.x - b.x) + uy * (m.y - b.y) + uz * (m.z - b.z)  # (q - p) . (r - q)
            if cross <= tol * math.hypot(vx, vy, vz) and ahead >= 0:
                out[-1] = m
                continue
        out.append(m)
    return out


@dataclass
class Drill:
    """Plunge straight down at points: holes as wide as the cutter, for screws, dowels and pilot holes.

    Each point is drilled in pecks of at most `peck` mm (spread evenly, as Profile's stepdown): after each peck
    the cutter rises to RETRACT above the stock to clear the chips, drops back at plunge feed to where it was,
    and goes on. `peck=None` pecks by the cutter's stepdown, `peck=0` drills in one plunge. Every vertical move
    in the material runs at the preset's plunge feed; the cutter goes to safe Z between holes.

    The order is canonical, a rule of the points alone: the left-top point first (as Trace), then the nearest
    point not yet drilled, of equally near ones the left-top one. A point given twice is drilled once.
    """
    points: list                 # (x, y) pairs, mm
    tool: str
    depth: float                 # mm below stock top (positive)
    peck: float | None = None    # mm per peck; None = the cutter's stepdown, 0 = one plunge
    plunge: float | None = None
    rpm: int | None = None
    label: str = "drill"

    def generate(self, job: Job) -> Toolpath:
        tool = job.tool(self.tool)
        preset = tool.preset(job.preset)
        plunge = self.plunge or preset.plunge
        safe = job.machine.as_mill().safe_z
        if self.depth <= 0:
            raise InputError(f"{self.label}: drill depth must be above 0 mm")
        peck = preset.stepdown if self.peck is None else self.peck
        if peck < 0:
            raise InputError(f"{self.label}: peck depth must be 0 (one plunge) or more")
        todo = list(dict.fromkeys((float(p[0]), float(p[1])) for p in self.points))
        if not todo:
            raise InputError(f"{self.label}: no point to drill")
        n_pecks = max(1, int(np.ceil(self.depth / peck - 1e-9))) if peck > 0 else 1
        levels = [-self.depth * (i + 1) / n_pecks for i in range(n_pecks)]
        pts = np.array(todo)
        here = pts[_left_top(pts)]
        moves = [Move.at(here, safe)]
        left = list(range(len(pts)))
        while left:
            cancels.check()   # a hole
            d = np.linalg.norm(pts[left] - here, axis=1)
            near = [left[i] for i in np.flatnonzero(d <= d.min() + TIE)]
            j = near[_left_top(pts[near])]
            left.remove(j)
            p = pts[j]
            moves += [Move.at(p, safe), Move.at(p, RETRACT), Move.at(p, 0.0, plunge)]
            done = 0.0
            for z in levels:
                if done < 0:   # chips out: up above the stock, back down to the floor so far
                    moves += [Move.at(p, RETRACT), Move.at(p, done, plunge)]
                moves.append(Move.at(p, z, plunge))
                done = z
            moves.append(Move.at(p, safe))
            here = p
        return Toolpath(tool.id, self.rpm or preset.rpm, _simplify(moves), self.label)
