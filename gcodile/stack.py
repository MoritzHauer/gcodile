"""Layered projects: a picture or object built from stacked sheets, each milled on its own.

A Stack lists its planes from back to front. A plane is one Layer, or a tuple of Layers that
lie side by side at the same depth (a turning disc and the spacer frame around it).
Shapes are drawn in picture coordinates: mm, X to the right, Y up, seen from the front.
Every layer is milled front face up, so picture coordinates reach the machine unmirrored.
A layer with pockets in its back face (`back_pockets`) is milled back face up instead, mirrored.
A layer can name another machine: a laser layer is cut and engraved there (`gcodile.laser`).

A Layer can carry a motion attribute, and the stack derives what the motion needs:
- Rotary: the swept circle plus clearance is cut out of the other layers in its plane; the
  axle gets a glue hole in its seat layer, a running hole in the moving layer and clearance
  holes in the planes between.
- Linear: the area swept along the travel plus clearance is cut out of the other layers in
  its plane: a groove for a slider, a channel for a push rod drawn as part of the slider.
- PinTrack: two pins glued into the layer ride a track along a curve in the plane behind or in
  front: the stack drills the pin holes, cuts the track (a groove or a slot) and the swept area.
It reports what it derived, where a moving part reaches beyond the outline (the edge you
grip), and warns when a layer falls apart, layers in a plane overlap or a plane is too thin,
when a track shows, when a push would jam the pins, and when a loose piece is small enough to swallow.

Loose pieces (`Stack.pieces`) are parts that are not in the picture, like magnetic letters: they
are milled on the nested sheets with the layers and shown on their own preview.

build_stack() writes one folder per layer (G-code per tool, previews, SVG, SETUP.md; laser files
for a laser layer), plus STACK.md (layers, pieces, parts to buy, assembly), <name>_stack.png
(front views and an exploded view), <name>_pieces.png and <name>.svg (the assembled picture in colour).
"""
from __future__ import annotations

import hashlib
import math
import pickle
from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import substring, unary_union

from .config import Machine, Stock, load_machine, load_tools
from .job import Built, Job, Output, resolved, toolpaths_of
from .mpl import agg
from .ops import Pocket, Profile, Tabs, prepare_pockets
from .problems import Finding, InputError, Unsupported
from .shapes import SMALL_PARTS, min_width
from .toolpath import Toolpath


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
        pts = np.vstack([np.array(p.exterior.coords) for p in _polys(geom)])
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
        for poly in _polys(geom):  # exact: the part at both ends plus every edge swept along t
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
        return unary_union([Polygon(q.exterior) for l in self.layers for q in _polys(l.shape)])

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


