"""A V-carve inlay pair, planned as one: the pocket in the base board and the mirrored plug on a second board.

Both halves are cut to the same section at every height (docs/inlay.md has the pictures). With the drawing S,
the wall slope t = tan(half angle) and the flat tip radius r0, at pocket depth h:

    S_h  = S narrowed by h * t                    the drawing as the sloping walls leave it
    P(h) = S_h opened by r0                       what the pocket carving alone removes (outward corners rounded)
    N(h) = S_h closed by r0                       what the plug carving alone leaves (inward corners filled)
    F(h) = P(h) closed by r0                      the section both halves get

The pocket carving leaves F(h) - P(h) standing in its inward corners and the plug carving leaves N(h) - F(h)
on its outward corners and on parts too thin for the tip. Both are cut away here in steps of 0.01 mm of depth
("ladders"), so the halves meet on F(h). The plug is cut face down: plug depth d is pocket depth E - d.

Everything is planned in the drawing's coordinates. The plug's V moves are mirrored at the end, its flat
cutter operations are made on the mirrored shapes so that their cutting direction stays right.
"""
from __future__ import annotations

import functools
import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.affinity import scale
from shapely.geometry import LineString, Point, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import gcode
from .config import Machine, Preset, Stock, Tool, load_machine, load_tools
from .inlay_model import (
    MAX_OUTLINE_CHANGE,
    MERGE,
    TIP_MARGIN,
    Depths,
    InlayProblem,
    InlaySpec,
    VProfile,
    mm,
    resolve_depths,
)
from .job import Job
from .medial import EngineMissing, _polygons
from .ops import Pocket, Profile, Tabs
from .post import to_gcode
from .toolpath import Move, Toolpath
from .vcarve import MEDIAL_ERROR, QUAD, SIMPLIFY, Cutting, carve_lines, cut_in_levels, simplify

GUARD = 0.0003          # mm: the ladder passes keep this far from the common section
SLIVER = 0.00001        # mm: thinner differences between two sections are rounding, not material
LADDER = 0.01           # mm of depth between two ladder passes
OVERLAP = 0.12          # mm: the V-bit's floor clearing reaches this far into what the flat cutter cleared
FINE = 0.02             # mm: highest ridge the last floor pass leaves (or a quarter of the glue gap)
LINK = 10.0             # mm: longest feed move at depth between two floor rows
NEAR = 1.0              # mm: a corner's ladder pass carries on from the one above only this close to its end
OPENING_LIMIT = 0.001   # mm: how much a section may change when it is opened by the tip once more
OVERCUT = 0.8           # mm into the spoilboard when the plug's carrier is cut out
CLEARING_MARGIN = 10.0  # mm around the drawing that is cleared on the plug board
EDGE_ROOM = 1.0         # mm: with the whole board cleared, the plug's widest outline stays this far inside its edges
CARRIER_MARGIN = 6.0    # mm around the drawing that stays as the plug's carrier
TABS = Tabs(count=4, width=6.0, height=2.0)
PRECISION = 5           # decimals of the pair's G-code

# mm of height each half may be off by, and what it is spent on (docs/inlay.md, "Accuracy")
ALLOWANCE = {"drawing": 0.0005, "medial": 0.0005, "grid": 0.0005, "sections": 0.00245, "rounding": 0.00005}
ARC = 1 - math.cos(math.pi / (4 * QUAD))    # how far a round offset's chords fall short, per mm of radius
CHORD = 0.015           # of the tip radius: shortest chord an offset by the tip radius is given in an inward corner
SHALLOW = 0.068         # of the tip radius: below this much narrowing the plug's section is built another way
PLUG_CORNER = 0.00041   # of the tip radius: how far the plug's section can be off at an inward corner for that


# ---------------------------------------------------------------- sections

@dataclass(frozen=True)
class SectionSet:
    """The sections at pocket depth `h` (see the module text). `error`: how much `common` changes when it is
    opened by the tip again, as area per mm of outline."""
    h: float
    inset: BaseGeometry
    pocket: BaseGeometry
    plug: BaseGeometry
    common: BaseGeometry
    error: float


