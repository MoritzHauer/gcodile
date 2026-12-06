"""What each layer is made of: its shapes, drawing, move and objects, and what that becomes on its machine."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .. import drawing, motifs
from ..config import Machine, load_machine, load_tools
from ..problems import Finding
from ..raster import polygons
from ..shapes import soften
from ..trace import Trace
from .state import (
    OBJECTS,
    ROLE_COLORS,
    ROLES,
    LayerSpec,
    ObjectSpec,
    Project,
    WorkflowError,
    get_trace,
    slug,
    trace_signature,
)


@dataclass
class Resolved:
    """A layer with its shapes: which shape ids it takes per role, and their union per role."""
    index: int
    spec: LayerSpec
    machine: Machine | None
    ids: dict[str, list[int]]
    geom: dict[str, BaseGeometry]
    place: Callable[[BaseGeometry], BaseGeometry] | None = None  # moves a shape of the layer into place (shift)
    drawn: bool = False                     # the geometry comes from the layer's drawing, not from its shapes
    base: dict = field(default_factory=dict)  # per role before the objects: shapes or drawing, moved
    objects: list = field(default_factory=list)  # (ObjectSpec, geometry) placed on it

    @property
    def number(self) -> int:
        return self.index + 1

    @property
    def label(self) -> str:
        return f"{self.number:02d}-{slug(self.spec.name)}"

    @property
    def kind(self) -> str:
        return self.machine.kind if self.machine else ""


def resolve(p: Project, trace: Trace | None = None) -> list[Resolved]:
    trace = trace if trace is not None else get_trace(p)
    shapes = trace.shapes if trace else []
    moves = p.shapes if p.shapes_trace == trace_signature(p) else {}
    index = {l.name: i for i, l in enumerate(p.layers)}
    ids: list[dict[str, list[int]]] = [{r: [] for r in ROLES} for _ in p.layers]
    for s in shapes:
        mv = moves.get(str(s.id))
        if mv is not None:
            if mv.get("layer") in index:
                ids[index[mv["layer"]]][mv.get("role") or "sheet"].append(s.id)
            continue
        for i, l in enumerate(p.layers):
            for role, levels in l.levels.items():
                if s.level in levels and role in ROLES:
                    ids[i][role].append(s.id)
    geom_of = {s.id: s.geom for s in shapes}
    frame = picture_frame(trace)
    out = []
    for i, l in enumerate(p.layers):
        try:
            machine = load_machine(l.machine) if l.machine else None
        except KeyError:
            machine = None
        geom = drawn_layer(p, l)
        drawn = geom is not None
        if geom is None:
            geom = {r: unary_union([geom_of[k] for k in ids[i][r]]) if ids[i][r] else Polygon() for r in ROLES}
        dx, dy = [*l.offset, 0.0, 0.0][:2]
        place: Callable[[BaseGeometry], BaseGeometry] = (
            partial(shift, dx=dx, dy=dy, frame=frame) if (dx or dy) and frame is not None else _same)
        base = {r: place(g) for r, g in geom.items()}
        placed = [(o, g) for o in p.objects if o.layer == l.name for g in [_object_geom(p, o, frame)] if g is not None]
        out.append(Resolved(i, l, machine, ids[i], apply_objects(base, placed), place, drawn, base, placed))
    return out


def object_geom(p: Project, o: ObjectSpec) -> BaseGeometry:
    """The object's shape where it is placed (picture coordinates), or WorkflowError."""
    try:
        if o.source.startswith("text:"):
            g = motifs.text(o.source[5:], o.size)
        elif o.source.startswith("file:"):
            rel = o.source[5:]
            path = (p.folder / rel).resolve()
            if not rel.startswith(f"{OBJECTS}/") or p.folder.resolve() not in path.parents or not path.is_file():
                raise WorkflowError(f"object {o.id}: {rel} is missing")
            g = motifs.parse(path.read_text(encoding="utf-8", errors="replace"))
        else:
            g = motifs.motif(o.source)
    except motifs.MotifError as e:
        raise WorkflowError(f"object {o.id}: {e}") from None
    if o.mirror:
        g = affinity.scale(g, -1, 1, origin=(0, 0))
    g = affinity.rotate(affinity.scale(g, o.scale, o.scale, origin=(0, 0)), o.rotate, origin=(0, 0))
    return affinity.translate(g, o.x, o.y)


