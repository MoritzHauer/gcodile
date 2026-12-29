"""The project's state: project.json and its dataclasses, loading and saving, the traced image."""
from __future__ import annotations

import datetime
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from ..problems import InputError
from ..trace import Trace, trace_image

STATE = "project.json"


VERSION = 1                 # project.json's format version, written on save; a file without one is version 1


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


class WorkflowError(InputError):
    """A step cannot run in the project's current state (the message says what is missing)."""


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
    material: str = "multiplex"             # gcodile/data/tools/materials.toml
    thickness: float = 3.0
    machine: str = ""                       # gcodile/data/machines/<id>.toml; its kind decides the process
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
    direction: str = "conventional"         # how the walls that stay are cut: conventional | climb (ops.DIRECTIONS)
    overcut: float = 0.8                    # through cuts reach this far into the spoilboard
    margin: float = 15.0                    # stock around each part (the board to clamp, it does not move X0 Y0)
    round: bool = True                      # round each sheet to what the cut tool can make
    air_frame: bool = False                 # every mill file traces its outer bound at Z3 first, then waits 3 s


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
        data = {"version": VERSION, **data}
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
    check_version(d, path)
    _known(Project, d, STATE, skip={"folder"})
    return Project(
        folder=folder, name=d.get("name") or folder.name, image=d.get("image"),
        trace=_make(TraceSettings, d.get("trace", {}), "trace"),
        layers=[_make(LayerSpec, l, f"layers[{i}]") for i, l in enumerate(d.get("layers", []))],
        objects=[_make(ObjectSpec, o, f"objects[{i}]") for i, o in enumerate(d.get("objects", []))],
        shapes={str(k): v for k, v in d.get("shapes", {}).items()}, shapes_trace=d.get("shapes_trace", ""),
        mill=_make(MillSettings, d.get("mill", {}), "mill"), laser=_make(LaserSettings, d.get("laser", {}), "laser"),
        history=d.get("history", []))


def check_version(d: dict, path: Path) -> None:
    """Take the format version out of a project.json's data (image workflow or plate). A file without one is
    version 1, from before the version was written; a newer version is refused with one sentence."""
    v = d.pop("version", VERSION)
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise WorkflowError(f"{path}: 'version' must be a whole number from 1, not {v!r}")
    if v > VERSION:
        raise WorkflowError(f"{path} is version {v} of {STATE}, made by a newer gcodile; this one reads version "
                            f"{VERSION}. Update gcodile to open it.")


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