def flat_tip_sections(shape: BaseGeometry, profile: VProfile, h: float) -> SectionSet:
    """The sections at pocket depth h.

    The offsets are ordered with care. The geometry library leaves out points of an outline that lie within
    1/100 of the offset distance of the point before them, on the side the offset closes up, and can tilt the
    edge next to them by as much. So no offset here is given the close points another one left in an inward
    corner: the pocket's and the common section start from the tip centre's region, whose inward corners are
    arcs of at least the tip radius, and the plug's section handles shallow depths separately."""
    r0, grow = profile.r0, h * profile.tan
    inset = shape.buffer(-grow, quad_segs=QUAD)
    if r0 <= 0:
        return SectionSet(h, inset, inset, inset, inset, 0.0)
    centre = shape.buffer(-(grow + r0), quad_segs=QUAD)       # where the tip's centre can be in the pocket
    pocket = centre.buffer(r0, quad_segs=QUAD)
    common = centre.buffer(2 * r0, quad_segs=QUAD).buffer(-r0, quad_segs=QUAD)
    # the plug's section is the narrowed drawing grown by r0 and narrowed by r0 again. The narrowed drawing's
    # inward corners are arcs of radius `grow`: close points when that is small against r0
    if grow <= 0:
        grown = shape.buffer(r0, quad_segs=QUAD)
    elif grow < SHALLOW * r0:
        # the same shape by another way: opened by `grow` (inward corners sharp again), then grown by the rest
        grown = inset.buffer(grow, quad_segs=QUAD).buffer(r0 - grow, quad_segs=QUAD)
    else:
        # coarser arcs in the inward corners, with chords the offset keeps. Growing by r0 gives the same
        # shape: it fills an inward corner up to radius r0 anyway
        half = CHORD / 2 * r0 / grow
        quad = QUAD if half <= math.sin(math.pi / (4 * QUAD)) else max(1, int(math.pi / (4 * math.asin(half))))
        coarse = inset if quad == QUAD else shape.buffer(-grow, quad_segs=quad)
        grown = coarse.buffer(r0, quad_segs=QUAD)
    plug = grown.buffer(-r0, quad_segs=QUAD)
    again = common.buffer(-r0, quad_segs=QUAD).buffer(r0, quad_segs=QUAD)
    error = 0.0 if common.is_empty else common.symmetric_difference(again).area / max(common.length, 1e-12)
    return SectionSet(h, inset, pocket, plug, common, error)


class Sections:
    """The sections of one drawing and bit, each depth computed once."""

    def __init__(self, shape: BaseGeometry, profile: VProfile):
        self.shape, self.profile = shape, profile
        self._at: dict[int, SectionSet] = {}

    def at(self, h: float) -> SectionSet:
        key = round(h * 1e9)
        if key not in self._at:
            self._at[key] = flat_tip_sections(self.shape, self.profile, h)
        return self._at[key]


def _real(g: BaseGeometry) -> BaseGeometry:
    """Without the hairlines that two almost equal outlines leave between them."""
    return g.buffer(-SLIVER, quad_segs=16).buffer(SLIVER, quad_segs=16)


def _polylines(g: BaseGeometry) -> list[np.ndarray]:
    """The lines of a geometry as point arrays (n, 2), pieces that touch joined."""
    if g.is_empty:
        return []
    if g.geom_type in ("MultiLineString", "GeometryCollection"):
        parts = [p for p in getattr(g, "geoms", []) if p.geom_type in ("LineString", "LinearRing") and not p.is_empty]
        g = shapely.line_merge(shapely.MultiLineString([list(p.coords) for p in parts])) if parts else g
    lines = [g] if g.geom_type in ("LineString", "LinearRing") else [
        p for p in getattr(g, "geoms", []) if p.geom_type in ("LineString", "LinearRing")]
    return [np.asarray(ln.coords)[:, :2] for ln in lines if ln.length > 1e-7]


def _rings(g: BaseGeometry) -> list[np.ndarray]:
    return [np.asarray(r.coords)[:, :2] for p in _polygons(g) for r in [p.exterior, *p.interiors]]


def _link(a, b) -> BaseGeometry:
    return LineString([a, b]) if math.dist(a, b) > 1e-12 else Point(a)


# ---------------------------------------------------------------- ladders: matching corners, thin parts

Chain = list[tuple[float, np.ndarray]]      # passes cut one after the other without lifting: (depth, points)


def _join(parts: list[np.ndarray], clear: Callable[[BaseGeometry], bool], closed: list[bool]) -> list[np.ndarray]:
    """Lines of one depth joined into as few as possible: the nearest next, over a straight move where
    `clear` allows it. A closed line may be entered anywhere."""
    todo = list(range(len(parts)))
    out: list[np.ndarray] = []
    while todo:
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
                if clear(_link(here, p[0])):
                    out[-1] = np.vstack([out[-1], p])
                    todo.remove(i)
                    continue
        out.append(parts[todo.pop(0)])
    return out


