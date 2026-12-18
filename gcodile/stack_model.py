"""The layer-stack model: the plain types a layered project is made of.

`Layer` is one sheet, `Piece` a loose part, `Rotary`, `Linear` and `PinTrack` are the motions a layer can
carry, `Alignment` an edge that must line up. They hold the picture's data and what each motion sweeps and
how it poses a shape. `Stack` (stack.py) works out what the motions need and builds the files; plan, pieces
and the viewer take their types from here (architecture debt D16).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring, unary_union

from .ops import Pocket
from .problems import Finding, InputError


@dataclass
class Rotary:
    """The layer turns on an axle at `center`. Positions 0..1 are one full turn."""
    center: tuple[float, float]
    axle: float                 # axle diameter (dowel, tube), mm
    seat: str                   # layer the axle is glued into
    play: float = 0.4           # running hole in the moving layer: axle + play
    fit: float = 0.0            # glue hole in the seat: axle + fit
    clearance: float = 1.5      # gap between the swept circle and the layers beside it

    def pose(self, geom: BaseGeometry, s: float) -> BaseGeometry:
        return affinity.rotate(geom, 360.0 * s, origin=self.center)

    def envelope(self, geom: BaseGeometry) -> BaseGeometry:
        pts = np.vstack([np.array(p.exterior.coords) for p in polys(geom)])
        r = float(np.max(np.hypot(*(pts - self.center).T)))
        return Point(self.center).buffer(r, quad_segs=64)


@dataclass
class Linear:
    """The layer slides by `travel` (dx, dy) mm from where it is drawn. Positions 0..1 of the travel."""
    travel: tuple[float, float]
    clearance: float = 0.5

    def pose(self, geom: BaseGeometry, s: float) -> BaseGeometry:
        return affinity.translate(geom, s * self.travel[0], s * self.travel[1])

    def envelope(self, geom: BaseGeometry) -> BaseGeometry:
        t = np.array(self.travel, dtype=float)
        parts = [geom, self.pose(geom, 1.0)]
        for poly in polys(geom):  # exact: the part at both ends plus every edge swept along t
            for ring in (poly.exterior, *poly.interiors):
                c = np.array(ring.coords)
                parts += [MultiPoint([a, b, a + t, b + t]).convex_hull for a, b in zip(c[:-1], c[1:])]
        return unary_union(parts)


@dataclass
class PinTrack:
    """The layer rides on two pins in a track along `path`, cut into `seat`: a layer in the plane just
    behind or just in front. Both pins stay on the path, so the path sets where the layer is and how
    it tilts: a wavy path rocks a boat as it is pushed along. Positions 0..1 of the travel; at 0 the
    layer is where it is drawn.

    The pins are dowels glued into holes in the layer. The track is a groove `depth` mm deep in the
    seat's face towards the layer, or a slot through the seat when `depth` is None.
    """
    path: Any                   # centre line of the track: a LineString or a list of (x, y)
    pins: tuple[tuple[float, float], tuple[float, float]]  # pin centres as drawn, on the path, in travel order
    travel: float               # mm the first pin moves along the path
    seat: str                   # layer the track is cut into
    pin: float = 8.0            # pin diameter (dowel), mm
    depth: float | None = None  # groove depth; None = a slot through the seat
    fit: float = 0.0            # pin holes in the moving layer: pin + fit (glued)
    play: float = 0.5           # track width: pin + 2 x play
    clearance: float = 0.5      # gap between the swept area and the layers beside it

    @property
    def line(self) -> LineString:
        return self.path if isinstance(self.path, LineString) else LineString(self.path)

    @property
    def spacing(self) -> float:
        return math.dist(*self.pins)

    def pins_at(self, s: float) -> tuple[np.ndarray, np.ndarray]:
        """Centres of the two pins at position s."""
        line, d = self.line, self.spacing
        a0, b0 = (line.project(Point(p)) for p in self.pins)
        if b0 <= a0:
            raise InputError("PinTrack: list the pins in travel order (the first pin leads along the path)")
        a = a0 + s * self.travel
        if not -1e-9 <= a <= line.length + 1e-9:
            raise InputError("PinTrack: the path is too short for the travel")
        p = _at(line, a)
        lo, hi = a, a + d  # the second pin sits where the chord from the first one is d long
        while np.linalg.norm(_at(line, hi) - p) < d:
            if hi >= line.length:
                raise InputError("PinTrack: the path is too short for the travel")
            lo, hi = hi, min(line.length, hi + d)
        for _ in range(48):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if np.linalg.norm(_at(line, mid) - p) < d else (lo, mid)
        return p, _at(line, (lo + hi) / 2)

    def pose(self, geom: BaseGeometry, s: float) -> BaseGeometry:
        (p0, q0), (p, q) = self.pins_at(0.0), self.pins_at(s)
        turn = math.degrees(math.atan2(*(q - p)[::-1]) - math.atan2(*(q0 - p0)[::-1]))
        return affinity.translate(affinity.rotate(geom, turn, origin=tuple(p0)), *(p - p0))

    def envelope(self, geom: BaseGeometry) -> BaseGeometry:
        # poses every 0.5 mm of travel: the gaps between them are far below the clearance
        g = geom.simplify(0.05)
        return unary_union([self.pose(g, s) for s in np.linspace(0, 1, max(2, math.ceil(self.travel / 0.5) + 1))])

    def holes(self) -> BaseGeometry:
        """The pin holes in the moving layer, as drawn."""
        return unary_union([Point(p).buffer((self.pin + self.fit) / 2, quad_segs=32) for p in self.pins_at(0.0)])

    def track(self) -> BaseGeometry:
        """The groove or slot in the seat: the stretch of path each pin runs on, as wide as pin + 2 play."""
        line = self.line
        (p0, q0), (p1, q1) = self.pins_at(0.0), self.pins_at(1.0)
        runs = [substring(line, line.project(Point(a)), line.project(Point(b))) for a, b in ((p0, p1), (q0, q1))]
        return unary_union([r.buffer(self.pin / 2 + self.play, quad_segs=32) for r in runs])

    def stick_out(self, seat: Layer) -> float:
        """How far the pins reach into the track: short of a groove's floor, inside a slot's sheet."""
        return self.depth - 0.3 if self.depth is not None else seat.thickness - 0.5


@dataclass
class Layer:
    name: str
    thickness: float
    shape: BaseGeometry                 # the sheet: outline with holes, picture coordinates
    color: str = "#e2cfa8"              # its finish, for previews
    pockets: list[Pocket] = field(default_factory=list)  # recesses milled into the front face
    paint: list[tuple[BaseGeometry, str]] = field(default_factory=list)  # colour areas (previews, templates)
    motion: Rotary | Linear | PinTrack | None = None
    material: str | None = None         # gcodile/data/tools/materials.toml id; None = the stack's material
    back_pockets: list[Pocket] = field(default_factory=list)  # recesses in the back face, drawn seen from the front
    engrave: BaseGeometry | None = None  # areas burned dark into the front face (laser layers)
    machine: str | None = None          # machine id it is made on; None = the stack's machine
    depth_labels: float = 0.0           # > 0: write an SVG that engraves each pocket's depth, capitals this tall (mm)
    holes: list[Pocket] = field(default_factory=list)  # pockets set so deep they go through: cut out of `shape` by
    # the job, listed here to stay linked to their setting and named on the setup sheet

    def posed(self, geom: BaseGeometry, s) -> BaseGeometry:
        """`geom` moved with the layer to position s: a number for every motion, or {layer name: position}."""
        if isinstance(s, dict):
            s = s.get(self.name, 0.0)
        return self.motion.pose(geom, s) if self.motion else geom


@dataclass
class Piece:
    """A loose part that is not in the picture, e.g. a magnetic letter: one layer, or several glued face
    to face (back to front). Drawn in its own coordinates."""
    name: str
    layers: list[Layer]                 # back to front, glued
    hardware: list[str] = field(default_factory=list)  # bought parts inside it, one line each (e.g. a magnet)
    at: tuple[float, float] | None = None  # shown in the picture previews: its origin moves to this point

    @property
    def outline(self) -> BaseGeometry:
        return unary_union([Polygon(q.exterior) for l in self.layers for q in polys(l.shape)])

    @property
    def thickness(self) -> float:
        return sum(l.thickness for l in self.layers)


@dataclass
class Alignment:
    """Layer boundaries intended to coincide inside a picture-coordinate region.

    A line region selects witness points; a polygon compares whole edge sections.
    Checked after motion-derived cut-outs, at the drawn pose. Declare only edges
    intended to match, not hidden overlaps.
    """
    name: str
    layers: tuple[str, str]
    region: BaseGeometry
    tolerance: float = 0.1  # mm, Hausdorff distance between clipped boundaries

    def check(self, shapes: dict[str, BaseGeometry]) -> list[Finding]:
        if self.tolerance < 0 or not math.isfinite(self.tolerance) or self.region.is_empty:
            raise InputError(f"{self.name}: alignment needs a nonempty region and nonnegative tolerance")
        if any(name not in shapes for name in self.layers):
            raise InputError(f"{self.name}: unknown alignment layer in {self.layers}")
        a, b = (shapes[name].boundary.intersection(self.region) for name in self.layers)
        if a.is_empty or b.is_empty:
            return [Finding("WARNING", f"{self.name}: alignment edge missing in {' / '.join(self.layers)}")]
        distance = a.hausdorff_distance(b)
        if distance > self.tolerance:
            return [Finding("WARNING", f"{self.name}: {' / '.join(self.layers)} edges differ by {distance:.2f} mm "
                                       f"(alignment tolerance {self.tolerance:g} mm)")]
        return []


def pose_matrix(motion, s: float) -> tuple[float, ...]:
    """The motion's pose at s as an affine matrix (a, b, c, d, e, f): (x, y) -> (ax + cy + e, bx + dy + f), as in SVG."""
    (x0, y0), (x1, y1), (x2, y2) = (p.coords[0] for p in motion.pose(MultiPoint([(0, 0), (1, 0), (0, 1)]), s).geoms)
    return x1 - x0, y1 - y0, x2 - x0, y2 - y0, x0, y0


def _at(line: LineString, a: float) -> np.ndarray:
    return np.array(line.interpolate(a).coords[0])


def polys(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in g.geoms for p in polys(part)] if hasattr(g, "geoms") else []
