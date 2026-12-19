"""The fit check of a V-carve inlay pair, made on the router files as they will be cut (docs/inlay.md).

The files of both boards are swept exactly (`gcodile.sweep`) and laid onto each other on the plate the plug
stays on: the plug mirrored back and pushed in by E. With the pocket's surface hp and the plug's surface hm
(both 0 at the board's top, negative below), `hp + E + hm` is how far the two boards would be inside each other
at a point. The check reads nothing of the planner's shapes: its reference is the drawing and the bit, with the
common section F(h) built here straight from its definition.

Four things are checked, each on its own:

* overlap: on a grid of 0.00625 mm no cell may overlap by more than 0.05 mm, counting the highest the
  surfaces can be anywhere in the cell (the V-bit's cone slope times the cell's half diagonal; a flat cutter
  counts only where its footprint covers the whole cell) plus the planner's numerical budget. A cell above
  the limit is split in four, up to three times, and judged on its parts. Where neither board's surface
  changes over a whole square (untouched top, flat floor) the square is judged as one exact value.
* glue gap: on the pocket's flat floor, 0.1 mm away from its edge, the space under the plug is G within 0.05.
* sections: at the base board's top, every 0.25 mm down to E and at the pocket floor, the pocket is open
  and the plug is solid inside F(h), and the other way round outside. Within 0.05 mm of F(h)'s outline
  nothing is asked; between 0.05 and 0.10 mm, wrong spots may add up to 0.5 % of F(h)'s area; further away
  none is allowed. A part or a hole of F(h) that is 0.3 mm wide or wider therefore cannot get lost.
* outline: F at the top differs from the shapes as drawn by at most 0.15 mm.

"Checked on a grid" is what this is: no proof for the points between, beyond the cell bound described above.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import sweep
from .config import Tool
from .gcode import Program
from .inlay_model import MAX_OUTLINE_CHANGE, InlayProblem, InlaySpec, VProfile, mm, resolve_depths
from .model.inlay_budget import CARRIER_MARGIN, error_budget, over_allowance
from .raster import polygons

GRID = 0.00625              # mm between the points of the check
REFINE = 3                  # how often a cell above the limit is split in four (down to 0.00078 mm)
LIMIT = 0.05                # mm of overlap a cell may have, all margins counted
GAP_TOLERANCE = 0.05        # mm the glue gap may differ from the one asked for
FLOOR_EDGE = 0.10           # mm of the pocket floor's edge left out of the glue gap
LEVEL_STEP = 0.25           # mm between two sections that are compared
BAND, EXTENT = 0.05, 0.10   # mm around a section's outline: nothing asked / small faults allowed up to here
AREA_SHARE = 0.005          # share of a section's area the small faults may add up to
Z_TOLERANCE = 0.05          # mm a surface may be off a section's height before a spot counts as wrong
STRIDE = 4                  # every 4th point of the grid (0.025 mm) is kept for the sections and the pictures
TILE = 512                  # cells along a tile: 262144 points at most are looked at together
CHUNK = 400_000             # move-point pairs evaluated at once (about 100 MB of temporaries)
QUAD = 64                   # segments per quarter circle of the sections built here
MAX_POINTS = 100_000_000    # grid points that may have to be evaluated one by one
MAX_MOVES = 500_000         # cutter moves below the board tops, both boards together
TIME_LIMIT = 900.0          # seconds
PREVIEW_CELLS = 4_000_000   # points kept of each board's surface for the pictures
ROLES = ("pocket", "plug")


@dataclass
class Preview:
    """Both surfaces on a coarse grid of the checked points, [row j, column i], base board coordinates:
    point (i, j) is at x0 + i * step, y0 + j * step. The plug's surface is mirrored back onto the drawing."""
    x0: float
    y0: float
    step: float
    pocket: np.ndarray
    plug: np.ndarray


