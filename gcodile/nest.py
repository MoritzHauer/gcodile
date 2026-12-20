"""Nesting: put the parts of one material and thickness onto as few sheets as possible.

Heuristic: first-fit decreasing with bottom-left placement on a raster (default 1 mm cells).
Parts go largest first. Each part tries every sheet already in use, then a new one; on a sheet
it tries the rotations 0/90/180/270 and every free position, and takes the one whose top edge
is lowest (then the left-most). Collisions for all positions at once come from one FFT
correlation of the sheet's occupancy with the part's footprint.

- True outline shapes, not bounding boxes: a part may sit in a notch of another, or inside
  another part's window (smaller parts are cut first, so the window's waste still holds them).
- Spacing: between two outlines there is room for both cutters plus a `web`, so the holding
  tabs of each part have material to hold on to. The outlines keep `margin` from the sheet edge.
- Limits: positions snap to the raster (up to ~1.5 cells of extra gap per part), parts are never
  mirrored, the grain direction is ignored, and a greedy order is not an optimum. A part that
  only fits when another one moves stays on the next sheet.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields, replace
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .model import cancel as cancels
from .model.cancel import NEVER, CancelToken
from .toolpath import Move, Toolpath

if TYPE_CHECKING:
    from .job import Job

# (a, b, d, e) of x' = a x + b y, y' = d x + e y: counter-clockwise turns, exact
TURNS = {0: (1, 0, 0, 1), 90: (0, -1, 1, 0), 180: (-1, 0, 0, -1), 270: (0, 1, -1, 0)}


@dataclass
class Part:
    """One piece to cut out: its material and the operations that make it, in one coordinate system."""
    name: str
    material: str
    thickness: float
    shape: BaseGeometry          # the material the part is (outline with its holes)
    ops: list                    # operations that make it, same coordinates as `shape`
    kerf: float                  # diameter of the cutter that cuts the outline, mm

    @property
    def outline(self) -> BaseGeometry:
        return unary_union([Polygon(p.exterior) for p in _polys(self.shape)])

    @property
    def size(self) -> tuple[float, float]:
        minx, miny, maxx, maxy = self.shape.bounds
        return maxx - minx, maxy - miny


@dataclass
class Placement:
    """Where a part goes on a sheet: turned `rotation` degrees counter-clockwise about the origin
    of its own coordinates, then moved by `offset`."""
    part: Part
    rotation: int
    offset: tuple[float, float]

    def place(self, g: BaseGeometry) -> BaseGeometry:
        a, b, d, e = TURNS[self.rotation]
        return affinity.affine_transform(g, [a, b, d, e, *self.offset])

    def xy(self, x: float, y: float) -> tuple[float, float]:
        a, b, d, e = TURNS[self.rotation]
        return a * x + b * y + self.offset[0], d * x + e * y + self.offset[1]

    def unplace(self, g: BaseGeometry) -> BaseGeometry:
        """Sheet geometry back to this part's coordinates (inverse rigid placement)."""
        a, b, d, e = TURNS[self.rotation]
        x, y = self.offset
        return affinity.affine_transform(g, [a, d, b, e, -a * x - d * y, -b * x - e * y])

    @property
    def shape(self) -> BaseGeometry:
        return self.place(self.part.shape)

    def ops(self) -> list[Placed]:
        return [Placed(op, self) for op in self.part.ops]


@dataclass
class Planned:
    """Toolpaths in cutting order and setup-sheet notes, as a `plan(job)` gives them."""
    toolpaths: list[Toolpath]
    notes: list[str]