@dataclass
class Stack:
    name: str
    machine: Machine                    # a Machine, or its id in machines/ (loaded on creation)
    planes: list                        # Layer or tuple of Layers, back to front
    material: str = "wood"              # gcodile/data/tools/materials.toml id (or a tool preset key) for every layer
    cut_tool: str = "flat-4mm-2f"       # outlines, windows and holes
    overcut: float = 0.8                # through cuts reach this far into the spoilboard
    stepdown: float | None = None       # for through cuts; None = library preset
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    margin: float = 15.0                # stock around each part (the board to clamp), not an offset of X0 Y0
    air_frame: bool = False             # every mill file traces its outer bound at Z3 first, then waits 3 s
    arcs: bool = False                  # runs of short cuts on an arc as G2/G3 (post.fit_arcs)
    tab_spacing: float = 150.0          # mm of contour per holding tab
    notes: list[str] = field(default_factory=list)
    positions: tuple = (0.0, 0.5)       # motion positions shown in the preview: numbers, or {layer name: position}
    pieces: list[Piece] = field(default_factory=list)  # loose parts, milled with the layers
    hardware: list[str] = field(default_factory=list)  # more parts to buy, one line each
    alignments: list[Alignment] = field(default_factory=list)
    tools: dict = field(default_factory=dict)  # cutters outside the library, by id, for the plan of the boards
    _corners: dict = field(default_factory=dict, init=False, repr=False, compare=False)  # see cut_corner

    def __post_init__(self):
        if isinstance(self.machine, str):
            self.machine = load_machine(self.machine)
        if self.machine.kind != "mill":
            raise Unsupported(f"layered projects need a mill, '{self.machine.id}' is a {self.machine.kind}")

    def machine_of(self, layer: Layer) -> Machine:
        return load_machine(layer.machine) if layer.machine else self.machine

    def lasered(self, layer: Layer) -> bool:
        return self.machine_of(layer).kind == "laser"

    def resolve(self) -> tuple[list[tuple[Layer, ...]], list[Finding]]:
        """Apply what the motions need. Returns the planes with final shapes and what was derived."""
        planes = [tuple(p) if isinstance(p, (tuple, list)) else (p,) for p in self.planes]
        names = [l.name for p in planes for l in p] + [l.name for pc in self.pieces for l in pc.layers]
        if len(set(names)) != len(names):
            raise InputError(f"layer names must be unique: {names}")
        where = {l.name: i for i, p in enumerate(planes) for l in p}
        shapes = {l.name: l.shape for p in planes for l in p}
        extra: dict[str, tuple[list[Pocket], list[Pocket]]] = {l.name: ([], []) for p in planes for l in p}  # front, back
        tracks = []
        found: list[Finding] = []
        outline = unary_union([Polygon(q.exterior) for p in planes for l in p if not l.motion
                               for q in _polys(l.shape)])

        for i, plane in enumerate(planes):
            for a, b in combinations([l for l in plane if not l.motion], 2):
                if shapes[a.name].intersection(shapes[b.name]).area > 1.0:
                    found.append(Finding("WARNING", f"{a.name} and {b.name} share a plane and overlap"))
            for m in (l for l in plane if l.motion):
                kind = type(m.motion).__name__.lower()
                env = m.motion.envelope(m.shape)
                free = env.buffer(m.motion.clearance, quad_segs=32)
                for o in plane:
                    if o is m:
                        continue
                    # cut out the swept area and drop slivers under 1 mm that would only break off;
                    # the intersection keeps the outline exactly as drawn
                    rest = shapes[o.name].difference(free)
                    shapes[o.name] = rest.intersection(rest.buffer(-0.5).buffer(0.51))
                    found.append(Finding("INFO", f"{o.name}: cut-out for the {kind} {m.name}, "
                                                 f"{m.motion.clearance:g} mm clearance"))
                    if o.thickness < m.thickness + 0.3:
                        found.append(Finding("WARNING", f"{o.name} ({o.thickness:g} mm) is not thicker than "
                                                        f"{m.name} ({m.thickness:g} mm): it will rub or jam"))
                beyond = env.difference(outline) if not outline.is_empty else outline
                if not beyond.is_empty:
                    reach = max(outline.boundary.distance(Point(c)) for q in _polys(beyond)
                                for c in q.exterior.coords)
                    found.append(Finding("INFO", f"{m.name} reaches up to {reach:.1f} mm beyond the outline: "
                                                 f"that edge stays open for the hand"))
                if isinstance(m.motion, Rotary):
                    mo = m.motion
                    if mo.seat not in where or where[mo.seat] == i:
                        raise InputError(f"{m.name}: axle seat '{mo.seat}' must be a layer in another plane")
                    lo, hi = sorted((where[mo.seat], i))
                    c = Point(mo.center)
                    shapes[m.name] = shapes[m.name].difference(c.buffer((mo.axle + mo.play) / 2, quad_segs=32))
                    shapes[mo.seat] = shapes[mo.seat].difference(c.buffer((mo.axle + mo.fit) / 2, quad_segs=32))
                    for p in planes[lo + 1:hi]:
                        for o in p:
                            shapes[o.name] = shapes[o.name].difference(c.buffer(mo.axle / 2 + mo.clearance))
                    length = sum(_plane_thickness(p) for p in planes[lo:hi + 1])
                    found.append(Finding("INFO", f"axle for {m.name}: {mo.axle:g} mm x {length:g} mm, glued into "
                                                 f"{mo.seat} (hole {mo.axle + mo.fit:g} mm), {m.name} runs on it "
                                                 f"(hole {mo.axle + mo.play:g} mm)"))
                if isinstance(m.motion, PinTrack):
                    found += self._pin_track(m, i, planes, where, shapes, extra)
                    tracks.append((m, i))
        for m, i in tracks:
            found += self._track_hidden(m, i, planes, where, shapes)
        frame = unary_union([Polygon(q.exterior) for l in planes[0] if not l.motion for q in _polys(shapes[l.name])])
        for plane in planes[1:] if not frame.is_empty else ():
            for o in (l for l in plane if not l.motion):
                beyond = shapes[o.name].difference(frame.buffer(0.5))
                if beyond.area > 1.0:
                    reach = max(frame.boundary.distance(Point(c)) for q in _polys(beyond) for c in q.exterior.coords)
                    found.append(Finding("WARNING", f"{o.name} reaches up to {reach:.1f} mm outside the frame (the "
                                                    f"outline of {', '.join(l.name for l in planes[0])} at the back): "
                                                    f"nothing holds it there"))
        for name, g in shapes.items():
            n = len(_polys(g))
            if n != 1:
                found.append(Finding("WARNING", f"{name} is {n} separate pieces" if n else f"{name} is cut away completely"))
        found += self._check_pieces()
        found += [f for alignment in self.alignments for f in alignment.check(shapes)]
        return [tuple(replace(l, shape=shapes[l.name], pockets=l.pockets + extra[l.name][0],
                              back_pockets=l.back_pockets + extra[l.name][1]) for l in p) for p in planes], found

    def _pin_track(self, m: Layer, i: int, planes, where, shapes, extra) -> list[Finding]:
        """Pin holes, the track in the seat, and how well the pins ride it."""
        mo, found = _motion(m, PinTrack), []
        if mo.seat not in where or abs(where[mo.seat] - i) != 1:
            raise InputError(f"{m.name}: track seat '{mo.seat}' must be a layer in the plane just behind or in front")
        seat = next(l for l in planes[where[mo.seat]] if l.name == mo.seat)
        off = max(mo.line.distance(Point(p)) for p in mo.pins)
        if off > 0.5:
            found.append(Finding("WARNING", f"the pins of {m.name} are drawn up to {off:.1f} mm off its track: the pin "
                                            f"holes go onto the track, so {m.name} rides elsewhere than drawn (move "
                                            f"the pins or the track)"))
        wall = mo.holes().buffer(1.0, quad_segs=16).difference(shapes[m.name]).area
        if wall > 0.5:
            found.append(Finding("WARNING", f"the pin holes of {m.name} are not inside it with 1 mm of material "
                                            f"around them ({wall:.0f} mm² outside): the pins tear out or miss it"))
        shapes[m.name] = shapes[m.name].difference(mo.holes())
        track = mo.track()
        behind = where[mo.seat] < i
        if mo.depth is None:
            shapes[mo.seat] = shapes[mo.seat].difference(track)
            what = "slot"
        else:
            if mo.depth > seat.thickness - 0.8:
                raise InputError(f"{m.name}: a {mo.depth:g} mm groove leaves less than 0.8 mm of {seat.name} "
                                 f"({seat.thickness:g} mm)")
            pocket = Pocket(track, self.cut_tool, mo.depth, stepdown=self.stepdown, feed=self.feed,
                            plunge=self.plunge, rpm=self.rpm, label=f"track for {m.name}")
            extra[mo.seat][0 if behind else 1].append(pocket)
            what = f"groove {mo.depth:g} mm deep in its {'front' if behind else 'back'} face"
        stick = mo.stick_out(seat)
        play = _plane_thickness(planes[i]) - m.thickness
        found.append(Finding("INFO", f"pins for {m.name}: 2 x {mo.pin:g} mm dowel, {m.thickness + stick:g} mm long, "
                                     f"glued into {m.name} (holes {mo.pin + mo.fit:g} mm) flush with its "
                                     f"{'front' if behind else 'back'} face; they ride {stick:g} mm deep in the track in "
                                     f"{seat.name} ({what}, {mo.pin + 2 * mo.play:g} mm wide)"))
        if shapes[mo.seat].is_empty or track.buffer(1.0).difference(shapes[mo.seat]).area > 0.5:
            found.append(Finding("WARNING", f"the track for {m.name} runs out of the material of {seat.name}"))
        if stick - play < 1.0:
            found.append(Finding("WARNING", f"the pins of {m.name} reach only {stick - play:g} mm into the track when "
                                            f"it moves {play:g} mm away from {seat.name}: they can jump out"))
        # lever: a push this far from the pin line presses the pins on opposite walls of the track
        p0, q0 = mo.pins_at(0.0)
        u = (q0 - p0) / mo.spacing
        pts = np.vstack([np.array(q.exterior.coords) for q in _polys(m.shape)])
        h = float(np.max(np.abs((pts - p0) @ np.array([-u[1], u[0]]))))
        ratio = h / mo.spacing
        found.append(Finding("WARNING" if ratio > 1.4 else "INFO",
                             f"{m.name}: pushed up to {h:.0f} mm from its pins, which are {mo.spacing:.0f} mm apart: "
                             f"lever {ratio:.2f} (keep it below 1.4; the pins bind above 1/(2 x friction), "
                             f"1.7 on bare wood, 2.5 waxed)"))
        # slope of the track against the way it runs overall (the push), and how the pin line swings
        line = mo.line
        q1 = mo.pins_at(1.0)[1]
        run = substring(line, line.project(Point(p0)), line.project(Point(q1)))
        c = np.array(run.segmentize(0.5).coords)
        go = (c[-1] - c[0]) / np.linalg.norm(c[-1] - c[0])
        d = np.diff(c, axis=0)
        steep = float(np.degrees(np.max(np.abs(np.arctan2(d @ np.array([-go[1], go[0]]), d @ go)))))
        angle = lambda p, q: math.degrees(math.atan2(*(q - p)[::-1]))
        swing = [angle(*mo.pins_at(s)) for s in np.linspace(0, 1, 41)]
        found.append(Finding("WARNING" if steep > 25 else "INFO",
                             f"{m.name}: the track climbs up to {steep:.0f} deg against the push (a push jams above "
                             f"about 25 deg); the line through the pins swings between {min(swing):+.1f} and "
                             f"{max(swing):+.1f} deg (drawn at {angle(p0, q0):+.1f})"))
        return found

    def _track_hidden(self, m: Layer, i: int, planes, where, shapes) -> list[Finding]:
        """A track in front of a moving layer's face shows unless the planes in front cover it."""
        mo = _motion(m, PinTrack)
        j = where[mo.seat]
        if j > i and mo.depth is not None:
            return []  # a groove in the back face of the plane in front: its own sheet hides it
        front = unary_union([shapes[o.name] for p in planes[max(i, j) + 1:] for o in p if not o.motion])
        visible = mo.track().difference(front)
        if visible.area > 1.0:
            return [Finding("WARNING", f"the track for {m.name} shows from the front: {visible.area:.0f} mm² of it "
                                       f"are not covered by the planes in front")]
        return [Finding("INFO", f"the track for {m.name} is hidden behind the planes in front")]

    def _check_pieces(self) -> list[Finding]:
        if not self.pieces:
            return []
        found = []
        widths = {pc.name: min_width(pc.outline) for pc in self.pieces}
        for pc in self.pieces:
            if widths[pc.name] <= SMALL_PARTS:
                found.append(Finding("WARNING", f"piece {pc.name} is only {widths[pc.name]:.1f} mm across at its "
                                                f"narrowest: it fits the {SMALL_PARTS:g} mm small-parts cylinder "
                                                f"(a choking hazard for small children)"))
        narrow = min(widths, key=widths.__getitem__)
        found.append(Finding("INFO", f"{len(self.pieces)} loose pieces, the narrowest {widths[narrow]:.1f} mm across "
                                     f"({narrow}); pieces wider than {SMALL_PARTS:g} mm everywhere do not fit the "
                                     f"small-parts cylinder in any position"))
        return found

    def bought(self, planes) -> list[str]:
        """Parts to buy: axles and pins the motions need, what goes into the pieces, and `hardware`."""
        where = {l.name: i for i, p in enumerate(planes) for l in p}
        lines = []
        for i, plane in enumerate(planes):
            for m in (l for l in plane if l.motion):
                mo = m.motion
                if isinstance(mo, Rotary):
                    lo, hi = sorted((where[mo.seat], i))
                    length = sum(_plane_thickness(p) for p in planes[lo:hi + 1])
                    lines.append(f"1 x dowel {mo.axle:g} mm, {length:g} mm long: axle for {m.name}")
                elif isinstance(mo, PinTrack):
                    seat = next(l for l in planes[where[mo.seat]] if l.name == mo.seat)
                    lines.append(f"2 x dowel {mo.pin:g} mm, {m.thickness + mo.stick_out(seat):g} mm long: "
                                 f"pins for {m.name}")
        counts = Counter(h for pc in self.pieces for h in pc.hardware)
        lines += [f"{n} x {h}" for h, n in counts.items()]
        return lines + list(self.hardware)

    def view(self, planes) -> list:
        """The planes for the previews: with the pieces that are shown in the picture as one more plane in front."""
        shown = tuple(replace(pc.layers[-1], name=pc.name, thickness=pc.thickness, motion=None,
                              shape=affinity.translate(pc.layers[-1].shape, *pc.at),
                              pockets=[replace(p, shape=affinity.translate(p.shape, *pc.at)) for p in pc.layers[-1].pockets],
                              paint=[(affinity.translate(g, *pc.at), c) for g, c in pc.layers[-1].paint])
                      for pc in self.pieces if pc.at is not None)
        return list(planes) + ([shown] if shown else [])

    def placement(self, layer: Layer) -> tuple[Stock, list[float]]:
        """The layer's own stock, and the affine transform [a, b, d, e, xoff, yoff] that moves picture
        coordinates into its G-code coordinates: X0 Y0 on the front-left corner of the cut's outer edge, where the
        cutter reaches furthest left and front (`cut_corner`), so no move of its files goes below X0 or Y0. The
        layer's shape sits in the middle of the stock, `margin` mm from its edges. A layer milled back face up is
        turned over left to right (mirrored)."""
        stock, m = self._part_placement(layer)
        ex, ey = self._cut_corner(layer, stock, m)
        ox, oy = stock.origin
        return replace(stock, origin=(round(ox + ex, 3), round(oy + ey, 3))), [*m[:4], m[4] - ex, m[5] - ey]

    def _part_placement(self, layer: Layer) -> tuple[Stock, list[float]]:
        """The placement with X0 Y0 on the front-left corner of the layer's shape (its bounding box)."""
        flip = bool(layer.back_pockets)
        g = affinity.scale(layer.shape, -1, 1, origin=(0, 0)) if flip else layer.shape
        minx, miny, maxx, maxy = g.bounds
        w, h = maxx - minx, maxy - miny
        sx, sy = math.ceil(w + 2 * self.margin - 1e-6), math.ceil(h + 2 * self.margin - 1e-6)
        stock = Stock(sx, sy, layer.thickness, layer.material or self.material,
                      origin=(round((sx - w) / 2, 3), round((sy - h) / 2, 3)))
        return stock, [-1.0 if flip else 1.0, 0.0, 0.0, 1.0, -minx, -miny]

    def _cut_corner(self, layer: Layer, stock: Stock, m: list[float]) -> tuple[float, float]:
        """Where the cutter's edge reaches furthest left and front, in the coordinates of `m`: per axis the
        minimum over every move of every file of the layer of (tool centre - that tool's radius), so all its
        files share one X0 Y0. Rounded down to 0.001 mm. Generated once per layer and its settings."""
        tools = {**load_tools(self.machine.as_mill().tools), **self.tools}
        try:
            key: bytes | None = hashlib.sha256(pickle.dumps(
                (layer, stock, m, self.cut_tool, self.overcut, self.stepdown, self.feed, self.plunge, self.rpm,
                 self.tab_spacing, tools))).digest()
        except (pickle.PicklingError, TypeError, AttributeError):
            key = None  # something in it does not pickle: work it out every time
        if key is not None and key in self._corners:
            return self._corners[key]
        job = prepare_pockets(self._layer_job(layer, 0, None, None, stock, m, tools))
        corner = cut_corner(job, toolpaths_of(job)[0])
        if key is not None:
            self._corners[key] = corner
        return corner

    def layer_job(self, layer: Layer, number: int, name: str | None = None,
                  notes: list[str] | None = None) -> tuple[Job, tuple[float, float]]:
        """One sheet: pockets first (sheet still whole), then holes and windows, the outline last.
        Returns the job and the (dx, dy) that moves picture coordinates into its G-code coordinates; a layer with
        back pockets is milled back face up and mirrored (x -> -x) before that move."""
        stock, m = self.placement(layer)
        job = self._layer_job(layer, number, name, notes, stock, m,
                              {**load_tools(self.machine.as_mill().tools), **self.tools})
        return job, (m[4], m[5])

    def _layer_job(self, layer: Layer, number: int, name: str | None, notes: list[str] | None, stock: Stock,
                   m: list[float], tools: dict) -> Job:
        if layer.pockets and layer.back_pockets:
            raise InputError(f"{layer.name}: pockets in both faces need two setups; move one side's pockets "
                             f"to a neighbouring layer")
        if layer.engrave is not None:
            raise InputError(f"{layer.name}: engraving needs a laser layer (Layer(machine=<a laser>))")
        flip = bool(layer.back_pockets)
        move = lambda g: affinity.affine_transform(g, m)
        r = tools[self.cut_tool].radius
        cut: dict[str, Any] = dict(tool=self.cut_tool, depth=layer.thickness + self.overcut,
                   stepdown=self.stepdown, feed=self.feed, plunge=self.plunge, rpm=self.rpm)
        ops: list = [replace(p, shape=move(p.shape.intersection(layer.shape)), label=f"{layer.name}: {p.label}")
                     for p in (layer.back_pockets if flip else layer.pockets)]
        sheet = move(layer.shape)
        parts = _polys(sheet)
        for q in parts:
            for n, ring in enumerate(q.interiors, 1):
                hole = Polygon(ring)
                tabs = self._tabs(hole, layer)
                # tabs only hold a loose core the cutter leaves, and only where they leave most of the lap free
                # (around a bore just over the cutter's size they would cover all of it: it never cuts through)
                slug = (not hole.buffer(-2 * r - 0.1).is_empty
                        and tabs.count * (tabs.width + 2 * r) < hole.buffer(-r).length / 2)
                ops.append(Profile(hole, side="inside", tabs=tabs if slug else None,
                                   label=f"{layer.name}: hole {n}", **cut))
        for n, q in enumerate(parts, 1):
            outer = Polygon(q.exterior)
            ops.append(Profile(outer, side="outside", tabs=self._tabs(outer, layer),
                               label=f"{layer.name}: outline" + (f" {n}" if len(parts) > 1 else ""), **cut))
        face = ("Mill it BACK FACE UP, turned over left to right: the face that is seen lies on the spoilboard. "
                "Its drawings here are mirrored to match." if flip else
                "Mill it FRONT FACE UP: the face that is seen in the finished picture.")
        notes = notes or [f"Layer {number} of the stack '{self.name}': see ../STACK.md for the whole picture."]
        if layer.holes:
            notes = [*notes, "Through cuts that are pockets set deep enough to go through: "
                             + ", ".join(p.label for p in layer.holes) + "."]
        notes = [*notes, face, f"Through cuts go {self.overcut:g} mm into the spoilboard. If the sheet is thicker "
                               f"than {layer.thickness + self.overcut:g} mm, change its thickness in job.py and rebuild."]
        return resolved(Job(name=name or f"{number:02d}-{layer.name}", machine=self.machine, stock=stock,
                            operations=ops, notes=notes, tools=tools, air_frame=self.air_frame, arcs=self.arcs))

    def piece_job(self, piece: Piece, layer: Layer) -> tuple[Job, tuple[float, float]]:
        k = piece.layers.index(layer) + 1
        notes = [f"Part {k} of {len(piece.layers)} (back to front) of the loose piece '{piece.name}' of the stack "
                 f"'{self.name}': see STACK.md."]
        return self.layer_job(layer, 0, name=layer.name, notes=notes)

    def to_stock(self, layer: Layer, geom: BaseGeometry) -> BaseGeometry:
        """Picture coordinates of `layer` -> coordinates on its own stock, as milled."""
        return affinity.affine_transform(geom, self.placement(layer)[1])

    def _tabs(self, contour: Polygon, layer: Layer) -> Tabs:
        count = max(2, round(contour.length / self.tab_spacing))
        return Tabs(count=count, width=6.0, height=min(1.5, layer.thickness / 2))


