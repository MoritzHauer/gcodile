"""Layered projects: a picture or object built from stacked sheets, each milled on its own.

A Stack lists its planes from back to front. A plane is one Layer, or a tuple of Layers that
lie side by side at the same depth (a turning disc and the spacer frame around it).
Shapes are drawn in picture coordinates: mm, X to the right, Y up, seen from the front.
Every layer is milled front face up, so picture coordinates reach the machine unmirrored.

A Layer can carry a motion attribute, and the stack derives what the motion needs:
- Rotary: the swept circle plus clearance is cut out of the other layers in its plane; the
  axle gets a glue hole in its seat layer, a running hole in the moving layer and clearance
  holes in the planes between.
- Linear: the area swept along the travel plus clearance is cut out of the other layers in
  its plane: a groove for a slider, a channel for a push rod drawn as part of the slider.
It reports what it derived, where a moving part reaches beyond the outline (the edge you
grip), and warns when a layer falls apart, layers in a plane overlap or a plane is too thin.

build_stack() writes one folder per layer (G-code per tool, previews, SVG, SETUP.md), plus
STACK.md (layers and assembly), <name>_stack.png (front views and an exploded view) and
<name>.svg (the assembled picture in colour).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import PathPatch
from matplotlib.path import Path as MplPath
from shapely import affinity
from shapely.geometry import MultiPoint, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from .check import Finding
from .config import Machine, Stock, load_machine, load_tools
from .job import Built, Job, Output, build_job
from .ops import Pocket, Profile, Tabs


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
class Layer:
    name: str
    thickness: float
    shape: BaseGeometry                 # the sheet: outline with holes, picture coordinates
    color: str = "#e2cfa8"              # its finish, for previews
    pockets: list[Pocket] = field(default_factory=list)  # recesses milled into the front face
    paint: list[tuple[BaseGeometry, str]] = field(default_factory=list)  # colour areas (previews, templates)
    motion: Rotary | Linear | None = None
    material: str | None = None         # tools/materials.toml id; None = the stack's material

    def posed(self, geom: BaseGeometry, s: float) -> BaseGeometry:
        return self.motion.pose(geom, s) if self.motion else geom


@dataclass
class Stack:
    name: str
    machine: Machine | str
    planes: list                        # Layer or tuple of Layers, back to front
    material: str = "wood"              # tools/materials.toml id (or a tool preset key) for every layer
    cut_tool: str = "flat-4mm-2f"       # outlines, windows and holes
    overcut: float = 0.8                # through cuts reach this far into the spoilboard
    stepdown: float | None = None       # for through cuts; None = library preset
    feed: float | None = None
    plunge: float | None = None
    margin: float = 15.0                # stock around each part: room for the tool and screws
    tab_spacing: float = 150.0          # mm of contour per holding tab
    notes: list[str] = field(default_factory=list)
    positions: tuple[float, ...] = (0.0, 0.5)  # motion positions shown in the preview

    def __post_init__(self):
        if isinstance(self.machine, str):
            self.machine = load_machine(self.machine)
        if self.machine.kind != "mill":
            raise NotImplementedError(f"layered projects need a mill, '{self.machine.id}' is a {self.machine.kind}")

    def resolve(self) -> tuple[list[tuple[Layer, ...]], list[Finding]]:
        """Apply what the motions need. Returns the planes with final shapes and what was derived."""
        planes = [tuple(p) if isinstance(p, (tuple, list)) else (p,) for p in self.planes]
        names = [l.name for p in planes for l in p]
        if len(set(names)) != len(names):
            raise ValueError(f"layer names must be unique: {names}")
        where = {l.name: i for i, p in enumerate(planes) for l in p}
        shapes = {l.name: l.shape for p in planes for l in p}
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
                        raise ValueError(f"{m.name}: axle seat '{mo.seat}' must be a layer in another plane")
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
        for name, g in shapes.items():
            n = len(_polys(g))
            if n != 1:
                found.append(Finding("WARNING", f"{name} is {n} separate pieces" if n else f"{name} is cut away completely"))
        return [tuple(replace(l, shape=shapes[l.name]) for l in p) for p in planes], found

    def layer_job(self, layer: Layer, number: int) -> tuple[Job, tuple[float, float]]:
        """One sheet: pockets first (sheet still whole), then holes and windows, the outline last.
        Returns the job and the (dx, dy) that moves picture coordinates onto its stock."""
        minx, miny, maxx, maxy = layer.shape.bounds
        stock = Stock(math.ceil(maxx - minx + 2 * self.margin - 1e-6), math.ceil(maxy - miny + 2 * self.margin - 1e-6),
                      layer.thickness, layer.material or self.material)
        dx = (stock.size_x - (maxx - minx)) / 2 - minx
        dy = (stock.size_y - (maxy - miny)) / 2 - miny
        tools = load_tools(self.machine.mill.tools)
        r = tools[self.cut_tool].radius
        cut = dict(tool=self.cut_tool, depth=layer.thickness + self.overcut,
                   stepdown=self.stepdown, feed=self.feed, plunge=self.plunge)
        ops: list = [replace(p, shape=affinity.translate(p.shape.intersection(layer.shape), dx, dy),
                             label=f"{layer.name}: {p.label}") for p in layer.pockets]
        sheet = affinity.translate(layer.shape, dx, dy)
        parts = _polys(sheet)
        for q in parts:
            for n, ring in enumerate(q.interiors, 1):
                hole = Polygon(ring)
                slug = not hole.buffer(-2 * r - 0.1).is_empty  # the cutter leaves a loose core
                ops.append(Profile(hole, side="inside", tabs=self._tabs(hole, layer) if slug else None,
                                   label=f"{layer.name}: hole {n}", **cut))
        for n, q in enumerate(parts, 1):
            outer = Polygon(q.exterior)
            ops.append(Profile(outer, side="outside", tabs=self._tabs(outer, layer),
                               label=f"{layer.name}: outline" + (f" {n}" if len(parts) > 1 else ""), **cut))
        notes = [f"Layer {number} of the stack '{self.name}': see ../STACK.md for the whole picture.",
                 "Mill it FRONT FACE UP: the face that is seen in the finished picture.",
                 f"Through cuts go {self.overcut:g} mm into the spoilboard. If the sheet is thicker "
                 f"than {layer.thickness + self.overcut:g} mm, change its thickness in job.py and rebuild."]
        job = Job(name=f"{number:02d}-{layer.name}", machine=self.machine, stock=stock,
                  operations=ops, notes=notes, tools=tools)
        return job, (dx, dy)

    def _tabs(self, contour: Polygon, layer: Layer) -> Tabs:
        count = max(2, round(contour.length / self.tab_spacing))
        return Tabs(count=count, width=6.0, height=min(1.5, layer.thickness / 2))


@dataclass
class StackBuild:
    planes: list[tuple[Layer, ...]]               # with the derived shapes
    layers: list[tuple[Layer, Built, float]]      # back to front: layer, its build, depth of its plane from the back
    derived: list[Finding]
    preview: Path                                 # front views and exploded view
    picture: Path                                 # the assembled picture, colour SVG
    depth: float                                  # total depth of the stack

    @property
    def outputs(self) -> list[Output]:
        return [o for _, b, _ in self.layers for o in b.outputs]


def build_stack(stack: Stack, out_dir: Path) -> tuple[list[Output], list[Finding]]:
    """Build every layer into out_dir/NN-<layer>/, then STACK.md, the preview and the colour SVG."""
    sb = build_stack_layers(stack, out_dir)
    return sb.outputs, sb.derived


def build_stack_layers(stack: Stack, out_dir: Path) -> StackBuild:
    out_dir.mkdir(parents=True, exist_ok=True)
    planes, derived = stack.resolve()
    layers, rows, number = [], [], 0
    z = 0.0
    for plane in planes:
        t = _plane_thickness(plane)
        for layer in plane:
            number += 1
            job, offset = stack.layer_job(layer, number)
            built = build_job(job, out_dir / job.name)
            write_layer_svg(layer, job.stock, offset, out_dir / job.name / f"{job.name}.svg")
            layers.append((layer, built, z))
            rows.append((number, layer, job, built.outputs, z, t))
        z += t
    moving = any(l.motion for p in planes for l in p)
    preview = out_dir / f"{stack.name}_stack.png"
    render_stack(stack.name, planes, stack.positions if moving else (0.0,), preview)
    write_picture_svg(planes, out_dir / f"{stack.name}.svg")
    (out_dir / "STACK.md").write_text(_stack_sheet(stack, planes, rows, derived, z), encoding="utf-8")
    return StackBuild(planes, layers, derived, preview, out_dir / f"{stack.name}.svg", z)


def _stack_sheet(stack: Stack, planes, rows, derived: list[Finding], total: float) -> str:
    bad = [job.name for _, _, job, outs, _, _ in rows if any(f.level == "ERROR" for o in outs for f in o.findings)]
    findings = derived + [f for _, _, _, outs, _, _ in rows for o in outs for f in o.findings]
    warnings = sum(f.level == "WARNING" for f in findings)
    status = ("DO NOT RUN " + ", ".join(bad) + " - see their SETUP.md" if bad
              else f"no errors, but {warnings} warnings - read them before milling" if warnings
              else "all layers passed the checks")
    minx, miny, maxx, maxy = unary_union([l.shape for p in planes for l in p if not l.motion]).bounds
    lines = [
        f"# Stack: {stack.name}",
        "",
        "_Generated - do not edit by hand. Change `job.py` and rebuild._",
        "",
        f"**Status:** {status}",
        "",
        f"**Machine:** {stack.machine.title} (`{stack.machine.id}`)",
        "",
        f"Picture {maxx - minx:.0f} x {maxy - miny:.0f} mm, {total:g} mm deep, {len(rows)} sheets of "
        + ", ".join(sorted({job.stock.material for _, _, job, *_ in rows})) + ". "
        f"Preview: `{stack.name}_stack.png`, colour picture: `{stack.name}.svg`.",
        "",
        "Material, nested sheet loads, tool changes and run time: `PLAN.md`. All of it with pictures: `viewer.html`.",
        "",
        "## Layers, back to front",
        "",
        "| # | Layer | Sheet | Depth from the back | Stock | Files | Moves |",
        "|---|---|---|---|---|---|---|",
    ]
    for number, layer, job, outs, z, t in rows:
        st = job.stock
        moves = type(layer.motion).__name__ if layer.motion else ""
        files = ", ".join(f"`{job.name}/{o.nc.name}`" for o in outs)
        lines.append(f"| {number} | {layer.name} | {layer.thickness:g} mm | {z:g}-{z + t:g} mm "
                     f"| {st.size_x:g} x {st.size_y:g} mm | {files} | {moves} |")
    lines += ["", "## Derived from the layers and their motion", ""]
    lines += [f"- {f}" for f in derived] or ["- nothing to derive: no layer moves"]
    lines += [
        "",
        "## Assembly",
        "",
        "1. Mill the sheet loads in `sheets/` (see PLAN.md), or each layer from its own piece with the files in its "
        "folder; either way as its SETUP.md says. Break out the tabs and sand them flush.",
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

def render_stack(title: str, planes, positions, path: Path) -> None:
    """Front views at the motion positions, and an exploded view of the stack."""
    n = max(1, len(positions))
    fig = plt.figure(figsize=(6 * n, 11), constrained_layout=True)
    gs = fig.add_gridspec(2, n, height_ratios=[1, 1.1])
    for k, s in enumerate(positions):
        ax = fig.add_subplot(gs[0, k])
        _draw_front(ax, planes, s)
        ax.set_title(f"Front view, motion at {s:g}" if n > 1 else "Front view")
    ax = fig.add_subplot(gs[1, :])
    _draw_exploded(ax, planes)
    ax.set_title("Exploded view, back to front")
    fig.suptitle(title)
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _draw_front(ax, planes, s: float) -> None:
    for i, plane in enumerate(planes):
        if i:  # each plane casts a shadow on the ones behind it
            for l in plane:
                _fill(ax, affinity.translate(l.posed(l.shape, s), 1.5, -1.5), "#000000", alpha=0.3, lw=0)
        for l in plane:
            sheet = l.posed(l.shape, s)
            _fill(ax, sheet, l.color)
            for g, c in l.paint:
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
                for g, c in l.paint:
                    if zz > depth[i]:
                        _fill(ax, g.intersection(l.shape), c, transform=lambda xy, zz=zz: project(xy, zz), lw=0)
            if isinstance(l.motion, Rotary):  # the axle, from the seat's face to the moving layer's face
                seat = next(j for j, p in enumerate(planes) for o in p if o.name == l.motion.seat)
                a, b = ((depth[seat] + _plane_thickness(planes[seat]), depth[i] + l.thickness) if seat < i
                        else (depth[i], depth[seat]))
                c = np.array([l.motion.center])
                ends = np.vstack([project(c, a), project(c, b)])
                ax.plot(*ends.T, color=AXLE, lw=3, solid_capstyle="round")
        x, y = project(np.array([[maxx, maxy]]), depth[i] + _plane_thickness(plane))[0]
        ax.annotate(" + ".join(f"{l.name} {l.thickness:g} mm" for l in plane), (x, y), (6, 6),
                    textcoords="offset points", fontsize=8)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.axis("off")


def _fill(ax, geom, color, transform=None, alpha=1.0, ec="#00000055", lw=0.5) -> None:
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
    rgb = matplotlib.colors.to_rgb(color)
    return matplotlib.colors.to_hex([v * f for v in rgb])


def write_layer_svg(layer: Layer, stock: Stock, offset: tuple[float, float], path: Path) -> None:
    """One sheet in stock coordinates (as milled): paint areas, pockets (blue), cut lines (black)."""
    dx, dy = offset
    h = stock.size_y
    move = lambda g: affinity.translate(g, dx, dy)
    sheet = move(layer.shape)
    groups = [
        ("paint", [(sheet, f"fill:{layer.color};stroke:none")]
         + [(move(g).intersection(sheet), f"fill:{c};stroke:none") for g, c in layer.paint]),
        ("pockets", [(move(p.shape), "fill:#0000ff;fill-opacity:0.2;stroke:#0000ff;stroke-width:0.2")
                     for p in layer.pockets]),
        ("cut", [(sheet, "fill:none;stroke:#000000;stroke-width:0.3")]),
    ]
    _write_svg(path, stock.size_x, h, groups, lambda x, y: (x, h - y))


def write_picture_svg(planes, path: Path) -> None:
    """The assembled picture in colour, back to front, picture coordinates."""
    allg = unary_union([l.shape for p in planes for l in p])
    minx, miny, maxx, maxy = allg.bounds
    w, h = maxx - minx, maxy - miny
    groups = []
    for plane in planes:
        for l in plane:
            items = [(l.shape, f"fill:{l.color};stroke:#000000;stroke-opacity:0.35;stroke-width:0.3")]
            items += [(g.intersection(l.shape), f"fill:{c};stroke:none") for g, c in l.paint]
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


def _plane_thickness(plane) -> float:
    return max(l.thickness for l in plane)


def _polys(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in g.geoms for p in _polys(part)] if hasattr(g, "geoms") else []
