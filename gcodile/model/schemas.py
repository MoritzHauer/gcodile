"""Plain-data serialization and JSON Schema definitions (Draft 2020-12) for `gcodile.model`.

No external schema library is required at runtime; `jsonschema` (a dev dependency) validates
instances against `gcodile/data/schemas/model.schema.json` and `findings.schema.json` in tests.

The external contracts' schemas (`CONTRACT_SCHEMAS`: the package and inlay results, the progress line,
`pair.json`, the settings answer, `project.json` and the v3 hello and library answers) are written by hand in
`gcodile/data/schemas/` and read with `load_schema`; `tests/test_contract_schemas.py` and the tests of each writer
hold the code to them.
"""
from __future__ import annotations

import json
from importlib import resources
from typing import Any, TypeVar

from .errors import Finding
from .findings import FINDING_CODES, SEVERITIES
from .geometry import PathSet, Polygon2D, Region, Ring2D
from .operations import (
    JobSpec,
    OperationSpec,
    PocketSpec,
    ProfileSpec,
    TabsSpec,
    TraceSpec,
    VCarveSpec,
    VEngraveSpec,
)
from .previews import DrawingPreview, ToolpathPreview, VerifiedFileSummary
from .types import (
    LaserSpec,
    LibraryData,
    Machine,
    Material,
    MillSpec,
    Move,
    PostContext,
    Preset,
    Provenance,
    StockData,
    Tool,
    Toolpath,
)
from .vprofile import VProfile

SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
MODEL_SCHEMA_ID = "https://github.com/MoritzHauer/cnc-gcodile/model.schema.json"
FINDINGS_SCHEMA_ID = "https://github.com/MoritzHauer/cnc-gcodile/findings.schema.json"

_OP_KIND_BY_TYPE: dict[type, str] = {
    ProfileSpec: "profile",
    PocketSpec: "pocket",
    TraceSpec: "trace",
    VCarveSpec: "vcarve",
    VEngraveSpec: "vengrave",
}
_OP_TYPE_BY_KIND: dict[str, type] = {kind: cls for cls, kind in _OP_KIND_BY_TYPE.items()}

T = TypeVar("T")


# ---------------------------------------------------------------- serialization