def cut_corner(job: Job, toolpaths: list[Toolpath]) -> tuple[float, float]:
    """The front-left corner of everything the cutters touch: per axis the minimum over all moves (feed and
    rapid) of the tool centre minus that tool's radius, rounded down to 0.001 mm. (0, 0) without moves."""
    xs = [mv.x - job.tool(tp.tool_id).radius for tp in toolpaths for mv in tp.moves]
    ys = [mv.y - job.tool(tp.tool_id).radius for tp in toolpaths for mv in tp.moves]
    if not xs:
        return 0.0, 0.0
    return math.floor(min(xs) * 1000 + 1e-6) / 1000, math.floor(min(ys) * 1000 + 1e-6) / 1000


def laser_files(lb) -> list[Path]:
    """The files a laser layer's build wrote: the SVG for the laser, the burn preview, SETUP.md."""
    return [lb.svg] + ([lb.burn] if lb.burn else []) + [lb.svg.parent / "SETUP.md"]


@dataclass
class StackBuild:
    planes: list[tuple[Layer, ...]]               # with the derived shapes
    layers: list[tuple[Layer, Built, float]]      # milled, back to front: layer, its build, depth of its plane from the back
    derived: list[Finding]
    preview: Path                                 # front views and exploded view
    picture: Path                                 # the assembled picture, colour SVG
    depth: float                                  # total depth of the stack
    lasered: list = field(default_factory=list)   # laser layers: (layer, gcodile.laser.LaserBuilt, depth)
    pieces: Path | None = None                    # preview of the loose pieces
    bought: list[str] = field(default_factory=list)
    view: list = field(default_factory=list)      # the planes as previewed: with the pieces shown in the picture

    @property
    def outputs(self) -> list[Output]:
        return [o for _, b, _ in self.layers for o in b.outputs]

    @property
    def findings(self) -> list[Finding]:
        """Derived, per milled layer and per laser layer."""
        out = [f for o in self.outputs for f in o.findings]
        out += [f for _, b, _ in self.layers if b.milled for f in b.milled.findings]
        out += [f for _, lb, _ in self.lasered for f in lb.findings]
        return self.derived + out