def _object_geom(p: Project, o: ObjectSpec, frame) -> BaseGeometry | None:
    try:
        g = object_geom(p, o)
    except WorkflowError:
        return None  # check() reports it
    return g.intersection(frame) if frame is not None else g


def apply_objects(base: dict[str, BaseGeometry], placed) -> dict[str, BaseGeometry]:
    """The layer's geometry per role with its objects: sheet = (shapes + added) - cut out; the face roles get
    theirs, an outline is engraved as a band along the object's edge."""
    if not placed:
        return dict(base)
    sheet = unary_union([base["sheet"], *[g for o, g in placed if o.sheet == "add"]])
    cut = [g for o, g in placed if o.sheet == "cut"]
    out = {"sheet": sheet.difference(unary_union(cut)) if cut else sheet}
    for role in ("top", "pocket", "engrave"):
        out[role] = unary_union([base[role], *[g for o, g in placed if role in o.face]])
    lines = [g.boundary.buffer(o.outline / 2, quad_segs=8) for o, g in placed if "outline" in o.face and not g.is_empty]
    if lines:
        out["engrave"] = unary_union([out["engrave"], *lines])
    return out


def _same(g: BaseGeometry) -> BaseGeometry:
    return g


def picture_frame(trace: Trace | None) -> Polygon | None:
    """The picture's frame: what stays where it is when a layer moves."""
    return box(0, 0, trace.width, trace.height) if trace is not None else None


def shift(g: BaseGeometry, dx: float, dy: float, frame: Polygon) -> BaseGeometry:
    """`g` moved by (dx, dy) within the frame. What leaves the frame is cut off. In the strip the move uncovers
    along the frame's edge, what was there before stays: a part of `g` that touches that edge (a band of waves
    along the bottom) keeps reaching it, while a part away from the edge (a sun) leaves the strip empty."""
    if g.is_empty or not (dx or dy):
        return g
    x0, y0, x1, y1 = frame.bounds
    o = 0.5  # the strip overlaps the moved part a little, so the two join without a seam
    edges = []  # (edge line, strip uncovered along it)
    if dy > 0:
        edges.append((LineString([(x0, y0), (x1, y0)]), box(x0, y0, x1, y0 + dy + o)))
    if dy < 0:
        edges.append((LineString([(x0, y1), (x1, y1)]), box(x0, y1 + dy - o, x1, y1)))
    if dx > 0:
        edges.append((LineString([(x0, y0), (x0, y1)]), box(x0, y0, x0 + dx + o, y1)))
    if dx < 0:
        edges.append((LineString([(x1, y0), (x1, y1)]), box(x1 + dx - o, y0, x1, y1)))
    keep = [unary_union([q for q in polygons(g) if q.distance(edge) < 0.5] or [Polygon()]).intersection(strip)
            for edge, strip in edges]
    return unary_union([affinity.translate(g, dx, dy), *keep]).intersection(frame)


_DRAWN: dict[tuple, dict] = {}


def drawn_layer(p: Project, l: LayerSpec) -> dict[str, BaseGeometry] | None:
    """A redrawn layer's geometry per role, from its file; None if it is not redrawn (or the file is gone)."""
    if not l.drawn:
        return None
    path = p.folder / l.drawn
    if not path.is_file():
        return None
    key = (str(path.resolve()), path.stat().st_mtime_ns)
    if key not in _DRAWN:
        if len(_DRAWN) > 32:
            _DRAWN.clear()
        _DRAWN[key] = _parse_layer(path.read_text(encoding="utf-8"), (0.0, 0.0, 0.0, 0.0), l.name)[0]
    return dict(_DRAWN[key])


def _parse_layer(text: str, fallback, name: str) -> tuple[dict[str, BaseGeometry], list[str]]:
    geoms, notes = {}, []
    try:
        for role, color in ROLE_COLORS.items():
            geoms[role], n = drawing.parse(text, "area", fallback, color, required=role == "sheet",
                                           what=f"the sheet of {name}" if role == "sheet" else f"the {role} of {name}")
            notes += [x for x in n if x not in notes]
    except drawing.DrawingError as e:
        raise WorkflowError(str(e)) from None
    return geoms, notes


@dataclass
class Made:
    """What a layer becomes on its machine (picture coordinates)."""
    sheet: BaseGeometry                     # the material, cut out
    pocket: BaseGeometry                    # mill: milled to the pocket depth
    engrave: BaseGeometry                   # laser: engraved; mill: milled to the engrave depth
    top: list[tuple[BaseGeometry, str]]     # areas at full height on a two-level sheet, with their colour
    findings: list[Finding]