def _ladder(depths: list[float], levels: list[list[np.ndarray]],
            clear: Callable[[int, BaseGeometry], bool], near: float = NEAR) -> list[Chain]:
    """Passes of rising depth as chains. A pass carries on from the end of a pass one level above when it
    starts within `near` of it and the straight move between them, made at the upper level, is clear there
    (`clear(level, move)`)."""
    chains: list[Chain] = []
    above: list[int] = []
    for k, parts in enumerate(levels):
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
                if clear(k - 1, _link(chains[ci][-1][1][-1], q[0])):
                    chains[ci].append((depths[k], q))
                    here.append(ci)
                    continue
            chains.append([(depths[k], pts)])
            here.append(len(chains) - 1)
        above = here
    return chains


def symmetric_tip_relief(shape: BaseGeometry, profile: VProfile, pocket_depth: float, insertion: float,
                         step: float = LADDER, sections: Sections | None = None,
                         ) -> tuple[list[Chain], list[Chain], list[Chain]]:
    """The extra passes that make both halves meet on the common section, in the drawing's coordinates:
    (pocket corners, plug corners, plug parts too thin for the tip). Depths are positive, each on its own
    board. Nothing for a pointed bit.

    Why a chain may stay down: the common sections only shrink with depth, by at least the wall slope. A tip
    that is clear of the section at its own level is therefore clear of every section above it, and so is a
    straight move at that level whose distance to the section is checked here. The next pass starts 0.01 mm
    below the end of that move, where it is clear by its own construction.

    A pass keeps GUARD away from the common section, so it can only take material that stands further out
    than that. Where the carving left less (every vertex of a flattened curve leaves a little), there is no
    pass: it would cut nothing."""
    r0 = profile.r0
    if r0 <= 0:
        return [], [], []
    sec = sections or Sections(shape, profile)
    reach = 2 * r0 + 0.02
    # pocket: the inward corners of the drawing, as deep as the tip's radius reaches up the wall
    depths = [float(h) for h in np.linspace(0, pocket_depth, math.ceil(pocket_depth / step - 1e-9) + 1)]
    levels: list[list[np.ndarray]] = []
    for h in depths:
        s = sec.at(h)
        # what the pocket carving left of the common section, where a pass can take any of it
        within = s.common.buffer(-GUARD, quad_segs=QUAD)
        missing = unary_union([p for p in _polygons(_real(s.common.difference(s.pocket))) if p.intersects(within)])
        if h <= 0 or missing.is_empty:
            levels.append([])
            continue
        centre = s.common.buffer(-(r0 + GUARD), quad_segs=QUAD)
        levels.append(_polylines(centre.boundary.intersection(missing.buffer(reach, quad_segs=32))))
    room: dict[int, BaseGeometry] = {}

    def inside(k: int, move: BaseGeometry) -> bool:
        if k not in room:
            room[k] = sec.at(depths[k]).common.buffer(-r0, quad_segs=QUAD)
        return bool(room[k].covers(move))

    pocket = _ladder(depths, levels, inside)

    # plug: the outward corners, and whatever of the drawing the tip cannot follow at all
    depths = [float(d) for d in np.linspace(0, insertion, math.ceil(insertion / step - 1e-9) + 1)]
    corners: list[list[np.ndarray]] = []
    thin: list[list[np.ndarray]] = []

    def outside(k: int, move: BaseGeometry) -> bool:
        return bool(move.distance(sec.at(insertion - depths[k]).common) >= r0)

    for k, d in enumerate(depths):
        s = sec.at(insertion - d)
        # what the plug carving left outside the common section, where a pass can take any of it
        around = s.common.buffer(GUARD, quad_segs=QUAD)
        loss = unary_union([p for p in _polygons(_real(s.plug.difference(s.common))) if not around.covers(p)])
        if d <= 0 or loss.is_empty:
            corners.append([])
            thin.append([])
            continue
        keep = s.common.buffer(r0 + GUARD, quad_segs=QUAD)
        corners.append(_polylines(keep.boundary.intersection(loss.buffer(reach, quad_segs=32))))
        patches = []
        for patch in _polygons(s.plug.difference(keep)):
            rings = _rings(patch)
            parts = [*_hatch(patch, max(0.01, r0)), *rings]
            closed = [False] * (len(parts) - len(rings)) + [True] * len(rings)
            patches += _join(parts, functools.partial(outside, k), closed)
        thin.append(patches)
    # a thin part's passes change their pattern as it widens: the next one may start at its other end
    return pocket, _ladder(depths, corners, outside), _ladder(depths, thin, outside, LINK)


# ---------------------------------------------------------------- floors

