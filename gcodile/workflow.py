"""The workflow from an image to machine files, one decision at a time.

    image -> 1 shapes -> 2 layers -> 3 material -> 4 process -> 5 simulate and check -> 6 machine files

This is the one operation layer. Every step is a plain function here: the web app (`gcodile app`), the
command line (`gcodile workflow ...`) and Python call the same functions, so an agent runs the same workflow
without the browser. Each step shows what the tools suggest (`suggest`) and lets the user decide otherwise;
the decisions are kept in the project, so the app and an agent can open, change and continue it.

A project is a folder, `projects/<name>/` or the gitignored `private/<name>/`:

  project.json   the state: image, trace settings, layers (shapes, material, machine, process), shape moves,
                 project settings and a history of the decisions. Plain JSON: read it, edit it, rebuild.
  image.<ext>    the input image
  out/           generated: trace and layer previews, one folder per machine with its files, PROJECT.md

Shapes come from tracing the image into tone levels (gcodile.trace). Layers take shapes by level, per role:
  sheet    the layer's material, cut out along its outline (laser cut, or mill profile with tabs)
  top      mill: stays at full height, the rest of the sheet is pocketed: two picture levels on one sheet
  pocket   mill: milled down to the layer's pocket depth
  engrave  laser: engraved (black fill); mill: milled down to the engrave depth
Single shapes can be moved to another layer or role, or left out (`assign`). Layers are listed back to front.
Objects are placed on a layer on top of its shapes (`add_object`): a motif from the shared or the private library
(gcodile.motifs), text, or a traced shape taken out of its level to move it freely (`detach_shape`). Each has a
position, scale, rotation and mirror, and its own combination of effects: on the sheet (added, cut out, or
neither) and on the face (top level, pocket, engrave, engraved outline).
A layer can be moved within the picture's frame (`offset`, see `shift`), and redrawn in Inkscape: export_layer()
writes it as an SVG in mm (one colour per role), import_layer() reads the edited file back into overrides/, and
from then on the drawing replaces the layer's shapes until revert_layer().

Building (`simulate`, `export`) uses the existing toolchain: mill layers become a Stack's layer jobs (G-code,
checks, milled-result simulation) and nested sheet loads with PLAN.md and viewer.html; laser layers become
laser jobs (hand-off SVG, laser checks, burn simulation) and nested sheets; the whole picture is rendered
front and exploded. Every checker reads the written files, never this module's geometry.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
import shutil
import zipfile
from dataclasses import asdict, dataclass, field, fields
from itertools import groupby
from pathlib import Path

from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from . import drawing, motifs
from .check import Finding
from .config import ROOT, Machine, load_machine, load_materials, load_tools, machine_ids
from .nest import Part
from .ops import Pocket
from .plan import make_plan, minutes, plan_sheet
from .project import ProjectBuild
from .raster import polygons
from .shapes import soften
from .stack import Layer, Stack, StackBuild, render_stack, write_layer_svg, write_picture_svg
from .trace import Trace, auto_thresholds, darkness, load_image, render_trace, trace_image

STATE = "project.json"
ROLES = ("sheet", "top", "pocket", "engrave")
THIN = 3.0                  # mm: a shape narrower than this everywhere is a detail: engraved, not cut out
SMALL = 100.0               # mm²: so is a shape smaller than this (too fiddly to glue as its own piece)
ENGRAVED = "#4a2e1c"        # burnt or milled engraving, in previews
ROOTS = ("projects", "private")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff")
ROLE_COLORS = {"sheet": "#ff0000", "top": "#0000ff", "pocket": "#00a000", "engrave": "#000000"}  # in a layer's SVG
OVERRIDES = "overrides"
SHEET_EFFECTS = ("add", "cut", "")          # an object on the sheet: added, cut out, or the sheet as it is
FACE_EFFECTS = ("top", "pocket", "engrave", "outline")  # and on the sheet's face
OBJECTS = "objects"                         # the folder of placed copies of traced shapes and uploads


class WorkflowError(ValueError):
    """A step cannot run in the project's current state (the message says what is missing)."""


# ---------------------------------------------------------------- state

@dataclass
class TraceSettings:
    width: float = 200.0                    # mm, the picture's width; the height follows the image
    levels: int = 3                         # tone levels
    thresholds: list[float] | None = None   # darkness 0..1 per level, None = automatic
    invert: bool = False                    # trace the light parts instead
    blur: float = 0.5                       # mm: smooths the outlines
    simplify: float = 0.2                   # mm: outline tolerance
    min_area: float = 4.0                   # mm²: smaller specks and pinholes are dropped
    board: bool = True                      # shape 0 = the whole picture, the backing sheet


@dataclass
class LayerSpec:
    name: str
    levels: dict[str, list[int]] = field(default_factory=dict)   # role -> trace levels on this layer
    color: str = "#e2cfa8"                  # its finish, for previews
    material: str = "multiplex"             # tools/materials.toml
    thickness: float = 3.0
    machine: str = ""                       # machines/<id>.toml; its kind decides the process
    pocket_depth: float = 2.0               # mill: the top level and pockets, mm below the face
    engrave_depth: float = 0.5              # mill: engraving, mm below the face
    tool: str = ""                          # mill: cutter for pockets and engraving, "" = the cut tool
    offset: list[float] = field(default_factory=lambda: [0.0, 0.0])  # mm the layer is moved: right, up (see shift)
    drawn: str = ""                         # a redrawn layer: overrides/<file>.svg replaces its shapes


@dataclass
class ObjectSpec:
    """Something placed on a layer, on top of its shapes."""
    id: str
    source: str                             # shared/<motif>, private/<motif>, text:<words>, file:objects/<id>.svg
    layer: str
    x: float = 0.0                          # mm, where its centre is in the picture
    y: float = 0.0
    scale: float = 1.0                      # of the motif's drawn size
    rotate: float = 0.0                     # degrees, counter-clockwise
    mirror: bool = False                    # left to right, before turning
    sheet: str = "add"                      # add: material added; cut: cut out of the sheet; "": the sheet as it is
    face: list[str] = field(default_factory=list)  # also on the face: top, pocket, engrave, outline
    outline: float = 1.0                    # mm, width of an engraved outline
    size: float = 10.0                      # text: cap height in mm
    color: str = ""                         # in previews ("" = the layer's)
    shape: int | None = None                # the traced shape it was taken from (detach_shape)


@dataclass
class MillSettings:
    cut_tool: str = "flat-4mm-2f"           # outlines and holes
    stepdown: float = 2.5                   # the heart's cautious first-run values, below the library
    feed: float = 800.0
    plunge: float = 300.0
    rpm: int | None = None
    overcut: float = 0.8                    # through cuts reach this far into the spoilboard
    margin: float = 15.0                    # stock around each part
    round: bool = True                      # round each sheet to what the cut tool can make


@dataclass
class LaserSettings:
    mode: str = "threshold"                 # burn preview: vector fills scan like threshold
    beam: float = 0.1                       # mm
    dpi: float = 254.0                      # line interval
    power: float = 0.5                      # relative power for the burn preview (the real one is set in LightBurn)
    burn: float = 2.5                       # burn factor, calibrate with the test strip
    min_gap: float = 1.0                    # mm between cut lines
    margin: float = 5.0                     # mm of sheet around each part


@dataclass
class Project:
    folder: Path
    name: str
    image: str | None = None                # file name in the folder
    trace: TraceSettings = field(default_factory=TraceSettings)
    layers: list[LayerSpec] = field(default_factory=list)     # back to front
    objects: list[ObjectSpec] = field(default_factory=list)   # placed on the layers, in this order
    shapes: dict[str, dict] = field(default_factory=dict)     # shape id -> {"layer": name or None, "role": role, "why"}
    shapes_trace: str = ""                  # the trace the shape ids in `shapes` belong to
    mill: MillSettings = field(default_factory=MillSettings)
    laser: LaserSettings = field(default_factory=LaserSettings)
    history: list[dict] = field(default_factory=list)

    @property
    def out(self) -> Path:
        return self.folder / "out"

    @property
    def slug(self) -> str:
        return slug(self.name)

    def layer(self, which: int | str) -> LayerSpec:
        if isinstance(which, int) or str(which).isdigit():
            i = int(which)
            if not 0 <= i < len(self.layers):
                raise WorkflowError(f"no layer {i}: the project has {len(self.layers)} (0 = back)")
            return self.layers[i]
        for l in self.layers:
            if l.name == which:
                return l
        raise WorkflowError(f"no layer '{which}' (layers: {', '.join(l.name for l in self.layers) or 'none'})")

    def save(self) -> Path:
        data = asdict(self)
        del data["folder"]
        data["history"] = data["history"][-200:]
        text = _dump(data)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / STATE).write_text(text + "\n", encoding="utf-8")
        return self.folder / STATE


def _dump(o, indent: str = "") -> str:
    """JSON for people: anything short on one line, the rest one item per line."""
    flat = json.dumps(o, ensure_ascii=False)
    if len(flat) + len(indent) <= 100 or not isinstance(o, (dict, list)) or not o:
        return flat
    inner = indent + "  "
    if isinstance(o, dict):
        items = [f"{inner}{json.dumps(k)}: {_dump(v, inner)}" for k, v in o.items()]
        return "{\n" + ",\n".join(items) + "\n" + indent + "}"
    return "[\n" + ",\n".join(inner + _dump(v, inner) for v in o) + "\n" + indent + "]"