@dataclass
class FitReport:
    grid: float                             # mm between the points
    finest: float                           # finest spacing used after splitting cells
    points: int                             # points evaluated one by one, split cells included
    tiles: int                              # squares judged as one exact value
    refined_cells: int                      # cells of the grid that were split
    insertion: float                        # E
    max_overlap: float                      # highest overlap at a point (negative: space everywhere)
    max_overlap_at: tuple[float, float]
    max_bound: float                        # highest overlap of a whole cell with all margins: judged against `limit`
    max_bound_at: tuple[float, float]
    bound_spacing: float                    # spacing of the cell that gave max_bound (0: an exact square)
    grid_margin: float                      # of max_bound: what the cell bound added to the overlap at its point
    cone_margin: float                      # the largest the cell bound can add on the unsplit grid
    budget: float                           # of max_bound: the planner's numerical budget, both boards
    limit: float
    flat_floor: bool
    floor_gap: tuple[float, float] | None   # smallest and largest space under the plug on the flat floor
    glue_gap: float
    sections: list[dict]                    # per board and height: area of F(h), wrong area near and far
    outline_change: float                   # mm between the shapes as drawn and F at the top
    seconds: float
    problems: list[InlayProblem] = field(default_factory=list)
    preview: Preview | None = field(default=None, repr=False)

    @property
    def ok(self) -> bool:
        return not self.problems

    def check(self) -> FitReport:
        """Raise the first problem, if there is one."""
        if self.problems:
            raise self.problems[0]
        return self

    @property
    def sentence(self) -> str:
        grid = f"Checked on a grid of {self.grid:g} mm"
        if self.refined_cells:
            places = "1 place" if self.refined_cells == 1 else f"{self.refined_cells} places"
            grid += f", refined to {self.finest:g} mm in {places}"
        return f"{grid}; maximum overlap including grid margin: {mm(self.max_bound, 3)} mm."

    @property
    def floor_sentence(self) -> str:
        if self.floor_gap is None:
            return "No flat floor; tapered contact checked."
        return f"Space under the plug on the flat floor: {mm(self.floor_gap[0])} to {mm(self.floor_gap[1])} mm."

    def as_dict(self) -> dict:
        at = lambda p: [round(p[0], 3), round(p[1], 3)]
        return {
            "grid_mm": self.grid, "finest_spacing_mm": self.finest, "points": self.points,
            "exact_squares": self.tiles, "refined_cells": self.refined_cells, "insertion_mm": round(self.insertion, 5),
            "max_overlap_mm": round(self.max_overlap, 5), "max_overlap_at": at(self.max_overlap_at),
            "max_overlap_with_margins_mm": round(self.max_bound, 5), "max_overlap_with_margins_at": at(self.max_bound_at),
            "decided_at_spacing_mm": self.bound_spacing, "grid_margin_mm": round(self.grid_margin, 5),
            "largest_grid_margin_mm": round(self.cone_margin, 5), "numerical_budget_mm": round(self.budget, 5),
            "limit_mm": self.limit, "flat_floor": self.flat_floor,
            "floor_gap_mm": None if self.floor_gap is None else [round(v, 5) for v in self.floor_gap],
            "glue_gap_mm": self.glue_gap, "sections": self.sections,
            "outline_change_mm": round(self.outline_change, 4), "seconds": round(self.seconds, 1),
            "sentence": self.sentence, "floor_sentence": self.floor_sentence,
            "problems": [p.as_dict() for p in self.problems],
        }


class _Best:
    """The largest value seen and what belongs to it."""

    def __init__(self) -> None:
        self.value = -math.inf
        self.info: tuple = ()

    def take(self, values: np.ndarray, info: Callable[[int], tuple]) -> None:
        if values.size:
            k = int(np.argmax(values))
            if values.flat[k] > self.value:
                self.value, self.info = float(values.flat[k]), info(k)

    def __bool__(self) -> bool:
        return self.value > -math.inf


@dataclass
class _Tally:
    sampled: _Best = field(default_factory=_Best)      # overlap at a point: (x, y)
    judged: _Best = field(default_factory=_Best)       # accepted cell bound: (x, y, spacing, overlap at its point)
    collision: _Best = field(default_factory=_Best)    # refused cell bound, the same
    low: _Best = field(default_factory=_Best)          # minus the smallest floor gap: (x, y)
    high: _Best = field(default_factory=_Best)         # largest floor gap: (x, y)
    points: int = 0
    tiles: int = 0
    refined: int = 0
    finest: float = GRID