@dataclass
class Placed:
    """An operation cut where a Placement puts its part. The toolpath is generated as drawn and
    then moved, so the part is cut exactly as on its own (same start points, same tabs). An operation with
    several cutters is planned where it is cut instead (`plan`)."""
    op: Any
    at: Placement

    @property
    def tool(self) -> str:
        return self.op.tool

    @property
    def label(self) -> str:
        return self.op.label

    def generate(self, job: Job) -> Toolpath:
        tp = self.op.generate(job)
        return replace(tp, moves=[Move(*self.at.xy(m.x, m.y), m.z, m.feed) for m in tp.moves])

    def plan(self, job: Job) -> Any:
        """An operation with several cutters (`plan`, see job.toolpaths_of) is planned where it is cut, so its
        notes name places on the sheet; any other is generated as drawn and moved."""
        if hasattr(self.op, "plan"):
            return self.as_drawn().plan(job)
        return Planned([self.generate(job)], [])

    def as_drawn(self):
        """The operation with its geometry where it is cut (for comparing design and result)."""
        geo = {f.name: self.at.place(getattr(self.op, f.name)) for f in fields(self.op)
               if isinstance(getattr(self.op, f.name), BaseGeometry)}
        return replace(self.op, **geo)


@dataclass
class Sheet:
    blank: tuple[float, float]               # mm, what goes on the machine
    placements: list[Placement] = field(default_factory=list)

    @property
    def area(self) -> float:
        return self.blank[0] * self.blank[1]

    @property
    def used(self) -> float:
        """mm² that end up in parts (holes excluded)."""
        return sum(p.part.shape.area for p in self.placements)

    @property
    def top(self) -> float:
        """Highest Y of any outline: above it the sheet is free."""
        return max((p.shape.bounds[3] for p in self.placements), default=0.0)


def nest(parts: list[Part], blank: tuple[float, float], margin: float = 15.0, web: float = 4.0,
         cell: float = 1.0, rotations: tuple[int, ...] = (0, 90, 180, 270),
         cancel: CancelToken = NEVER) -> tuple[list[Sheet], list[Part]]:
    """Place `parts` onto blanks of size `blank` (mm). Returns the sheets and the parts that fit none.
    `cancel` (`gcodile.model.cancel`) is checked before each part is placed; once set, `Cancelled` is raised."""
    with cancels.using(cancel):
        return _nest(parts, blank, margin, web, cell, rotations)


def _nest(parts: list[Part], blank: tuple[float, float], margin: float, web: float, cell: float,
          rotations: tuple[int, ...]) -> tuple[list[Sheet], list[Part]]:
    bw, bh = blank
    pad = max((p.kerf + web / 2 for p in parts), default=0.0) + 2 * cell
    pcells = math.ceil(pad / cell)
    nx, ny = math.ceil(bw / cell) + 2 * pcells, math.ceil(bh / cell) + 2 * pcells
    origin = -pcells * cell  # grid cell (i, j) spans x = origin + i * cell .. + cell
    grow = cell * math.sqrt(0.5) + 1e-6  # a cell whose centre is this close may touch the shape

    sheets: list[tuple[Sheet, np.ndarray]] = []
    unplaced = []
    variants = {id(p): [_variant(p, r, web, cell, grow) for r in rotations] for p in parts}
    for part in sorted(parts, key=lambda p: -p.outline.area):
        cancels.check()
        best = None
        for sheet, occ in sheets:  # noqa: B007 - the sheet it fits on is used after the loop
            best = _best(occ, variants[id(part)], bw, bh, margin, origin, cell)
            if best:
                break
        if not best:
            sheet, occ = Sheet(blank), np.zeros((ny, nx), dtype=bool)
            best = _best(occ, variants[id(part)], bw, bh, margin, origin, cell)
            if not best:
                unplaced.append(part)
                continue
            sheets.append((sheet, occ))
        rot, (x, y), (rbx, rby), (i, j), mask = best
        occ[j:j + mask.shape[0], i:i + mask.shape[1]] |= mask > 0.5
        sheet.placements.append(Placement(part, rot, (x - rbx, y - rby)))
    return [s for s, _ in sheets], unplaced


def check_spacing(sheet: Sheet, margin: float, web: float) -> list[str]:
    """Exact check of a nested sheet: every outline inside the margin, every pair far enough apart."""
    bw, bh = sheet.blank
    problems = []
    for p in sheet.placements:
        minx, miny, maxx, maxy = p.shape.bounds
        if min(minx, miny, bw - maxx, bh - maxy) < margin - 1e-6:
            problems.append(f"{p.part.name} is closer than {margin:g} mm to the sheet edge")
    for i, a in enumerate(sheet.placements):
        for b in sheet.placements[i + 1:]:
            need = a.part.kerf + b.part.kerf + web
            if a.shape.distance(b.shape) < need - 1e-6:
                problems.append(f"{a.part.name} and {b.part.name} are closer than {need:g} mm")
    return problems