def build_stack(stack: Stack, out_dir: Path) -> tuple[list[Output], list[Finding]]:
    """Build every layer into out_dir/NN-<layer>/, then STACK.md, the preview and the colour SVG."""
    sb = build_stack_layers(stack, out_dir)
    return sb.outputs, sb.derived


def build_stack_layers(stack: Stack, out_dir: Path, resolved=None) -> StackBuild:
    """`resolved`: what stack.resolve() returned, if the caller has it already."""
    out_dir.mkdir(parents=True, exist_ok=True)
    planes, derived = resolved or stack.resolve()
    layers: list = []
    lasered: list = []
    rows: list = []
    number = 0
    milled = []  # (row index, layer, job, z, plane thickness): built together below
    z = 0.0
    for plane in planes:
        t = _plane_thickness(plane)
        for layer in plane:
            number += 1
            if stack.lasered(layer):
                from .laser.build import build_layer
                lb = build_layer(layer, stack.machine_of(layer), out_dir / f"{number:02d}-{layer.name}",
                                 material=layer.material or stack.material,
                                 notes=[f"Layer {number} of the stack '{stack.name}': see ../STACK.md for the whole "
                                        f"picture."])
                lasered.append((layer, lb, z))
                rows.append((number, layer, lb.job, laser_files(lb), z, t))
                continue
            job, _ = stack.layer_job(layer, number)
            milled.append((len(rows), layer, job, z, t))
            rows.append(None)
        z += t
    from .parallel import start
    pending = start([(m[2], out_dir / m[2].name, True) for m in milled])  # milled in workers meanwhile
    moving = any(l.motion for p in planes for l in p)
    preview = out_dir / f"{stack.name}_stack.png"
    view = stack.view(planes)
    render_stack(stack.name, view, stack.positions if moving else (0.0,), preview)
    write_picture_svg(view, out_dir / f"{stack.name}.svg")
    pieces = None
    if stack.pieces:
        pieces = out_dir / f"{stack.name}_pieces.png"
        render_pieces(stack.name, stack.pieces, pieces)
    for (k, layer, job, zz, t), built in zip(milled, pending.results()):
        write_layer_svg(layer, job.stock, stack.placement(layer)[1], out_dir / job.name / f"{job.name}.svg")
        labels = out_dir / job.name / f"{job.name}-depth-labels.svg"
        labels.unlink(missing_ok=True)
        if layer.depth_labels > 0 and (layer.pockets or layer.back_pockets):
            from .laser.labels import write_depth_labels
            write_depth_labels(layer, job.stock, stack.placement(layer)[1], labels)
        layers.append((layer, built, zz))
        rows[k] = (k + 1, layer, built.job, built.outputs, zz, t)
    bought = stack.bought(planes)
    (out_dir / "STACK.md").write_text(_stack_sheet(stack, planes, rows, derived, z, bought, lasered), encoding="utf-8")
    return StackBuild(planes, layers, derived, preview, out_dir / f"{stack.name}.svg", z, lasered, pieces, bought, view)