def to_dict(obj: Any) -> Any:
    """Serialize any `gcodile.model` dataclass instance into JSON-compatible plain data."""
    if isinstance(obj, Ring2D):
        return {"points": [[float(x), float(y)] for x, y in obj.points]}
    if isinstance(obj, Polygon2D):
        return {"outer": to_dict(obj.outer), "holes": [to_dict(h) for h in obj.holes]}
    if isinstance(obj, Region):
        return {"polygons": [to_dict(p) for p in obj.polygons]}
    if isinstance(obj, PathSet):
        return {"lines": [[[float(x), float(y)] for x, y in line] for line in obj.lines]}
    if isinstance(obj, Provenance):
        return {"note": obj.note, "flag": obj.flag}
    if isinstance(obj, MillSpec):
        return {
            "tools": obj.tools,
            "clamp_area": [float(v) for v in obj.clamp_area],
            "spindle": obj.spindle,
            "spindle_rpm": [int(obj.spindle_rpm[0]), int(obj.spindle_rpm[1])],
            "spindle_control": obj.spindle_control,
            "collets": [float(v) for v in obj.collets],
            "max_feed": float(obj.max_feed),
            "rapid_feed": float(obj.rapid_feed),
            "max_spoilboard_cut": float(obj.max_spoilboard_cut),
            "safe_z": float(obj.safe_z),
            "rapid_feed_z": None if obj.rapid_feed_z is None else float(obj.rapid_feed_z),
            "acceleration": None if obj.acceleration is None else float(obj.acceleration),
            "z_acceleration": None if obj.z_acceleration is None else float(obj.z_acceleration),
            "junction_deviation": None if obj.junction_deviation is None else float(obj.junction_deviation),
            "arcs": bool(obj.arcs),
            "dialect": str(obj.dialect),
        }
    if isinstance(obj, LaserSpec):
        return {
            "source": obj.source,
            "power_w": float(obj.power_w),
            "motion": obj.motion,
            "autofocus": bool(obj.autofocus),
            "handoff": obj.handoff,
        }
    if isinstance(obj, Machine):
        return {
            "id": obj.id,
            "title": obj.title,
            "kind": obj.kind,
            "controller": obj.controller,
            "software": obj.software,
            "work_area": [float(v) for v in obj.work_area],
            "docs": obj.docs,
            "mill": None if obj.mill is None else to_dict(obj.mill),
            "laser": None if obj.laser is None else to_dict(obj.laser),
        }
    if isinstance(obj, Material):
        return {
            "id": obj.id,
            "title": obj.title,
            "preset": obj.preset,
            "thicknesses": [float(t) for t in obj.thicknesses],
            "sheet": [float(obj.sheet[0]), float(obj.sheet[1])],
            "verify": obj.verify,
            "color": obj.color,
        }
    if isinstance(obj, StockData):
        return {
            "size_x": float(obj.size_x),
            "size_y": float(obj.size_y),
            "thickness": float(obj.thickness),
            "material": obj.material,
            "origin": [float(obj.origin[0]), float(obj.origin[1])],
        }
    if isinstance(obj, Preset):
        return {
            "rpm": int(obj.rpm),
            "feed": float(obj.feed),
            "plunge": float(obj.plunge),
            "stepdown": float(obj.stepdown),
        }
    if isinstance(obj, Tool):
        return {
            "id": obj.id,
            "type": obj.type,
            "diameter": float(obj.diameter),
            "flutes": int(obj.flutes),
            "flute_length": float(obj.flute_length),
            "presets": {k: to_dict(v) for k, v in obj.presets.items()},
            "owned": bool(obj.owned),
            "angle": None if obj.angle is None else float(obj.angle),
            "tip_flat": float(obj.tip_flat),
            "shank_diameter": None if obj.shank_diameter is None else float(obj.shank_diameter),
            "verify": obj.verify,
        }
    if isinstance(obj, Move):
        return {
            "x": float(obj.x),
            "y": float(obj.y),
            "z": float(obj.z),
            "feed": None if obj.feed is None else float(obj.feed),
        }
    if isinstance(obj, Finding):
        return {
            "level": obj.level,
            "text": obj.text,
            "code": obj.code,
            "value": None if obj.value is None else float(obj.value),
        }
    if isinstance(obj, Toolpath):
        return {
            "tool_id": obj.tool_id,
            "rpm": int(obj.rpm),
            "moves": [to_dict(m) for m in obj.moves],
            "label": obj.label,
            "findings": [to_dict(f) for f in obj.findings],
        }
    if isinstance(obj, PostContext):
        return {
            "job_name": obj.job_name,
            "machine": to_dict(obj.machine),
            "stock": to_dict(obj.stock),
            "tool": to_dict(obj.tool),
            "air_frame": bool(obj.air_frame),
            "arcs": bool(obj.arcs),
            "precision": int(obj.precision),
        }
    if isinstance(obj, LibraryData):
        return {
            "machine": to_dict(obj.machine),
            "tools": {k: to_dict(v) for k, v in obj.tools.items()},
            "materials": {k: to_dict(v) for k, v in obj.materials.items()},
        }
    if isinstance(obj, VProfile):
        return {
            "tool_id": obj.tool_id,
            "angle": float(obj.angle),
            "tip": float(obj.tip),
            "diameter": float(obj.diameter),
            "length": float(obj.length),
        }
    if isinstance(obj, TabsSpec):
        return {"count": int(obj.count), "width": float(obj.width), "height": float(obj.height)}
    if isinstance(obj, ProfileSpec):
        return {
            "kind": "profile",
            "shape": to_dict(obj.shape),
            "tool": obj.tool,
            "depth": float(obj.depth),
            "side": obj.side,
            "direction": obj.direction,
            "stepdown": None if obj.stepdown is None else float(obj.stepdown),
            "feed": None if obj.feed is None else float(obj.feed),
            "plunge": None if obj.plunge is None else float(obj.plunge),
            "rpm": None if obj.rpm is None else int(obj.rpm),
            "tabs": None if obj.tabs is None else to_dict(obj.tabs),
            "ramp_length": float(obj.ramp_length),
            "label": obj.label,
        }
    if isinstance(obj, PocketSpec):
        return {
            "kind": "pocket",
            "shape": to_dict(obj.shape),
            "tool": obj.tool,
            "depth": float(obj.depth),
            "stepover": float(obj.stepover),
            "stepdown": None if obj.stepdown is None else float(obj.stepdown),
            "feed": None if obj.feed is None else float(obj.feed),
            "plunge": None if obj.plunge is None else float(obj.plunge),
            "rpm": None if obj.rpm is None else int(obj.rpm),
            "ramp_length": float(obj.ramp_length),
            "label": obj.label,
            "direction": obj.direction,
            "link_clearance": float(obj.link_clearance),
            "open_edges": bool(obj.open_edges),
            "clearance": None if obj.clearance is None else to_dict(obj.clearance),
        }
    if isinstance(obj, TraceSpec):
        return {
            "kind": "trace",
            "lines": to_dict(obj.lines),
            "tool": obj.tool,
            "depth": float(obj.depth),
            "stepdown": None if obj.stepdown is None else float(obj.stepdown),
            "feed": None if obj.feed is None else float(obj.feed),
            "plunge": None if obj.plunge is None else float(obj.plunge),
            "rpm": None if obj.rpm is None else int(obj.rpm),
            "label": obj.label,
        }
    if isinstance(obj, VCarveSpec):
        return {
            "kind": "vcarve",
            "region": to_dict(obj.region),
            "open_lines": to_dict(obj.open_lines),
            "tool": obj.tool,
            "max_depth": float(obj.max_depth),
            "reference_z": float(obj.reference_z),
            "stepdown": None if obj.stepdown is None else float(obj.stepdown),
            "feed": None if obj.feed is None else float(obj.feed),
            "plunge": None if obj.plunge is None else float(obj.plunge),
            "rpm": None if obj.rpm is None else int(obj.rpm),
            "label": obj.label,
            "clearing": list(obj.clearing),
            "ridge": float(obj.ridge),
            "clear_floor": bool(obj.clear_floor),
        }
    if isinstance(obj, VEngraveSpec):
        return {
            "kind": "vengrave",
            "region": to_dict(obj.region),
            "open_lines": to_dict(obj.open_lines),
            "tool": obj.tool,
            "width": None if obj.width is None else float(obj.width),
            "max_depth": None if obj.max_depth is None else float(obj.max_depth),
            "stepdown": None if obj.stepdown is None else float(obj.stepdown),
            "feed": None if obj.feed is None else float(obj.feed),
            "plunge": None if obj.plunge is None else float(obj.plunge),
            "rpm": None if obj.rpm is None else int(obj.rpm),
            "label": obj.label,
        }
    if isinstance(obj, JobSpec):
        return {
            "name": obj.name,
            "machine_id": obj.machine_id,
            "stock": to_dict(obj.stock),
            "operations": [to_dict(op) for op in obj.operations],
            "notes": list(obj.notes),
            "air_frame": bool(obj.air_frame),
            "arcs": bool(obj.arcs),
            "tool_order": list(obj.tool_order),
        }
    if isinstance(obj, VerifiedFileSummary):
        return {
            "name": obj.name,
            "tool_id": obj.tool_id,
            "rpm": int(obj.rpm),
            "minutes": float(obj.minutes),
            "findings": [to_dict(f) for f in obj.findings],
        }
    if isinstance(obj, DrawingPreview):
        return {
            "stock": to_dict(obj.stock),
            "shapes": [[label, to_dict(reg)] for label, reg in obj.shapes],
        }
    if isinstance(obj, ToolpathPreview):
        return {
            "tool_id": obj.tool_id,
            "moves": [to_dict(m) for m in obj.moves],
        }
    raise TypeError(f"unsupported model type: {type(obj).__name__}")