def load(folder: Path | str) -> Project:
    folder = Path(folder)
    path = folder / STATE
    if not path.exists():
        raise WorkflowError(f"{folder} has no {STATE}: start one with `gcodile workflow new {folder} --image ...`")
    d = json.loads(path.read_text(encoding="utf-8"))
    if d.get("kind") == "plate":
        raise WorkflowError(f"{folder} is a plate project: open it with gcodile.plate (`gcodile workflow show` does)")
    _known(Project, d, STATE, skip={"folder"})
    return Project(
        folder=folder, name=d.get("name") or folder.name, image=d.get("image"),
        trace=_make(TraceSettings, d.get("trace", {}), "trace"),
        layers=[_make(LayerSpec, l, f"layers[{i}]") for i, l in enumerate(d.get("layers", []))],
        objects=[_make(ObjectSpec, o, f"objects[{i}]") for i, o in enumerate(d.get("objects", []))],
        shapes={str(k): v for k, v in d.get("shapes", {}).items()}, shapes_trace=d.get("shapes_trace", ""),
        mill=_make(MillSettings, d.get("mill", {}), "mill"), laser=_make(LaserSettings, d.get("laser", {}), "laser"),
        history=d.get("history", []))


def create(folder: Path | str, image: Path | str | None = None, name: str | None = None, width: float | None = None,
           by: str = "python") -> Project:
    """A new project folder with project.json. Under private/ the folder gets a .gitignore first."""
    folder = Path(folder)
    if (folder / STATE).exists():
        raise WorkflowError(f"{folder} already has a {STATE}: open it instead")
    if folder.resolve().parent.name == "private":  # personal projects: never committed
        guard = folder.resolve().parent / ".gitignore"
        if not guard.exists():
            folder.resolve().parent.mkdir(parents=True, exist_ok=True)
            guard.write_text("*\n", encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    p = Project(folder, name or folder.name)
    if width:
        p.trace.width = float(width)
    _log(p, "new", f"project '{p.name}'", by)
    p.save()
    if image:
        set_image(p, Path(image), by=by)
    return p


def _known(cls, d: dict, where: str, skip=frozenset()) -> None:
    unknown = set(d) - ({f.name for f in fields(cls)} - set(skip))
    if unknown:
        raise WorkflowError(f"{where}: unknown keys {', '.join(sorted(unknown))}")


def _make(cls, d: dict, where: str):
    _known(cls, d, where)
    return cls(**d)


def _log(p: Project, step: str, change: str, by: str) -> None:
    p.history.append({"at": datetime.datetime.now().isoformat(timespec="seconds"), "by": by, "step": step,
                      "change": change})


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") or "layer"


# ---------------------------------------------------------------- shapes

_TRACES: dict[tuple, Trace] = {}


def image_path(p: Project) -> Path | None:
    return p.folder / p.image if p.image else None


def get_trace(p: Project) -> Trace | None:
    """The image traced with the project's settings (cached while image and settings stay the same)."""
    img = image_path(p)
    if img is None or not img.exists():
        return None
    key = (str(img.resolve()), img.stat().st_mtime_ns, json.dumps(asdict(p.trace), sort_keys=True))
    if key not in _TRACES:
        if len(_TRACES) > 16:
            _TRACES.clear()
        _TRACES[key] = trace_image(img, **asdict(p.trace))
    return _TRACES[key]


def trace_signature(p: Project) -> str:
    """Identifies the shapes: the same image and trace settings give the same shape ids."""
    img = image_path(p)
    h = hashlib.sha1(json.dumps(asdict(p.trace), sort_keys=True).encode())
    if img is not None and img.exists():
        h.update(img.read_bytes())
    return h.hexdigest()[:12]


@dataclass
class Resolved:
    """A layer with its shapes: which shape ids it takes per role, and their union per role."""
    index: int
    spec: LayerSpec
    machine: Machine | None
    ids: dict[str, list[int]]
    geom: dict[str, BaseGeometry]
    place: object = None                    # moves a shape of the layer into place (shift with its offset)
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
    ids = [{r: [] for r in ROLES} for _ in p.layers]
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
        if not drawn:
            geom = {r: unary_union([geom_of[k] for k in ids[i][r]]) if ids[i][r] else Polygon() for r in ROLES}
        dx, dy = (l.offset + [0.0, 0.0])[:2]
        place = (lambda g, dx=dx, dy=dy: shift(g, dx, dy, frame)) if (dx or dy) and frame is not None else (lambda g: g)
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
        tools = load_tools(r.machine.mill.tools)
        if p.mill.cut_tool in tools:
            sheet, notes = millable(sheet, tools[p.mill.cut_tool].radius, p.mill.cut_tool)
            found += notes
    for role in ("top", "pocket", "engrave"):
        outside = g[role].difference(sheet.buffer(0.01)).area if not g[role].is_empty else 0.0
        if outside > 1.0:
            found.append(Finding("WARNING", f"{outside:.0f} mm² of the {role} shapes lie outside the sheet: ignored"))
    top, pocket, engrave = Polygon(), Polygon(), g["engrave"].intersection(sheet)
    top_paint = []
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
            lv = (l.levels.get("top") or [None])[-1]
            color = trace.colors[lv] if trace and lv is not None and lv < len(trace.colors) else l.color
            top_paint = [(top, color)] if not top.is_empty else []
        else:
            place = r.place or (lambda g: g)
            top_paint = [(place(shapes[sid].geom).intersection(sheet), trace.colors[shapes[sid].level])
                         for sid in r.ids["top"]]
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


# ---------------------------------------------------------------- suggestions

def suggest_layers(p: Project, trace: Trace, count: int | None = None) -> tuple[list[LayerSpec], dict[str, dict]]:
    """One layer per tone level, back to front (the board first). With fewer layers than levels the front
    levels share a sheet: the first is the sheet, the rest stay at full height (a two-level mill sheet).
    Details (shapes too thin or too small to cut out) are engraved on the layer behind them."""
    levels = list(range(0 if p.trace.board else 1, trace.levels + 1))
    n = len(levels)
    count = max(1, min(int(count or n), n))
    sizes = [n // count + (1 if i >= count - n % count else 0) for i in range(count)]
    layers, k = [], 0
    for size in sizes:
        group = levels[k:k + size]
        k += size
        name = ("back" if group[0] == 0 and size == 1 else f"level {group[0]}" if size == 1
                else f"levels {group[0]}-{group[-1]}")
        lv = {"sheet": [group[0]]}
        if size > 1:
            lv["top"] = group[1:]
        layers.append(LayerSpec(name=name, levels=lv, color=trace.colors[group[0]]))
    _unique_names(layers)
    for l in layers:
        _suggest_material(l)
        _suggest_process(l, trace)

    # details: engraved on the front-most layer whose sheet holds them, or nowhere if a detail of a lower
    # level already engraves that spot
    # details: engraved on the front-most layer whose sheet holds them (another level's shapes: those of one
    # level never overlap), or on no layer if a detail of a lower level already engraves that spot
    moves: dict[str, dict] = {}
    details = [s for s in trace.shapes if s.level and (s.area < SMALL or s.geom.buffer(-THIN / 2).is_empty)]
    by_level = {lv: unary_union([s.geom for s in trace.shapes if s.level == lv]) for lv in levels}
    engraved: list[BaseGeometry] = []
    for s in sorted(details, key=lambda s: s.level):
        near = STRtree(engraved).query(s.geom) if engraved else []
        if any(engraved[i].intersection(s.geom).area > 0.5 * s.area for i in near):
            moves[str(s.id)] = {"layer": None, "role": "sheet", "why": "detail, engraved with the one below"}
            continue
        target = None
        for l in layers:
            held = [by_level[lv].intersection(s.geom).area for lv in l.levels.get("sheet", []) if lv != s.level]
            if max(held, default=0.0) > 0.9 * s.area:
                target = l.name
        moves[str(s.id)] = {"layer": target, "role": "engrave", "why": "detail, too thin or small to cut out"}
        engraved.append(s.geom)
    return layers, moves


def _unique_names(layers: list[LayerSpec]) -> None:
    seen: set[str] = set()
    for l in layers:
        base, n = l.name, 2
        while l.name in seen:
            l.name = f"{base} {n}"
            n += 1
        seen.add(l.name)


def _suggest_material(l: LayerSpec) -> None:
    """Plywood from the library; the thickest sheet in stock for two levels or pockets, else the thinnest."""
    mats = load_materials()
    mat = "multiplex" if "multiplex" in mats else next(iter(mats), l.material)
    l.material = mat
    stock = sorted(mats[mat].thicknesses) if mat in mats else [l.thickness]
    deep = bool(l.levels.get("top") or l.levels.get("pocket"))
    l.thickness = stock[-1] if deep else stock[0]


def _suggest_process(l: LayerSpec, trace: Trace | None = None) -> None:
    """A mill for two levels and pockets; the laser for flat sheets it can cut (up to 6 mm) and that fit
    its work area; the mill for everything else."""
    machines = [load_machine(m) for m in machine_ids()]
    mills = [m for m in machines if m.kind == "mill"]
    lasers = [m for m in machines if m.kind == "laser" and len(m.work_area) >= 2]
    deep = bool(l.levels.get("top") or l.levels.get("pocket"))
    w, h = (trace.width, trace.height) if trace else (0, 0)
    fits = lambda m: (w <= m.work_area[0] and h <= m.work_area[1]) or (h <= m.work_area[0] and w <= m.work_area[1])
    laser = next((m for m in lasers if fits(m)), None)
    if not deep and laser and l.thickness <= 6:
        l.machine = laser.id
    elif mills:
        l.machine = mills[0].id
    elif lasers:
        l.machine = lasers[0].id
    l.pocket_depth = max(0.5, min(3.0, round(l.thickness * 0.4 * 2) / 2))
    l.engrave_depth = 0.5
    l.tool = ""


def suggestions(p: Project, trace: Trace | None = None) -> dict:
    """What the tools suggest for every step, without changing anything."""
    trace = trace if trace is not None else get_trace(p)
    out: dict = {}
    img = image_path(p)
    if img is not None and img.exists():
        rgb = load_image(img)
        dark = darkness(rgb)
        out["trace"] = {"thresholds": auto_thresholds(1 - dark if p.trace.invert else dark, p.trace.levels),
                        "width": p.trace.width, "aspect": rgb.shape[0] / rgb.shape[1]}
    if trace is not None:
        layers, moves = suggest_layers(p, trace)
        out["layers"] = {"count": len(layers), "layers": [asdict(l) for l in layers], "shapes": moves}
    mats, procs = [], []
    for l in p.layers:
        c = LayerSpec(**asdict(l))
        _suggest_material(c)
        mats.append({"material": c.material, "thickness": c.thickness})
        c = LayerSpec(**asdict(l))
        _suggest_process(c, trace)
        procs.append({"machine": c.machine, "pocket_depth": c.pocket_depth, "engrave_depth": c.engrave_depth,
                      "tool": c.tool})
    out["materials"], out["process"] = mats, procs
    out["mill"], out["laser"] = asdict(MillSettings()), asdict(LaserSettings())
    return out


# ---------------------------------------------------------------- steps

def set_image(p: Project, source: Path | str, by: str = "python", name: str | None = None) -> dict:
    """Step 1: take an image into the project (copied as image.<ext>), trace it, suggest layers.
    `name`: the file's original name, for the history (an upload arrives under a temporary one)."""
    source = Path(source)
    if not source.exists():
        raise WorkflowError(f"no image at {source}")
    suffix = source.suffix.lower() or ".png"
    for old in p.folder.glob("image.*"):
        if old.suffix.lower() in IMAGE_TYPES and old.resolve() != source.resolve():
            old.unlink()
    target = p.folder / f"image{suffix}"
    if source.resolve() != target.resolve():
        shutil.copyfile(source, target)
    load_image(target)  # fails here on a file that is not an image
    p.image = target.name
    p.trace.thresholds = None
    _log(p, "image", f"image {name or source.name}", by)
    return trace(p, by=by, _new_image=True)


def trace(p: Project, by: str = "python", _new_image: bool = False, **settings) -> dict:
    """Step 1: trace the image into shapes with these settings (keys of TraceSettings). Changing the number of
    levels or the board makes new layer suggestions; any other change keeps the layers (they take shapes by
    level) but resets single shape moves, since shape ids change."""
    if not p.image:
        raise WorkflowError("no image yet: add one first (step 1)")
    _known(TraceSettings, settings, "trace settings")
    before = asdict(p.trace)
    for k, v in settings.items():
        setattr(p.trace, k, _cast(TraceSettings, k, v))
    if "levels" in settings and "thresholds" not in settings and p.trace.thresholds is not None \
            and len(p.trace.thresholds) != p.trace.levels:
        p.trace.thresholds = None
    if p.trace.thresholds is not None:
        p.trace.levels = len(p.trace.thresholds)
    if p.trace.levels < 1 or p.trace.width <= 0:
        raise WorkflowError("at least one level and a width above 0 mm")
    if p.trace.thresholds and not all(0 < t < 1 for t in p.trace.thresholds):
        raise WorkflowError(f"thresholds are darkness between 0 and 1: {p.trace.thresholds}")
    t = get_trace(p)
    changed = {k: v for k, v in asdict(p.trace).items() if before[k] != v}
    msg = [f"{len(t.shapes)} shapes in {t.levels} levels, {t.width:g} x {t.height:.0f} mm"]
    new_layers = _new_image or not p.layers or {"levels", "board", "invert"} & set(changed)
    sig = trace_signature(p)
    if new_layers:
        p.layers, p.shapes = suggest_layers(p, t)
        p.shapes_trace = sig
        msg.append(f"suggested {len(p.layers)} layers")
    elif p.shapes_trace != sig:
        if p.shapes:
            msg.append(f"{len(p.shapes)} single shape moves back to the suggestion (the shapes changed)")
        _, p.shapes = suggest_layers(p, t, len(p.layers))
        p.shapes = {k: v for k, v in p.shapes.items() if v.get("layer") is None or v["layer"] in {l.name for l in p.layers}}
        p.shapes_trace = sig
    if not _new_image:  # a new image is logged as such
        _log(p, "trace", ", ".join(f"{k} {v}" for k, v in changed.items()) or "traced again", by)
    p.save()
    p.out.mkdir(parents=True, exist_ok=True)
    render_trace(load_image(image_path(p)), t, p.out / "trace.png")
    return {"step": "trace", "message": "; ".join(msg)}


def suggest(p: Project, step: str, count: int | None = None, by: str = "python") -> dict:
    """Apply the tools' suggestion for one step: "trace" (automatic thresholds), "layers" (optionally `count`
    layers; also materials and processes, and thin shapes engraved), "materials", "process", "settings"."""
    t = get_trace(p)
    if step == "trace":
        return trace(p, by=by, thresholds=None)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    if step == "layers":
        p.layers, p.shapes = suggest_layers(p, t, count)
        p.shapes_trace = trace_signature(p)
        msg = f"{len(p.layers)} layers: " + ", ".join(l.name for l in p.layers)
    elif step == "materials":
        for l in p.layers:
            _suggest_material(l)
        msg = "; ".join(f"{l.name}: {l.material} {l.thickness:g} mm" for l in p.layers)
    elif step == "process":
        for l in p.layers:
            _suggest_process(l, t)
        msg = "; ".join(f"{l.name}: {l.machine}" for l in p.layers)
    elif step == "settings":
        p.mill, p.laser = MillSettings(), LaserSettings()
        msg = "mill and laser settings back to the defaults"
    else:
        raise WorkflowError(f"nothing to suggest for '{step}' (trace, layers, materials, process, settings)")
    _log(p, "suggest", f"{step}: {msg}", by)
    p.save()
    return {"step": "suggest", "message": msg}


def set_layer(p: Project, layer: int | str, by: str = "python", **changes) -> dict:
    """Steps 2-4: change one layer (keys of LayerSpec): name, color, levels {role: [levels]}, material,
    thickness, machine, pocket_depth, engrave_depth, tool, offset [right, up] in mm (or "dx,dy")."""
    l = p.layer(layer)
    _known(LayerSpec, changes, "layer")
    old_name = l.name
    for k, v in changes.items():
        if k == "levels":
            bad = set(v) - set(ROLES)
            if bad:
                raise WorkflowError(f"unknown roles {', '.join(sorted(bad))} (roles: {', '.join(ROLES)})")
            v = {r: sorted({int(x) for x in v[r]}) for r in ROLES if v.get(r)}
        elif k == "machine" and v:
            load_machine(v)  # unknown ids fail here
        elif k == "offset":
            l.offset = _offset(v)
            continue
        elif k == "drawn":
            raise WorkflowError("a layer is redrawn with import_layer and reverted with revert_layer")
        setattr(l, k, _cast(LayerSpec, k, v))
    if l.name != old_name:
        if not l.name.strip() or sum(o.name == l.name for o in p.layers) > 1:
            l.name = old_name
            raise WorkflowError(f"layer names must be unique and not empty: '{changes['name']}'")
        for mv in p.shapes.values():
            if mv.get("layer") == old_name:
                mv["layer"] = l.name
        for o in p.objects:
            if o.layer == old_name:
                o.layer = l.name
    _log(p, "layer", f"{old_name}: " + ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "layer", "message": f"layer {l.name} changed"}


def _offset(v) -> list[float]:
    try:
        vals = [float(x) for x in (re.split(r"[\s,]+", v.strip()) if isinstance(v, str) else v)]
    except (TypeError, ValueError):
        raise WorkflowError(f"offset: two numbers in mm, right and up, e.g. 0,5 (not {v!r})") from None
    if len(vals) != 2:
        raise WorkflowError(f"offset: two numbers in mm, right and up, e.g. 0,5 (not {v!r})")
    return vals


def add_layer(p: Project, name: str | None = None, by: str = "python") -> dict:
    """Step 2: a new, empty layer in front. Give it shapes with `assign` or level rules with `set_layer`."""
    l = LayerSpec(name or f"layer {len(p.layers) + 1}")
    p.layers.append(l)
    _unique_names(p.layers)
    _suggest_material(l)
    _suggest_process(l, get_trace(p))
    _log(p, "layer", f"added {l.name}", by)
    p.save()
    return {"step": "layer", "message": f"added layer {l.name}"}


def remove_layer(p: Project, layer: int | str, by: str = "python") -> dict:
    l = p.layer(layer)
    p.layers.remove(l)
    if l.drawn:
        (p.folder / l.drawn).unlink(missing_ok=True)
    for mv in p.shapes.values():
        if mv.get("layer") == l.name:
            mv["layer"] = None
    _log(p, "layer", f"removed {l.name}", by)
    p.save()
    return {"step": "layer", "message": f"removed layer {l.name}"}


def move_layer(p: Project, layer: int | str, to: int, by: str = "python") -> dict:
    """Step 2: change the stacking order (0 = back)."""
    l = p.layer(layer)
    p.layers.remove(l)
    to = max(0, min(int(to), len(p.layers)))
    p.layers.insert(to, l)
    _log(p, "layer", f"moved {l.name} to {to}", by)
    p.save()
    return {"step": "layer", "message": f"{l.name} is now layer {to} (0 = back)"}


def assign(p: Project, shapes: list[int], layer: int | str | None, role: str = "sheet", by: str = "python") -> dict:
    """Step 2: put single shapes on a layer with a role, whatever their level says. layer None leaves them out."""
    t = get_trace(p)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    if role not in ROLES:
        raise WorkflowError(f"unknown role '{role}' (roles: {', '.join(ROLES)})")
    name = p.layer(layer).name if layer is not None and layer != "" else None
    known = {s.id for s in t.shapes}
    ids = [int(s) for s in shapes]
    bad = [s for s in ids if s not in known]
    if bad:
        raise WorkflowError(f"no shapes {bad} in the trace (ids 0..{max(known, default=0)})")
    sig = trace_signature(p)
    if p.shapes_trace != sig:
        p.shapes, p.shapes_trace = {}, sig
    for s in ids:
        p.shapes[str(s)] = {"layer": name, "role": role}
    what = f"shapes {', '.join(map(str, ids))} -> " + (f"{name} as {role}" if name else "no layer")
    _log(p, "assign", what, by)
    p.save()
    return {"step": "assign", "message": what}


def reset_shapes(p: Project, shapes: list[int] | None = None, by: str = "python") -> dict:
    """Step 2: shapes follow their level again (all of them without `shapes`)."""
    if shapes is None:
        p.shapes = {}
    else:
        for s in shapes:
            p.shapes.pop(str(int(s)), None)
    what = "all shapes" if shapes is None else f"shapes {', '.join(map(str, shapes))}"
    _log(p, "assign", f"{what} follow their level again", by)
    p.save()
    return {"step": "assign", "message": f"{what} follow their level again"}


def layer_svg(p: Project, layer: int | str) -> str:
    """Step 2: the layer as made now (its offset applied) as an SVG to redraw in Inkscape: mm, the page is the
    picture with a margin; one stroke colour per role (red sheet, blue top level, green pocket, black engrave),
    the other layers grey for reference."""
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    l = p.layer(layer)
    layers = resolve(p, trace)
    r = next(x for x in layers if x.spec is l)
    frame = picture_frame(trace)
    items = [drawing.Drawn(role, f"{l.name}: {role}", r.base[role], ROLE_COLORS[role])
             for role in ROLES if not r.base[role].is_empty]
    ref = [(o.geom["sheet"], f"layer {o.spec.name}", False, None) for o in layers if o is not r]
    ref += [(g, f"object {o.id} (placed on top, not part of the drawing)", True, "#1f6feb") for o, g in r.objects]
    ref.append((frame.exterior, "the picture's frame", True, None))
    desc = (f"gcodile layer '{l.name}' of the image project '{p.name}'. Red = the sheet (cut out), blue = the top "
            f"level (stays at full height on a mill), green = pocket, black = engrave. Edit the paths of a colour, "
            f"delete them, or draw new ones with that stroke colour; outlines stay closed, a hole is a closed path "
            f"inside another. Save as SVG and load it in the app (2 Layers) or with `gcodile workflow import-layer`.")
    return drawing.page(drawing.frame_of([frame]), slug(l.name), f"{l.name} ({p.name})", desc, items, ref)


def export_layer(p: Project, layer: int | str, path: Path | str | None = None) -> Path:
    """Write layer_svg to a file; default out/layers/<layer>.svg."""
    text = layer_svg(p, layer)
    path = Path(path) if path else p.out / "layers" / f"{slug(p.layer(layer).name)}.svg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def import_layer(p: Project, layer: int | str, svg: str | bytes | Path, by: str = "python",
                 source: str | None = None) -> dict:
    """Step 2: a redrawn layer from an SVG (an exported one, edited). The drawing replaces the layer's shapes,
    with the move it was drawn with, so the offset goes back to 0; revert_layer() brings the shapes back."""
    if isinstance(svg, Path):
        source = source or svg.name
        svg = svg.read_bytes()
    if isinstance(svg, bytes):
        svg = svg.decode("utf-8", errors="replace")
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    l = p.layer(layer)
    frame = picture_frame(trace)
    geoms, notes = _parse_layer(svg, drawing.frame_of([frame]), l.name)
    outside = unary_union(list(geoms.values())).difference(frame.buffer(0.5)).area
    if outside > 1.0:
        notes.append(f"{outside:.0f} mm² of the drawing lie outside the picture's frame")
    if not l.drawn:
        taken = {o.drawn for o in p.layers}
        name, k = slug(l.name), 1
        while f"{OVERRIDES}/{name}.svg" in taken:
            k += 1
            name = f"{slug(l.name)}-{k}"
        l.drawn = f"{OVERRIDES}/{name}.svg"
    path = p.folder / l.drawn
    path.parent.mkdir(exist_ok=True)
    items = [drawing.Drawn(role, f"{l.name}: {role}", g, ROLE_COLORS[role]) for role, g in geoms.items() if not g.is_empty]
    path.write_text(drawing.page(drawing.frame_of([frame]), slug(l.name), f"{l.name} ({p.name}), redrawn",
                                 f"the redrawn layer '{l.name}' of '{p.name}' (from {source or 'an upload'}).", items,
                                 [(frame.exterior, "the picture's frame", True, None)]), encoding="utf-8")
    moved = any(l.offset)
    l.offset = [0.0, 0.0]
    _log(p, "redraw", f"{l.name} from {source or 'upload'} ({geoms['sheet'].area:.0f} mm²)", by)
    p.save()
    msg = f"{l.name}: the drawing replaces its shapes ({geoms['sheet'].area:.0f} mm² sheet)"
    if moved:
        msg += "; the move is part of the drawing now (offset 0)"
    return {"step": "redraw", "message": msg + "".join(f"; {n}" for n in notes), "notes": notes}


def revert_layer(p: Project, layer: int | str, by: str = "python") -> dict:
    """Step 2: the layer takes its shapes again; the drawing is deleted."""
    l = p.layer(layer)
    if not l.drawn:
        raise WorkflowError(f"layer {l.name} is not redrawn")
    (p.folder / l.drawn).unlink(missing_ok=True)
    l.drawn = ""
    _log(p, "revert", f"{l.name}: its shapes again", by)
    p.save()
    return {"step": "revert", "message": f"{l.name} takes its shapes again"}


def add_object(p: Project, source: str, layer: int | str, by: str = "python", **fields_) -> dict:
    """Step 2: place a motif (`shared/<name>`, `private/<name>`) or text (`text:<words>`) on a layer. Without x, y
    it goes to the middle of the picture; the other fields are those of ObjectSpec (sheet, face, scale, ...)."""
    l = p.layer(layer)
    trace = get_trace(p)
    base = source.split(":", 1)[1] if ":" in source else source.split("/")[-1]
    stem = slug(base)[:20] or "object"
    taken = {o.id for o in p.objects}
    oid, k = stem, 1
    while oid in taken:
        k += 1
        oid = f"{stem}-{k}"
    o = ObjectSpec(oid, source, l.name, x=trace.width / 2 if trace else 0.0, y=trace.height / 2 if trace else 0.0)
    _set_object_fields(o, fields_)
    object_geom(p, o)  # the source must exist
    p.objects.append(o)
    _log(p, "object", f"added {oid} ({source}) on {l.name}", by)
    p.save()
    return {"step": "object", "message": f"{oid} placed on {l.name}", "id": oid}


def _object(p: Project, oid: str) -> ObjectSpec:
    for o in p.objects:
        if o.id == oid:
            return o
    raise WorkflowError(f"no object '{oid}' (objects: {', '.join(o.id for o in p.objects) or 'none'})")


def _set_object_fields(o: ObjectSpec, changes: dict) -> None:
    _known(ObjectSpec, changes, "object")
    for k in ("id", "source", "shape"):
        if k in changes:
            raise WorkflowError(f"object: '{k}' cannot be changed (place a new object instead)")
    for k, v in changes.items():
        if k in ("x", "y", "scale", "rotate", "outline", "size"):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise WorkflowError(f"object {o.id}: {k} must be a number, not {v!r}") from None
        elif k == "mirror":
            v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
        elif k == "face":
            v = [x for x in (re.split(r"[\s,+]+", v) if isinstance(v, str) else v) if x]
            bad = [x for x in v if x not in FACE_EFFECTS]
            if bad:
                raise WorkflowError(f"object {o.id}: unknown face effects {bad} (face: {', '.join(FACE_EFFECTS)})")
            v = [x for x in FACE_EFFECTS if x in v]
        elif k == "sheet":
            v = "" if v in (None, "none") else str(v)
            if v not in SHEET_EFFECTS:
                raise WorkflowError(f"object {o.id}: sheet is add, cut or none (not {v!r})")
        setattr(o, k, v)
    if o.scale <= 0 or o.size <= 0 or o.outline <= 0:
        raise WorkflowError(f"object {o.id}: scale, size and outline must be above 0")
    if o.sheet == "cut" and o.face:
        raise WorkflowError(f"object {o.id}: a cut-out has no face to {' or '.join(o.face)}: choose add or none")
    if "top" in o.face and "pocket" in o.face:
        raise WorkflowError(f"object {o.id}: top level and pocket exclude each other")


def set_object(p: Project, oid: str, by: str = "python", **changes) -> dict:
    """Step 2: change a placed object: layer, x, y, scale, rotate, mirror, sheet (add, cut, none), face (top,
    pocket, engrave, outline: any that fit together), outline width, size (text), color."""
    o = _object(p, oid)
    if "layer" in changes:
        changes["layer"] = p.layer(changes["layer"]).name
    old = ObjectSpec(**{f.name: getattr(o, f.name) for f in fields(ObjectSpec)})
    try:
        _set_object_fields(o, changes)
    except WorkflowError:
        for f in fields(ObjectSpec):
            setattr(o, f.name, getattr(old, f.name))
        raise
    _log(p, "object", f"{oid}: " + ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "object", "message": f"{oid} changed"}


def remove_object(p: Project, oid: str, by: str = "python") -> dict:
    """Step 2: take an object away. One taken from a traced shape gives the shape back to its level."""
    o = _object(p, oid)
    p.objects.remove(o)
    if o.source.startswith(f"file:{OBJECTS}/"):
        (p.folder / o.source[5:]).unlink(missing_ok=True)
    if o.shape is not None and p.shapes.get(str(o.shape), {}).get("why", "").endswith(f"object {oid}"):
        del p.shapes[str(o.shape)]
    _log(p, "object", f"removed {oid}", by)
    p.save()
    return {"step": "object", "message": f"removed {oid}" + (f"; shape {o.shape} follows its level again"
                                                              if o.shape is not None else "")}


def detach_shape(p: Project, shape: int, by: str = "python") -> dict:
    """Step 2: take a traced shape out of its level and make it an object (to move, turn or scale it): a copy
    in objects/, placed where it was, on the layer and in the role it had."""
    t = get_trace(p)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    s_ = next((s for s in t.shapes if s.id == int(shape)), None)
    if s_ is None:
        raise WorkflowError(f"no shape {shape} in the trace")
    on = [(r, role) for r in resolve(p, t) for role, ids in r.ids.items() if s_.id in ids]
    if not on:
        raise WorkflowError(f"shape {shape} is on no layer: put it on one first")
    r, role = on[-1]
    x0, y0, x1, y1 = s_.geom.bounds
    stem, taken, k = f"shape-{s_.id}", {o.id for o in p.objects}, 1
    oid = stem
    while oid in taken:
        k += 1
        oid = f"{stem}-{k}"
    (p.folder / OBJECTS).mkdir(exist_ok=True)
    rel = f"{OBJECTS}/{oid}.svg"
    centred = affinity.translate(s_.geom, -(x0 + x1) / 2, -(y0 + y1) / 2)
    (p.folder / rel).write_text(drawing.page(drawing.frame_of([centred]), oid, f"shape {s_.id} of {p.name}",
                                             "a traced shape, placed as an object.",
                                             [drawing.Drawn(oid, oid, centred, "#000000")], []), encoding="utf-8")
    o = ObjectSpec(oid, f"file:{rel}", r.spec.name, x=(x0 + x1) / 2, y=(y0 + y1) / 2,
                   sheet="add" if role == "sheet" else "", face=[] if role == "sheet" else [role],
                   color=t.colors[s_.level] if role == "top" else "", shape=s_.id)
    sig = trace_signature(p)
    if p.shapes_trace != sig:
        p.shapes, p.shapes_trace = {}, sig
    p.shapes[str(s_.id)] = {"layer": None, "role": "sheet", "why": f"placed as object {oid}"}
    p.objects.append(o)
    _log(p, "object", f"shape {s_.id} -> object {oid} on {r.spec.name} ({role})", by)
    p.save()
    return {"step": "object", "message": f"shape {s_.id} is object {oid} now: move, turn or scale it", "id": oid}


def add_motif(library: str, name: str, svg: str | bytes, by: str = "python") -> dict:
    """Put an SVG into the shared (tools/motifs) or private (private/motifs) motif library."""
    try:
        mid = motifs.add(library, name, svg)
    except motifs.MotifError as e:
        raise WorkflowError(str(e)) from None
    return {"step": "motif", "message": f"motif {mid} added", "id": mid}


def set_settings(p: Project, mill: dict | None = None, laser: dict | None = None, by: str = "python") -> dict:
    """Step 4: project settings for the mill (cut tool, rpm, stepdown, feed, plunge, overcut, margin, round) and
    the laser (burn preview mode, beam, dpi, power, burn factor; min_gap; margin)."""
    for obj, cls, d in ((p.mill, MillSettings, mill or {}), (p.laser, LaserSettings, laser or {})):
        _known(cls, d, cls.__name__)
        for k, v in d.items():
            if cls is MillSettings and k == "rpm" and v not in (None, ""):
                try:
                    number = float(v)
                except (TypeError, ValueError):
                    raise WorkflowError("rpm must be a positive integer") from None
                if not math.isfinite(number) or number <= 0 or not number.is_integer():
                    raise WorkflowError("rpm must be a positive integer")
            setattr(obj, k, _cast(cls, k, v))
    changes = {**(mill or {}), **(laser or {})}
    _log(p, "settings", ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "settings", "message": "settings changed"}


def _cast(cls, key: str, v):
    """Values from JSON, forms or the command line into the field's type."""
    kind = {f.name: f.type for f in fields(cls)}[key]
    if v is None or v == "":
        return None if "None" in str(kind) else ("" if "str" in str(kind) else v)
    if "list[float]" in str(kind):
        if isinstance(v, str):
            v = [x for x in re.split(r"[\s,]+", v.strip()) if x]
        return sorted(float(x) for x in v)
    if "bool" in str(kind):
        return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
    if kind in ("float", "float | None"):
        return float(v)
    if kind in ("int", "int | None"):
        return int(v)
    return v


# ---------------------------------------------------------------- quick checks (no build)

def check(p: Project, trace: Trace | None = None, layers: list[Resolved] | None = None,
          made: list[Made] | None = None) -> tuple[list[Finding], list[list[Finding]]]:
    """Problems that show before anything is built: (for the project, per layer)."""
    trace = trace if trace is not None else get_trace(p)
    layers = layers if layers is not None else resolve(p, trace)
    made = made if made is not None else [make(p, r, trace) for r in layers]
    general: list[Finding] = []
    if trace is None:
        general.append(Finding("ERROR", "no image yet (step 1)"))
    elif not p.layers:
        general.append(Finding("ERROR", "no layers yet (step 2)"))
    if trace is not None:
        used = {i for r in layers for ids in r.ids.values() for i in ids} | {o.shape for o in p.objects}
        unused = [s.id for s in trace.shapes if s.id not in used]
        if unused:
            general.append(Finding("INFO", f"{len(unused)} shapes are on no layer: "
                                           + ", ".join(map(str, unused[:20])) + (" ..." if len(unused) > 20 else "")))
        if p.shapes and p.shapes_trace != trace_signature(p):
            general.append(Finding("WARNING", "the single shape moves belong to an older trace and are ignored"))
    names = {l.name for l in p.layers}
    for o in p.objects:
        if o.layer not in names:
            general.append(Finding("WARNING", f"object {o.id} is on layer '{o.layer}', which is gone: left out"))
    mats = load_materials()
    per = []
    for r, m in zip(layers, made):
        l, f = r.spec, list(m.findings)
        if r.machine is None:
            f.append(Finding("ERROR", f"no machine: '{l.machine}' is not in machines/" if l.machine else "no machine chosen"))
        if m.sheet.is_empty:
            f.append(Finding("ERROR", "no sheet: give the layer shapes as 'sheet'"))
        if l.drawn and not r.drawn:
            f.append(Finding("WARNING", f"its drawing {l.drawn} is missing: the layer takes its shapes"))
        elif r.drawn:
            f.append(Finding("INFO", f"redrawn ({l.drawn}): the drawing replaces the layer's shapes"))
        if any(l.offset):
            f.append(Finding("INFO", f"moved {l.offset[0]:g} mm right and {l.offset[1]:g} mm up within the picture"))
        f += _object_checks(p, r, trace)
        if l.material not in mats:
            f.append(Finding("WARNING", f"material '{l.material}' is not in tools/materials.toml"))
        elif not mats[l.material].in_stock(l.thickness):
            have = ", ".join(f"{t:g}" for t in mats[l.material].thicknesses)
            f.append(Finding("WARNING", f"{mats[l.material].title} {l.thickness:g} mm is not in stock (in stock: {have} mm)"))
        if l.thickness <= 0:
            f.append(Finding("ERROR", "thickness must be above 0 mm"))
        if not m.sheet.is_empty and r.machine is not None:
            minx, miny, maxx, maxy = m.sheet.bounds
            size = (maxx - minx, maxy - miny)
            area = r.machine.work_area[:2] if len(r.machine.work_area) >= 2 else None
            if r.kind == "mill":
                area = r.machine.mill.clamp_area[:2]
                size = (size[0] + 2 * p.mill.margin, size[1] + 2 * p.mill.margin)
            if area and not ((size[0] <= area[0] and size[1] <= area[1]) or (size[1] <= area[0] and size[0] <= area[1])):
                f.append(Finding("ERROR", f"{size[0]:.0f} x {size[1]:.0f} mm does not fit the {r.machine.id} "
                                          f"({area[0]:g} x {area[1]:g} mm)"))
        if r.kind == "mill":
            f += _mill_checks(p, r, m)
        per.append(f)
    return general, per


def _object_checks(p: Project, r: Resolved, trace: Trace | None) -> list[Finding]:
    """The layer's objects: can they be found, do they fit the frame, can the cutter make them."""
    f = []
    frame = picture_frame(trace)
    radius = None
    if r.kind == "mill":
        tools = load_tools(r.machine.mill.tools)
        radius = tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else None
    for o in (o for o in p.objects if o.layer == r.spec.name):
        try:
            g = object_geom(p, o)
        except WorkflowError as e:
            f.append(Finding("WARNING", f"{e}: left out"))
            continue
        out = g.difference(frame).area if frame is not None else 0.0
        if out > 1.0:
            f.append(Finding("INFO", f"object {o.id}: {out:.0f} mm² lie outside the picture's frame and are cut off"))
        if radius and (o.sheet or {"top", "pocket"} & set(o.face)):
            lost = g.difference(g.buffer(-radius).buffer(radius)).area
            if lost > max(2.0, 0.08 * g.area):
                f.append(Finding("WARNING", f"object {o.id}: {lost:.0f} mm² of it are narrower than the "
                                            f"{2 * radius:g} mm cutter: scale it up, or engrave it on a laser layer"))
        if radius and "outline" in o.face and o.outline < 2 * radius:
            f.append(Finding("WARNING", f"object {o.id}: a {o.outline:g} mm outline is narrower than the "
                                        f"{2 * radius:g} mm cutter: on the mill it is skipped (make it at least "
                                        f"{2 * radius:g} mm, or use a laser layer)"))
    return f


def _mill_checks(p: Project, r: Resolved, m: Made) -> list[Finding]:
    l, f = r.spec, []
    tools = load_tools(r.machine.mill.tools)
    preset_key = load_materials()[l.material].preset if l.material in load_materials() else l.material
    used = [(p.mill.cut_tool, "cut tool")]
    if l.tool and l.tool != p.mill.cut_tool and not (m.pocket.is_empty and m.engrave.is_empty):
        used.append((l.tool, "pocket tool"))
    for tid, what in used:
        if tid not in tools:
            f.append(Finding("ERROR", f"{what} '{tid}' is not in tools/{r.machine.mill.tools}.toml"))
            continue
        if not tools[tid].owned:
            f.append(Finding("WARNING", f"{what} {tid} is not owned"))
        if preset_key not in tools[tid].presets:
            f.append(Finding("ERROR", f"{what} {tid} has no preset for '{preset_key}'"))
            continue
        pre = tools[tid].presets[preset_key]
        for k, lim in (("feed", pre.feed), ("plunge", pre.plunge), ("stepdown", pre.stepdown)):
            if getattr(p.mill, k) > lim + 1e-9:
                f.append(Finding("WARNING", f"{k} {getattr(p.mill, k):g} is above the library for {tid} ({lim:g}): "
                                            f"only on the owner's explicit request"))
    if not m.pocket.is_empty and l.pocket_depth > l.thickness - 1.0:
        f.append(Finding("ERROR", f"pocket depth {l.pocket_depth:g} mm leaves less than 1 mm of the {l.thickness:g} mm sheet"))
    if not m.engrave.is_empty and l.engrave_depth > l.thickness - 1.0:
        f.append(Finding("ERROR", f"engrave depth {l.engrave_depth:g} mm leaves less than 1 mm of the sheet"))
    return f


# ---------------------------------------------------------------- build: simulate and export

def preview_layers(p: Project, layers: list[Resolved], made: list[Made]) -> list[Layer]:
    """Every layer as a stack Layer for the previews: its colour, two levels and engraving painted."""
    out = []
    for r, m in zip(layers, made):
        if m.sheet.is_empty:
            continue
        paint = [(g, c) for g, c in m.top if not g.is_empty]
        if not m.engrave.is_empty:
            paint.append((m.engrave, ENGRAVED))
        pockets = [Pocket(m.pocket, p.mill.cut_tool, r.spec.pocket_depth, label="pocket")] if not m.pocket.is_empty else []
        out.append(Layer(r.label, r.spec.thickness, m.sheet, r.spec.color, pockets=pockets, paint=paint,
                         material=r.spec.material))
    return out


def build(p: Project) -> dict:
    """Build everything into out/ and return the report (also written to out/report.json)."""
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no image yet (step 1)")
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    out = p.out
    out.mkdir(parents=True, exist_ok=True)
    for mid in machine_ids():
        shutil.rmtree(out / mid, ignore_errors=True)
    previews = preview_layers(p, layers, made)
    planes = [(l,) for l in previews]
    stack_png, picture = out / f"{p.slug}_stack.png", out / f"{p.slug}.svg"
    if planes:
        render_stack(p.name, planes, (0.0,), stack_png)
        write_picture_svg(planes, picture)
    depth, z = 0.0, {}
    for r, m in zip(layers, made):
        z[r.index] = depth
        depth += r.spec.thickness if not m.sheet.is_empty else 0.0

    report: dict = {"built_at": datetime.datetime.now().isoformat(timespec="seconds"), "state": _state_hash(p),
                    "previews": {"stack": _rel(p, stack_png), "picture": _rel(p, picture)} if planes else {},
                    "depth": depth, "layers": [], "machines": []}
    rows = {r.index: {"index": r.index, "name": r.spec.name, "label": r.label, "machine": r.spec.machine, "kind": r.kind,
                      "findings": per[i], "previews": [], "files": []} for i, r in enumerate(layers)}
    buildable = [(r, m) for r, m in zip(layers, made) if r.machine is not None and not m.sheet.is_empty]
    key = lambda rm: (rm[0].kind, rm[0].machine.id)
    started = []  # every machine's files are made in workers at the same time; then collected in order
    for (kind, mid), group in groupby(sorted(buildable, key=key), key=key):
        group = list(group)
        if kind == "mill":
            started.append(_build_mill(p, mid, group, rows, planes, stack_png, picture, depth, z))
        elif kind == "laser":
            started.append(_build_laser(p, mid, group, rows))
    report["machines"] = [finish() for finish in started]
    report["layers"] = [rows[i] for i in sorted(rows)]
    report["findings"] = general + [f for m in report["machines"] for f in m["findings"]]
    everything = report["findings"] + [f for row in report["layers"] for f in row["findings"]] \
        + [f for m in report["machines"] for ld in m["loads"] for f in ld["findings"]]
    report["errors"] = sum(f.level == "ERROR" for f in everything)
    report["warnings"] = sum(f.level == "WARNING" for f in everything)
    (out / "PROJECT.md").write_text(project_sheet(p, trace, layers, made, report), encoding="utf-8")
    report["project_md"] = _rel(p, out / "PROJECT.md")
    report = _jsonable(report)
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def _build_mill(p: Project, mid: str, group, rows, planes, stack_png: Path, picture: Path, depth: float, z):
    """Start the mill's layer jobs and sheet loads in workers; returns finish() -> the machine's report."""
    machine = load_machine(mid)
    tools = load_tools(machine.mill.tools)
    out = p.out / mid
    stack = Stack(p.name, machine, [], material="multiplex", cut_tool=p.mill.cut_tool, overcut=p.mill.overcut,
                  stepdown=p.mill.stepdown, feed=p.mill.feed, plunge=p.mill.plunge, rpm=p.mill.rpm, margin=p.mill.margin)
    parts, todo = [], []
    cut_r = tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else 2.0
    for r, m in group:
        row = rows[r.index]
        layer = Layer(slug(r.spec.name), r.spec.thickness, m.sheet, r.spec.color, material=r.spec.material,
                      paint=[(g, c) for g, c in m.top] + ([(m.engrave, ENGRAVED)] if not m.engrave.is_empty else []))
        tool = r.spec.tool or p.mill.cut_tool
        for g, depth_, label in ((m.pocket, r.spec.pocket_depth, "pocket"), (m.engrave, r.spec.engrave_depth, "engrave")):
            if g.is_empty:
                continue
            tr = tools[tool].radius if tool in tools else cut_r
            if g.buffer(-tr).is_empty:
                row["findings"].append(Finding("WARNING", f"the {label} is narrower than {tool} everywhere: skipped "
                                                          f"({g.area:.0f} mm²)"))
                continue
            layer.pockets.append(Pocket(g, tool, depth_, stepdown=p.mill.stepdown, feed=p.mill.feed,
                                        plunge=p.mill.plunge, rpm=p.mill.rpm, label=label))
        try:
            job, (dx, dy) = stack.layer_job(layer, r.number)
            for op in job.operations:
                job.tool(op.tool)  # every cutter known before the jobs leave for the workers
        except (ValueError, KeyError) as e:
            row["findings"].append(Finding("ERROR", f"cannot make the mill job: {e.args[0] if e.args else e}"))
            continue
        todo.append((r, layer, job, dx, dy))
        parts.append(Part(job.name, job.stock.material, layer.thickness, affinity.translate(layer.shape, dx, dy),
                          list(job.operations), job.tool(p.mill.cut_tool).diameter))
    plan = make_plan(p.name, machine, parts, tools, margin=p.mill.margin)
    from .parallel import start
    layer_builds = start([(t[2], out / t[2].name, True) for t in todo])
    load_builds = start([(ld.job, out / "sheets" / ld.job.name, False) for ld in plan.loads])
    return lambda: _finish_mill(p, machine, stack, plan, todo, layer_builds, load_builds, rows, planes, stack_png,
                                picture, depth, z, out)


def _finish_mill(p: Project, machine, stack, plan, todo, layer_builds, load_builds, rows, planes, stack_png, picture,
                 depth, z, out) -> dict:
    built = []
    for (r, layer, job, dx, dy), b in zip(todo, layer_builds.results()):
        row = rows[r.index]
        write_layer_svg(layer, job.stock, (dx, dy), out / job.name / f"{job.name}.svg")
        built.append((layer, b, z[r.index]))
        row["findings"] += [f for o in b.outputs for f in o.findings] + (b.milled.findings if b.milled else [])
        row["files"] += [_rel(p, o.nc) for o in b.outputs] + [_rel(p, out / job.name / "SETUP.md")]
        row["previews"] += ([{"path": _rel(p, b.milled.figure), "caption": "Milled result (simulated from the G-code): "
                                                                            "top view, red = not reached; 3D view"}]
                            if b.milled else [])
        row["previews"] += [{"path": _rel(p, o.preview), "caption": f"{o.nc.name}: toolpath and the stock after it"}
                            for o in b.outputs]
        row["minutes"] = b.minutes
        row["stock"] = [job.stock.size_x, job.stock.size_y, job.stock.thickness]
    for ld, b in zip(plan.loads, load_builds.results()):
        ld.built = b
    (out / "PLAN.md").write_text(plan_sheet(plan), encoding="utf-8")
    sb = StackBuild([pl for pl in planes], built, [], stack_png, picture, depth)
    pb = ProjectBuild(p.name, out, stack, plan, stack=sb)
    from .viewer import write_viewer
    pb.viewer = write_viewer(pb, out / "viewer.html")
    return mill_summary(lambda f: _rel(p, f), machine, plan, out, pb.viewer)


def mill_summary(rel, machine: Machine, plan, out: Path, viewer: Path | None) -> dict:
    """A mill's plan for the report: boards, sheet loads in order with files and findings, time. `out` holds
    PLAN.md and sheets/; `rel` turns a path into the one the report shows."""
    loads = []
    for ld in plan.loads:
        b = ld.built
        loads.append({"name": ld.job.name, "material": ld.group.label, "parts": [pl.part.name for pl in ld.sheet.placements],
                      "files": [rel(o.nc) for o in b.outputs] + [rel(out / "sheets" / ld.job.name / "SETUP.md")],
                      "tools": [o.tool.id for o in b.outputs], "minutes": b.minutes,
                      "preview": rel(b.milled.figure) if b.milled else None,
                      "findings": [f for o in b.outputs for f in o.findings] + (b.milled.findings if b.milled else [])})
    return {"machine": machine.id, "title": machine.title, "kind": "mill", "plan": rel(out / "PLAN.md"),
            "viewer": rel(viewer) if viewer else None, "loads": loads, "findings": plan.findings,
            "boards": [{"material": g.label, "count": len(g.sheets), "board": list(g.board), "blank": list(g.blank),
                        "in_stock": bool(g.info and g.info.in_stock(g.thickness))} for g in plan.groups],
            "minutes": plan.minutes, "tool_changes": plan.tool_changes, "files": len(plan.files)}


def _build_laser(p: Project, mid: str, group, rows):
    """Start the laser's layer files and sheet loads in workers; returns finish() -> the machine's report."""
    from .laser import BurnSettings, LaserJob, Limits, build_laser, plan_laser
    from .laser.build import sheet_size
    from .parallel import call
    machine = load_machine(mid)
    out = p.out / mid
    s = p.laser
    burn = BurnSettings(mode=s.mode, beam=s.beam, dpi=s.dpi, max_power=s.power, burn=s.burn)
    limits = Limits(spot=s.beam, min_gap=s.min_gap)
    parts, engr, jobs = [], {}, []
    for r, m in group:
        (w, h), (dx, dy) = sheet_size(m.sheet, s.margin)
        move = lambda g: affinity.translate(g, dx, dy)
        jobs.append((r, LaserJob(r.label, machine, (w, h), r.spec.material, r.spec.thickness, move(m.sheet),
                                 move(m.engrave), notes=[f"Layer {r.number} of '{p.name}' on its own piece; the nested "
                                                         f"sheets are in ../sheets/."]), w, h))
        parts.append(Part(r.label, r.spec.material, r.spec.thickness, move(m.sheet), [], s.beam))
        engr[r.label] = move(m.engrave)
    plan = plan_laser(p.name, machine, parts, engr, margin=s.margin)
    layer_builds = call([(build_laser, (job, out / r.label, burn, limits), {}) for r, job, _, _ in jobs])
    load_builds = call([(build_laser, (ld.job, out / "sheets" / ld.job.name, burn, limits), {}) for ld in plan.loads])
    return lambda: _finish_laser(p, machine, plan, jobs, layer_builds, load_builds, rows, out)


def _finish_laser(p: Project, machine, plan, jobs, layer_builds, load_builds, rows, out) -> dict:
    from .laser.build import laser_plan_sheet
    for (r, job, w, h), b in zip(jobs, layer_builds.results()):
        row = rows[r.index]
        row["findings"] += b.findings
        row["files"] += [_rel(p, b.svg), _rel(p, out / r.label / "SETUP.md")]
        row["previews"].append({"path": _rel(p, b.burn), "caption": "Burn preview (simulated): engraving burnt in, "
                                                                    "dark lines = cuts, grey = cut away"})
        row["cut_length"], row["engrave_area"] = b.cut_length, b.engrave_area
        row["stock"] = [w, h, r.spec.thickness]
    loads = []
    for ld, b in zip(plan.loads, load_builds.results()):
        ld.built = b
        loads.append({"name": ld.job.name, "material": ld.group.label, "parts": [pl.part.name for pl in ld.sheet.placements],
                      "files": [_rel(p, ld.built.svg), _rel(p, ld.built.svg.parent / "SETUP.md")], "tools": [],
                      "cut_length": ld.built.cut_length, "engrave_area": ld.built.engrave_area,
                      "preview": _rel(p, ld.built.burn), "findings": ld.built.findings})
    (out / "PLAN.md").write_text(laser_plan_sheet(plan), encoding="utf-8")
    return {"machine": machine.id, "title": machine.title, "kind": "laser", "plan": _rel(p, out / "PLAN.md"), "viewer": None,
            "loads": loads, "findings": plan.findings,
            "boards": [{"material": g.label, "count": len(g.sheets), "board": list(g.board), "blank": list(g.blank),
                        "in_stock": bool(g.info and g.info.in_stock(g.thickness))} for g in plan.groups],
            "cut_length": sum(ld["cut_length"] for ld in loads), "files": len(loads)}


def simulate(p: Project, by: str = "python") -> dict:
    """Step 5: build every machine file, then check and simulate what was written: milled result per mill
    layer and sheet, burn preview per laser layer and sheet, stacked front and exploded view, nesting and
    plans. Returns the report (also in out/report.json). A build is no decision: project.json stays as it is."""
    report = build(p)
    msg = f"{report['errors']} errors, {report['warnings']} warnings"
    return {"step": "simulate", "message": msg, "report": report}


def export(p: Project, by: str = "python") -> dict:
    """Step 6: the machine files, setup sheets and plans (built again if the project changed since), and a
    zip of them for the workshop computer."""
    report = last_report(p)
    if report is None or report.get("stale"):
        report = build(p)
    zpath = p.out / f"{p.slug}-files.zip"
    skip = {zpath.name, "report.json", "trace.png"}
    files = [f for f in sorted(p.out.rglob("*")) if f.is_file() and f.name not in skip]
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.relative_to(p.out).as_posix())
    msg = (f"{report['errors']} errors: DO NOT RUN, see PROJECT.md" if report["errors"] else
           f"{len(files)} files, {report['warnings']} warnings") + f"; zip: {_rel(p, zpath)}"
    return {"step": "export", "message": msg, "report": report, "zip": _rel(p, zpath),
            "files": [_rel(p, f) for f in files]}


