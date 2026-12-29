"""Plates: icons, letters and simple shapes on one stock plate, one operation per colour (like LightBurn's layers).

The operation layer for plate projects, as gcodile.workflow is for image projects: the web app's workbench
(`gcodile app`), the command line (`gcodile plate ...`) and Python call the same functions on the same
`project.json` (with `"kind": "plate"`).

  stock     width x length (mm), material and thickness from gcodile/data/tools/materials.toml, and the measured thickness:
            through cuts go `measured + overcut` deep (the nominal thickness while nothing is measured)
  colours   the plate's colour table: each colour is one operation with its depth, for the whole plate. An object
            (or a part of it) gets another operation by getting another colour.
  objects   motifs, icons, imported SVGs, text and shapes placed on the plate: centre x, y on the stock (X0 Y0 =
            front-left corner, Y up), scale, turn, mirror, and a colour. An SVG with several colours keeps them
            apart: each of its colours goes to a plate colour (`parts`), so one import can be pocket, groove and
            cut at once. Text has a font by purpose: sans, stencil (for cutting through) or stroke (single lines,
            traced with the cutter centre)

Operations (OPS): pocket, top level (the area around is pocketed), groove along the outline, hole, cut out with
tabs, and off (a guide that is not made). Shapes of the cut-out colour combine even-odd, as in an SVG: a circle
inside the outline is a hole. The mill job runs, per tool, pockets shallow to deep, the top levels, grooves,
holes, and the outline last, so the plate stays whole until the end. The other tools' files come first.

Laser colours (engrave an area, engrave a line, cut) go to a LightBurn SVG instead, one LightBurn layer per
colour (`Colour.layer`); power and speed stay in LightBurn. The laser settings say which runs first. Mill first
(the default): the mill also cuts two shallow marks A and B into the waste, and LightBurn's Print and Cut
aligns the laser job on them. Laser first (only on a board with a squared edge): the laser burns the marks, and
the mill takes its zero from mark A.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, cast

import numpy as np
from shapely import affinity
from shapely.geometry import GeometryCollection, LineString, MultiLineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points, unary_union

from . import motifs, settings
from .config import ROOT, Stock, load_machine, load_materials, load_tools, machine_ids
from .formats.svg import read_svg
from .job import Job, build_job, resolved
from .laser.build import render_burn
from .laser.burn import BurnSettings
from .laser.check import Limits, check_svg
from .laser.layers import PALETTE, TOOL_LAYERS, write_layers
from .laser.layers import lines as line_parts
from .ops import DIRECTIONS, Pocket, Profile, Tabs, Trace
from .problems import Finding
from .raster import polygons
from .workflow import (
    OBJECTS,
    ROOTS,
    STATE,
    VERSION,
    WorkflowError,
    _dump,
    _jsonable,
    _known,
    check_version,
    path_d,
    slug,
)

KIND = "plate"
OPS = {  # operation -> machine kind, label, depth ("depth": set per colour, "through": computed, None: none)
    "mill-pocket": ("mill", "Pocket", "depth"),
    "mill-raise": ("mill", "Top level (pocket around)", "depth"),
    "mill-groove": ("mill", "Engrave line (groove)", "depth"),
    "mill-hole": ("mill", "Cut inside (hole)", "through"),
    "mill-cut": ("mill", "Cut out, tabs", "through"),
    "laser-fill": ("laser", "Laser: engrave area (Fill)", None),
    "laser-line": ("laser", "Laser: engrave line (Line)", None),
    "laser-cut": ("laser", "Laser: cut through", None),
    "off": ("", "Off (guide only)", None),
}
MODE = {"laser-fill": "fill", "laser-line": "line", "laser-cut": "cut"}  # LightBurn's layer mode per operation
DEFAULT_LAYER = {"fill": "00", "line": "01", "cut": "02"}
ORDERS = ("mill-first", "laser-first")
MODES = ("plate", "layers")         # one plate, or a layered piece: several sheets back to front (gcodile.plate_layers)
ORDER = ("mill-pocket", "mill-raise", "mill-groove", "mill-hole", "mill-cut")  # within one tool's file
DEPTHS = (0.5, 1.0, 2.0, 4.0)       # the quick depth buttons, mm
SHAPES = ("rect", "circle", "ellipse", "hexagon", "slot")
AREA_OPS = ("mill-pocket", "mill-raise", "mill-cut", "mill-hole")  # where details narrower than the cutter are lost
LINE_OPS = ("mill-pocket", "mill-groove", "laser-line")  # what single-stroke letters can be: a line along the strokes
MIN_FLOOR = 1.0                     # mm of material a pocket must leave under it
FINE_AREA, FINE_SHARE = 2.0, 0.08   # an object is too fine when this much of it (mm², share) is lost to the cutter
LASER_LINE = 0.2                    # mm, how wide a burnt line is drawn (ESTIMATE)
MARK_LAYER = "09"                   # the LightBurn layer the laser burns its alignment marks on (laser first)
MARK_ARM = 3.0                      # mm, half a crosshair arm: the marks' drawing and the laser's (ESTIMATE)
MARK_RING = 2.0                     # mm, radius of the ring round a burnt mark (ESTIMATE)
MARK_DEPTH = 0.6                    # mm, how deep the mill's mark dimples go (ESTIMATE: visible, gone with the waste)
MARK_APART = 50.0                   # mm: marks closer than this align the rotation poorly
DEFAULT_COLOURS: list[dict[str, Any]] = [
    {"id": "C01", "rgb": "#e53935", "name": "outline", "op": "mill-cut", "depth": None},
    {"id": "C02", "rgb": "#00897b", "name": "deep", "op": "mill-pocket", "depth": 4.0},
    {"id": "C03", "rgb": "#43a047", "name": "letters", "op": "mill-pocket", "depth": 2.0},
    {"id": "C04", "rgb": "#1e63d6", "name": "line", "op": "mill-groove", "depth": 1.0},
    {"id": "C05", "rgb": "#fb8c00", "name": "raised", "op": "mill-raise", "depth": 2.0},
    {"id": "C06", "rgb": "#9e9e9e", "name": "guide", "op": "off", "depth": None},
]


# ---------------------------------------------------------------- state

@dataclass
class PlateStock:
    width: float = 300.0                # mm, X
    length: float = 200.0               # mm, Y
    material: str = "multiplex"         # gcodile/data/tools/materials.toml
    thickness: float = 8.0              # mm, nominal
    measured: float | None = None       # mm, measured on the board: through cuts follow it


@dataclass
class Colour:
    id: str
    rgb: str
    name: str = ""
    op: str = "mill-pocket"
    depth: float | None = 2.0           # mm, for the "depth" operations
    tool: str = ""                      # "" = the plate's cutter
    output: bool = True                 # False: not made this time (kept in the design)
    layer: str = ""                     # laser colours: the LightBurn layer ("" = 00 fill, 01 line, 02 cut)


@dataclass
class PlateObject:
    id: str
    source: str                         # shape:<kind>, text:<words>, file:objects/<name>.svg or a motif id
    colour: str = "C01"
    x: float = 0.0                      # mm, centre on the stock
    y: float = 0.0
    scale: float = 1.0
    rotate: float = 0.0                 # degrees, counter-clockwise
    mirror: bool = False
    size: float = 20.0                  # mm, cap height of text
    width: float = 40.0                 # mm, of a shape (circle, hexagon: across)
    height: float = 40.0
    radius: float = 0.0                 # mm, rounded corners of a rect
    font: str = "sans"                  # text: sans, stencil or stroke (motifs.FONTS)
    parts: dict = field(default_factory=dict)  # an SVG's other colours (#rrggbb) -> plate colour; the rest: colour
    layer: str = ""                     # layered mode: the layer it is on ("" = the first)


@dataclass
class PlateMill:
    cut_tool: str = "flat-4mm-2f"
    stepdown: float | None = None       # None: the tool's preset for the material
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    direction: str = "conventional"     # how the walls that stay are cut: conventional | climb (ops.DIRECTIONS)
    overcut: float = 0.8                # mm into the spoilboard on through cuts
    tab_spacing: float = 150.0          # mm of outline per holding tab (at least 2)
    air_frame: bool = False             # every mill file traces its outer bound at Z3 first, then waits 3 s


@dataclass
class PlateLaser:
    machine: str = ""                   # a laser profile ("" = the first that takes LightBurn files)
    order: str = "mill-first"           # ORDERS: which machine works the board first
    squared: bool = False               # the board has a squared edge to place it by (laser first needs it)
    marks: bool = True                  # alignment marks A and B in the waste (when both machines work the plate)


@dataclass
class PlateLayer:
    """One sheet of a layered piece (`Plate.mode = "layers"`): the objects on it make it as on a plate of its own."""
    id: str
    name: str                           # unique, a folder name: the layer's files go to out/NN-<name>/
    thickness: float = 6.0              # mm, nominal
    measured: float | None = None       # mm, measured on the sheet: through cuts follow it
    material: str = ""                  # "" = the plate's
    laser: bool = False                 # cut and engraved on the laser instead of milled
    beside: bool = False                # in the same plane as the layer before it (a disc in its frame)
    motion: dict = field(default_factory=dict)  # {} or {"kind": rotary | linear | pintrack, ...} (gcodile.plate_layers)


@dataclass
class Plate:
    folder: Path
    name: str
    kind: str = KIND
    mode: str = "plate"                 # MODES: one plate, or layers stacked back to front
    machine: str = "shapeoko-3-xxl"
    stock: PlateStock = field(default_factory=PlateStock)
    colours: list[Colour] = field(default_factory=lambda: [Colour(**c) for c in DEFAULT_COLOURS])
    objects: list[PlateObject] = field(default_factory=list)
    mill: PlateMill = field(default_factory=PlateMill)
    laser: PlateLaser = field(default_factory=PlateLaser)
    layers: list[PlateLayer] = field(default_factory=list)  # back to front (layered mode)
    history: list[dict] = field(default_factory=list)

    @property
    def out(self) -> Path:
        return self.folder / "out"

    @property
    def slug(self) -> str:
        return slug(self.name)

    @property
    def thickness(self) -> float:
        """What the board is: measured, or the nominal thickness while nothing is measured."""
        return self.stock.measured or self.stock.thickness

    @property
    def through(self) -> float:
        return round(self.thickness + self.mill.overcut, 3)

    def colour(self, cid: str) -> Colour:
        for c in self.colours:
            if c.id == cid:
                return c
        raise WorkflowError(f"no colour {cid} (colours: {', '.join(c.id for c in self.colours)})")

    def object(self, oid: str) -> PlateObject:
        for o in self.objects:
            if o.id == oid:
                return o
        raise WorkflowError(f"no object {oid!r} (objects: {', '.join(o.id for o in self.objects) or 'none'})")

    def depth(self, c: Colour) -> float | None:
        kind = OPS[c.op][2]
        return self.through if kind == "through" else c.depth if kind == "depth" else None

    def save(self) -> Path:
        data = asdict(self)
        del data["folder"]
        data = {"kind": KIND, "version": VERSION, **{k: v for k, v in data.items() if k != "kind"}}
        data["history"] = data["history"][-200:]
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / STATE).write_text(_dump(data) + "\n", encoding="utf-8")
        return self.folder / STATE


def is_plate(folder: Path | str) -> bool:
    path = Path(folder) / STATE
    if not path.is_file() or (Path(folder) / "job.py").exists():
        return False
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("kind") == KIND
    except (ValueError, AttributeError):
        return False


def load(folder: Path | str) -> Plate:
    folder = Path(folder)
    path = folder / STATE
    if not is_plate(folder):
        raise WorkflowError(f"{folder} is not a plate project: start one with `gcodile plate new {folder}`")
    d = json.loads(path.read_text(encoding="utf-8"))
    check_version(d, path)
    _known(Plate, d, STATE, skip={"folder"})

    def make(cls, v, where):
        _known(cls, v, where)
        return cls(**v)
    return Plate(folder=folder, name=d.get("name") or folder.name, mode=d.get("mode", Plate.mode),
                 machine=d.get("machine", Plate.machine),
                 stock=make(PlateStock, d.get("stock", {}), "stock"),
                 colours=[make(Colour, c, f"colours[{i}]") for i, c in enumerate(d.get("colours", []))],
                 objects=[make(PlateObject, o, f"objects[{i}]") for i, o in enumerate(d.get("objects", []))],
                 mill=make(PlateMill, d.get("mill", {}), "mill"), laser=make(PlateLaser, d.get("laser", {}), "laser"),
                 layers=[make(PlateLayer, ly, f"layers[{i}]") for i, ly in enumerate(d.get("layers", []))],
                 history=d.get("history", []))


def create(folder: Path | str, name: str | None = None, machine: str | None = None, width: float | None = None,
           length: float | None = None, material: str | None = None, thickness: float | None = None,
           outline: bool = True, by: str = "python") -> Plate:
    """A new plate project. With `outline`, a rounded rectangle 10 mm inside the stock is cut out.
    Under private/ the folder gets a .gitignore first."""
    folder = Path(folder)
    if (folder / STATE).exists():
        raise WorkflowError(f"{folder} already has a {STATE}: open it instead")
    if folder.resolve().parent.name == "private":  # personal projects: never committed
        guard = folder.resolve().parent / ".gitignore"
        if not guard.exists():
            folder.resolve().parent.mkdir(parents=True, exist_ok=True)
            guard.write_text("*\n", encoding="utf-8")
    p = Plate(folder, name or folder.name)
    changes: dict[str, Any] = {k: v for k, v in dict(machine=machine, width=width, length=length, material=material,
                                     thickness=thickness).items() if v is not None}
    if "material" in changes and "thickness" not in changes:
        m = load_materials().get(changes["material"])
        if m and m.thicknesses:
            changes["thickness"] = max(m.thicknesses)
    _set_plate(p, changes)
    if outline:
        p.objects.append(PlateObject("outline", "shape:rect", "C01", p.stock.width / 2, p.stock.length / 2,
                                     width=p.stock.width - 20, height=p.stock.length - 20, radius=10.0))
    _log(p, "new", f"plate '{p.name}' {p.stock.width:g} x {p.stock.length:g} mm", by)
    p.save()
    return p


class Layers(Protocol):
    """What the layered mode (`gcodile.plate_layers`) offers. This module does not import it: `gcodile.plate_service`
    passes the module as `layers=` to the functions below when a plate is in mode `layers`."""

    def set_mode(self, p: Plate, mode: Any) -> None: ...
    def check(self, p: Plate) -> tuple[list[Finding], list[dict]]: ...
    def build(self, p: Plate) -> dict: ...
    def steps(self, p: Plate) -> list[dict]: ...
    def view(self, p: Plate, result: Callable[[Plate, Resolved], dict]) -> dict: ...
    def summary(self, p: Plate) -> list[str]: ...
    def layer_of(self, p: Plate, o: PlateObject) -> PlateLayer | None: ...


def _single(p: Plate) -> None:
    """This module works on one plate. A layered piece goes through `gcodile.plate_service`."""
    if p.mode == "layers":
        raise WorkflowError("a layered piece is worked on through gcodile.plate_service, not gcodile.plate")


def _log(p: Plate, step: str, change: str, by: str) -> None:
    p.history.append({"at": datetime.datetime.now().isoformat(timespec="seconds"), "by": by, "step": step,
                      "change": change})


# ---------------------------------------------------------------- changes

def _num(key: str, v, lo: float = 0.0, none: bool = False):
    if v is None or v == "":
        if none:
            return None
        raise WorkflowError(f"{key}: a number is needed")
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise WorkflowError(f"{key}: not a number: {v!r}") from None
    if not math.isfinite(v) or v < lo:
        raise WorkflowError(f"{key}: {v:g} is below {lo:g}")
    return v


def _set_plate(p: Plate, changes: dict, layers: Layers | None = None) -> list[str]:
    done = []
    for k, v in sorted(changes.items(), key=lambda kv: kv[0] == "mode"):  # the first layer takes the new board
        if k == "name":
            p.name = str(v).strip() or p.name
        elif k == "machine":
            if v not in machine_ids():
                raise WorkflowError(f"unknown machine {v!r} (known: {', '.join(machine_ids())})")
            if load_machine(v).kind != "mill":
                raise WorkflowError(f"{v} is a {load_machine(v).kind}: a plate is milled (the laser hand-off follows)")
            p.machine = v
        elif k in ("width", "length", "thickness"):
            setattr(p.stock, k, _num(k, v, 1.0))
        elif k == "measured":
            p.stock.measured = _num(k, v, 0.5, none=True)
        elif k == "material":
            if v not in load_materials():
                raise WorkflowError(f"unknown material {v!r} "
                                    f"(gcodile/data/tools/materials.toml: {', '.join(load_materials())})")
            p.stock.material = v
        elif k == "cut_tool":
            if v not in load_tools(load_machine(p.machine).as_mill().tools):
                raise WorkflowError(f"unknown tool {v!r}")
            p.mill.cut_tool = v
        elif k in ("stepdown", "feed", "plunge", "rpm"):
            n = _num(k, v, 0.01, none=True)
            if k == "rpm" and n is not None and not n.is_integer():
                raise WorkflowError("rpm must be an integer")
            setattr(p.mill, k, int(n) if k == "rpm" and n is not None else n)
        elif k in ("overcut", "tab_spacing"):
            setattr(p.mill, k, _num(k, v, 0.0 if k == "overcut" else 20.0))
        elif k == "direction":
            if v not in DIRECTIONS:
                raise WorkflowError(f"direction: {' or '.join(DIRECTIONS)}, not {v!r}")
            p.mill.direction = v
        elif k == "laser_machine":
            if v and (v not in machine_ids() or load_machine(v).kind != "laser"):
                raise WorkflowError(f"not a laser profile: {v!r} (lasers: {', '.join(laser_ids())})")
            p.laser.machine = v or ""
        elif k == "order":
            if v not in ORDERS:
                raise WorkflowError(f"order: {' or '.join(ORDERS)}, not {v!r}")
            p.laser.order = v
        elif k in ("squared", "marks"):
            setattr(p.laser, k, v in (True, "true", "yes", "on", 1, "1"))
        elif k == "air_frame":
            p.mill.air_frame = v in (True, "true", "yes", "on", 1, "1")
        elif k == "mode":
            if layers is None:
                raise WorkflowError("the mode is set through gcodile.plate_service (set_plate)")
            layers.set_mode(p, v)
        else:
            raise WorkflowError(f"no plate setting {k!r}")
        done.append(f"{k}={v}")
    return done


def set_plate(p: Plate, by: str = "python", **changes) -> dict:
    """Change the plate: name, machine, stock (width, length, material, thickness, measured), the mill settings
    (cut_tool, stepdown, feed, plunge, overcut, tab_spacing; an empty value = the tool's preset; direction:
    conventional or climb, for outlines, holes and pockets, not grooves; air_frame: every mill file traces its
    outer bound 3 mm above the stock first, then waits 3 s) or the laser settings (laser_machine, order: mill-first
    or laser-first, squared, marks), or the mode: plate or layers (a layered piece, gcodile.plate_layers; through
    `plate_service.set_plate`)."""
    return apply_plate(p, changes, by)


def apply_plate(p: Plate, changes: dict, by: str = "python", layers: Layers | None = None) -> dict:
    """`set_plate` with the changes as a dict, so no setting name can collide with `layers`, which only
    `plate_service.set_plate` passes (for the mode)."""
    done = _set_plate(p, changes, layers)
    _log(p, "plate", ", ".join(done), by)
    p.save()
    return {"step": "plate", "message": ", ".join(done)}


def set_colour(p: Plate, id: str, by: str = "python", **changes) -> dict:
    """Change a colour: rgb, name, op (OPS), depth (mm), tool ("" = the plate's cutter), output, and the
    LightBurn layer of a laser colour ("" = by its mode)."""
    c = p.colour(id)
    for k, v in changes.items():
        if k == "op":
            if v not in OPS:
                raise WorkflowError(f"no operation {v!r} (operations: {', '.join(OPS)})")
            c.op = v
            if OPS[v][2] == "depth" and c.depth is None:
                c.depth = 2.0
        elif k == "depth":
            c.depth = _num("depth", v, 0.1, none=True)
        elif k == "rgb":
            if not isinstance(v, str) or len(v) != 7 or not v.startswith("#"):
                raise WorkflowError(f"rgb: not a colour like #e53935: {v!r}")
            c.rgb = v.lower()
        elif k == "name":
            c.name = str(v)
        elif k == "tool":
            if v and v not in load_tools(load_machine(p.machine).as_mill().tools):
                raise WorkflowError(f"unknown tool {v!r}")
            c.tool = v or ""
        elif k == "output":
            c.output = bool(v)
        elif k == "layer":
            v = "" if v is None else str(v).upper()
            if v and (v not in PALETTE or v in TOOL_LAYERS or v == MARK_LAYER):
                raise WorkflowError(f"layer: one of {', '.join(LAYERS)} (T1, T2 are tool layers, {MARK_LAYER} takes "
                                    f"the alignment marks), not {v!r}")
            c.layer = v
        else:
            raise WorkflowError(f"no colour setting {k!r}")
    _log(p, "colour", f"{id}: " + ", ".join(f"{k}={v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "colour", "message": f"colour {id} changed"}


def add_colour(p: Plate, rgb: str = "#6d4c41", op: str = "mill-pocket", depth: float | None = 2.0, name: str = "",
               by: str = "python") -> dict:
    n = max([int(c.id[1:]) for c in p.colours if c.id[1:].isdigit()] or [0]) + 1
    c = Colour(f"C{n:02d}", rgb)
    p.colours.append(c)
    set_colour(p, c.id, by=by, rgb=rgb, op=op, depth=depth, name=name or f"colour {n}")
    return {"step": "colour", "message": f"new colour {c.id}", "id": c.id}


def remove_colour(p: Plate, id: str, by: str = "python") -> dict:
    p.colour(id)
    used = [o.id for o in p.objects if id in _colours_of(o)]
    if used:
        raise WorkflowError(f"colour {id} is used by {', '.join(used)}: give them another colour first")
    p.colours = [c for c in p.colours if c.id != id]
    _log(p, "colour", f"removed {id}", by)
    p.save()
    return {"step": "colour", "message": f"colour {id} removed"}


LAYERS = [k for k in PALETTE if k not in TOOL_LAYERS and k != MARK_LAYER]  # the layers a laser colour can take


def layer_of(c: Colour) -> str:
    """The LightBurn layer of a laser colour."""
    return c.layer or DEFAULT_LAYER[MODE[c.op]]


def laser_ids() -> list[str]:
    return [m for m in machine_ids() if load_machine(m).kind == "laser"]


def laser_machine(p: Plate):
    """The laser the plate's laser colours go to: the one set, or the first that takes LightBurn files (None: none)."""
    if p.laser.machine:
        return load_machine(p.laser.machine)
    return next((load_machine(m) for m in laser_ids() if load_machine(m).as_laser().handoff == "lightburn"), None)


def _colours_of(o: PlateObject) -> set[str]:
    return {o.colour, *o.parts.values()}


def _new_id(p: Plate, source: str) -> str:
    base = slug(Path(source.split(":", 1)[-1].split("/")[-1]).stem if source.startswith("file:") else
                source.split(":", 1)[-1].split("/")[-1])[:24] or "object"
    taken = {o.id for o in p.objects}
    oid, n = base, 2
    while oid in taken:
        oid, n = f"{base}-{n}", n + 1
    return oid


def _set_fields(o: PlateObject, changes: dict, folder: Path | None = None) -> None:
    for k, v in changes.items():
        if k in ("x", "y", "rotate"):
            setattr(o, k, _num(k, v, -1e6))
        elif k == "scale":
            setattr(o, k, _num(k, v, 0.01))
        elif k in ("size", "width", "height"):
            setattr(o, k, _num(k, v, 0.5))
        elif k == "radius":
            o.radius = _num(k, v, 0.0)
        elif k == "mirror":
            o.mirror = bool(v)
        elif k == "colour":
            o.colour = str(v)
        elif k == "layer":
            o.layer = str(v or "")
        elif k == "text" and o.source.startswith("text:"):
            if not str(v).strip():
                raise WorkflowError("text: empty")
            o.source = "text:" + str(v)
        elif k == "font" and o.source.startswith("text:"):
            if v not in motifs.FONTS:
                raise WorkflowError(f"no font {v!r} (fonts: {', '.join(motifs.FONTS)})")
            o.font = v
        elif k == "parts" and isinstance(v, dict):
            _set_fields(o, {f"part:{rgb}": cid for rgb, cid in v.items()}, folder)
        elif k.startswith("part:"):  # part:#ff0000=C03: that colour of the SVG goes to C03
            rgb = k[5:].lower()
            if rgb not in svg_colours(o, folder):
                raise WorkflowError(f"{o.id} has no colour {rgb} (colours: {', '.join(svg_colours(o, folder)) or 'none'})")
            o.parts[rgb] = str(v)
        else:
            raise WorkflowError(f"no object setting {k!r}")


def _on_layer(p: Plate, o: PlateObject) -> None:
    if o.layer and o.layer not in {ly.id for ly in p.layers}:
        raise WorkflowError(f"no layer {o.layer!r} (layers: {', '.join(ly.id for ly in p.layers) or 'none'})")


def add_object(p: Plate, source: str, by: str = "python", **changes) -> dict:
    """Place a motif or icon (`shared/star`, `phosphor/cat`), an SVG in the project (`file:objects/logo.svg`), text
    (`text:Hello`) or a shape (`shape:circle`) on the plate. Without x/y it goes in the middle; without a colour it
    takes the first pocket colour. An SVG with several colours: the largest part gets the object's colour, every
    other one the plate colour of the same rgb, or a new colour that is off until you give it an operation."""
    if source.startswith("shape:") and source[6:] not in SHAPES:
        raise WorkflowError(f"no shape {source[6:]!r} (shapes: {', '.join(SHAPES)})")
    default = next((c.id for c in p.colours if c.op == "mill-pocket"), p.colours[0].id if p.colours else "C01")
    o = PlateObject(_new_id(p, source), source, default, p.stock.width / 2, p.stock.length / 2)
    svg = _svg_parts(o, p.folder)  # it must exist
    _set_fields(o, changes, p.folder)
    p.colour(o.colour)
    if svg and len(svg) > 1:
        main = max(svg, key=lambda k: svg[k].area)
        for rgb in sorted(svg, key=lambda k: -svg[k].area):
            if rgb == main or rgb in o.parts:
                continue
            same = next((c.id for c in p.colours if c.rgb.lower() == rgb), None)
            o.parts[rgb] = same or add_colour(p, rgb=rgb, op="off", depth=2.0, name=f"{o.id} {rgb}", by=by)["id"]
    for cid in o.parts.values():
        p.colour(cid)
    _on_layer(p, o)
    object_geom(p, o)  # it must make a shape
    p.objects.append(o)
    _log(p, "objects", f"added {o.id} ({source})", by)
    p.save()
    return {"step": "objects", "message": f"added {o.id}", "id": o.id}


def set_object(p: Plate, id: str, by: str = "python", **changes) -> dict:
    o = p.object(id)
    _set_fields(o, changes, p.folder)
    for cid in _colours_of(o):
        p.colour(cid)
    _on_layer(p, o)
    object_geom(p, o)
    _log(p, "objects", f"{id}: " + ", ".join(f"{k}={v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "objects", "message": f"{id} changed"}


def remove_object(p: Plate, id: str, by: str = "python") -> dict:
    o = p.object(id)
    p.objects = [q for q in p.objects if q.id != id]
    if o.source.startswith(f"file:{OBJECTS}/") and not any(q.source == o.source for q in p.objects):
        (p.folder / o.source[5:]).unlink(missing_ok=True)  # an imported SVG nothing uses any more
    _log(p, "objects", f"removed {id}", by)
    p.save()
    return {"step": "objects", "message": f"removed {id}"}


def import_svg(p: Plate, name: str, svg: str, by: str = "python", **changes) -> dict:
    """Put an SVG of your own into the project (objects/<name>.svg) and place it, split by its colours."""
    try:
        motifs.parts(svg)
    except motifs.MotifError as e:
        raise WorkflowError(f"{name}: {e}") from None
    base = slug(Path(name).stem)[:40] or "import"
    folder = p.folder / OBJECTS
    folder.mkdir(parents=True, exist_ok=True)
    fn, n = f"{base}.svg", 2
    while (folder / fn).exists() and (folder / fn).read_text(encoding="utf-8", errors="replace") != svg:
        fn, n = f"{base}-{n}.svg", n + 1
    (folder / fn).write_text(svg, encoding="utf-8")
    return add_object(p, f"file:{OBJECTS}/{fn}", by=by, **changes)


# ---------------------------------------------------------------- geometry

def shape(kind: str, w: float, h: float, radius: float = 0.0) -> BaseGeometry:
    """A basic shape centred on (0, 0): rect (corners rounded by `radius`), circle and hexagon (`w` across),
    ellipse, slot (a rect with round ends)."""
    if kind == "rect":
        r = min(radius, w / 2 - 0.01, h / 2 - 0.01)
        g = box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r)
        return g.buffer(r, quad_segs=16) if r > 0 else g
    if kind == "circle":
        return Point(0, 0).buffer(w / 2, quad_segs=32)
    if kind == "ellipse":
        return affinity.scale(Point(0, 0).buffer(1, quad_segs=32), w / 2, h / 2)
    if kind == "hexagon":
        return Polygon([(w / 2 * math.cos(math.radians(60 * k)), w / 2 * math.sin(math.radians(60 * k)))
                        for k in range(6)])
    if kind == "slot":
        r = min(w, h) / 2
        return box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r).buffer(r, quad_segs=16) if w != h \
            else Point(0, 0).buffer(r, quad_segs=32)
    raise WorkflowError(f"no shape {kind!r} (shapes: {', '.join(SHAPES)})")


def _svg_parts(o: PlateObject, folder: Path | None) -> dict[str, BaseGeometry] | None:
    """An SVG object's shape by its colours (centred on 0, 0); None for text and shapes."""
    if o.source.startswith(("shape:", "text:")):
        return None
    try:
        if o.source.startswith("file:"):
            rel = o.source[5:]
            path = (folder / rel).resolve() if folder else None
            if not rel.startswith(f"{OBJECTS}/") or path is None or cast(Path, folder).resolve() not in path.parents \
                    or not path.is_file():
                raise WorkflowError(f"object {o.id}: {rel} is missing")
            return motifs.file_parts(path)
        return motifs.motif_parts(o.source)
    except motifs.MotifError as e:
        raise WorkflowError(f"object {o.id}: {e}") from None


def svg_colours(o: PlateObject, folder: Path | None) -> list[str]:
    """The colours of an SVG object, largest part first."""
    svg = _svg_parts(o, folder) or {}
    return sorted(svg, key=lambda k: -svg[k].area)


def object_parts(p: Plate, o: PlateObject) -> dict[str, BaseGeometry]:
    """The object where it is placed (stock coordinates), per plate colour: areas, or lines for single-stroke
    letters. WorkflowError if it makes nothing."""
    try:
        if o.source.startswith("shape:"):
            local = {o.colour: shape(o.source[6:], o.width, o.height, o.radius)}
        elif o.source.startswith("text:"):
            local = {o.colour: motifs.text(o.source[5:], o.size, o.font)}
        else:
            local = {}
            for rgb, g in cast(dict[str, BaseGeometry], _svg_parts(o, p.folder)).items():  # not None for SVG objects
                cid = o.parts.get(rgb, o.colour)
                local[cid] = local[cid].union(g) if cid in local else g
    except (motifs.MotifError, ValueError) as e:
        raise WorkflowError(f"object {o.id}: {e}") from None
    out = {}
    for cid, g in local.items():
        if o.mirror:
            g = affinity.scale(g, -1, 1, origin=(0, 0))
        g = affinity.rotate(affinity.scale(g, o.scale, o.scale, origin=(0, 0)), o.rotate, origin=(0, 0))
        out[cid] = affinity.translate(g, o.x, o.y)
    return out


def is_lines(g: BaseGeometry) -> bool:
    return isinstance(g, (LineString, MultiLineString))


def _line_width(p: Plate, cid: str) -> float:
    """How wide a traced line comes out: the diameter of the colour's cutter, or a burnt line."""
    c = next((c for c in p.colours if c.id == cid), None)
    if c and OPS[c.op][0] == "laser":
        return LASER_LINE
    machine = load_machine(p.machine)
    tools = load_tools(machine.mill.tools) if machine.mill else {}
    tid = _tool_of(p, c) if c else p.mill.cut_tool
    return tools[tid].diameter if tid in tools else 3.0


def _area(p: Plate, cid: str, g: BaseGeometry) -> BaseGeometry:
    """A piece as the area it mills: traced lines as wide as the cutter."""
    return g.buffer(_line_width(p, cid) / 2, quad_segs=8) if is_lines(g) else g


def object_geom(p: Plate, o: PlateObject) -> BaseGeometry:
    """The object's shape where it is placed (stock coordinates), all colours together, or WorkflowError."""
    return unary_union([_area(p, cid, g) for cid, g in object_parts(p, o).items()])


@dataclass
class Resolved:
    """The plate worked out: the shapes per colour, the part that stays, and what each operation mills."""
    stock: Polygon
    shapes: dict[str, BaseGeometry]             # colour id -> its objects (cut colours even-odd), on the stock
    geoms: dict[str, BaseGeometry]              # object id -> shape (only those that could be made)
    part: BaseGeometry                          # what stays after the through cuts
    cut: bool                                   # the plate has an outline that is cut out
    pockets: list[tuple[Colour, BaseGeometry]]  # pockets and top-level grounds, inside the part
    grooves: list[tuple[Colour, BaseGeometry]]
    holes: list[tuple[Colour, BaseGeometry]]
    errors: list[Finding] = field(default_factory=list)
    pieces: dict[str, dict[str, BaseGeometry]] = field(default_factory=dict)  # object id -> colour id -> shape
    traces: list[tuple[Colour, BaseGeometry]] = field(default_factory=list)   # single-stroke lines, inside the part
    lasers: list[tuple[Colour, BaseGeometry]] = field(default_factory=list)   # laser colours: areas and lines, on the part
    marks: list[tuple[float, float]] = field(default_factory=list)            # alignment marks A, B (or none)
    mark_findings: list[Finding] = field(default_factory=list)

    @property
    def milled(self) -> bool:
        return self.cut or any(not g.is_empty for _, g in self.pockets + self.grooves + self.holes + self.traces)

    @property
    def lasered(self) -> bool:
        return any(not g.is_empty for _, g in self.lasers)


def resolve(p: Plate) -> Resolved:
    stock = box(0, 0, p.stock.width, p.stock.length)
    geoms, pieces, errors = {}, {}, []
    for o in p.objects:
        try:
            for cid in _colours_of(o):
                p.colour(cid)
            pieces[o.id] = object_parts(p, o)
            geoms[o.id] = unary_union([_area(p, cid, g) for cid, g in pieces[o.id].items()])
        except WorkflowError as e:
            errors.append(Finding("ERROR", str(e)))
    live = {c.id: c for c in p.colours if c.output and c.op != "off"}
    shapes: dict[str, BaseGeometry] = {}
    lines: dict[str, list[BaseGeometry]] = {}
    for o in p.objects:
        for cid, g in pieces.get(o.id, {}).items():
            if cid not in live:
                continue
            if is_lines(g):
                lines.setdefault(cid, []).append(g)
                continue
            prev = shapes.get(cid, Polygon())
            shapes[cid] = prev.symmetric_difference(g) if live[cid].op == "mill-cut" else prev.union(g)
    shapes = {k: v.intersection(stock) for k, v in shapes.items()}
    cuts = [shapes[c.id] for c in live.values() if c.op == "mill-cut" and c.id in shapes]
    part = unary_union(cuts).intersection(stock) if cuts else stock
    holes = [(c, shapes[c.id].intersection(part)) for c in live.values() if c.op == "mill-hole" and c.id in shapes]
    for _, h in holes:
        part = part.difference(h)
    raised = unary_union([shapes[c.id] for c in live.values() if c.op == "mill-raise" and c.id in shapes] or [Polygon()])
    pockets, grooves = [], []
    for c in live.values():
        if c.id not in shapes:
            continue
        if c.op == "mill-pocket":
            pockets.append((c, shapes[c.id].intersection(part)))
        elif c.op == "mill-raise":
            pockets.append((c, part.difference(raised)))
        elif c.op == "mill-groove":
            grooves.append((c, shapes[c.id].intersection(part)))
    traces = [(live[cid], unary_union(ls).intersection(part)) for cid, ls in lines.items()
              if live[cid].op in LINE_OPS and OPS[live[cid].op][0] == "mill"]
    lasers = []
    for c in live.values():
        if OPS[c.op][0] == "laser" and (c.id in shapes or c.id in lines):
            g = unary_union([shapes.get(c.id, Polygon()), *lines.get(c.id, [])]).intersection(part)
            lasers.append((c, unary_union([*polygons(g), *line_parts(g)])))
    res = Resolved(stock, shapes, geoms, part, bool(cuts), pockets, grooves, holes, errors, pieces, traces, lasers)
    res.marks, res.mark_findings = _marks(p, res)
    return res


def _marks(p: Plate, res: Resolved) -> tuple[list[tuple[float, float]], list[Finding]]:
    """Where the alignment marks A and B go when both machines work the plate: in the waste, 1 mm clear of the board's
    edge and of the outline's cutter path, as far apart as the board allows (towards opposite corners). The mill's
    mark is a shallow dimple a little wider than the cutter, the laser's a crosshair in a ring."""
    if not (p.laser.marks and res.milled and res.lasered):
        return [], []
    off = lambda why: [Finding("ERROR", f"alignment marks: {why}, or turn the marks off and place the laser by the "
                                        "squared corner")]
    cuts = [Polygon(q.exterior) for q in polygons(res.part)] if res.cut else []
    cuts += [Polygon(q.exterior) for c, g in res.lasers if c.op == "laser-cut" for q in polygons(g)]
    if not cuts:
        return [], off("the plate has no outline, so there is no waste to put them on. Cut an outline")
    machine = load_machine(p.machine)
    tools = load_tools(machine.mill.tools) if machine.mill else {}
    r = tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else 0.0
    made = [g for _, g in res.pockets + res.grooves + res.holes + res.traces + res.lasers]
    product = unary_union([q.buffer(2 * r) for q in cuts] + [g.buffer(r) for g in made])  # outline: the cutter's path
    size = max(MARK_ARM, MARK_RING, dimple(r))
    room = res.stock.buffer(-(size + 1), join_style="mitre").difference(product.buffer(size + 1))
    if room.is_empty or room.area < 0.01:
        return [], off("no room in the waste for two marks. Make the board larger")
    w, h = p.stock.width, p.stock.length
    pairs = []
    for c1, c2 in (((0, 0), (w, h)), ((0, h), (w, 0))):
        a, b = (nearest_points(room, Point(c))[0] for c in (c1, c2))
        pairs.append((a.distance(b), sorted([(round(a.x, 1), round(a.y, 1)), (round(b.x, 1), round(b.y, 1))])))
    apart, marks = max(pairs)
    found = []
    if apart < MARK_APART:
        found.append(Finding("WARNING", f"alignment marks A and B are only {apart:.0f} mm apart: the laser lines up "
                                        f"less exactly. More waste at the board's corners helps"))
    return marks, found


def dimple(r: float) -> float:
    """The radius of the mill's mark for a cutter of radius `r`: a little wider, so the cutter circles once."""
    return r + 0.2


def mark_lines(x: float, y: float, ring: float = MARK_RING) -> list[LineString]:
    """A crosshair in a ring, centred on (x, y): for the laser to burn, or to aim the red dot at."""
    return [LineString([(x - MARK_ARM, y), (x + MARK_ARM, y)]), LineString([(x, y - MARK_ARM), (x, y + MARK_ARM)]),
            Point(x, y).buffer(ring, quad_segs=8).exterior]


def fine(g: BaseGeometry, r: float) -> BaseGeometry:
    """What a cutter of radius `r` cannot make of `g`: details narrower than the cutter (empty if it all fits)."""
    lost = g.difference(g.buffer(-r).buffer(r))
    return lost if lost.area > max(FINE_AREA, FINE_SHARE * g.area) else Polygon()


def lost(p: Plate, pieces: dict[str, BaseGeometry], tools: dict) -> BaseGeometry:
    """What the cutters cannot make of an object's pieces: details narrower than the cutter of their colour."""
    out = []
    for cid, g in pieces.items():
        c = next((c for c in p.colours if c.id == cid), None)
        if c and c.output and c.op in AREA_OPS and not is_lines(g) and _tool_of(p, c) in tools:
            out.append(fine(g, tools[_tool_of(p, c)].radius))
    return unary_union(out) if out else Polygon()


def fit_scale(p: Plate, o: PlateObject, tools: dict) -> float | None:
    """The smallest scale (in steps of 5 %) at which the object fits the cutters, up to 5x; None if none does."""
    for k in range(1, 81):
        s = round(o.scale * (1 + 0.05 * k), 2)
        trial = PlateObject(**{**asdict(o), "scale": s})
        if lost(p, object_parts(p, trial), tools).is_empty:
            return s
    return None


# ---------------------------------------------------------------- checks

def _tool_of(p: Plate, c: Colour) -> str:
    return c.tool or p.mill.cut_tool


def check(p: Plate, res: Resolved | None = None) -> tuple[list[Finding], list[dict]]:
    """Quick checks without building: findings, and the one-click fixes that go with some of them."""
    _single(p)
    res = res or resolve(p)
    found = list(res.errors)
    fixes: list[dict] = []
    machine = load_machine(p.machine)
    if machine.kind != "mill":
        return [*found, Finding("ERROR", f"{machine.title} is a {machine.kind}: a plate is milled")], fixes
    tools = load_tools(machine.as_mill().tools)
    mat = load_materials().get(p.stock.material)
    if mat is None:
        found.append(Finding("WARNING", f"material {p.stock.material} is not in gcodile/data/tools/materials.toml"))
    else:
        if not mat.in_stock(p.stock.thickness):
            found.append(Finding("WARNING", f"{mat.title} {p.stock.thickness:g} mm is not in stock "
                                            f"(in stock: {', '.join(f'{t:g}' for t in mat.thicknesses)} mm)"))
        if mat.verify:
            found.append(Finding("INFO", f"{mat.title}: VERIFY: {mat.verify}"))
    if p.stock.measured is None:
        found.append(Finding("WARNING", f"thickness not measured: through cuts go {p.through:g} mm deep from the "
                                        f"nominal {p.stock.thickness:g} mm. Measure the board and enter it"))
    elif abs(p.stock.measured - p.stock.thickness) > 0.5:
        found.append(Finding("WARNING", f"measured {p.stock.measured:g} mm, nominal {p.stock.thickness:g} mm: "
                                        f"is it the right board?"))
    cx, cy, cz = [*machine.as_mill().clamp_area, 0, 0, 0][:3]
    if p.stock.width > cx or p.stock.length > cy:
        found.append(Finding("ERROR", f"the stock {p.stock.width:g} x {p.stock.length:g} mm does not fit the "
                                      f"clamp area {cx:g} x {cy:g} mm of {machine.title}"))
    if cz and p.thickness > cz:
        found.append(Finding("ERROR", f"the stock is {p.thickness:g} mm thick, {machine.title} takes {cz:g} mm"))
    if p.mill.overcut > machine.as_mill().max_spoilboard_cut:
        found.append(Finding("ERROR", f"overcut {p.mill.overcut:g} mm is deeper than the spoilboard allows "
                                      f"({machine.as_mill().max_spoilboard_cut:g} mm)"))
    used_tools = set()
    in_use = {cid for o in p.objects for cid in _colours_of(o)}
    for c in p.colours:
        if not c.output or OPS[c.op][0] != "mill" or c.id not in in_use:
            continue
        tid = _tool_of(p, c)
        if tid not in tools:
            found.append(Finding("ERROR", f"colour {c.id} ({c.name}): unknown tool {tid}"))
            continue
        used_tools.add(tid)
        d = p.depth(c)
        if OPS[c.op][2] == "depth":
            if d is None:
                found.append(Finding("ERROR", f"colour {c.id} ({c.name}): {OPS[c.op][1]} needs a depth"))
            elif d > p.thickness - MIN_FLOOR:
                found.append(Finding("ERROR", f"colour {c.id} ({c.name}): {d:g} mm deep leaves under "
                                              f"{MIN_FLOOR:g} mm of the {p.thickness:g} mm board"))
        if d and d > tools[tid].flute_length:
            found.append(Finding("ERROR", f"colour {c.id} ({c.name}): {d:g} mm is deeper than the "
                                          f"{tools[tid].flute_length:g} mm flutes of {tid}"))
    for tid in sorted(used_tools):
        t = tools[tid]
        if not t.owned:
            found.append(Finding("WARNING", f"{tid} is not one of the owner's cutters (gcodile/data/tools/mill.toml)"))
        preset = t.presets.get(mat.preset if mat else p.stock.material)
        if preset is None:
            found.append(Finding("ERROR", f"{tid} has no preset for {p.stock.material}"))
            continue
        for key in ("feed", "plunge", "stepdown"):
            v = getattr(p.mill, key)
            if v is not None and v > getattr(preset, key):
                found.append(Finding("WARNING", f"{key} {v:g} is above the library's {getattr(preset, key):g} "
                                                f"for {tid} in {p.stock.material}"))
    colours = {c.id: c for c in p.colours}
    for o in p.objects:
        g, pieces = res.geoms.get(o.id), res.pieces.get(o.id, {})
        made = {cid: q for cid, q in pieces.items() if colours[cid].output and colours[cid].op != "off"}
        if g is None or not made:
            continue
        if not g.within(res.stock.buffer(0.01)):
            found.append(Finding("WARNING", f"{o.id} is partly off the stock: only the part on it is made"))
        for cid, q in made.items():
            if is_lines(q) and colours[cid].op not in LINE_OPS:
                found.append(Finding("ERROR", f"{o.id}: single-stroke letters are a groove along the strokes: give "
                                              f"them a pocket or engrave-line colour, not {OPS[colours[cid].op][1]}"))
        gone = lost(p, made, tools)
        if not gone.is_empty:
            d = min(tools[_tool_of(p, colours[cid])].diameter for cid in made if _tool_of(p, colours[cid]) in tools)
            n = sum(q.area > 0.5 for q in polygons(gone)) or 1  # not every sliver of a curve
            found.append(Finding("WARNING", f"{o.id}: {n} detail{'s' * (n > 1)} narrower than the {d:g} mm "
                                            f"cutter ({gone.area:.0f} mm²) are lost"))
            s = fit_scale(p, o, tools)
            if s:
                fixes.append({"object": o.id, "text": f"Scale {o.id} to {s * 100:.0f} %"
                              + (f" ({o.size * s:.0f} mm letters)" if o.source.startswith("text:") else ""),
                              "op": "set_object", "args": {"id": o.id, "scale": s}})
            fill = next((c for c in p.colours if c.op == "laser-fill" and c.output), None)
            if fill and not o.parts and colours[o.colour].op in ("mill-pocket", "mill-raise"):
                fixes.append({"object": o.id, "text": f"Engrave {o.id} with the laser ({fill.id}"
                              + (f" {fill.name}" if fill.name else "") + "): no cutter limit",
                              "op": "set_object", "args": {"id": o.id, "colour": fill.id}})
            if o.source.startswith("text:") and all(colours[cid].op in LINE_OPS for cid in made):
                fixes.append({"object": o.id, "text": f"Single-stroke letters for {o.id} (a groove as wide as the "
                                                      f"cutter)", "op": "set_object",
                              "args": {"id": o.id, "font": "stroke"}})
    for c, g in res.pockets + res.holes:
        tid = _tool_of(p, c)
        if tid in tools and not g.is_empty and g.buffer(-tools[tid].radius).is_empty:
            found.append(Finding("ERROR", f"colour {c.id} ({c.name}): nothing is wide enough for the "
                                          f"{tools[tid].diameter:g} mm cutter"))
    if not any(g.area > 0 for _, g in res.pockets + res.grooves + res.holes) and not res.traces and not res.cut \
            and not res.lasered:
        found.append(Finding("WARNING", "nothing to make: give objects a colour with an operation"))
    found += _laser_checks(p, res, in_use)
    if any(f.level == "ERROR" for f in res.mark_findings):
        fixes.append({"object": "", "text": "Turn the alignment marks off (place the laser by the squared corner)",
                      "op": "plate", "args": {"marks": False}})
    found += settings.findings(p.machine, sorted(used_tools))
    return found, fixes


def _laser_checks(p: Plate, res: Resolved, in_use: set[str]) -> list[Finding]:
    """The laser colours' layers, the laser, and the order of the two machines."""
    used = [c for c in p.colours if c.output and OPS[c.op][0] == "laser" and c.id in in_use]
    if not used:
        return []
    found = []
    laser = laser_machine(p)
    if laser is None:
        found.append(Finding("ERROR", "no laser profile that takes LightBurn files (machines/): the laser colours "
                                      "cannot be handed off"))
    elif laser.laser.handoff != "lightburn":
        found.append(Finding("WARNING", f"{laser.id} takes '{laser.laser.handoff}' files (VERIFY in the profile): the "
                                        "hand-off SVG follows LightBurn's colour layers"))
    by_layer: dict[str, list[Colour]] = {}
    for c in used:
        by_layer.setdefault(layer_of(c), []).append(c)
    for layer, cs in sorted(by_layer.items()):
        if layer not in LAYERS:
            found.append(Finding("ERROR", f"colour {cs[0].id}: layer {layer} cannot be burnt (tool layer or the marks' "
                                          f"layer {MARK_LAYER})"))
        if len({MODE[c.op] for c in cs}) > 1:
            both = " and ".join(f"{c.id} ({MODE[c.op]})" for c in cs)
            found.append(Finding("ERROR", f"LightBurn layer {layer} gets {both}: one layer does one thing. "
                                          f"Give them separate layers"))
    cut_layers = sorted({layer_of(c) for c in used if c.op == "laser-cut"})
    if len(cut_layers) > 1:
        found.append(Finding("ERROR", f"laser cuts on layers {', '.join(cut_layers)}: put every laser cut on one layer"))
    if not (res.milled and res.lasered):
        return found + res.mark_findings
    first = p.laser.order == "laser-first"
    if first and not p.laser.squared:
        found.append(Finding("ERROR", "laser first needs a board with a squared edge: the mill lines up on the laser's "
                                      "marks only if the board lies square on both machines. Square the board and tick "
                                      "'squared', or mill first"))
    if first and any(c.op == "laser-cut" for c in used):
        found.append(Finding("WARNING", "laser first with laser cuts: cut pieces can drop out or shift before the mill "
                                        "runs. Mill first, or make those cuts on the mill"))
    if not p.laser.marks and not p.laser.squared:
        found.append(Finding("WARNING", "no alignment marks and no squared edge: the laser is placed by the board's "
                                        "corner, only as exact as the board is square"))
    floors = unary_union([g for c, g in res.pockets if c.depth] or [Polygon()])
    for c, g in res.lasers:
        lap = g.buffer(LASER_LINE / 2).intersection(floors) if not g.is_empty else Polygon()
        if lap.area > 1.0:
            deep = max(d.depth for d, q in res.pockets if d.depth and q.intersects(lap))
            why = (": the laser runs first, on the top, and the mill cuts the burn away" if first
                   else ": focus there (LightBurn: Z offset), or the burn comes out wider and weaker")
            found.append(Finding("WARNING", f"colour {c.id} ({c.name}): the laser works on a pocket floor up to "
                                            f"{deep:g} mm down{why}"))
    return found + res.mark_findings


# ---------------------------------------------------------------- the mill job

def _tabs(p: Plate, contour: Polygon) -> Tabs:
    return Tabs(count=max(2, round(contour.length / p.mill.tab_spacing)), width=6.0,
                height=min(1.5, p.thickness / 2))


def job(p: Plate, res: Resolved | None = None) -> Job:
    """The plate as a mill job on its stock: per tool pockets shallow to deep, top levels, grooves, holes, outline."""
    res = res or resolve(p)
    machine = load_machine(p.machine)
    tools = load_tools(machine.as_mill().tools)
    feeds: dict[str, Any] = dict(stepdown=p.mill.stepdown, feed=p.mill.feed, plunge=p.mill.plunge, rpm=p.mill.rpm)
    ops = []  # (tool rank, operation rank, depth, op)

    def add(c: Colour, kind: str, op, depth: float):
        tid = _tool_of(p, c)
        ops.append((tid == p.mill.cut_tool, ORDER.index(kind), depth, op))

    for c, g in res.pockets:
        tid = _tool_of(p, c)
        if tid not in tools or c.depth is None:
            continue
        r = tools[tid].radius
        parts = [q for q in polygons(g) if not q.buffer(-r).is_empty]
        if parts:
            add(c, c.op, Pocket(unary_union(parts), tid, c.depth, label=f"{c.name or c.id}: "
                                + ("pocket" if c.op == "mill-pocket" else "around the top level"),
                                direction=p.mill.direction, **feeds), c.depth)
    for c, g in res.grooves:
        tid = _tool_of(p, c)
        if tid not in tools or c.depth is None:
            continue
        for n, q in enumerate(polygons(g), 1):
            for ring in (q.exterior, *q.interiors):
                add(c, "mill-groove", Profile(Polygon(ring), tid, c.depth, side="on", label=f"{c.name or c.id}: groove {n}",
                                              **feeds), c.depth)
    for c, g in res.traces:
        tid = _tool_of(p, c)
        lines = [ln for ln in getattr(g, "geoms", [g]) if is_lines(ln) and ln.length > 0]
        if tid in tools and c.depth is not None and lines:
            add(c, "mill-groove", Trace(lines, tid, c.depth, label=f"{c.name or c.id}: strokes", **feeds), c.depth)
    through: dict[str, Any] = dict(depth=p.through, direction=p.mill.direction, **feeds)
    holes: list[tuple[Colour | None, Polygon]] = [(c, q) for c, g in res.holes for q in polygons(g)]
    cut_holes = [(None, Polygon(ring)) for q in polygons(res.part) for ring in q.interiors] if res.cut else []
    seen: list = []
    for owner, q in holes + cut_holes:
        hole = Polygon(q.exterior)
        if any(hole.equals_exact(s, 0.01) for s in seen):
            continue
        seen.append(hole)
        tid = _tool_of(p, owner) if owner else p.mill.cut_tool
        r = tools[tid].radius if tid in tools else 0
        if tid not in tools or hole.buffer(-r).is_empty:
            continue
        slug_left = not hole.buffer(-2 * r - 0.1).is_empty  # the cutter leaves a loose core
        op = Profile(hole, tid, side="inside", tabs=_tabs(p, hole) if slug_left else None,
                     label=f"hole {len(seen)}", **through)
        ops.append((tid == p.mill.cut_tool, ORDER.index("mill-hole"), p.through, op))
    if res.cut:
        parts = polygons(res.part)
        for n, q in enumerate(parts, 1):
            outer = Polygon(q.exterior)
            op = Profile(outer, p.mill.cut_tool, side="outside", tabs=_tabs(p, outer),
                         label="outline" + (f" {n}" if len(parts) > 1 else ""), **through)
            ops.append((True, ORDER.index("mill-cut"), p.through, op))
    first = p.laser.order == "laser-first"
    if res.marks and not first and p.mill.cut_tool in tools:
        spots = unary_union([Point(x, y).buffer(dimple(tools[p.mill.cut_tool].radius), quad_segs=16)
                             for x, y in res.marks])
        ops.append((True, -1, MARK_DEPTH, Pocket(spots, p.mill.cut_tool, MARK_DEPTH, label="alignment marks A and B "
                                                 "for the laser", **feeds)))
    ops.sort(key=lambda t: (t[0], t[1], t[2]))
    (ax, ay), (bx, by) = res.marks if len(res.marks) == 2 else ((0, 0), (0, 0))
    notes = [f"Plate '{p.name}' ({p.stock.width:g} x {p.stock.length:g} mm {p.stock.material}): "
             + (f"the laser ran first. Zero X Y on its mark A: X{ax:g} Y{ay:g} (mark B at X{bx:g} Y{by:g} checks "
                f"that the board lies square), Z0 on the top." if first and res.marks else
                "zero X0 Y0 on the front-left corner of the stock, Z0 on its top."),
             f"Through cuts go {p.through:g} mm deep: {'measured' if p.stock.measured else 'NOMINAL (not measured)'} "
             f"{p.thickness:g} mm + {p.mill.overcut:g} mm into the spoilboard.",
             "The outline with its tabs comes last: the plate stays whole until then. Break the tabs at the end."]
    stock = Stock(p.stock.width, p.stock.length, p.thickness, p.stock.material)
    return resolved(Job(name=p.slug, machine=machine, stock=stock,
                        operations=[op for *_, op in ops], parts=[res.part] if res.cut else [], notes=notes, tools=tools,
                        air_frame=p.mill.air_frame))


# ---------------------------------------------------------------- build, report, export

def build(p: Plate) -> dict:
    """Write the mill files, the laser's SVG, the setup sheet and previews to out/, read them back through the
    checkers and simulations, and return the report in the form the app shows for image projects (also
    out/report.json)."""
    from .code import _mill_row
    _single(p)
    res = resolve(p)
    quick, _ = check(p, res)
    out = p.out
    if out.exists():
        shutil.rmtree(out)  # generated: a build in the other mode leaves nothing behind
    out.mkdir(parents=True)
    rel = lambda f: _rel(p, f)
    rows, machines = [], []
    sheet = out / "SETUP.md"
    mat = load_materials().get(p.stock.material)
    boards = [{"material": f"{p.stock.material} {p.stock.thickness:g} mm", "count": 1,
               "board": [p.stock.width, p.stock.length], "blank": [p.stock.width, p.stock.length],
               "in_stock": bool(mat and mat.in_stock(p.stock.thickness))}]
    j = job(p, res)
    text = ""
    if j.operations:
        b = build_job(j, out)
        text = sheet.read_text(encoding="utf-8").replace(
            "Change `job.py` and rebuild.", "Change the plate in the app (`gcodile app`) or with `gcodile plate`, "
            "then build again.")
        if res.marks and p.laser.order == "laser-first":
            (ax, ay), _ = res.marks
            text = text.replace("- **X0 Y0 = front-left corner** of the stock",
                                f"- **X Y zero on the laser's mark A = X{ax:g} Y{ay:g}** (see the job steps below)")
        row = _mill_row(rel, 0, p.name, p.slug, b, p.machine)
        rows.append(row)
        machines.append({
            "machine": j.machine.id, "title": j.machine.title, "kind": "mill", "plan": rel(sheet),
            "viewer": None, "findings": [],
            "loads": [{"name": p.slug, "material": f"{p.stock.material} {p.thickness:g} mm", "parts": [p.name],
                       "files": row["files"], "tools": [o.tool.id for o in b.outputs], "minutes": b.minutes,
                       "preview": rel(b.milled.figure) if b.milled else None, "findings": []}],
            "boards": boards, "minutes": b.minutes, "tool_changes": max(0, len(b.outputs) - 1),
            "files": len(b.outputs)})
    laser = laser_machine(p)
    if res.lasered and laser is not None:
        row, entry, section = _build_laser(p, res, laser, rel, len(rows))
        rows.append(row)
        machines.append(entry | {"plan": rel(sheet), "boards": boards})
        if not text:
            text = "\n".join([f"# Setup sheet: {p.slug}", "",
                              "_Generated - do not edit by hand. Change the plate in the app (`gcodile app`) or with "
                              "`gcodile plate`, then build again._", "",
                              f"**Stock:** {p.stock.material}, {p.stock.width:g} x {p.stock.length:g} mm, "
                              f"{p.thickness:g} mm", ""])
        text = text.rstrip("\n") + "\n\n" + section
    if p.laser.order == "laser-first":
        machines.reverse()
    if text:
        text = text.rstrip("\n") + "\n\n" + "\n".join(_steps_md(p, res)) + "".join(
            f"\n{line}\n" for line in ["## Credits", *credits(p)] if credits(p))
        sheet.write_text(text, encoding="utf-8")
    if not rows:
        quick.append(Finding("ERROR", "no machine files: nothing on the plate is milled or lasered"))
    everything = quick + [f for r in rows for f in r["findings"]]
    report: dict[str, Any] = {"built_at": datetime.datetime.now().isoformat(timespec="seconds"), "state": _state_hash(p),
              "kind": KIND, "previews": {}, "depth": p.thickness, "layers": rows, "machines": machines,
              "findings": quick, "errors": sum(f.level == "ERROR" for f in everything),
              "warnings": sum(f.level == "WARNING" for f in everything),
              "project_md": rel(sheet) if rows else None}
    report = _jsonable(report)
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def _build_laser(p: Plate, res: Resolved, laser, rel, index: int) -> tuple[dict, dict, str]:
    """The laser's SVG, read back like any other file: the laser checker on it, and the burn preview of what it
    burns (fills, and lines at beam width). Returns the report row, the machine entry and the setup sheet's part."""
    out, burn = p.out, BurnSettings()
    layers = laser_layers(p, res)
    svg = write_layers(out / f"{p.slug}_laser.svg", p.stock.width, p.stock.length, layers, p.slug)
    cut = next((PALETTE[layer] for layer, mode, _ in layers if mode == "cut"), PALETTE[DEFAULT_LAYER["cut"]])
    parsed = read_svg(svg, cut_color=cut)
    tool = {PALETTE[t] for t in TOOL_LAYERS}
    parsed.lines = [ln for ln in parsed.lines if ln[2] not in tool]  # judged as it burns: tool layers never do
    findings = check_svg(parsed, laser, Limits(spot=burn.beam))
    if not any(mode == "cut" for _, mode, _ in layers):  # engraving only: nothing to cut is no warning here
        findings = [f for f in findings if not f.text.startswith("no cut lines")]
    burnt = [LineString(np.vstack([s.points, s.points[:1]]) if s.closed else s.points).buffer(burn.beam / 2)
             for s, _, _ in parsed.lines if len(s.points) >= 2]
    engrave = unary_union([parsed.engrave(), *burnt])
    png = out / f"{p.slug}_laser_burn.png"
    render_burn(parsed, burn, png, engrave=engrave)
    cut_length = sum(LineString(np.vstack([s.points, s.points[:1]]) if s.closed else s.points).length
                     for s in parsed.cuts if len(s.points) >= 2)
    name = f"{p.slug}_laser"
    row = {"index": index, "name": f"{p.name} (laser)", "label": name, "machine": laser.id, "kind": "laser",
           "findings": findings, "files": [rel(svg)], "cut_length": cut_length, "engrave_area": engrave.area,
           "previews": [{"path": rel(png), "caption": "Burn preview (simulated): fills and lines burnt in, dark lines "
                                                     "= cuts. Power and speed are set in LightBurn"}],
           "stock": [p.stock.width, p.stock.length, p.thickness]}
    entry = {"machine": laser.id, "title": laser.title, "kind": "laser", "viewer": None, "findings": [],
             "loads": [{"name": name, "material": f"{p.stock.material} {p.thickness:g} mm", "parts": [p.name],
                        "files": [rel(svg)], "tools": [], "cut_length": cut_length, "engrave_area": engrave.area,
                        "preview": rel(png), "findings": findings}],
             "cut_length": cut_length, "files": 1}
    names: dict[str, list[str]] = {}
    for c, _ in res.lasers:
        names.setdefault(layer_of(c), []).append(f"{c.id} {c.name}".strip())
    what = {"fill": "Fill", "line": "Line", "cut": "Line, cuts through"}
    lines = [f"## Laser: {laser.title} (`{laser.id}`)", "",
             f"File: `{svg.name}` ({p.stock.width:g} x {p.stock.length:g} mm, the board; Y up from its front-left "
             f"corner). Burn preview (simulated): `{png.name}`.", "",
             f"Power and speed are set per layer in {laser.software or 'the laser software'}, not here.", "",
             "| Layer | Colour | Mode | Plate colours |", "|---|---|---|---|"]
    for layer, mode, _ in layers:
        if layer == "T1":
            lines.append(f"| T1 | {PALETTE['T1']} | tool layer, not burnt | alignment marks A and B for Print and Cut |")
        elif layer == "T2":
            lines.append(f"| T2 | {PALETTE['T2']} | tool layer, not burnt | the board's outline |")
        elif layer == MARK_LAYER and res.marks and p.laser.order == "laser-first":
            lines.append(f"| {layer} | {PALETTE[layer]} | Line | alignment marks A and B (the mill zeroes on A) |")
        else:
            lines.append(f"| {layer} | {PALETTE[layer]} | {what[mode]} | {', '.join(names.get(layer, []))} |")
    if res.marks:
        (ax, ay), (bx, by) = res.marks
        lines += ["", ("Alignment marks (burnt crosshairs, the mill zeroes on A)" if p.laser.order == "laser-first"
                       else "Alignment marks (milled dimples, Print and Cut aims at their centres)")
                  + f": A at X{ax:g} Y{ay:g}, B at X{bx:g} Y{by:g}."]
    lines += ["", "Checks (the SVG read back):", "", *[f"- {f}" for f in findings], ""]
    return row, entry, "\n".join(lines)


def _steps_md(p: Plate, res: Resolved) -> list[str]:
    order = "laser first" if res.milled and res.lasered and p.laser.order == "laser-first" else "mill first"
    out = ["## Job steps" + (f" ({order})" if res.milled and res.lasered else ""), ""]
    n = 0
    for setup in steps(p, res):
        out += [f"**{setup['title']}** ({', '.join(f'`{f}`' for f in setup['files'])})", ""]
        for t in setup["steps"]:
            n += 1
            out.append(f"{n}. {t}")
        out.append("")
    return out


def simulate(p: Plate, by: str = "python", layers: Layers | None = None) -> dict:
    """Build every file and check and simulate what was written. A build is no decision: project.json stays.
    `layers`: the layered mode, for a plate in it (see `plate_service`)."""
    report = layers.build(p) if layers else build(p)
    return {"step": "simulate", "message": f"{report['errors']} errors, {report['warnings']} warnings", "report": report}


def export(p: Plate, by: str = "python", layers: Layers | None = None) -> dict:
    """The machine files and setup sheet (built again if the plate changed since), and a zip of them."""
    if layers is None:
        _single(p)
    report = last_report(p)
    if report is None or report.get("stale"):
        report = layers.build(p) if layers else build(p)
    zpath = p.out / f"{p.slug}-files.zip"
    skip = {zpath.name, "report.json"}
    files = [f for f in sorted(p.out.rglob("*")) if f.is_file() and f.name not in skip]
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.relative_to(p.out).as_posix())
    msg = (f"{report['errors']} errors: DO NOT RUN, see {report['project_md']}" if report["errors"] else
           f"{len(files)} files, {report['warnings']} warnings") + f"; zip: {_rel(p, zpath)}"
    _log(p, "export", msg, by)
    p.save()
    return {"step": "export", "message": msg, "report": report, "zip": _rel(p, zpath),
            "files": [_rel(p, f) for f in files]}