def _variant(part: Part, rot: int, web: float, cell: float, grow: float):
    """The part turned by `rot`: its footprint mask (the outline grown by the cutter and half the web),
    the outline's bounding box corner and size, and where that corner sits in the mask."""
    a, b, d, e = TURNS[rot]
    shape = affinity.affine_transform(part.shape, [a, b, d, e, 0, 0])
    rbx, rby, rmx, rmy = shape.bounds
    e_cells = math.ceil((part.kerf + web / 2 + grow) / cell)
    w, h = rmx - rbx, rmy - rby
    kx, ky = math.ceil(w / cell) + 2 * e_cells + 1, math.ceil(h / cell) + 2 * e_cells + 1
    xs = rbx - e_cells * cell + (np.arange(kx) + 0.5) * cell
    ys = rby - e_cells * cell + (np.arange(ky) + 0.5) * cell
    keep = shape.buffer(part.kerf + web / 2, quad_segs=8).buffer(grow, quad_segs=4)
    return rot, _raster(keep, xs, ys).astype(float), (rbx, rby, w, h), e_cells


def _best(occ: np.ndarray, variants, bw, bh, margin, origin, cell):
    """Lowest, then left-most free position over all rotations. Returns (rotation, outline corner
    (x, y), rotated outline corner, mask cell (i, j), mask) or None."""
    ny, nx = occ.shape
    ky_max = max(v[1].shape[0] for v in variants)
    kx_max = max(v[1].shape[1] for v in variants)
    shape = (_fast(ny + ky_max), _fast(nx + kx_max))
    f_occ = np.fft.rfft2(occ.astype(float), shape)
    best = None
    for rot, mask, (rbx, rby, w, h), e_cells in variants:
        ky, kx = mask.shape
        if ky > ny or kx > nx:
            continue
        # hit[j, i] = cells the footprint shares with the sheet's occupancy, mask origin at cell (i, j)
        hit = np.fft.irfft2(f_occ * np.conj(np.fft.rfft2(mask, shape)), shape)[:ny - ky + 1, :nx - kx + 1]
        cx = origin + (np.arange(nx - kx + 1) + e_cells) * cell  # the outline's corner for each i
        cy = origin + (np.arange(ny - ky + 1) + e_cells) * cell
        okx = (cx >= margin - 1e-9) & (cx + w <= bw - margin + 1e-9)
        oky = (cy >= margin - 1e-9) & (cy + h <= bh - margin + 1e-9)
        free = (hit < 0.5) & oky[:, None] & okx[None, :]
        rows = np.flatnonzero(free.any(axis=1))
        if not len(rows):
            continue
        j = int(rows[0])
        i = int(np.flatnonzero(free[j])[0])
        score = (round(cy[j] + h, 6), round(cx[i], 6))
        if best is None or score < best[0]:
            best = (score, (rot, (float(cx[i]), float(cy[j])), (rbx, rby), (i, j), mask))
    return best[1] if best else None


def _fast(n: int) -> int:
    """A size the FFT handles fast (a multiple of 32)."""
    return -(-n // 32) * 32


def _raster(g: BaseGeometry, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    out = np.zeros((len(ys), len(xs)), dtype=bool)
    if g.is_empty:
        return out
    minx, miny, maxx, maxy = g.bounds
    ia, ib = np.searchsorted(xs, [minx, maxx])
    ja, jb = np.searchsorted(ys, [miny, maxy])
    if ia < ib and ja < jb:
        X, Y = np.meshgrid(xs[ia:ib], ys[ja:jb])
        out[ja:jb, ia:ib] = shapely.contains_xy(g, X, Y)
    return out


def _polys(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in getattr(g, "geoms", []) for p in _polys(part)]