def last_report(p: Project) -> dict | None:
    path = p.out / "report.json"
    if not path.exists():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    report["stale"] = report.get("state") != _state_hash(p)
    return report


def _state_hash(p: Project) -> str:
    d = asdict(p)
    for k in ("folder", "history", "name"):
        d.pop(k)
    h = hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode())
    img = image_path(p)
    if img is not None and img.exists():
        h.update(img.read_bytes())
    for l in p.layers:
        if l.drawn and (p.folder / l.drawn).is_file():
            h.update((p.folder / l.drawn).read_bytes())
    for o in p.objects:
        if o.source.startswith("file:") and (p.folder / o.source[5:]).is_file():
            h.update((p.folder / o.source[5:]).read_bytes())
    return h.hexdigest()[:12]


def _rel(p: Project, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return Path(path).relative_to(p.folder).as_posix()
    except ValueError:
        return str(path)


def _jsonable(o):
    if isinstance(o, Finding):
        return {"level": o.level, "text": o.text}
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, float):
        return round(o, 3)
    return o


def project_sheet(p: Project, trace: Trace, layers: list[Resolved], made: list[Made], report: dict) -> str:
    """PROJECT.md: the layers back to front, what each machine makes, material, files and findings."""
    errors, warnings = report["errors"], report["warnings"]
    status = ("DO NOT RUN - see the errors below" if errors else f"no errors, {warnings} warnings - read them first"
              if warnings else "all checks passed")
    lines = [f"# Project: {p.name}", "",
             "_Generated by the workflow from `project.json` - do not edit by hand. Change the project in the app "
             "(`gcodile app`) or with `gcodile workflow`, then build again._", "",
             f"**Status:** {status}", "",
             f"Picture {trace.width:g} x {trace.height:.0f} mm from `{p.image}`, {len(layers)} layers, "
             f"{report['depth']:g} mm deep. Front and exploded view: `out/{p.slug}_stack.png`; the picture in colour: "
             f"`out/{p.slug}.svg`. Paths are relative to the project folder.", "",
             "## Layers, back to front", "",
             "| # | Layer | Machine | Material | Process | Files |", "|---|---|---|---|---|---|"]
    for r, m, row in zip(layers, made, report["layers"]):
        files = ", ".join(f"`{f}`" for f in row["files"] if not f.endswith("SETUP.md")) or "-"
        lines.append(f"| {r.number} | {r.spec.name} | {r.spec.machine or '-'} | {r.spec.material} {r.spec.thickness:g} mm "
                     f"| {describe(p, r, m)} | {files} |")
    lines += ["", "## Machines, sheet loads in order", ""]
    for mc in report["machines"]:
        lines.append(f"### {mc['title']} (`{mc['machine']}`)")
        lines.append("")
        lines.append(f"Plan: `{mc['plan']}`" + (f", all of it with pictures: `{mc['viewer']}`" if mc["viewer"] else ""))
        lines.append("")
        for b in mc["boards"]:
            lines.append(f"- {b['count']} x {b['material']} board {b['board'][0]:g} x {b['board'][1]:g} mm"
                         + ("" if b["in_stock"] else " (**not in stock**)"))
        for ld in mc["loads"]:
            extra = (f", {minutes(ld['minutes'])} milling (ESTIMATE)" if mc["kind"] == "mill"
                     else f", cut {ld['cut_length']:.0f} mm, engrave {ld['engrave_area']:.0f} mm²")
            lines.append(f"- Load `{ld['name']}` ({ld['material']}): {', '.join(ld['parts'])}{extra}; files "
                         + ", ".join(f"`{f}`" for f in ld["files"]))
        lines.append("")
    found = [("project", f) for f in report["findings"]] + [(row["name"], f) for row in report["layers"]
                                                            for f in row["findings"]]
    loud = [(w, f) for w, f in found if f.level != "INFO"]
    lines += ["## Findings", ""] + ([f"- {w}: {f}" for w, f in loud] or ["- no errors or warnings"])
    lines += ["", "## Assembly", "",
              "1. Make every sheet load as its SETUP.md says (each machine's PLAN.md lists them in order). Every new "
              "file runs as an air cut or frame first.",
              "2. Break out the tabs and sand the edges. Finish (paint, stain, oil) each layer before gluing; the "
              "colours in the previews come from the image.",
              "3. Glue the layers back to front, each on the one behind it, outlines aligned as in the front view.", ""]
    return "\n".join(lines)