def last_report(p: Plate) -> dict | None:
    path = p.out / "report.json"
    if not path.exists():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if report.get("kind") != KIND:  # another kind's report
        return None
    report["stale"] = report.get("state") != _state_hash(p)
    return report


def _state_hash(p: Plate) -> str:
    """The plate as built: everything but its name and history, the uploaded files and the local settings."""
    d = asdict(p)
    for k in ("folder", "history", "name"):
        d.pop(k)
    mill = load_machine(p.machine).mill
    d["settings"] = [settings.machine(p.machine)["fields"], settings.tools(mill.tools) if mill else None]
    h = hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode())
    for o in p.objects:
        if o.source.startswith("file:") and (p.folder / o.source[5:]).is_file():
            h.update((p.folder / o.source[5:]).read_bytes())
    return h.hexdigest()[:12]


def _rel(p: Plate, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return Path(path).relative_to(p.folder).as_posix()
    except ValueError:
        return str(path)


# ---------------------------------------------------------------- views for the app and the command line

def credits(p: Plate) -> list[str]:
    """The attributions the plate's icons need (CC BY), for the setup sheet."""
    return motifs.credits(o.source for o in p.objects if not o.source.startswith(("shape:", "text:", "file:")))


def _icons(r: float) -> list[dict]:
    """The libraries for the workbench: light path data, and whether each one fits the cutter at its drawn size."""
    return _icons_of(r, motifs.signature())


@lru_cache(maxsize=4)
def _icons_of(r: float, signature: tuple) -> list[dict]:
    return [{k: v for k, v in m.items() if k != "geom"} | {"d": path_d(m["geom"], tol=0.3),
                                                          "fits": fine(m["geom"], r).is_empty}
            for m in motifs.listing()]


def library(p: Plate) -> dict:
    """What the workbench offers: mills, materials, the machine's cutters, the motifs, shapes and operations."""
    machine = load_machine(p.machine)
    tools = load_tools(machine.mill.tools) if machine.mill else {}
    return {
        "machines": [{"id": m, "title": load_machine(m).title, "kind": load_machine(m).kind} for m in machine_ids()],
        "materials": [{"id": m.id, "title": m.title, "thicknesses": list(m.thicknesses), "sheet": list(m.sheet),
                       "verify": m.verify, "color": m.color} for m in load_materials().values()],
        "tools": [{"id": t.id, "diameter": t.diameter, "type": t.type, "owned": t.owned,
                   "flute_length": t.flute_length} for t in tools.values()],
        "motifs": _icons(tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else 0.0),
        "sets": motifs.icon_sets(), "fonts": list(motifs.FONTS),
        "shapes": list(SHAPES),
        "ops": [{"id": k, "machine": v[0], "label": v[1], "depth": v[2]} for k, v in OPS.items()],
        "depths": list(DEPTHS),
        "lasers": [{"id": m, "title": load_machine(m).title, "handoff": load_machine(m).as_laser().handoff}
                   for m in laser_ids()],
        "layers": [{"id": k, "rgb": PALETTE[k]} for k in LAYERS], "orders": list(ORDERS),
    }


def _result(p: Plate, res: Resolved, tools: dict) -> dict:
    """What each operation makes, for the result view: SVG path data in stock coordinates."""
    return {"part": path_d(res.part), "cut": res.cut,
            "pockets": [{"colour": c.id, "depth": c.depth, "d": path_d(g)} for c, g in res.pockets],
            "grooves": [{"colour": c.id, "depth": c.depth, "d": path_d(g)} for c, g in res.grooves],
            "holes": [{"colour": c.id, "d": path_d(g)} for c, g in res.holes],
            "traces": [{"colour": c.id, "depth": c.depth, "d": path_d(_area(p, c.id, g))} for c, g in res.traces
                       if not g.is_empty],
            "lasers": [{"colour": c.id, "mode": MODE[c.op], "d": path_d(unary_union(
                polygons(g) + [ln.buffer(LASER_LINE / 2) for ln in line_parts(g)])),
                "outline": c.op != "laser-fill"} for c, g in res.lasers if not g.is_empty],
            "marks": [{"name": n, "x": x, "y": y} for n, (x, y) in zip("AB", res.marks)],
            "mark_arm": MARK_ARM, "mark_ring": MARK_RING if p.laser.order == "laser-first"
            else dimple(tools[p.mill.cut_tool].radius) if p.mill.cut_tool in tools else MARK_RING}


def view(p: Plate, layers: Layers | None = None) -> dict:
    """Everything the workbench shows: the plate, colours, objects as SVG path data (stock coordinates, Y up),
    what each operation mills, the quick checks with their fixes, and the last build."""
    res = resolve(p)
    machine = load_machine(p.machine)
    tools = load_tools(machine.mill.tools) if machine.mill else {}
    layered = None
    if layers is not None:      # a layered piece
        layered = layers.view(p, lambda sp, r: _result(sp, r, tools))
        found, fixes = layered.pop("findings"), layered.pop("fixes")
    else:
        found, fixes = check(p, res)
    objects = []
    for o in p.objects:
        v = asdict(o)
        g = res.geoms.get(o.id)
        if g is None:
            v.update(d="", bounds=None, dims=[0, 0], error=next((f.text for f in res.errors if o.id in f.text), "error"))
        else:
            pieces = res.pieces[o.id]
            gone = lost(p, pieces, tools)
            x0, y0, x1, y1 = g.bounds
            v.update(d=path_d(g), bounds=[x0, y0, x1, y1], dims=[x1 - x0, y1 - y0], error=None,
                     fine=path_d(gone) if not gone.is_empty else "",
                     pieces=[{"colour": cid, "d": path_d(_area(p, cid, q)), "lines": is_lines(q)}
                             for cid, q in pieces.items()],
                     svg_colours=[{"rgb": rgb, "colour": o.parts.get(rgb, o.colour)}
                                  for rgb in svg_colours(o, p.folder)] if not o.source.startswith(("shape:", "text:"))
                     else [])
        objects.append(v)
    state = asdict(p)
    del state["folder"]
    state["history"] = state["history"][-30:]
    zpath = p.out / f"{p.slug}-files.zip"
    report = last_report(p)
    zipped = report and zpath.exists() and zpath.stat().st_mtime >= (p.out / "report.json").stat().st_mtime
    mat = load_materials().get(p.stock.material)
    laser = laser_machine(p)
    return _jsonable({
        "kind": KIND, "name": p.name, "state": state,
        "machine": {"id": machine.id, "title": machine.title, "kind": machine.kind,
                    "work_area": list(machine.work_area),
                    "clamp_area": list(machine.mill.clamp_area) if machine.mill else None,
                    "max_spoilboard_cut": machine.mill.max_spoilboard_cut if machine.mill else None},
        "stock": {**asdict(p.stock), "through": p.through, "used": p.thickness,
                  "material_title": mat.title if mat else p.stock.material, "verify": mat.verify if mat else "",
                  "color": mat.color if mat else "#e2cfa8", "in_stock": bool(mat and mat.in_stock(p.stock.thickness))},
        "colours": [asdict(c) | {"machine": OPS[c.op][0], "label": OPS[c.op][1], "depth_kind": OPS[c.op][2],
                                 "mode": MODE.get(c.op), "layer_used": layer_of(c) if c.op in MODE else None,
                                 "computed": p.depth(c), "tool": c.tool, "tool_used": _tool_of(p, c),
                                 "count": sum(c.id in _colours_of(o) for o in p.objects)} for c in p.colours],
        "objects": objects,
        "result": None if layered else _result(p, res, tools), "layered": layered,
        "laser": {"machine": laser.id if laser else None,
                  "title": laser.title if laser else None, "used": res.lasered, "both": res.milled and res.lasered},
        "credits": credits(p),
        "steps": layered.pop("steps") if layered else steps(p, res),
        "findings": found, "fixes": fixes, "library": library(p), "report": report,
        "zip": _rel(p, zpath) if zipped else None})


def steps(p: Plate, res: Resolved | None = None) -> list[dict]:
    """The job steps in order: one setup per machine (the one that runs first first), its steps (one per tool file
    and operation) and files."""
    _single(p)
    res = res or resolve(p)
    j = job(p, res)
    by_tool: dict[str, list[str]] = {}
    for op in j.operations:
        by_tool.setdefault(op.tool, []).append(f"{op.label} ({op.depth:g} mm)")
    machine = load_machine(p.machine)
    both = res.milled and res.lasered
    first = both and p.laser.order == "laser-first"
    if first and res.marks:
        (ax, ay), (bx, by) = res.marks
        cmd = f" (Grbl: `G10 L20 P1 X{ax:g} Y{ay:g}`)" if machine.controller == "grbl" else ""
        out = ["Clamp the board, the laser's work face up, its squared edge along X",
               f"Jog the cutter tip over the centre of the burnt mark A and set the work zero there to X{ax:g} "
               f"Y{ay:g}{cmd}; Z0 on the top. Jog to X{bx:g} Y{by:g}: the tip must be over mark B, or the board "
               f"lies turned"]
    else:
        out = [f"Clamp the {p.stock.width:g} x {p.stock.length:g} mm board"
               + (", its squared edge along X" if first else "")
               + (" (keep the clamps off the marks at " + " and ".join(f"X{x:g} Y{y:g}" for x, y in res.marks) + ")"
                  if res.marks else "")
               + ", zero X0 Y0 on its front-left corner and Z0 on its top"]
    files = []
    for n, (tid, labels) in enumerate(by_tool.items(), 1):
        name = f"{p.slug}_{n}_{tid}.nc" if len(by_tool) > 1 else f"{p.slug}.nc"
        files.append(name)
        out.append(f"{'Put in' if n == 1 else 'Change to'} {tid}" + (", zero Z again" if n > 1 else "")
                   + f", run {name}: " + "; ".join(labels))
    if res.cut:
        out.append("Leave the plate in the board (the tabs hold it) and take the whole board to the laser"
                   if both and not first else "Break the tabs, sand the edges")
    mill = [{"machine": machine.id, "title": machine.title, "kind": "mill", "steps": out, "files": files}] \
        if by_tool else []
    laser = laser_machine(p)
    if not res.lasered or laser is None:
        return mill
    soft = laser.software or "the laser software"
    used = laser_layers(p, res)
    table = "; ".join(f"{layer} {mode}" + (f" ({names})" if names else "") for layer, mode, names in
                      [(l, m, "alignment marks A and B" if l == MARK_LAYER
                        else ", ".join(c.name or c.id for c, _ in res.lasers if layer_of(c) == l)) for l, m, _ in used
                       if l not in TOOL_LAYERS])
    out = ["Lay the board on the laser bed, face up" + (", its squared edge along X" if first else "")
           + (" (the plate still in it)" if both and not first and res.cut else ""),
           f"Open {p.slug}_laser.svg in {soft}. Layers: {table}. Set power and speed per layer for "
           f"{p.stock.material} (a test on scrap first)",
           "Focus on the board's top" + (" (autofocus)" if laser.laser.autofocus else "")]
    if res.marks and not first:
        out.append("Line up on the milled marks with Print and Cut (Tools menu, VERIFY the names in your LightBurn): "
                   "select both marks on tool layer T1, jog the red dot to the centre of the milled mark A and set the "
                   "first point, then mark B and the second point, then align the target points")
    elif res.marks:
        out.append(f"Place the job so its outline on tool layer T2 (the board) lies on the board; a few mm off is fine: "
                   f"marks A and B burn with it (layer {MARK_LAYER}), and the mill takes its zero from them")
    else:
        out.append("Place the job by the board's front-left corner: the SVG is the board, its outline on tool layer T2 "
                   "(VERIFY in LightBurn: job origin bottom-left, start from the user origin at the corner)")
    out.append("Frame it, then start")
    if both and not first and res.cut:
        out.append("Break the tabs, sand the edges")
    elif any(c.op == "laser-cut" for c, _ in res.lasers) and not both:
        out.append("Take the parts out")
    lasered = [{"machine": laser.id, "title": laser.title, "kind": "laser", "steps": out,
                "files": [f"{p.slug}_laser.svg"]}]
    return lasered + mill if first else mill + lasered


def laser_layers(p: Plate, res: Resolved) -> list[tuple[str, str, BaseGeometry]]:
    """What goes into the hand-off SVG: (LightBurn layer, mode, geometry), the laser colours merged per layer, the
    alignment marks (to burn on the marks' layer when the laser runs first, else on tool layer T1 for Print and
    Cut) and the board's outline on tool layer T2."""
    merged: dict[tuple[str, str], list[BaseGeometry]] = {}
    for c, g in res.lasers:
        merged.setdefault((layer_of(c), MODE[c.op]), []).append(g)
    out: list[tuple[str, str, BaseGeometry]] = []
    for (layer, mode), gs in sorted(merged.items()):
        areas = unary_union([q for g in gs for q in polygons(g)] or [Polygon()])
        out.append((layer, mode, GeometryCollection(polygons(areas) + [ln for g in gs for ln in line_parts(g)])))
    if res.marks:
        first = p.laser.order == "laser-first"
        machine = load_machine(p.machine)
        tools = load_tools(machine.mill.tools) if machine.mill else {}
        ring = MARK_RING if first or p.mill.cut_tool not in tools else dimple(tools[p.mill.cut_tool].radius)
        crosses = MultiLineString([ln.coords for x, y in res.marks for ln in mark_lines(x, y, ring)])
        out.append((MARK_LAYER if first else "T1", "line", crosses))
    out.append(("T2", "line", res.stock))
    return out


def projects(root: Path = ROOT) -> list[dict]:
    """Plate projects under projects/ and private/."""
    return [{"folder": f"{where}/{state.parent.name}", "name": state.parent.name, "private": where == "private",
             "kind": KIND}
            for where in ROOTS for state in sorted((root / where).glob(f"*/{STATE}")) if is_plate(state.parent)]


def summary(p: Plate, layers: Layers | None = None) -> str:
    """The plate as text: for the command line and for an agent to read."""
    res = resolve(p)
    found, fixes = layers.check(p) if layers else check(p, res)
    lines = [f"Plate {p.name} ({p.folder}): {p.stock.width:g} x {p.stock.length:g} mm {p.stock.material} "
             f"{p.stock.thickness:g} mm" + (f", measured {p.stock.measured:g}" if p.stock.measured else ", NOT measured")
             + f", on {p.machine}, cutter {p.mill.cut_tool}",
             f"  colours (`gcodile plate colour {p.folder} <id> op=... depth=...`):"]
    for c in p.colours:
        d = p.depth(c)
        n = sum(c.id in _colours_of(o) for o in p.objects)
        lines.append(f"    {c.id} {c.rgb} {c.name or '-'}: {OPS[c.op][1]}" + (f", {d:g} mm" if d else "")
                     + (f", LightBurn layer {layer_of(c)}" if c.op in MODE else "")
                     + (f", tool {c.tool}" if c.tool else "") + ("" if c.output else ", OUTPUT OFF") + f", {n} objects")
    if any(c.op in MODE for c in p.colours):
        laser = laser_machine(p)
        lines.append(f"  laser: {laser.id if laser else 'NONE'}, {p.laser.order}"
                     + (", squared edge" if p.laser.squared else ", edge not squared")
                     + (", alignment marks " + (" ".join(f"{n} {x:g},{y:g}" for n, (x, y) in zip("AB", res.marks))
                                                or "(none: one machine only)") if p.laser.marks else ", marks off")
                     + f" (`gcodile plate set {p.folder} order=... squared=yes marks=no laser_machine=...`)")
    if layers is not None:
        lines += layers.summary(p)
    lines.append(f"  objects (`gcodile plate place {p.folder} <source> ...`):")
    for o in p.objects:
        g = res.geoms.get(o.id)
        size = f"{g.bounds[2] - g.bounds[0]:.0f} x {g.bounds[3] - g.bounds[1]:.0f} mm" if g is not None else "BROKEN"
        lines.append(f"    {o.id}: {o.source} at {o.x:g}, {o.y:g}, scale {o.scale:g}, turn {o.rotate:g}"
                     + (", mirrored" if o.mirror else "") + f", colour {o.colour}"
                     + (f", font {o.font}" if o.source.startswith("text:") else "")
                     + "".join(f", {rgb} -> {cid}" for rgb, cid in o.parts.items()) + f", {size}"
                     + (f", on {cast(PlateLayer, layers.layer_of(p, o)).id}" if layers is not None else ""))
    for s in (layers.steps(p) if layers else steps(p, res)):
        lines.append(f"  {s['title']}:")
        lines += [f"    {k}. {t}" for k, t in enumerate(s["steps"], 1)]
    lines += [f"  {f}" for f in found if f.level != "INFO"]
    lines += [f"  fix: {fx['text']}" for fx in fixes]
    rep = last_report(p)
    if rep:
        lines.append(f"  last build {rep['built_at']}: {rep['errors']} errors, {rep['warnings']} warnings"
                     + (" (OUTDATED: the plate changed since)" if rep["stale"] else "") + f"; {rep['project_md']}")
    else:
        lines.append(f"  not built yet: `gcodile plate simulate {p.folder}`")
    return "\n".join(lines)