def _opt_float(v: Any) -> float | None:
    return None if v is None else float(v)


def _opt_int(v: Any) -> int | None:
    return None if v is None else int(v)


def operation_from_dict(data: dict[str, Any]) -> OperationSpec:
    """Deserialize a tagged operation dict (`kind`: profile | pocket | trace | vcarve | vengrave)."""
    kind = data["kind"]
    cls = _OP_TYPE_BY_KIND.get(kind)
    if cls is None:
        raise ValueError(f"unknown operation kind: {kind!r}")
    return from_dict(cls, data)


def from_dict(cls: type[T], data: dict[str, Any]) -> T:
    """Deserialize plain JSON-compatible data back into a `gcodile.model` dataclass."""
    if cls is Ring2D:
        return Ring2D(points=tuple((float(p[0]), float(p[1])) for p in data["points"]))  # type: ignore[return-value]
    if cls is Polygon2D:
        return Polygon2D(
            outer=from_dict(Ring2D, data["outer"]),
            holes=tuple(from_dict(Ring2D, h) for h in data.get("holes", ())),
        )  # type: ignore[return-value]
    if cls is Region:
        return Region(polygons=tuple(from_dict(Polygon2D, p) for p in data["polygons"]))  # type: ignore[return-value]
    if cls is PathSet:
        return PathSet(
            lines=tuple(tuple((float(p[0]), float(p[1])) for p in line) for line in data["lines"])
        )  # type: ignore[return-value]
    if cls is Provenance:
        return Provenance(note=str(data["note"]), flag=data.get("flag"))  # type: ignore[return-value]
    if cls is MillSpec:
        return MillSpec(
            tools=str(data["tools"]),
            clamp_area=tuple(float(v) for v in data["clamp_area"]),
            spindle=str(data["spindle"]),
            spindle_rpm=(int(data["spindle_rpm"][0]), int(data["spindle_rpm"][1])),
            spindle_control=str(data["spindle_control"]),
            collets=tuple(float(v) for v in data["collets"]),
            max_feed=float(data["max_feed"]),
            rapid_feed=float(data["rapid_feed"]),
            max_spoilboard_cut=float(data["max_spoilboard_cut"]),
            safe_z=float(data["safe_z"]),
            rapid_feed_z=_opt_float(data.get("rapid_feed_z")),
            acceleration=_opt_float(data.get("acceleration")),
            z_acceleration=_opt_float(data.get("z_acceleration")),
            junction_deviation=_opt_float(data.get("junction_deviation")),
            arcs=bool(data.get("arcs", False)),
            dialect=str(data.get("dialect", "grbl")),
        )  # type: ignore[return-value]
    if cls is LaserSpec:
        return LaserSpec(
            source=str(data["source"]),
            power_w=float(data["power_w"]),
            motion=str(data["motion"]),
            autofocus=bool(data["autofocus"]),
            handoff=str(data["handoff"]),
        )  # type: ignore[return-value]
    if cls is Machine:
        return Machine(
            id=str(data["id"]),
            title=str(data["title"]),
            kind=str(data["kind"]),
            controller=str(data["controller"]),
            software=str(data["software"]),
            work_area=tuple(float(v) for v in data.get("work_area", ())),
            docs=str(data.get("docs", "")),
            mill=None if data.get("mill") is None else from_dict(MillSpec, data["mill"]),
            laser=None if data.get("laser") is None else from_dict(LaserSpec, data["laser"]),
        )  # type: ignore[return-value]
    if cls is Material:
        return Material(
            id=str(data["id"]),
            title=str(data["title"]),
            preset=str(data["preset"]),
            thicknesses=tuple(float(t) for t in data.get("thicknesses", ())),
            sheet=(float(data["sheet"][0]), float(data["sheet"][1])),
            verify=str(data.get("verify", "")),
            color=str(data.get("color", "")),
        )  # type: ignore[return-value]
    if cls is StockData:
        origin = data.get("origin", (0.0, 0.0))
        return StockData(
            size_x=float(data["size_x"]),
            size_y=float(data["size_y"]),
            thickness=float(data["thickness"]),
            material=str(data.get("material", "wood")),
            origin=(float(origin[0]), float(origin[1])),
        )  # type: ignore[return-value]
    if cls is Preset:
        return Preset(
            rpm=int(data["rpm"]),
            feed=float(data["feed"]),
            plunge=float(data["plunge"]),
            stepdown=float(data["stepdown"]),
        )  # type: ignore[return-value]
    if cls is Tool:
        return Tool(
            id=str(data["id"]),
            type=str(data["type"]),
            diameter=float(data["diameter"]),
            flutes=int(data["flutes"]),
            flute_length=float(data["flute_length"]),
            presets={k: from_dict(Preset, v) for k, v in data.get("presets", {}).items()},
            owned=bool(data.get("owned", False)),
            angle=_opt_float(data.get("angle")),
            tip_flat=float(data.get("tip_flat", 0.0)),
            shank_diameter=_opt_float(data.get("shank_diameter")),
            verify=str(data.get("verify", "")),
        )  # type: ignore[return-value]
    if cls is Move:
        return Move(
            x=float(data["x"]),
            y=float(data["y"]),
            z=float(data["z"]),
            feed=_opt_float(data.get("feed")),
        )  # type: ignore[return-value]
    if cls is Finding:
        return Finding(
            level=str(data["level"]),
            text=str(data["text"]),
            code=str(data.get("code", "")),
            value=_opt_float(data.get("value")),
        )  # type: ignore[return-value]
    if cls is Toolpath:
        return Toolpath(
            tool_id=str(data["tool_id"]),
            rpm=int(data["rpm"]),
            moves=[from_dict(Move, m) for m in data["moves"]],
            label=str(data.get("label", "")),
            findings=[from_dict(Finding, f) for f in data.get("findings", ())],
        )  # type: ignore[return-value]
    if cls is PostContext:
        return PostContext(
            job_name=str(data["job_name"]),
            machine=from_dict(Machine, data["machine"]),
            stock=from_dict(StockData, data["stock"]),
            tool=from_dict(Tool, data["tool"]),
            air_frame=bool(data.get("air_frame", False)),
            arcs=bool(data.get("arcs", False)),
            precision=int(data.get("precision", 3)),
        )  # type: ignore[return-value]
    if cls is LibraryData:
        return LibraryData(
            machine=from_dict(Machine, data["machine"]),
            tools={k: from_dict(Tool, v) for k, v in data["tools"].items()},
            materials={k: from_dict(Material, v) for k, v in data["materials"].items()},
        )  # type: ignore[return-value]
    if cls is VProfile:
        return VProfile(
            tool_id=str(data["tool_id"]),
            angle=float(data["angle"]),
            tip=float(data["tip"]),
            diameter=float(data["diameter"]),
            length=float(data["length"]),
        )  # type: ignore[return-value]
    if cls is TabsSpec:
        return TabsSpec(
            count=int(data.get("count", 4)),
            width=float(data.get("width", 6.0)),
            height=float(data.get("height", 1.5)),
        )  # type: ignore[return-value]
    if cls is ProfileSpec:
        return ProfileSpec(
            shape=from_dict(Polygon2D, data["shape"]),
            tool=str(data["tool"]),
            depth=float(data["depth"]),
            side=str(data.get("side", "outside")),
            direction=str(data.get("direction", "conventional")),
            stepdown=_opt_float(data.get("stepdown")),
            feed=_opt_float(data.get("feed")),
            plunge=_opt_float(data.get("plunge")),
            rpm=_opt_int(data.get("rpm")),
            tabs=None if data.get("tabs") is None else from_dict(TabsSpec, data["tabs"]),
            ramp_length=float(data.get("ramp_length", 10.0)),
            label=str(data.get("label", "profile")),
        )  # type: ignore[return-value]
    if cls is PocketSpec:
        return PocketSpec(
            shape=from_dict(Region, data["shape"]),
            tool=str(data["tool"]),
            depth=float(data["depth"]),
            stepover=float(data.get("stepover", 0.4)),
            stepdown=_opt_float(data.get("stepdown")),
            feed=_opt_float(data.get("feed")),
            plunge=_opt_float(data.get("plunge")),
            rpm=_opt_int(data.get("rpm")),
            ramp_length=float(data.get("ramp_length", 10.0)),
            label=str(data.get("label", "pocket")),
            direction=str(data.get("direction", "conventional")),
            link_clearance=float(data.get("link_clearance", 0.2)),
            open_edges=bool(data.get("open_edges", True)),
            clearance=None if data.get("clearance") is None else from_dict(Region, data["clearance"]),
        )  # type: ignore[return-value]
    if cls is TraceSpec:
        return TraceSpec(
            lines=from_dict(PathSet, data["lines"]),
            tool=str(data["tool"]),
            depth=float(data["depth"]),
            stepdown=_opt_float(data.get("stepdown")),
            feed=_opt_float(data.get("feed")),
            plunge=_opt_float(data.get("plunge")),
            rpm=_opt_int(data.get("rpm")),
            label=str(data.get("label", "trace")),
        )  # type: ignore[return-value]
    if cls is VCarveSpec:
        return VCarveSpec(
            region=from_dict(Region, data["region"]),
            open_lines=from_dict(PathSet, data["open_lines"]),
            tool=str(data["tool"]),
            max_depth=float(data["max_depth"]),
            reference_z=float(data.get("reference_z", 0.0)),
            stepdown=_opt_float(data.get("stepdown")),
            feed=_opt_float(data.get("feed")),
            plunge=_opt_float(data.get("plunge")),
            rpm=_opt_int(data.get("rpm")),
            label=str(data.get("label", "V carving")),
            clearing=tuple(str(c) for c in data.get("clearing", ())),
            ridge=float(data.get("ridge", 0.05)),
            clear_floor=bool(data.get("clear_floor", True)),
        )  # type: ignore[return-value]
    if cls is VEngraveSpec:
        return VEngraveSpec(
            region=from_dict(Region, data["region"]),
            open_lines=from_dict(PathSet, data["open_lines"]),
            tool=str(data["tool"]),
            width=_opt_float(data.get("width")),
            max_depth=_opt_float(data.get("max_depth")),
            stepdown=_opt_float(data.get("stepdown")),
            feed=_opt_float(data.get("feed")),
            plunge=_opt_float(data.get("plunge")),
            rpm=_opt_int(data.get("rpm")),
            label=str(data.get("label", "V engraving")),
        )  # type: ignore[return-value]
    if cls is JobSpec:
        return JobSpec(
            name=str(data["name"]),
            machine_id=str(data["machine_id"]),
            stock=from_dict(StockData, data["stock"]),
            operations=tuple(operation_from_dict(op) for op in data["operations"]),
            notes=tuple(str(n) for n in data.get("notes", ())),
            air_frame=bool(data.get("air_frame", False)),
            arcs=bool(data.get("arcs", False)),
            tool_order=tuple(str(t) for t in data.get("tool_order", ())),
        )  # type: ignore[return-value]
    if cls is VerifiedFileSummary:
        return VerifiedFileSummary(
            name=str(data["name"]),
            tool_id=str(data["tool_id"]),
            rpm=int(data["rpm"]),
            minutes=float(data["minutes"]),
            findings=tuple(from_dict(Finding, f) for f in data.get("findings", ())),
        )  # type: ignore[return-value]
    if cls is DrawingPreview:
        return DrawingPreview(
            stock=from_dict(StockData, data["stock"]),
            shapes=tuple((str(item[0]), from_dict(Region, item[1])) for item in data.get("shapes", ())),
        )  # type: ignore[return-value]
    if cls is ToolpathPreview:
        return ToolpathPreview(
            tool_id=str(data["tool_id"]),
            moves=tuple(from_dict(Move, m) for m in data.get("moves", ())),
        )  # type: ignore[return-value]
    raise TypeError(f"unsupported model class: {cls!r}")