def _hatch(region: BaseGeometry, spacing: float) -> list[np.ndarray]:
    """Rows across a region, `spacing` apart, from its front edge."""
    if region.is_empty:
        return []
    x0, y0, x1, y1 = region.bounds
    rows: list[np.ndarray] = []
    for y in np.arange(y0, y1 + spacing, spacing):
        rows += _polylines(LineString([(x0 - 1, y), (x1 + 1, y)]).intersection(region))
    return rows


def _serpentine(rows: list[np.ndarray], region: BaseGeometry, start: tuple[float, float]) -> list[np.ndarray]:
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
        d = np.hypot(*(ends[idx] - here).transpose(2, 0, 1))
        j = int(np.argmin(d))
        i, k = int(idx[j // 2]), j % 2
        row = rows[i][::-1] if k else rows[i]
        gap = float(d.flat[j])
        if paths and gap <= LINK and reach.covers(_link(here, row[0])):
            paths[-1].append(row)
        else:
            paths.append([row])
        left[i] = False
        here = row[-1]
    return [np.vstack(p) for p in paths]


def _cut_rows(c: Cutting, paths: list[np.ndarray], depth: float, stepdown: float | None, cut: BaseGeometry) -> None:
    """Cut paths at `depth`. With a stepdown each path is cut back and forth, one stepdown deeper each way,
    without lifting: the same line at every level, so no pass meets more than one stepdown of material."""
    for pts in paths:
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


def _cut_chains(c: Cutting, chains: list[Chain], start: tuple[float, float]) -> None:
    """Cut ladder chains, the nearest next. Inside a chain: over to the next pass at the level of the last,
    then straight down to its own."""
    todo = list(chains)
    here = start
    while todo:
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


# ---------------------------------------------------------------- the plan

@dataclass(frozen=True)
class PairConfig:
    machine: Machine
    tools: dict[str, Tool]


@dataclass
class PlannedFile:
    number: int                 # 1 pocket flat, 2 pocket V, 3 plug flat, 4 plug V
    role: str                   # "pocket" | "plug"
    tool: Tool
    name: str
    text: str                   # the G-code as it will be written
    toolpaths: list[Toolpath] = field(repr=False, default_factory=list)
    descent: float = 0.0        # mm the V-bit goes down at plunge feed through space that is already cut
    stock: Stock | None = None  # the board as this file is zeroed on it
    raised: float = 0.0         # mm this file's Z0 lies above the surface its board is planned from (the facing)


@dataclass
class InlayPlan:
    spec: InlaySpec
    config: PairConfig
    profile: VProfile
    depths: Depths
    clearing: BaseGeometry              # drawing coordinates: what the plug board is cleared around
    carrier: BaseGeometry               # drawing coordinates: the plate the plug stays on
    base: Stock
    board: Stock                        # the plug board as the pair is planned on it: after facing, if faced
    files: list[PlannedFile]
    budget: dict[str, float]            # mm of height each half may be off by, by cause
    outline_change: dict[str, float]    # mm the flat tip moves the drawn outline: "outward" and "inward" corners
    flat_floor: bool                    # the pocket has a flat floor somewhere
    fine_details: bool                  # parts of the drawing are too narrow for the full depth
    counts: dict[str, int]              # how many ladder chains of each kind
    notes: list[str] = field(default_factory=list)

    @property
    def flat(self) -> Tool | None:
        return self.config.tools[self.spec.clear_tool] if self.spec.clear_tool else None

    def mirror(self, g: BaseGeometry) -> BaseGeometry:
        """Drawing to plug board and back."""
        return scale(g, xfact=-1, yfact=1, origin=(self.spec.stock_x / 2, 0))


def error_budget(profile: VProfile, depth: float) -> dict[str, float]:
    """mm of height each half's planned surface may differ from the common section, by cause. The steps of the
    ladders and the ridges between floor rows are real shapes of the cut and are measured by the fit check;
    they are not part of this."""
    t, r0 = profile.tan, profile.r0
    budget = {
        "drawing": ALLOWANCE["drawing"],                                 # the allowance for flattened curves
        "medial": MEDIAL_ERROR + math.sqrt(2) * SIMPLIFY,                # lines between points, points left out
        "grid": math.sqrt(2) * 0.000005 / t,                             # the outline on the diagram's grid
        # round offsets (measured against exact sections: twice the chords' share), the plug's inward corners
        # at shallow depths, guard, slivers
        "sections": (2 * (depth * t + r0) * ARC + PLUG_CORNER * r0 + GUARD + 2 * SLIVER) / t,
        "rounding": 0.000005 + math.sqrt(2) * 0.000005 / t,              # five decimals in the file
    }
    if any(budget[k] > ALLOWANCE[k] + 1e-12 for k in budget):
        raise InlayProblem("INLAY_FIT_UNRESOLVED")
    return budget


def _far(piece: BaseGeometry, other: BaseGeometry) -> tuple[float, tuple[float, float]]:
    """How far the outline of `piece` gets from `other`, and where."""
    pts = shapely.get_coordinates(shapely.segmentize(piece.boundary, 0.02))
    if other.is_empty:
        return math.inf, (float(pts[0][0]), float(pts[0][1]))
    d = np.asarray(shapely.distance(shapely.points(pts), other))
    k = int(np.argmax(d))
    return float(d[k]), (float(pts[k][0]), float(pts[k][1]))


def _width(piece: BaseGeometry) -> float:
    """Width of a narrow piece: twice the radius of the largest circle that fits into it."""
    lo, hi = 0.0, max(1e-6, math.sqrt(piece.area))
    for _ in range(30):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if not piece.buffer(-mid, quad_segs=16).is_empty else (lo, mid)
    return 2 * lo


def check_outline(spec: InlaySpec, profile: VProfile, sections: Sections) -> dict[str, float]:
    """Refuse a drawing this tip cannot follow: lines narrower than the tip plus its margin, and corners it
    would move by more than the limit. Returns how far the outline moves at outward and at inward corners."""
    shape = spec.shape
    need = profile.tip + TIP_MARGIN

    def thin(piece: BaseGeometry, at: tuple[float, float]) -> InlayProblem:
        label = spec.label_at(*at)
        return InlayProblem("FEATURE_TOO_THIN", label, at, shape=label, width=mm(min(_width(piece), need - 0.01)),
                            tip=mm(profile.tip), needed=mm(need))

    # lines and necks: what an opening by half the needed width takes away, corner tips aside
    opened = shape.buffer(-need / 2, quad_segs=QUAD).buffer(need / 2, quad_segs=QUAD)
    lost = _polygons(_real(shape.difference(opened)))
    count = lambda g: (len(_polygons(g)), sum(len(p.interiors) for p in _polygons(g)))
    for piece in sorted(lost, key=lambda p: -p.area):
        far, at = _far(piece, opened)
        width = _width(piece)
        if far > MAX_OUTLINE_CHANGE and piece.area > 0.8 * far * width:      # as long as it is wide: a line
            raise thin(piece, at)
    if count(opened) != count(shape) and lost:
        piece = max(lost, key=lambda p: p.area)
        raise thin(piece, _far(piece, opened)[1])
    f0 = sections.at(0.0).common
    change = {}
    for name, a, b in (("outward", shape, f0), ("inward", f0, shape)):
        worst, at = 0.0, (0.0, 0.0)
        for piece in _polygons(_real(a.difference(b))):
            far, where = _far(piece, b)
            if far > worst:
                worst, at = far, where
        if worst > MAX_OUTLINE_CHANGE:
            label = spec.label_at(*at)
            raise InlayProblem("INLAY_CORNER_LOSS", label, at, loss=mm(worst) if math.isfinite(worst) else "all",
                               shape=label, x=mm(at[0], 1), y=mm(at[1], 1))
        change[name] = worst
    return change


def _stable(spec: InlaySpec, profile: VProfile, sections: Sections, depths: list[float]) -> None:
    """Every section must stay as it is when the tip opens it once more."""
    for h in depths:
        s = sections.at(h)
        if s.error > OPENING_LIMIT:
            again = s.common.buffer(-profile.r0, quad_segs=QUAD).buffer(profile.r0, quad_segs=QUAD)
            piece = max(_polygons(s.common.symmetric_difference(again)), key=lambda p: p.area)
            at = piece.representative_point()
            label = spec.label_at(at.x, at.y)
            need = profile.tip + TIP_MARGIN
            raise InlayProblem("FEATURE_TOO_THIN", label, (at.x, at.y), shape=label,
                               width=mm(min(_width(piece), need - 0.01)), tip=mm(profile.tip), needed=mm(need))


def load_config(spec: InlaySpec) -> PairConfig:
    try:
        machine = load_machine(spec.machine)
    except (FileNotFoundError, KeyError, ValueError) as e:
        raise InlayProblem("INLAY_FILE", why=f"Machine '{spec.machine}' is not known.") from e
    if not machine.mill:
        raise InlayProblem("INLAY_FILE", why=f"Machine '{spec.machine}' is not a mill.")
    return PairConfig(machine, load_tools(machine.as_mill().tools))


def _tool(config: PairConfig, tool_id: str, kind: str) -> tuple[Tool, Preset]:
    tool = config.tools.get(tool_id)
    if tool is None:
        raise InlayProblem("INLAY_FILE", why=f"Cutter '{tool_id}' is not in the tool library.")
    if kind == "flat" and tool.type != "flat":
        raise InlayProblem("INLAY_FILE", why=f"Clearing needs a flat cutter; '{tool_id}' is not one.")
    try:
        return tool, tool.preset("wood")
    except KeyError as e:
        raise InlayProblem("INLAY_FILE", why=f"Cutter '{tool_id}' has no speeds for wood.") from e


def _wide(floor: BaseGeometry, radius: float) -> BaseGeometry:
    """The parts of a floor the flat cutter fits into."""
    return unary_union([p for p in _polygons(floor) if not p.buffer(-radius, quad_segs=16).is_empty])


def _swept(text: str, depth: float, radius: float) -> BaseGeometry:
    """Where the flat cutter of a file really was at the floor or below it."""
    prog = gcode.parse(text, strict=True)
    low = -depth + 1e-4
    runs = [LineString([s.start[:2], s.end[:2]]) if math.dist(s.start[:2], s.end[:2]) > 0 else Point(s.start[:2])
            for s in prog.segments if not s.rapid and s.start[2] <= low and s.end[2] <= low]
    return unary_union([r.buffer(radius, quad_segs=16) for r in runs]) if runs else box(0, 0, 0, 0)


def _v_moves(shape: BaseGeometry, profile: VProfile, preset: Preset, safe_z: float, depth: float, ref: float,
             cap: BaseGeometry, rest: BaseGeometry, cut: BaseGeometry, glue_gap: float,
             ladders: list[tuple[str, list[Chain]]], keep: tuple[float, float] | None = None,
             ) -> tuple[list[tuple[str, list[Move]]], float]:
    """One board's V-bit work in the drawing's coordinates: (label, moves) in cutting order, and the mm it
    goes down at plunge feed through space that is already cut. With `keep` = the board's size, carving lines
    that lie wholly beyond the board are left out (the region then reaches past its edges on purpose)."""
    t = profile.tan
    out: list[tuple[str, list[Move]]] = []
    here = (0.0, 0.0)
    descent = 0.0

    def done(label: str, c: Cutting) -> None:
        nonlocal here, descent
        descent += c.descent
        if c.moves:
            out.append((label, simplify(c.moves, t)))
            here = (c.moves[-1].x, c.moves[-1].y)

    lines = carve_lines(shape, profile, depth, ref)
    if keep is not None:
        on = [bool(np.all((ln[:, 0] >= 0) & (ln[:, 0] <= keep[0]) & (ln[:, 1] >= 0) & (ln[:, 1] <= keep[1])))
              for ln in lines]
        off = [bool(np.all((ln[:, 0] < 0) | (ln[:, 0] > keep[0]) | (ln[:, 1] < 0) | (ln[:, 1] > keep[1])))
               for ln in lines]
        if not all(a or b for a, b in zip(on, off)):
            raise InlayProblem("INLAY_CHECK_FAILED", why="A V-bit line would run over the inlay board's edge.")
        lines = [ln for ln, a in zip(lines, on) if a]
    c = Cutting(safe_z, preset.feed, preset.plunge)
    cut_in_levels(c, lines, preset.stepdown, t)
    done("V carving", c)
    if not rest.is_empty:
        c = Cutting(safe_z, preset.feed, preset.plunge)
        coarse = _serpentine(_hatch(rest, profile.tip + 2 * t * preset.stepdown), rest, here)
        _cut_rows(c, coarse, depth, preset.stepdown, cut)
        fine = _serpentine(_hatch(rest, profile.tip + 2 * t * min(FINE, glue_gap / 4)), rest,
                           (c.moves[-1].x, c.moves[-1].y) if c.moves else here)
        _cut_rows(c, fine, depth, None, cap)
        done("V floor clearing", c)
    for label, chains in ladders:
        if chains:
            c = Cutting(safe_z, preset.feed, preset.plunge)
            _cut_chains(c, chains, here)
            done(label, c)
    return out, descent


def _lowered(path: Toolpath, depth: float) -> Toolpath:
    """A flat cutter path made for the faced board, as it runs from the original top: every feed move `depth`
    deeper. Rapids keep their heights, which are above the original top."""
    return Toolpath(path.tool_id, path.rpm, [m if m.rapid else Move(m.x, m.y, m.z - depth, m.feed) for m in path.moves],
                    path.label)


def plan_pair(spec: InlaySpec, config: PairConfig | None = None, omit: tuple[str, ...] = ()) -> InlayPlan:
    """Plan both boards of a pair: depths, regions, and the G-code of every file. Raises InlayProblem for a
    pair that cannot be made.

    `omit` leaves work out and is for tests of the fit check only: "rest" (the V-bit's floor clearing),
    "pocket_corners", "plug_corners", "thin" (the ladders) and "mirror" (the plug cut unmirrored)."""
    config = config or load_config(spec)
    mill = config.machine.as_mill()
    vbit, v_preset = _tool(config, spec.vbit, "vbit")
    profile = VProfile.from_tool(vbit)
    depths = resolve_depths(spec, profile)
    flat, flat_preset = _tool(config, spec.clear_tool, "flat") if spec.clear_tool else (None, None)
    shape, t, r0 = spec.shape, profile.tan, profile.r0
    D, E, plug_depth = depths.pocket, depths.insertion, depths.plug_cut
    budget = error_budget(profile, max(D, plug_depth))
    if (max(D, plug_depth) * t + 2 * r0) / 100 > MERGE:
        # the widest offset would leave out points of the drawing again (see flat_tip_sections)
        raise InlayProblem("INLAY_FIT_UNRESOLVED")

    face = round(spec.plug_face_depth, PRECISION)      # as the file writes it: the facing then lies exactly on Z0
    x0, y0, x1, y1 = shape.bounds
    whole = box(0, 0, spec.stock_x, spec.stock_y)       # the board; the mirror leaves it where it is
    carrier = box(x0 - CARRIER_MARGIN, y0 - CARRIER_MARGIN, x1 + CARRIER_MARGIN, y1 + CARRIER_MARGIN)
    if spec.clear_outside:
        # the whole board is cleared: only the plug itself needs room, its widest outline at its bottom
        clearing = whole
        fits = whole.buffer(-EDGE_ROOM, join_style="mitre").covers(shape.buffer(depths.backing_gap * t, quad_segs=QUAD))
    else:
        clearing = box(x0 - CLEARING_MARGIN, y0 - CLEARING_MARGIN, x1 + CLEARING_MARGIN, y1 + CLEARING_MARGIN)
        # room on the board: the V-bit runs along the edge of the clearing, the flat cutter around the carrier
        room = max(CLEARING_MARGIN + vbit.radius, CARRIER_MARGIN + flat.diameter if flat and spec.cut_carrier else 0.0)
        fits = whole.buffer(1e-9).covers(box(x0 - room, y0 - room, x1 + room, y1 + room))
    area, clamps = config.machine.work_area, mill.clamp_area
    for size, limit in ((spec.stock_x, 0), (spec.stock_y, 1)):
        fits = fits and size <= clamps[limit] and (not area or size <= area[limit])
    if not fits:
        raise InlayProblem("INLAY_OUTSIDE_STOCK")
    through = spec.plug_board + OVERCUT      # below the plug board's planned top: the faced surface, if faced
    if flat is not None:
        deepest = max(D, plug_depth, through if spec.cut_carrier else 0.0, face)
        if deepest > flat.flute_length:
            raise InlayProblem("INLAY_CHECK_FAILED", why=f"'{flat.id}' cuts {mm(flat.flute_length)} mm deep, "
                               f"this pair needs {mm(deepest)} mm from it.")
        if spec.cut_carrier and mill.max_spoilboard_cut < OVERCUT:
            raise InlayProblem("INLAY_CHECK_FAILED", why=f"Cutting the plug out goes {mm(OVERCUT)} mm into the "
                               f"spoilboard; this machine allows {mm(mill.max_spoilboard_cut)} mm.")

    sections = Sections(shape, profile)
    outline_change = check_outline(spec, profile, sections)
    mirror = lambda g: scale(g, xfact=-1, yfact=1, origin=(spec.stock_x / 2, 0))
    base = Stock(spec.stock_x, spec.stock_y, spec.base_thickness)
    board = Stock(spec.stock_x, spec.stock_y, spec.plug_board)
    raw = Stock(spec.stock_x, spec.stock_y, spec.plug_thickness)     # the plug board before facing
    files: list[PlannedFile] = []
    counts: dict[str, int] = {}
    try:
        pocket_chains, plug_chains, thin_chains = symmetric_tip_relief(shape, profile, D, E, sections=sections)
        _stable(spec, profile, sections, [k / 1e9 for k in sorted(sections._at)])
        counts = {"pocket_corners": len(pocket_chains), "plug_corners": len(plug_chains), "thin": len(thin_chains)}
        plug_region = clearing.difference(shape)
        v_region, keep = plug_region, None
        if spec.clear_outside and flat is not None:
            # the flat cutter runs out past the board's edges by its radius, so no lip is left: its floor ends
            # one radius beyond them and its centre reaches the edges, never further. The V-bit's region reaches
            # 1 mm beyond its full-depth inset, so that its floor clearing reaches the edges too where the flat
            # cutter does not fit; its lines along that far outline lie wholly beyond the board and are left out
            plug_region = whole.buffer(flat.radius + (plug_depth - E) * t, join_style="mitre").difference(shape)
            v_region = whole.buffer(r0 + (plug_depth - E) * t + 1.0, join_style="mitre").difference(shape)
            keep = (spec.stock_x, spec.stock_y)
        halves = [
            ("pocket", 1, shape, shape, base, D, 0.0,
             [("Corner matching", [] if "pocket_corners" in omit else pocket_chains)]),
            ("plug", 3, plug_region, v_region, board, plug_depth, -E,
             [("Corner matching", [] if "plug_corners" in omit else plug_chains),
              ("Thin part clearing", [] if "thin" in omit else thin_chains)]),
        ]
        flat_floor = False
        for role, number, region, v_area, stock, depth, ref, ladders in halves:
            flip = role == "plug" and "mirror" not in omit
            placed = (lambda g: mirror(g)) if flip else (lambda g: g)
            job = Job(f"{spec.name} {role}", config.machine, stock, tools=config.tools)
            inset = r0 + (depth + ref) * t
            cap = region.buffer(-inset, quad_segs=QUAD)      # where the tip can be at full depth
            v_cap = cap if v_area is region else v_area.buffer(-inset, quad_segs=QUAD)
            floor = cap.buffer(r0, quad_segs=QUAD)
            if role == "pocket":
                flat_floor = not cap.is_empty
            cut: BaseGeometry = box(0, 0, 0, 0)
            if flat is not None and flat_preset is not None:
                ops: list = []
                wide = _wide(floor, flat.radius)
                if not wide.is_empty:
                    ops.append(Pocket(placed(wide), flat.id, depth, open_edges=False,
                                      label="Pocket floor" if role == "pocket" else
                                      "Clearing the board outside the plug" if spec.clear_outside else
                                      "Clearing around the plug"))
                if role == "plug" and spec.cut_carrier:
                    ops.append(Profile(placed(carrier), flat.id, through, side="outside", tabs=TABS,
                                       label="Cut out the plug's carrier, tabs hold it"))
                raised = face if role == "plug" else 0.0
                if ops or raised > 0:
                    paths = [op.generate(job) for op in ops]
                    out_job = job
                    if raised > 0:
                        # the facing first, from the original top; the rest from the same zero, as deep again
                        # as the facing went
                        out_job = Job(f"{spec.name} {role}", config.machine, raw, tools=config.tools)
                        facing = Pocket(whole.buffer(flat.radius, join_style="mitre"), flat.id, raised,
                                        open_edges=False, label="Face the inlay board").generate(out_job)
                        paths = [facing, *(_lowered(p, raised) for p in paths)]
                    text = to_gcode(out_job, paths, precision=PRECISION)
                    files.append(PlannedFile(number, role, flat, f"{spec.name}_{number:02}_{role}_{flat.id}.nc",
                                             text, paths, stock=out_job.stock, raised=raised))
                    cut = placed(_swept(text, depth + raised, flat.radius))
            rest = v_cap if cut.is_empty else v_cap.difference(cut).buffer(OVERLAP, quad_segs=16).intersection(v_cap)
            if keep is not None:
                rest = rest.intersection(whole)
            if "rest" in omit:
                rest = box(0, 0, 0, 0)
            parts, descent = _v_moves(v_area, profile, v_preset, mill.safe_z, depth, ref, v_cap, rest, cut,
                                      depths.glue_gap, ladders, keep)
            w = spec.stock_x
            paths = [Toolpath(vbit.id, v_preset.rpm,
                              [Move(w - m.x, m.y, m.z, m.feed) for m in moves] if flip else moves, label)
                     for label, moves in parts]
            files.append(PlannedFile(number + 1, role, vbit, f"{spec.name}_{number + 1:02}_{role}_{vbit.id}.nc",
                                     to_gcode(job, paths, precision=PRECISION), paths, descent, stock=stock))
    except EngineMissing as e:
        raise InlayProblem("INLAY_ENGINE_MISSING") from e
    reach = (r0 + D * t) * 1.5
    full = sections.at(D).pocket.buffer(-r0, quad_segs=QUAD) if r0 > 0 else sections.at(D).pocket
    fine_details = shape.difference(full.buffer(reach, quad_segs=16)).area > 1e-6
    notes = list(depths.notes)
    return InlayPlan(spec, config, profile, depths, clearing, carrier, base, board, files, budget, outline_change,
                     flat_floor, fine_details, counts, notes)