def describe(p: Project, r: Resolved, m: Made) -> str:
    """What the layer gets on its machine, in a few words."""
    if m.sheet.is_empty:
        return "nothing: no sheet"
    parts = polygons(m.sheet)
    holes = sum(len(q.interiors) for q in parts)
    cut = f"cut out: {len(parts)} part{'s' if len(parts) != 1 else ''}" + (f", {holes} holes" if holes else "")
    if r.kind == "laser":
        return cut + (f"; engrave {m.engrave.area:.0f} mm²" if not m.engrave.is_empty else "")
    if r.kind == "mill":
        bits = [cut.replace("cut out", "profile")]
        if not m.pocket.is_empty:
            bits.append(f"pocket {m.pocket.area:.0f} mm² {r.spec.pocket_depth:g} mm deep"
                        + (" (two levels)" if r.ids["top"] else ""))
        if not m.engrave.is_empty:
            bits.append(f"engrave {m.engrave.area:.0f} mm² {r.spec.engrave_depth:g} mm deep")
        return "; ".join(bits)
    return cut


# ---------------------------------------------------------------- views for the app and the command line

def library() -> dict:
    machines = []
    for mid in machine_ids():
        m = load_machine(mid)
        machines.append({"id": mid, "title": m.title, "kind": m.kind, "work_area": list(m.work_area),
                         "tools": m.mill.tools if m.mill else None})
    tools = {}
    for lib in sorted({m["tools"] for m in machines if m["tools"]}):
        tools.update({t.id: {"id": t.id, "diameter": t.diameter, "type": t.type, "owned": t.owned,
                             "presets": {k: asdict(v) for k, v in t.presets.items()}} for t in load_tools(lib).values()})
    mats = [{"id": m.id, "title": m.title, "preset": m.preset, "thicknesses": list(m.thicknesses), "sheet": list(m.sheet),
             "verify": m.verify, "color": m.color} for m in load_materials().values()]
    return {"machines": machines, "tools": list(tools.values()), "materials": mats, "roles": list(ROLES)}