@dataclass
class _Level:
    """One height at which both boards are compared with the common section."""
    h: float
    boards: tuple[str, ...]
    area: float
    inner: list[np.ndarray]       # edges of F(h) shrunk by EXTENT and by BAND
    outer: list[np.ndarray]       # edges of F(h) grown by EXTENT and by BAND
    span: tuple[float, float]     # lowest and highest Y of F(h) grown by EXTENT
    near: dict[str, float] = field(default_factory=dict)        # wrong area between BAND and EXTENT, per board
    far: dict[str, float] = field(default_factory=dict)         # wrong area beyond EXTENT
    at: dict[str, tuple[float, float]] = field(default_factory=dict)


def common_section(shape: BaseGeometry, profile: VProfile, h: float) -> BaseGeometry:
    """F(h) as it is defined: the drawing narrowed by h * tan, opened and then closed by the tip's radius.
    Built in this plain order it is off by up to a hundredth of each offset (see `inlay.flat_tip_sections`):
    far below the 0.05 mm this check asks for, and on purpose not the planner's way of building it."""
    s = shape.buffer(-h * profile.tan, quad_segs=QUAD)
    r0 = profile.r0
    if r0 <= 0:
        return s
    return s.buffer(-r0, quad_segs=QUAD).buffer(2 * r0, quad_segs=QUAD).buffer(-r0, quad_segs=QUAD)


def _edges(g: BaseGeometry) -> np.ndarray:
    """(n, 4) the edges of a region's rings: x and y of both ends."""
    out = []
    for poly in polygons(g):
        for ring in (poly.exterior, *poly.interiors):
            p = np.asarray(ring.coords)[:, :2]
            out.append(np.hstack([p[:-1], p[1:]]))
    return np.concatenate(out) if out else np.zeros((0, 4))


def _inside(edges: np.ndarray, x0: float, y0: float, cell: float, nx: int, ny: int) -> np.ndarray:
    """Which points x0 + (i + 0.5) * cell, y0 + (j + 0.5) * cell lie inside a region given by its edges
    ([j, i], even-odd): every edge switches the points to its right in the rows it crosses."""
    ya, yb = (edges[:, 1] - y0) / cell - 0.5, (edges[:, 3] - y0) / cell - 0.5
    lo = np.clip(np.ceil(np.minimum(ya, yb)), 0, ny).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb)), 0, ny).astype(np.int64)     # rows lo .. hi - 1
    n = hi - lo
    keep = np.flatnonzero(n > 0)
    if not len(keep):
        return np.zeros((ny, nx), dtype=bool)
    n = n[keep]
    e = np.repeat(keep, n)
    j = lo[e] + np.arange(len(e)) - np.repeat(np.cumsum(n) - n, n)
    xa, xb = (edges[e, 0] - x0) / cell - 0.5, (edges[e, 2] - x0) / cell - 0.5
    i = np.clip(np.ceil(xa + (j - ya[e]) * (xb - xa) / (yb[e] - ya[e])), 0, nx).astype(np.int64)
    cross = np.bincount(j * (nx + 1) + i, minlength=ny * (nx + 1)).reshape(ny, nx + 1)
    return (np.cumsum(cross[:, :nx], axis=1) & 1).astype(bool)


def _far(piece: BaseGeometry, other: BaseGeometry) -> float:
    """How far the outline of `piece` gets from `other`."""
    pts = shapely.get_coordinates(shapely.segmentize(piece.boundary, 0.02))
    if other.is_empty or not len(pts):
        return math.inf if len(pts) else 0.0
    return float(np.max(shapely.distance(shapely.points(pts), other)))


def _count(n: int) -> str:
    return f"{n / 1e6:.0f} million" if n >= 1_000_000 else str(n)