# ---------------------------------------------------------------- JSON Schemas

def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"oneOf": [schema, {"type": "null"}]}


def findings_schema() -> dict[str, Any]:
    """Build the Draft 2020-12 JSON Schema for canonical `Finding` objects and the finding-code registry."""
    canonical = sorted(FINDING_CODES)
    legacy = sorted(alias for alias in FINDING_CODES.values() if alias)
    return {
        "$schema": SCHEMA_DRAFT,
        "$id": FINDINGS_SCHEMA_ID,
        "title": "gcodile findings and finding-code registry",
        "description": (
            "Canonical finding objects and registered finding codes shared across the checker, "
            "generators, and host adapters. Codes are additive only; legacy aliases map to canonical codes."
        ),
        "$ref": "#/$defs/Finding",
        "x-finding-codes": dict(FINDING_CODES),
        "$defs": {
            "Severity": {"type": "string", "enum": list(SEVERITIES)},
            "FindingCode": {"type": "string", "enum": canonical},
            "LegacyFindingCode": {"type": "string", "enum": legacy},
            "Finding": {
                "type": "object",
                "required": ["level", "text", "code"],
                "additionalProperties": False,
                "properties": {
                    "level": {"$ref": "#/$defs/Severity"},
                    "text": {"type": "string"},
                    "code": {"$ref": "#/$defs/FindingCode"},
                    "value": {"type": ["number", "null"]},
                },
            },
        },
    }