def view(p: Project) -> dict:
    """Everything the app shows for a project: state, shapes, resolved layers, quick checks, suggestions,
    previews as SVG path data (picture coordinates, Y up) and the last build report."""
    trace = get_trace(p)
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    on = {}
    for r in layers:
        for role, ids in r.ids.items():
            for i in ids:
                on.setdefault(i, []).append([r.index, role])
    state = asdict(p)
    del state["folder"]
    state["history"] = state["history"][-30:]
    zpath = p.out / f"{p.slug}-files.zip"  # from the last export, if nothing was built after it
    moves = p.shapes if p.shapes_trace == trace_signature(p) else {}
    return _jsonable({
        "folder": _project_ref(p.folder),
        "state": state,
        "image": p.image,
        "trace": None if trace is None else {
            "width": trace.width, "height": trace.height, "thresholds": trace.thresholds, "colors": trace.colors,
            "levels": trace.levels},
        "shapes": [] if trace is None else [
            {"id": s.id, "level": s.level, "area": round(s.area, 1), "d": path_d(s.geom), "on": on.get(s.id, []),
             "moved": moves[str(s.id)].get("why", "moved by hand") if str(s.id) in moves else None}
            for s in trace.shapes],
        "layers": [{"index": r.index, "name": r.spec.name, "label": r.label, "kind": r.kind, "ids": r.ids,
                    "describe": describe(p, r, m), "findings": f, "drawn": r.drawn, "offset": r.spec.offset,
                    "size": _size(m.sheet), "sheet": path_d(m.sheet), "pocket": path_d(m.pocket),
                    "engrave": path_d(m.engrave), "top": [[path_d(g), c] for g, c in m.top]}
                   for r, m, f in zip(layers, made, per)],
        "findings": general,
        "objects": [_object_view(p, o) for o in p.objects],
        "motifs": [{k: v for k, v in m.items() if k != "geom"} | ({"d": path_d(m["geom"])} if "geom" in m else {})
                   for m in motifs.listing()],
        "effects": {"sheet": list(SHEET_EFFECTS), "face": list(FACE_EFFECTS)},
        "suggestions": suggestions(p, trace),
        "library": library(),
        "report": last_report(p),
        "zip": _rel(p, zpath) if zpath.exists() and (p.out / "report.json").exists()
        and zpath.stat().st_mtime >= (p.out / "report.json").stat().st_mtime else None,
    })