def make(p: Project, r: Resolved, trace: Trace | None) -> Made:
    l, g = r.spec, r.geom
    found: list[Finding] = []
    sheet = g["sheet"]
    shapes = {s.id: s for s in trace.shapes} if trace else {}
    if r.kind == "mill" and not sheet.is_empty and p.mill.round:
        tools = _mill_tools(r)
        if p.mill.cut_tool in tools:
            sheet, notes = millable(sheet, tools[p.mill.cut_tool].radius, p.mill.cut_tool)
            found += notes
    for role in ("top", "pocket", "engrave"):
        outside = g[role].difference(sheet.buffer(0.01)).area if not g[role].is_empty else 0.0
        if outside > 1.0:
            found.append(Finding("WARNING", f"{outside:.0f} mm² of the {role} shapes lie outside the sheet: ignored"))
    top: BaseGeometry = Polygon()
    pocket: BaseGeometry = Polygon()
    engrave = g["engrave"].intersection(sheet)
    top_paint: list[tuple[BaseGeometry, str]] = []
    if r.kind == "laser":
        if not (g["top"].is_empty and g["pocket"].is_empty):
            found.append(Finding("WARNING", "top level and pockets need a mill: ignored on the laser (make them "
                                            "engrave, or put the layer on a mill)"))
    else:
        top = g["top"].intersection(sheet)
        pocket = unary_union([sheet.difference(top) if not top.is_empty else Polygon(), g["pocket"].intersection(sheet)])
        pocket = pocket.buffer(-0.5).buffer(0.5)   # no slivers where the outlines of two levels nearly meet
        overlap = engrave.intersection(pocket).area
        if overlap > 1.0:
            found.append(Finding("WARNING", f"{overlap:.0f} mm² of engraving lie in the pocketed area: no effect there"))
        engrave = engrave.difference(pocket)
        if r.drawn:
            tops = l.levels.get("top")
            lv = tops[-1] if tops else None
            color = trace.colors[lv] if trace and lv is not None and lv < len(trace.colors) else l.color
            top_paint = [(top, color)] if not top.is_empty else []
        else:
            place = r.place or (lambda g: g)
            top_paint = [(place(shapes[sid].geom).intersection(sheet), trace.colors[shapes[sid].level])
                         for sid in r.ids["top"]] if trace is not None else []
        top_paint += [(g.intersection(sheet), o.color or _shade(l.color)) for o, g in r.objects if "top" in o.face]
    return Made(sheet, pocket, engrave, top_paint, found)


def _shade(color: str, f: float = 0.8) -> str:
    try:
        n = int(color.lstrip("#"), 16)
    except ValueError:
        return color
    return "#" + "".join(f"{round(((n >> k) & 255) * f):02x}" for k in (16, 8, 0))


def millable(g: BaseGeometry, r: float, tool: str = "the cutter") -> tuple[BaseGeometry, list[Finding]]:
    """The sheet as a cutter of radius r can make it: corners rounded, parts and slits narrower than the
    cutter dropped, holes it cannot enter (or not in one lap) left solid."""
    soft = soften(g, r + 0.05)
    parts, filled = [], 0
    for poly in polygons(soft):
        holes = []
        for ring in poly.interiors:
            inner = Polygon(ring).buffer(-r)
            if inner.is_empty or inner.geom_type != "Polygon":
                filled += 1
                continue
            holes.append(ring)
        parts.append(Polygon(poly.exterior, holes))
    out = unary_union(parts) if parts else Polygon()
    found = []
    lost = [q for q in polygons(g) if q.area > 0 and q.intersection(out).area < 0.1 * q.area]
    if lost:
        found.append(Finding("WARNING", f"{len(lost)} parts narrower than {tool} are dropped "
                                        f"({sum(q.area for q in lost):.0f} mm²): engrave them, or use a laser"))
    if filled:
        found.append(Finding("WARNING", f"{filled} holes too small or too narrow for {tool} are left solid"))
    changed = g.symmetric_difference(out).area
    if changed > 0.5:
        found.append(Finding("INFO", f"Rounded to {tool}: {changed:.0f} mm² of corners and fine detail changed"))
    return out, found


def _mill_tools(r: Resolved) -> dict:
    """The cutters of a mill layer's machine."""
    if r.machine is None:
        raise WorkflowError(f"layer {r.spec.name}: no machine")
    return load_tools(r.machine.as_mill().tools)