def model_schema() -> dict[str, Any]:
    """Build the Draft 2020-12 JSON Schema for all `gcodile.model` types (root: `JobSpec`)."""
    canonical = sorted(FINDING_CODES)
    return {
        "$schema": SCHEMA_DRAFT,
        "$id": MODEL_SCHEMA_ID,
        "title": "gcodile plain-data domain model",
        "description": (
            "Canonical plain-data model shared across Python and native implementations. "
            "Units are mm, mm/min, mm/s^2, rpm, and degrees; Z0 is the stock top."
        ),
        "$ref": "#/$defs/JobSpec",
        "$defs": {
            "Point2": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 2,
                "maxItems": 2,
            },
            "Ring2D": {
                "type": "object",
                "required": ["points"],
                "additionalProperties": False,
                "properties": {
                    "points": {"type": "array", "items": {"$ref": "#/$defs/Point2"}},
                },
            },
            "Polygon2D": {
                "type": "object",
                "required": ["outer", "holes"],
                "additionalProperties": False,
                "properties": {
                    "outer": {"$ref": "#/$defs/Ring2D"},
                    "holes": {"type": "array", "items": {"$ref": "#/$defs/Ring2D"}},
                },
            },
            "Region": {
                "type": "object",
                "required": ["polygons"],
                "additionalProperties": False,
                "properties": {
                    "polygons": {"type": "array", "items": {"$ref": "#/$defs/Polygon2D"}},
                },
            },
            "PathSet": {
                "type": "object",
                "required": ["lines"],
                "additionalProperties": False,
                "properties": {
                    "lines": {
                        "type": "array",
                        "items": {"type": "array", "items": {"$ref": "#/$defs/Point2"}},
                    },
                },
            },
            "Provenance": {
                "type": "object",
                "required": ["note"],
                "additionalProperties": False,
                "properties": {
                    "note": {"type": "string"},
                    "flag": {"type": ["string", "null"], "enum": ["VERIFY", "ESTIMATE", None]},
                },
            },
            "MillSpec": {
                "type": "object",
                "required": [
                    "tools", "clamp_area", "spindle", "spindle_rpm", "spindle_control",
                    "collets", "max_feed", "rapid_feed", "max_spoilboard_cut", "safe_z",
                ],
                "additionalProperties": False,
                "properties": {
                    "tools": {"type": "string"},
                    "clamp_area": {"type": "array", "items": {"type": "number"}},
                    "spindle": {"type": "string"},
                    "spindle_rpm": {
                        "type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2,
                    },
                    "spindle_control": {"type": "string", "enum": ["manual", "gcode"]},
                    "collets": {"type": "array", "items": {"type": "number"}},
                    "max_feed": {"type": "number"},
                    "rapid_feed": {"type": "number"},
                    "max_spoilboard_cut": {"type": "number"},
                    "safe_z": {"type": "number"},
                    "rapid_feed_z": {"type": ["number", "null"]},
                    "acceleration": {"type": ["number", "null"]},
                    "z_acceleration": {"type": ["number", "null"]},
                    "junction_deviation": {"type": ["number", "null"]},
                    "arcs": {"type": "boolean"},
                    "dialect": {"type": "string"},
                },
            },
            "LaserSpec": {
                "type": "object",
                "required": ["source", "power_w", "motion", "autofocus", "handoff"],
                "additionalProperties": False,
                "properties": {
                    "source": {"type": "string", "enum": ["co2", "fiber", "diode"]},
                    "power_w": {"type": "number"},
                    "motion": {"type": "string", "enum": ["gantry", "galvo"]},
                    "autofocus": {"type": "boolean"},
                    "handoff": {"type": "string"},
                },
            },
            "Machine": {
                "type": "object",
                "required": ["id", "title", "kind", "controller", "software", "work_area"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": ["mill", "laser"]},
                    "controller": {"type": "string"},
                    "software": {"type": "string"},
                    "work_area": {"type": "array", "items": {"type": "number"}},
                    "docs": {"type": "string"},
                    "mill": _nullable({"$ref": "#/$defs/MillSpec"}),
                    "laser": _nullable({"$ref": "#/$defs/LaserSpec"}),
                },
            },
            "Material": {
                "type": "object",
                "required": ["id", "title", "preset", "thicknesses", "sheet"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "preset": {"type": "string"},
                    "thicknesses": {"type": "array", "items": {"type": "number"}},
                    "sheet": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                    "verify": {"type": "string"},
                    "color": {"type": "string"},
                },
            },
            "StockData": {
                "type": "object",
                "required": ["size_x", "size_y", "thickness"],
                "additionalProperties": False,
                "properties": {
                    "size_x": {"type": "number"},
                    "size_y": {"type": "number"},
                    "thickness": {"type": "number"},
                    "material": {"type": "string"},
                    "origin": {"$ref": "#/$defs/Point2"},
                },
            },
            "Preset": {
                "type": "object",
                "required": ["rpm", "feed", "plunge", "stepdown"],
                "additionalProperties": False,
                "properties": {
                    "rpm": {"type": "integer"},
                    "feed": {"type": "number"},
                    "plunge": {"type": "number"},
                    "stepdown": {"type": "number"},
                },
            },
            "Tool": {
                "type": "object",
                "required": ["id", "type", "diameter", "flutes", "flute_length"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "type": {"type": "string", "enum": ["flat", "ball", "vbit"]},
                    "diameter": {"type": "number"},
                    "flutes": {"type": "integer"},
                    "flute_length": {"type": "number"},
                    "presets": {
                        "type": "object",
                        "additionalProperties": {"$ref": "#/$defs/Preset"},
                    },
                    "owned": {"type": "boolean"},
                    "angle": {"type": ["number", "null"]},
                    "tip_flat": {"type": "number"},
                    "shank_diameter": {"type": ["number", "null"]},
                    "verify": {"type": "string"},
                },
            },
            "Move": {
                "type": "object",
                "required": ["x", "y", "z"],
                "additionalProperties": False,
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "z": {"type": "number"},
                    "feed": {"type": ["number", "null"]},
                },
            },
            "FindingCode": {"type": "string", "enum": canonical},
            "Finding": {
                "type": "object",
                "required": ["level", "text"],
                "additionalProperties": False,
                "properties": {
                    "level": {"type": "string", "enum": list(SEVERITIES)},
                    "text": {"type": "string"},
                    "code": {"oneOf": [{"$ref": "#/$defs/FindingCode"}, {"const": ""}]},
                    "value": {"type": ["number", "null"]},
                },
            },
            "Toolpath": {
                "type": "object",
                "required": ["tool_id", "rpm", "moves"],
                "additionalProperties": False,
                "properties": {
                    "tool_id": {"type": "string"},
                    "rpm": {"type": "integer"},
                    "moves": {"type": "array", "items": {"$ref": "#/$defs/Move"}},
                    "label": {"type": "string"},
                    "findings": {"type": "array", "items": {"$ref": "#/$defs/Finding"}},
                },
            },
            "PostContext": {
                "type": "object",
                "required": ["job_name", "machine", "stock", "tool"],
                "additionalProperties": False,
                "properties": {
                    "job_name": {"type": "string"},
                    "machine": {"$ref": "#/$defs/Machine"},
                    "stock": {"$ref": "#/$defs/StockData"},
                    "tool": {"$ref": "#/$defs/Tool"},
                    "air_frame": {"type": "boolean"},
                    "arcs": {"type": "boolean"},
                    "precision": {"type": "integer"},
                },
            },
            "LibraryData": {
                "type": "object",
                "required": ["machine", "tools", "materials"],
                "additionalProperties": False,
                "properties": {
                    "machine": {"$ref": "#/$defs/Machine"},
                    "tools": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Tool"}},
                    "materials": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Material"}},
                },
            },
            "VProfile": {
                "type": "object",
                "required": ["tool_id", "angle", "tip", "diameter", "length"],
                "additionalProperties": False,
                "properties": {
                    "tool_id": {"type": "string"},
                    "angle": {"type": "number"},
                    "tip": {"type": "number"},
                    "diameter": {"type": "number"},
                    "length": {"type": "number"},
                },
            },
            "TabsSpec": {
                "type": "object",
                "required": ["count", "width", "height"],
                "additionalProperties": False,
                "properties": {
                    "count": {"type": "integer", "minimum": 1},
                    "width": {"type": "number"},
                    "height": {"type": "number"},
                },
            },
            "ProfileSpec": {
                "type": "object",
                "required": ["kind", "shape", "tool", "depth"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"const": "profile"},
                    "shape": {"$ref": "#/$defs/Polygon2D"},
                    "tool": {"type": "string"},
                    "depth": {"type": "number"},
                    "side": {"type": "string", "enum": ["outside", "inside", "on"]},
                    "direction": {"type": "string", "enum": ["conventional", "climb"]},
                    "stepdown": {"type": ["number", "null"]},
                    "feed": {"type": ["number", "null"]},
                    "plunge": {"type": ["number", "null"]},
                    "rpm": {"type": ["integer", "null"]},
                    "tabs": _nullable({"$ref": "#/$defs/TabsSpec"}),
                    "ramp_length": {"type": "number"},
                    "label": {"type": "string"},
                },
            },
            "PocketSpec": {
                "type": "object",
                "required": ["kind", "shape", "tool", "depth"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"const": "pocket"},
                    "shape": {"$ref": "#/$defs/Region"},
                    "tool": {"type": "string"},
                    "depth": {"type": "number"},
                    "stepover": {"type": "number"},
                    "stepdown": {"type": ["number", "null"]},
                    "feed": {"type": ["number", "null"]},
                    "plunge": {"type": ["number", "null"]},
                    "rpm": {"type": ["integer", "null"]},
                    "ramp_length": {"type": "number"},
                    "label": {"type": "string"},
                    "direction": {"type": "string", "enum": ["conventional", "climb"]},
                    "link_clearance": {"type": "number"},
                    "open_edges": {"type": "boolean"},
                    "clearance": _nullable({"$ref": "#/$defs/Region"}),
                },
            },
            "TraceSpec": {
                "type": "object",
                "required": ["kind", "lines", "tool", "depth"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"const": "trace"},
                    "lines": {"$ref": "#/$defs/PathSet"},
                    "tool": {"type": "string"},
                    "depth": {"type": "number"},
                    "stepdown": {"type": ["number", "null"]},
                    "feed": {"type": ["number", "null"]},
                    "plunge": {"type": ["number", "null"]},
                    "rpm": {"type": ["integer", "null"]},
                    "label": {"type": "string"},
                },
            },
            "VCarveSpec": {
                "type": "object",
                "required": ["kind", "region", "open_lines", "tool", "max_depth"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"const": "vcarve"},
                    "region": {"$ref": "#/$defs/Region"},
                    "open_lines": {"$ref": "#/$defs/PathSet"},
                    "tool": {"type": "string"},
                    "max_depth": {"type": "number"},
                    "reference_z": {"type": "number"},
                    "stepdown": {"type": ["number", "null"]},
                    "feed": {"type": ["number", "null"]},
                    "plunge": {"type": ["number", "null"]},
                    "rpm": {"type": ["integer", "null"]},
                    "label": {"type": "string"},
                    "clearing": {"type": "array", "items": {"type": "string"}},
                    "ridge": {"type": "number"},
                    "clear_floor": {"type": "boolean"},
                },
            },
            "VEngraveSpec": {
                "type": "object",
                "required": ["kind", "region", "open_lines", "tool"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"const": "vengrave"},
                    "region": {"$ref": "#/$defs/Region"},
                    "open_lines": {"$ref": "#/$defs/PathSet"},
                    "tool": {"type": "string"},
                    "width": {"type": ["number", "null"]},
                    "max_depth": {"type": ["number", "null"]},
                    "stepdown": {"type": ["number", "null"]},
                    "feed": {"type": ["number", "null"]},
                    "plunge": {"type": ["number", "null"]},
                    "rpm": {"type": ["integer", "null"]},
                    "label": {"type": "string"},
                },
            },
            "OperationSpec": {
                "oneOf": [
                    {"$ref": "#/$defs/ProfileSpec"},
                    {"$ref": "#/$defs/PocketSpec"},
                    {"$ref": "#/$defs/TraceSpec"},
                    {"$ref": "#/$defs/VCarveSpec"},
                    {"$ref": "#/$defs/VEngraveSpec"},
                ],
            },
            "JobSpec": {
                "type": "object",
                "required": ["name", "machine_id", "stock", "operations"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "machine_id": {"type": "string"},
                    "stock": {"$ref": "#/$defs/StockData"},
                    "operations": {"type": "array", "items": {"$ref": "#/$defs/OperationSpec"}},
                    "notes": {"type": "array", "items": {"type": "string"}},
                    "air_frame": {"type": "boolean"},
                    "arcs": {"type": "boolean"},
                    "tool_order": {"type": "array", "items": {"type": "string"}},
                },
            },
            "VerifiedFileSummary": {
                "type": "object",
                "required": ["name", "tool_id", "rpm", "minutes"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "tool_id": {"type": "string"},
                    "rpm": {"type": "integer"},
                    "minutes": {"type": "number"},
                    "findings": {"type": "array", "items": {"$ref": "#/$defs/Finding"}},
                },
            },
            "DrawingPreview": {
                "type": "object",
                "required": ["stock", "shapes"],
                "additionalProperties": False,
                "properties": {
                    "stock": {"$ref": "#/$defs/StockData"},
                    "shapes": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "prefixItems": [{"type": "string"}, {"$ref": "#/$defs/Region"}],
                            "minItems": 2,
                            "maxItems": 2,
                        },
                    },
                },
            },
            "ToolpathPreview": {
                "type": "object",
                "required": ["tool_id", "moves"],
                "additionalProperties": False,
                "properties": {
                    "tool_id": {"type": "string"},
                    "moves": {"type": "array", "items": {"$ref": "#/$defs/Move"}},
                },
            },
        },
    }


def load_model_schema() -> dict[str, Any]:
    """Load the shipped `gcodile/data/schemas/model.schema.json` package data."""
    text = resources.files("gcodile").joinpath("data", "schemas", "model.schema.json").read_text(encoding="utf-8")
    return json.loads(text)


def load_findings_schema() -> dict[str, Any]:
    """Load the shipped `gcodile/data/schemas/findings.schema.json` package data."""
    text = resources.files("gcodile").joinpath("data", "schemas", "findings.schema.json").read_text(encoding="utf-8")
    return json.loads(text)


CONTRACT_SCHEMAS = ("result", "inlay-result", "progress", "pair", "settings", "project", "hello", "library", "job-v3",
                    "result-v3", "pair-result-v3", "opkind")


def load_schema(name: str) -> dict[str, Any]:
    """Load a shipped schema by name, `gcodile/data/schemas/<name>.schema.json` (e.g. "result", "project")."""
    text = resources.files("gcodile").joinpath("data", "schemas", f"{name}.schema.json").read_text(encoding="utf-8")
    return json.loads(text)