def _object_view(p: Project, o: ObjectSpec) -> dict:
    v = asdict(o)
    try:
        g = object_geom(p, o)
        v.update(d=path_d(g), dims=_size(g), error=None)
    except WorkflowError as e:
        v.update(d="", dims=[0, 0], error=str(e))
    return v


def _size(g: BaseGeometry) -> list[float]:
    if g.is_empty:
        return [0, 0]
    minx, miny, maxx, maxy = g.bounds
    return [round(maxx - minx, 1), round(maxy - miny, 1)]


def path_d(g: BaseGeometry, tol: float = 0.05) -> str:
    """SVG path data of polygons in picture coordinates (draw it with transform scale(1,-1))."""
    out = []
    for poly in polygons(g):
        poly = poly.simplify(tol)
        for ring in (poly.exterior, *poly.interiors):
            out.append("M" + " ".join(f"{x:.2f},{y:.2f}" for x, y in ring.coords[:-1]) + "Z")
    return "".join(out)


def _project_ref(folder: Path) -> str:
    try:
        return folder.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(folder)


def _kind_of(state: Path) -> str:
    try:
        return json.loads(state.read_text(encoding="utf-8")).get("kind") or "image"
    except (ValueError, OSError, AttributeError):
        return "image"


def projects(root: Path = ROOT) -> list[dict]:
    """Image (workflow) projects under projects/ and private/."""
    out = []
    for where in ROOTS:
        for state in sorted((root / where).glob(f"*/{STATE}")):
            # a job.py makes it a code project (gcodile.code); "kind": "plate" a plate project (gcodile.plate)
            if not (state.parent / "job.py").exists() and _kind_of(state) != "plate":
                out.append({"folder": f"{where}/{state.parent.name}", "name": state.parent.name,
                            "private": where == "private", "kind": "image"})
    return out