def _stack_sheet(stack: Stack, planes, rows, derived: list[Finding], total: float, bought: list[str],
                 stack_lasered=()) -> str:
    milled = [r for r in rows if isinstance(r[2], Job)]
    lasered = [r for r in rows if not isinstance(r[2], Job)]
    found = {lb.job.name: lb.findings for _, lb, _ in stack_lasered}
    bad = [job.name for _, _, job, outs, _, _ in milled if any(f.level == "ERROR" for o in outs for f in o.findings)]
    bad += [job.name for _, _, job, *_ in lasered if any(f.level == "ERROR" for f in found[job.name])]
    findings = derived + [f for _, _, _, outs, _, _ in milled for o in outs for f in o.findings]
    findings += [f for fs in found.values() for f in fs]
    warnings = sum(f.level == "WARNING" for f in findings)
    status = ("DO NOT RUN " + ", ".join(bad) + " - see their SETUP.md" if bad
              else f"no errors, but {warnings} warnings - read them before milling" if warnings
              else "all layers passed the checks")
    minx, miny, maxx, maxy = unary_union([l.shape for p in planes for l in p if not l.motion]).bounds
    materials = sorted({job.stock.material for _, _, job, *_ in milled} | {job.material for _, _, job, *_ in lasered})
    lines = [
        f"# Stack: {stack.name}",
        "",
        "_Generated - do not edit by hand. Change `job.py` and rebuild._",
        "",
        f"**Status:** {status}",
        "",
        f"**Machine:** {stack.machine.title} (`{stack.machine.id}`)"
        + "".join(f", {job.machine.title} (`{job.machine.id}`) for {layer.name}" for _, layer, job, *_ in lasered),
        "",
        f"Picture {maxx - minx:.0f} x {maxy - miny:.0f} mm, {total:g} mm deep, {len(rows)} sheets of "
        + ", ".join(materials) + ". "
        f"Preview: `{stack.name}_stack.png`, colour picture: `{stack.name}.svg`"
        + (f", loose pieces: `{stack.name}_pieces.png`." if stack.pieces else "."),
        "",
        "Material, nested sheet loads, tool changes and run time: `PLAN.md`. All of it with pictures: `viewer.html`.",
        "",
        "## Layers, back to front",
        "",
        "| # | Layer | Sheet | Depth from the back | Stock | Files | Moves |",
        "|---|---|---|---|---|---|---|",
    ]
    for number, layer, job, outs, z, t in rows:
        moves = type(layer.motion).__name__ if layer.motion else ""
        if isinstance(job, Job):
            st = job.stock
            files = ", ".join(f"`{job.name}/{o.nc.name}`" for o in outs)
            stock = f"{st.size_x:g} x {st.size_y:g} mm" + (", back face up" if layer.back_pockets else "")
        else:
            files = ", ".join(f"`{job.name}/{f.name}`" for f in outs)
            stock = f"{job.size[0]:g} x {job.size[1]:g} mm, on the laser"
        lines.append(f"| {number} | {layer.name} | {layer.thickness:g} mm | {z:g}-{z + t:g} mm "
                     f"| {stock} | {files} | {moves} |")
    if stack.pieces:
        lines += ["", "## Loose pieces", "",
                  "Milled on the nested sheets with the layers (see PLAN.md). Each piece's parts are glued face to face, "
                  "back to front.", "",
                  "| Piece | Parts, back to front | Size | Narrowest | Inside |", "|---|---|---|---|---|"]
        for pc in stack.pieces:
            x0, y0, x1, y1 = pc.outline.bounds
            parts = " + ".join(f"{l.name} {l.thickness:g} mm" for l in pc.layers)
            lines.append(f"| {pc.name} | {parts} | {x1 - x0:.0f} x {y1 - y0:.0f} x {pc.thickness:g} mm "
                         f"| {min_width(pc.outline):.1f} mm | {', '.join(pc.hardware) or '-'} |")
    lines += ["", "## Derived from the layers and their motion", ""]
    lines += [f"- {f}" for f in derived] or ["- nothing to derive: no layer moves"]
    if bought:
        lines += ["", "## Parts to buy", "", *[f"- {b}" for b in bought]]
    lines += [
        "",
        "## Assembly",
        "",
        "1. Mill the sheet loads in `sheets/` (see PLAN.md), or each layer from its own piece with the files in its "
        "folder; either way as its SETUP.md says. Break out the tabs and sand them flush."
        + (" Laser layers: as their own SETUP.md says." if lasered else ""),
        "2. Finish (paint, oil) every layer before gluing. Keep glue and paint off the faces that slide.",
        "3. Glue plane by plane from the back. A layer that moves is never glued: "
        "dry-fit it, check that it moves freely, then close the plane in front of it.",
        "",
    ]
    if stack.notes:
        lines += ["## Notes", *[f"- {n}" for n in stack.notes], ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- previews

AXLE = "#5a3f2c"
BURN = "#3b2618"   # laser engraving on wood


def render_stack(title: str, planes, positions, path: Path) -> None:
    """Front views at the motion positions, and an exploded view of the stack."""
    agg()
    import matplotlib.pyplot as plt

    n = max(1, len(positions))
    fig = plt.figure(figsize=(6 * n, 11), constrained_layout=True)
    gs = fig.add_gridspec(2, n, height_ratios=[1, 1.1])
    for k, s in enumerate(positions):
        ax = fig.add_subplot(gs[0, k])
        _draw_front(ax, planes, s)
        ax.set_title(f"Front view, {position_label(s)}" if n > 1 else "Front view")
    ax = fig.add_subplot(gs[1, :])
    _draw_exploded(ax, planes)
    ax.set_title("Exploded view, back to front")
    fig.suptitle(title)
    fig.savefig(path, dpi=110)
    plt.close(fig)


def position_label(s) -> str:
    if isinstance(s, dict):
        return ", ".join(f"{k} at {v:g}" for k, v in s.items()) or "all at 0"
    return f"motion at {s:g}"


def surface(layer: Layer) -> list[tuple[BaseGeometry, str]]:
    """What is seen on a layer's face: its paint, then its laser engraving."""
    return list(layer.paint) + ([(layer.engrave, BURN)] if layer.engrave is not None else [])


def _draw_front(ax, planes, s) -> None:
    for i, plane in enumerate(planes):
        if i:  # each plane casts a shadow on the ones behind it
            for l in plane:
                _fill(ax, affinity.translate(l.posed(l.shape, s), 1.5, -1.5), "#000000", alpha=0.3, lw=0)
        for l in plane:
            sheet = l.posed(l.shape, s)
            _fill(ax, sheet, l.color)
            for g, c in surface(l):
                _fill(ax, l.posed(g, s).intersection(sheet), c, lw=0)
            for p in l.pockets:
                _fill(ax, l.posed(p.shape, s).intersection(sheet), "none", ec="#00000088", lw=0.6)
            if isinstance(l.motion, Rotary):
                _fill(ax, Point(l.motion.center).buffer(l.motion.axle / 2), AXLE)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.axis("off")


def _draw_exploded(ax, planes, yaw: float = 35.0, pitch: float = 18.0) -> None:
    allg = unary_union([l.shape for p in planes for l in p])
    minx, _, maxx, maxy = allg.bounds
    gap = 1.3 * (maxx - minx) / max(1, len(planes))
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))

    def project(xy: np.ndarray, z: float) -> np.ndarray:
        x, y = xy[:, 0], xy[:, 1]
        return np.column_stack([x * cy + z * sy, y * cp - (-x * sy + z * cy) * sp])

    depth, z = [], 0.0
    for i, plane in enumerate(planes):
        depth.append(z + i * gap)
        z += _plane_thickness(plane)
    for i, plane in enumerate(planes):
        for l in plane:
            for zz, color in ((depth[i], _shade(l.color, 0.6)), (depth[i] + l.thickness, l.color)):
                _fill(ax, l.shape, color, transform=lambda xy, zz=zz: project(xy, zz), lw=0.4)
                for g, c in surface(l):
                    if zz > depth[i]:
                        _fill(ax, g.intersection(l.shape), c, transform=lambda xy, zz=zz: project(xy, zz), lw=0)
            mo = l.motion
            if isinstance(mo, (Rotary, PinTrack)):  # axle or pins, from the seat's face to the moving layer's far face
                seat = next(j for j, p in enumerate(planes) for o in p if o.name == mo.seat)
                a, b = ((depth[seat] + _plane_thickness(planes[seat]), depth[i] + l.thickness) if seat < i
                        else (depth[i], depth[seat]))
                centers = [mo.center] if isinstance(mo, Rotary) else mo.pins_at(0.0)
                for pin in centers:
                    ends = np.vstack([project(np.array([pin]), a), project(np.array([pin]), b)])
                    ax.plot(*ends.T, color=AXLE, lw=3, solid_capstyle="round")
        x, y = project(np.array([[maxx, maxy]]), depth[i] + _plane_thickness(plane))[0]
        ax.annotate(" + ".join(f"{l.name} {l.thickness:g} mm" for l in plane), (x, y), (6, 6),
                    textcoords="offset points", fontsize=8)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.axis("off")