def verify_pair(spec: InlaySpec, files: Sequence[tuple[str, Program, Tool]], *, shortcut: bool = True,
                max_points: int = MAX_POINTS, time_limit: float = TIME_LIMIT) -> FitReport:
    """Check that the files of a pair fit: `files` are (board, parsed file, cutter) with board "pocket" or
    "plug", exactly as they will be cut (the plug's files mirrored, as written).

    Returns the numbers and the problems found (`report.check()` raises the first). Raises InlayProblem at
    once for a pair that cannot be checked: too many points (INLAY_CHECK_TOO_LARGE), too many moves, out of
    time or memory (INLAY_FIT_UNRESOLVED).

    `shortcut=False` evaluates every point a cutter can touch one by one instead of judging squares of
    constant height as one value. It is there to prove that both ways give the same numbers.
    """
    started = time.monotonic()

    def on_time() -> None:
        if time.monotonic() - started > time_limit:
            raise InlayProblem("INLAY_FIT_UNRESOLVED")

    vbits = {tool.id: tool for _, _, tool in files if tool.type == "vbit"}
    if len(vbits) != 1 or {role for role, _, _ in files} != set(ROLES):
        raise InlayProblem("INLAY_CHECK_FAILED", why="A pair is a pocket and a plug cut with the same V-bit.")
    profile = VProfile.from_tool(next(iter(vbits.values())))
    depths = resolve_depths(spec, profile)
    deep, e_in, gap = depths.pocket, depths.insertion, depths.glue_gap
    causes = error_budget(profile, max(deep, depths.plug_cut))
    if over_allowance(causes):
        raise InlayProblem("INLAY_FIT_UNRESOLVED")
    budget = 2 * sum(causes.values())
    limit = LIMIT - budget                      # what a cell bound may reach
    halves = [sweep.join([sweep.cuts(prog, tool, mirror_x=spec.stock_x if role == "plug" else None)
                          for r, prog, tool in files if r == role]) for role in ROLES]
    if sum(len(c) for c in halves) > MAX_MOVES:
        raise InlayProblem("INLAY_FIT_UNRESOLVED")
    for c in halves:
        cone = c.inv_t > 0
        if np.any(np.minimum(c.a[cone, 2], c.b[cone, 2]) < -profile.usable_depth - 1e-9):
            raise InlayProblem("INLAY_CHECK_FAILED", why="The V-bit would cut deeper than its cutting edge reaches.")

    # the plate the plug stays on, in the drawing's coordinates: the area that is checked
    shape = spec.shape
    bx0, by0, bx1, by1 = shape.bounds
    x0, y0, xe, ye = bx0 - CARRIER_MARGIN, by0 - CARRIER_MARGIN, bx1 + CARRIER_MARGIN, by1 + CARRIER_MARGIN
    if spec.clear_outside:
        # the plate is the whole board, whose edges may be nearer to the drawing: there is no wood beyond them
        x0, y0, xe, ye = max(x0, 0.0), max(y0, 0.0), min(xe, spec.stock_x), min(ye, spec.stock_y)
    unit = math.lcm(sweep.LEAF, STRIDE)
    nx = int((xe - x0) / GRID + 1e-6) // unit * unit
    ny = int((ye - y0) / GRID + 1e-6) // unit * unit
    x1, y1 = x0 + nx * GRID, y0 + ny * GRID
    carrier = box(x0, y0, x1, y1)
    problems: dict[str, InlayProblem] = {}

    def void(x: float, y: float) -> None:
        label = spec.label_at(x, y)
        problems.setdefault("INLAY_VOID", InlayProblem("INLAY_VOID", label, (x, y), shape=label, x=mm(x, 1), y=mm(y, 1)))

    # cuts that are no part of a pair: the pocket's cutter outside the plate, the cut-out's cutter inside it
    moved = [sweep.boxes(c) for c in halves]
    out = (moved[0][:, 0] < x0) | (moved[0][:, 1] < y0) | (moved[0][:, 2] > x1) | (moved[0][:, 3] > y1)
    if out.any():
        void(*halves[0].a[int(np.argmax(out)), :2])
    plug = halves[1]
    through = np.flatnonzero((plug.inv_t == 0) & (np.minimum(plug.a[:, 2], plug.b[:, 2]) < -depths.plug_cut - Z_TOLERANCE))
    if len(through):
        lines = shapely.linestrings(np.stack([plug.a[through, :2], plug.b[through, :2]], axis=1))
        inside = shapely.distance(lines, carrier.buffer(-BAND)) < plug.r[through]
        if inside.any():
            void(*plug.a[through[int(np.argmax(inside))], :2])

    # the sections to compare with
    drawn = unary_union([r.polygon for r in spec.regions])
    hs = [k * LEVEL_STEP for k in range(int(e_in / LEVEL_STEP - 1e-9) + 1)] + [e_in, deep]
    levels: list[_Level] = []
    top: BaseGeometry = box(0, 0, 0, 0)
    for k, h in enumerate(hs):
        f = common_section(shape, profile, h)
        if k == 0:
            top = f
        grown = f.buffer(EXTENT, quad_segs=16)
        levels.append(_Level(h, ROLES if k < len(hs) - 1 else ROLES[:1], f.area,
                             [_edges(f.buffer(-EXTENT, quad_segs=16)), _edges(f.buffer(-BAND, quad_segs=16))],
                             [_edges(grown), _edges(f.buffer(BAND, quad_segs=16))],
                             (grown.bounds[1], grown.bounds[3]) if not grown.is_empty else (math.inf, -math.inf)))
    change = max((_far(piece, b) for a, b in ((drawn, top), (top, drawn)) for piece in polygons(a.difference(b))),
                 default=0.0)
    if change > MAX_OUTLINE_CHANGE + 1e-6:
        pt = shape.representative_point()
        label = spec.label_at(pt.x, pt.y)
        problems["INLAY_CORNER_LOSS"] = InlayProblem(
            "INLAY_CORNER_LOSS", label, (pt.x, pt.y), loss=mm(change) if math.isfinite(change) else "all",
            shape=label, x=mm(pt.x, 1), y=mm(pt.y, 1))
    floor_region = shape.buffer(-deep * profile.tan, quad_segs=QUAD)
    if profile.r0 > 0:
        floor_region = floor_region.buffer(-profile.r0, quad_segs=QUAD).buffer(profile.r0, quad_segs=QUAD)
    floor_region = floor_region.buffer(-FLOOR_EDGE, quad_segs=16)
    flat_floor = not floor_region.is_empty
    floor_edges = _edges(floor_region)
    fy = (floor_region.bounds[1], floor_region.bounds[3]) if flat_floor else (math.inf, -math.inf)

    tiles = [(i0, j0) for j0 in range(0, ny, TILE) for i0 in range(0, nx, TILE)]

    def scan_tile(i0: int, j0: int, rows: list[np.ndarray]) -> sweep.Scan:
        w, h = min(TILE, nx - i0), min(TILE, ny - j0)
        ax, ay = x0 + i0 * GRID, y0 + j0 * GRID
        fields = []
        for c, b, row in zip(halves, moved, rows):
            hit = row[(b[row, 0] < ax + w * GRID) & (b[row, 2] > ax)]
            fields.append(c.take(hit))
        return sweep.scan(fields, ax, ay, GRID, w, h, shortcut=shortcut)

    def in_rows(j0: int) -> list[np.ndarray]:
        ya, yb = y0 + j0 * GRID, y0 + min(ny, j0 + TILE) * GRID
        return [np.flatnonzero((b[:, 1] < yb) & (b[:, 3] > ya)) for b in moved]

    tally = _Tally()
    step = STRIDE * GRID
    nxc, nyc = nx // STRIDE, ny // STRIDE
    thin = max(1, math.ceil(math.sqrt(nxc * nyc / PREVIEW_CELLS)))
    preview = Preview(x0 + (STRIDE // 2 + 0.5) * GRID, y0 + (STRIDE // 2 + 0.5) * GRID, step * thin,
                      np.zeros((-(-nyc // thin), -(-nxc // thin)), dtype=np.float32),
                      np.zeros((-(-nyc // thin), -(-nxc // thin)), dtype=np.float32))
    try:
        if nx * ny > max_points:
            # only points that have to be evaluated one by one count; find out how many before any is
            need, rows = 0, []
            for i0, j0 in tiles:
                on_time()
                if i0 == 0:
                    rows = in_rows(j0)
                need += scan_tile(i0, j0, rows).fine_points
            if need > max_points:
                raise InlayProblem("INLAY_CHECK_TOO_LARGE", points=_count(need))
        strip: list[np.ndarray] = []
        rows = []
        for i0, j0 in tiles:
            on_time()
            h = min(TILE, ny - j0)
            if i0 == 0:
                rows = in_rows(j0)
                strip = [np.zeros((h // STRIDE, nxc)) for _ in ROLES]
            sc = scan_tile(i0, j0, rows)
            _tile(sc, i0, j0, e_in, limit, tally, strip, floor_edges if fy[0] < sc.y0 + h * GRID and fy[1] > sc.y0 else None)
            if i0 + TILE >= nx:
                sy0 = y0 + j0 * GRID
                _sections(levels, strip, x0 + GRID / 2, sy0 + GRID / 2, step, e_in)
                r0 = j0 // STRIDE
                keep = np.flatnonzero((r0 + np.arange(h // STRIDE)) % thin == 0)
                preview.pocket[(r0 + keep) // thin] = strip[0][keep, ::thin]
                preview.plug[(r0 + keep) // thin] = strip[1][keep, ::thin]
    except MemoryError:
        raise InlayProblem("INLAY_FIT_UNRESOLVED") from None

    found: list[InlayProblem] = []
    worst = tally.collision or tally.judged
    wx, wy, spacing, at_point = worst.info
    if tally.collision:
        found.append(InlayProblem("INLAY_COLLISION", spec.label_at(wx, wy), (wx, wy), x=mm(wx, 1), y=mm(wy, 1),
                                  bound=mm(worst.value + budget, 3)))
    report_sections = []
    for lv in levels:
        for board in lv.boards:
            near, far = lv.near.get(board, 0.0), lv.far.get(board, 0.0)
            report_sections.append({"board": board, "depth_mm": round(lv.h, 5), "area_mm2": round(lv.area, 3),
                                    "wrong_near_outline_mm2": round(near, 5), "wrong_elsewhere_mm2": round(far, 5)})
            if far > 0 or near > AREA_SHARE * lv.area:
                void(*lv.at[board])
    found.extend(problems.pop(code) for code in ("INLAY_VOID",) if code in problems)
    floor_gap = None
    if flat_floor and tally.high:
        floor_gap = (-tally.low.value, tally.high.value)
        if floor_gap[0] < gap - GAP_TOLERANCE - 1e-9 or floor_gap[1] > gap + GAP_TOLERANCE + 1e-9:
            at = tally.low.info if floor_gap[0] < gap - GAP_TOLERANCE - 1e-9 else tally.high.info
            found.append(InlayProblem("INLAY_GLUE_GAP", spec.label_at(*at), at,
                                      range=f"{mm(floor_gap[0])} to {mm(floor_gap[1])}", gap=mm(gap)))
    found.extend(problems.values())
    return FitReport(
        grid=GRID, finest=tally.finest, points=tally.points, tiles=tally.tiles, refined_cells=tally.refined,
        insertion=e_in, max_overlap=tally.sampled.value, max_overlap_at=tally.sampled.info,
        max_bound=worst.value + budget, max_bound_at=(wx, wy), bound_spacing=spacing,
        grid_margin=worst.value - at_point, cone_margin=math.sqrt(2) * GRID / profile.tan, budget=budget, limit=LIMIT,
        flat_floor=flat_floor, floor_gap=floor_gap, glue_gap=gap, sections=report_sections,
        outline_change=change, seconds=time.monotonic() - started, problems=found, preview=preview)


def _tile(sc: sweep.Scan, i0: int, j0: int, e_in: float, limit: float, tally: _Tally, strip: list[np.ndarray],
          floor_edges: np.ndarray | None) -> None:
    """Judge one tile: its squares of constant height, its points, and the cells that have to be split."""
    leaf = sweep.LEAF
    floor = None
    if floor_edges is not None:
        floor = _inside(floor_edges, sc.x0, sc.y0, sc.cell, sc.nx, sc.ny)
        if not floor.any():
            floor = None

    # squares in which neither surface changes: one exact value each
    if len(sc.const_ij):
        ci, cj, cs = sc.const_ij.T
        ov = sc.const_z[0] + e_in + sc.const_z[1]
        centre = lambda k: (sc.x0 + (ci[k] + cs[k] / 2) * sc.cell, sc.y0 + (cj[k] + cs[k] / 2) * sc.cell)
        tally.tiles += len(ov)
        tally.sampled.take(ov, centre)
        bad = ov > limit
        tally.judged.take(np.where(bad, -np.inf, ov), lambda k: (*centre(k), 0.0, float(ov[k])))
        tally.collision.take(np.where(bad, ov, -np.inf), lambda k: (*centre(k), 0.0, float(ov[k])))
        for f in range(2):
            for i, j, s, z in zip(ci, cj, cs, sc.const_z[f]):
                if z != 0.0:
                    strip[f][j // STRIDE:(j + s) // STRIDE, (i0 + i) // STRIDE:(i0 + i + s) // STRIDE] = z
        if floor is not None:
            total = np.zeros((sc.ny + 1, sc.nx + 1), dtype=np.int64)
            total[1:, 1:] = np.cumsum(np.cumsum(floor, axis=0), axis=1)
            ia, ja, ib, jb = ci, cj, np.minimum(ci + cs, sc.nx), np.minimum(cj + cs, sc.ny)
            on = (total[jb, ib] - total[ja, ib] - total[jb, ia] + total[ja, ia]) > 0
            if on.any():
                which = np.flatnonzero(on)
                tally.low.take(ov[which], lambda k: centre(which[k]))
                tally.high.take(-ov[which], lambda k: centre(which[k]))

    # the points of the grid where a surface changes
    jj, ii = np.mgrid[0:leaf, 0:leaf]
    flagged = []
    for ids, zs, zgs in sc.leaves(guard=True, chunk=CHUNK):
        li, lj = sc.leaf_ij[ids, 0], sc.leaf_ij[ids, 1]
        ov = zs[0] + e_in + zs[1]
        og = zgs[0] + e_in + zgs[1]
        tally.points += ov.size

        def cell_at(k: int, li=li, lj=lj) -> tuple[float, float]:
            n, j, i = np.unravel_index(k, (len(li), leaf, leaf))
            return sc.x0 + (li[n] + i + 0.5) * sc.cell, sc.y0 + (lj[n] + j + 0.5) * sc.cell

        def cell_info(k: int, ov=ov, cell_at=cell_at) -> tuple:
            return (*cell_at(k), sc.cell, float(ov.flat[k]))

        tally.sampled.take(ov, cell_at)
        bad = og > limit
        sure = ov > limit      # over the limit at the point itself: no finer look can save the cell
        tally.judged.take(np.where(bad, -np.inf, og), cell_info)
        tally.collision.take(np.where(sure, og, -np.inf), cell_info)
        if (bad & ~sure).any():
            n, j, i = np.nonzero(bad & ~sure)
            flagged.append(np.column_stack([li[n] + i, lj[n] + j]))
        half = STRIDE // 2
        for a in range(0, leaf, STRIDE):
            for b in range(0, leaf, STRIDE):
                for f in range(2):
                    strip[f][(lj + a) // STRIDE, (i0 + li + b) // STRIDE] = zs[f][:, a + half, b + half]
        if floor is not None:
            on = floor[lj[:, None, None] + jj, li[:, None, None] + ii]
            if on.any():
                which = np.flatnonzero(on)

                def floor_at(k: int, which=which, cell_at=cell_at) -> tuple:
                    return cell_at(int(which[k]))

                tally.low.take(ov.ravel()[which], floor_at)
                tally.high.take(-ov.ravel()[which], floor_at)
    if flagged and not tally.collision:      # a pair that has failed is not looked at more closely
        cells = np.concatenate(flagged)
        tally.refined += len(cells)
        _refine(sc, cells, e_in, limit, tally)


def _refine(sc: sweep.Scan, cells: np.ndarray, e_in: float, limit: float, tally: _Tally) -> None:
    """Split the cells (i, j) of a tile in four, up to REFINE times, and judge the parts."""
    leaf = sweep.LEAF
    jj, ii = np.mgrid[0:leaf, 0:leaf]
    cell = sc.cell
    for level in range(1, REFINE + 1):
        cell /= 2
        kids = np.concatenate([cells * 2 + d for d in ((0, 0), (1, 0), (0, 1), (1, 1))])
        nx = sc.nx << level
        fine = sweep.scan(sc.fields, sc.x0, sc.y0, cell, nx, sc.ny << level, shortcut=False, only=kids)
        want = np.sort(kids[:, 1] * nx + kids[:, 0])
        keys, ovs, ogs = [np.zeros(0, dtype=np.int64)], [np.zeros(0)], [np.zeros(0)]
        for ids, zs, zgs in fine.leaves(guard=True, chunk=CHUNK):
            li, lj = fine.leaf_ij[ids, 0], fine.leaf_ij[ids, 1]
            key = (lj[:, None, None] + jj) * nx + li[:, None, None] + ii
            m = np.isin(key, want)
            keys.append(key[m])
            ovs.append((zs[0] + e_in + zs[1])[m])
            ogs.append((zgs[0] + e_in + zgs[1])[m])
        key, ov, og = np.concatenate(keys), np.concatenate(ovs), np.concatenate(ogs)
        # a part no cutter of either board reaches: both tops are untouched there
        missing = np.setdiff1d(want, key)
        key = np.concatenate([key, missing])
        ov = np.concatenate([ov, np.full(len(missing), e_in)])
        og = np.concatenate([og, np.full(len(missing), e_in)])
        tally.points += len(key)
        tally.finest = min(tally.finest, cell)

        def at(k: int, key=key, cell=cell, nx=nx) -> tuple[float, float]:
            return sc.x0 + (key[k] % nx + 0.5) * cell, sc.y0 + (key[k] // nx + 0.5) * cell

        tally.sampled.take(ov, at)
        bad = og > limit

        def info(k: int, ov=ov, cell=cell, at=at) -> tuple:
            return (*at(k), cell, float(ov[k]))

        sure = bad if level == REFINE else ov > limit
        tally.judged.take(np.where(bad, -np.inf, og), info)
        tally.collision.take(np.where(sure, og, -np.inf), info)
        again = bad & ~sure
        cells = np.column_stack([key[again] % nx, key[again] // nx])
        if not len(cells) or tally.collision:
            return


def _sections(levels: list[_Level], strip: list[np.ndarray], x0: float, y0: float, step: float, e_in: float) -> None:
    """Compare a strip of both surfaces ([j, i] at x0 + (i + 0.5) * step, y0 + (j + 0.5) * step) with the
    common section at every height."""
    ny, nx = strip[0].shape
    for lv in levels:
        if lv.span[0] > y0 + ny * step or lv.span[1] < y0:
            core = edge = np.zeros((ny, nx), dtype=bool)
            away = rim = np.ones((ny, nx), dtype=bool)
        else:
            core, edge = (_inside(e, x0, y0, step, nx, ny) for e in lv.inner)
            away, rim = (~_inside(e, x0, y0, step, nx, ny) for e in lv.outer)
        for board in lv.boards:
            if board == "pocket":      # open inside the section, solid outside
                missing = strip[0] > -lv.h + Z_TOLERANCE
                extra = strip[0] < -lv.h - Z_TOLERANCE
            else:                      # the plug, pushed in by E: solid inside, cut away outside
                missing = strip[1] < -(e_in - lv.h) - Z_TOLERANCE
                extra = strip[1] > -(e_in - lv.h) + Z_TOLERANCE
            far = (missing & core) | (extra & away)
            near = (missing & edge & ~core) | (extra & rim & ~away)
            lv.near[board] = lv.near.get(board, 0.0) + float(near.sum()) * step * step
            lv.far[board] = lv.far.get(board, 0.0) + float(far.sum()) * step * step
            for wrong in (far, near):
                if wrong.any() and (board not in lv.at or wrong is far):
                    j, i = np.unravel_index(int(np.argmax(wrong)), wrong.shape)
                    lv.at.setdefault(board, (x0 + (i + 0.5) * step, y0 + (j + 0.5) * step))
                    break