def summary(p: Project) -> str:
    """The project as text: for the command line and for an agent to read."""
    trace = get_trace(p)
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    lines = [f"Project {p.name} ({_project_ref(p.folder)})"]
    if trace is None:
        lines.append("  1 image: none yet")
    else:
        lines.append(f"  1 image {p.image}: {trace.width:g} x {trace.height:.0f} mm, {trace.levels} levels "
                     f"(thresholds {', '.join(f'{t:.2f}' for t in trace.thresholds)}"
                     f"{'' if p.trace.thresholds else ', automatic'}), {len(trace.shapes)} shapes; preview out/trace.png")
        for lv in range(0 if p.trace.board else 1, trace.levels + 1):
            ids = [s.id for s in trace.shapes if s.level == lv]
            lines.append(f"      level {lv} ({trace.colors[lv]}): shapes {', '.join(map(str, ids)) or '-'}")
    lines.append(f"  2-4 layers, back to front ({len(layers)}):")
    for r, m, f in zip(layers, made, per):
        roles = "; ".join(f"{role} {', '.join(map(str, ids))}" for role, ids in r.ids.items() if ids) or "no shapes"
        lines.append(f"    {r.index}: {r.spec.name} - {r.spec.machine or 'no machine'} ({r.kind or '?'}), "
                     f"{r.spec.material} {r.spec.thickness:g} mm, levels {r.spec.levels}")
        lines.append(f"       shapes: {roles}")
        lines.append(f"       makes: {describe(p, r, m)}")
        if r.drawn or any(r.spec.offset):
            lines.append("       " + "; ".join(([f"REDRAWN ({r.spec.drawn})"] if r.drawn else [])
                                               + ([f"moved {r.spec.offset[0]:g} mm right, {r.spec.offset[1]:g} mm up"]
                                                  if any(r.spec.offset) else [])))
        lines += [f"       {x}" for x in f if x.level != "INFO"]
    if p.shapes and p.shapes_trace == trace_signature(p):
        lines.append("  shape moves: " + ", ".join(f"{k} -> {v.get('layer') or 'none'}"
                                                   + (f" ({v.get('role')})" if v.get("layer") else "")
                                                   for k, v in p.shapes.items()))
    if p.objects:
        lines.append("  objects (placed on the layers):")
        for o in p.objects:
            face = "+".join(o.face)
            what = " + ".join(x for x in ((o.sheet or "") and f"sheet {o.sheet}", face and f"face {face}") if x)
            lines.append(f"    {o.id}: {o.source} on {o.layer} at x {o.x:g}, y {o.y:g} mm, scale {o.scale:g}, "
                         f"turned {o.rotate:g} deg{', mirrored' if o.mirror else ''}: {what or 'no effect'}")
    lines += [f"  {x}" for x in general]
    rep = last_report(p)
    if rep:
        lines.append(f"  5-6 last build {rep['built_at']}: {rep['errors']} errors, {rep['warnings']} warnings"
                     + (" (OUTDATED: the project changed since)" if rep["stale"] else "") + f"; {rep['project_md']}")
    else:
        lines.append("  5-6 not built yet: `gcodile workflow simulate`")
    return "\n".join(lines)