def render_pieces(title: str, pieces: list[Piece], path: Path, columns: int = 9) -> None:
    """The loose pieces from the front, in rows: each one's front part with its paint and pockets, the
    pockets of the parts behind it dashed (e.g. a magnet inside), and its narrowest width."""
    agg()
    import matplotlib.pyplot as plt

    size = max(max(b[2] - b[0], b[3] - b[1]) for b in (pc.outline.bounds for pc in pieces)) + 12
    rows = math.ceil(len(pieces) / columns)
    fig, ax = plt.subplots(figsize=(1.7 * min(columns, len(pieces)), 1.9 * rows + 0.6), constrained_layout=True)
    for k, pc in enumerate(pieces):
        x0, y0, x1, y1 = pc.outline.bounds
        dx = (k % columns) * size + (size - (x1 - x0)) / 2 - x0
        dy = -(k // columns) * size * 1.15 + (size - (y1 - y0)) / 2 - y0
        move = lambda g, dx=dx, dy=dy: affinity.translate(g, dx, dy)
        top = pc.layers[-1]
        _fill(ax, move(affinity.translate(pc.outline, 1.2, -1.2)), "#000000", alpha=0.25, lw=0)
        _fill(ax, move(top.shape), top.color, ec="#00000088", lw=0.6)
        for p in top.pockets:  # recessed: a shade darker
            _fill(ax, move(p.shape.intersection(top.shape)), _shade(top.color, 0.82), ec="#00000066", lw=0.4)
        for g, c in surface(top):
            _fill(ax, move(g.intersection(top.shape)), c, lw=0)
        for l in pc.layers[:-1]:
            for p in l.pockets + l.back_pockets:
                for q in _polys(move(p.shape)):
                    ax.plot(*q.exterior.xy, color="#444444", lw=0.6, ls=(0, (2, 2)))
        ax.annotate(f"{pc.name}  {min_width(pc.outline):.0f} mm", (dx + (x0 + x1) / 2, dy + y0 - 2), ha="center",
                    va="top", fontsize=7)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.axis("off")
    ax.set_title(f"{title}: {len(pieces)} loose pieces, front face (dashed: pockets inside, e.g. the magnet); "
                 f"number = narrowest width", fontsize=9)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def _fill(ax, geom, color, transform=None, alpha=1.0, ec="#00000055", lw=0.5) -> None:
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MplPath

    for poly in _polys(geom):
        poly = orient(poly, sign=1.0)
        verts, codes = [], []
        for ring in (poly.exterior, *poly.interiors):
            c = np.array(ring.coords)
            if transform is not None:
                c = transform(c)
            verts.append(c)
            codes += [MplPath.MOVETO] + [MplPath.LINETO] * (len(c) - 2) + [MplPath.CLOSEPOLY]
        ax.add_patch(PathPatch(MplPath(np.vstack(verts), codes), fc=color, ec=ec if lw else "none",
                               lw=lw, alpha=alpha))


def _shade(color: str, f: float) -> str:
    from matplotlib.colors import to_hex, to_rgb

    r, g, b = to_rgb(color)
    return to_hex((r * f, g * f, b * f))


def write_layer_svg(layer: Layer, stock: Stock, offset, path: Path) -> None:
    """One sheet on its stock (as milled), the SVG's origin at the stock's corner: paint areas, pockets (blue),
    cut lines (black). `offset` is (dx, dy), or the affine transform [a, b, d, e, dx, dy] of Stack.placement:
    it moves picture coordinates into G-code coordinates, `stock.origin` then onto the stock."""
    m = list(offset) if len(offset) == 6 else [1, 0, 0, 1, *offset]
    h = stock.size_y
    ox, oy = stock.origin
    move = lambda g: affinity.affine_transform(g, m)
    sheet = move(layer.shape)
    groups = [
        ("paint", [(sheet, f"fill:{layer.color};stroke:none")]
         + [(move(g).intersection(sheet), f"fill:{c};stroke:none") for g, c in layer.paint]),
        ("pockets", [(move(p.shape), "fill:#0000ff;fill-opacity:0.2;stroke:#0000ff;stroke-width:0.2")
                     for p in layer.pockets + layer.back_pockets]),
        ("cut", [(sheet, "fill:none;stroke:#000000;stroke-width:0.3")]),
    ]
    _write_svg(path, stock.size_x, h, groups, lambda x, y: (x + ox, h - y - oy))


def write_picture_svg(planes, path: Path) -> None:
    """The assembled picture in colour, back to front, picture coordinates."""
    allg = unary_union([l.shape for p in planes for l in p])
    minx, miny, maxx, maxy = allg.bounds
    w, h = maxx - minx, maxy - miny
    groups = []
    for plane in planes:
        for l in plane:
            items = [(l.shape, f"fill:{l.color};stroke:#000000;stroke-opacity:0.35;stroke-width:0.3")]
            items += [(g.intersection(l.shape), f"fill:{c};stroke:none") for g, c in surface(l)]
            items += [(p.shape.intersection(l.shape), "fill:none;stroke:#000000;stroke-opacity:0.5;stroke-width:0.3")
                      for p in l.pockets]
            groups.append((l.name, items))
    _write_svg(path, w, h, groups, lambda x, y: (x - minx, maxy - y))


def _write_svg(path: Path, w: float, h: float, groups, flip) -> None:
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.1f}mm" height="{h:.1f}mm" '
           f'viewBox="0 0 {w:.3f} {h:.3f}">']
    for gid, items in groups:
        out.append(f'  <g id="{gid}">')
        for geom, style in items:
            for poly in _polys(geom):
                d = " ".join("M " + " L ".join("{:.3f},{:.3f}".format(*flip(x, y)) for x, y in r.coords) + " Z"
                             for r in (poly.exterior, *poly.interiors))
                out.append(f'    <path d="{d}" style="{style};fill-rule:evenodd"/>')
        out.append("  </g>")
    out.append("</svg>\n")
    path.write_text("\n".join(out), encoding="utf-8")


def pose_matrix(motion, s: float) -> tuple[float, ...]:
    """The motion's pose at s as an affine matrix (a, b, c, d, e, f): (x, y) -> (ax + cy + e, bx + dy + f), as in SVG."""
    (x0, y0), (x1, y1), (x2, y2) = (p.coords[0] for p in motion.pose(MultiPoint([(0, 0), (1, 0), (0, 1)]), s).geoms)
    return x1 - x0, y1 - y0, x2 - x0, y2 - y0, x0, y0


_M = TypeVar("_M", Rotary, Linear, PinTrack)


def _motion(layer: Layer, kind: type[_M]) -> _M:
    """The layer's motion as the kind the caller handles."""
    if not isinstance(layer.motion, kind):
        raise TypeError(f"{layer.name}: a {kind.__name__} expected, not {type(layer.motion).__name__}")
    return layer.motion


def _plane_thickness(plane) -> float:
    return max(l.thickness for l in plane)


def _at(line: LineString, a: float) -> np.ndarray:
    return np.array(line.interpolate(a).coords[0])


def _polys(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in g.geoms for p in _polys(part)] if hasattr(g, "geoms") else []
