"""The operation registry: every operation kind a job document can name, what it needs, and how it becomes ops.

A kind (`cut_out`, `pocket`, `vcarve`, `drill`, ...) has a name, the machine kind it runs on (`mill` or `laser`),
the geometry it reads from the operation (`polygon`: `outer` and `holes`; `lines`; `rings`, even-odd; `points`),
its parameters (type, unit, limits, default, allowed values, description) and a factory that turns one operation
dict of the job document into op objects (`gcodile.ops`, `gcodile.vcarve`). The registry describes itself:
`capabilities()` is `capabilities.ops` of `engine.hello` (protocol-v3.md), so adapters build their forms from it
instead of hard-coding them. One kind's description holds to `gcodile/data/schemas/opkind.schema.json`.

The built-in kinds are registered when this module is imported. Third-party kinds come from the `gcodile.ops`
entry-point group, loaded the first time the registry is asked (docs/plugins.md). An entry point names an `OpKind`
or a callable without arguments that returns one; its name is the kind's name. A plugin that does not load, is not
a valid `OpKind`, or names a kind that is already there (a built-in above all) is left out and reported as a
WARNING finding (`plugin_findings()`), never a crash, and never replaces a kind silently.

The factory only builds: whether the shape lies on the stock, is wider than the cutter or is shallower than the
board is the job reader's to judge (`gcodile/package.py` today), as before. Laser kinds (`laser_cut`,
`laser_engrave`) are not listed: the laser pipeline (`gcodile/laser/`) builds from SVG and `LaserJob`, not from a
job document's operations, and an engine lists only what it runs.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from importlib.metadata import entry_points
from typing import Any

from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry

from .ops import Drill, Pocket, Profile, Tabs, Trace
from .problems import Finding, InputError, UnknownName
from .vcarve import VCarve

GROUP = "gcodile.ops"                       # the entry-point group of third-party kinds
MACHINES = ("mill", "laser")
GEOMETRIES = ("polygon", "lines", "rings", "points", "none")
TYPES = ("number", "integer", "boolean", "string", "tool")
TOOL_TYPES = ("flat", "ball", "vbit")
NAME = re.compile(r"^[a-z][a-z0-9_]*$")
OVERCUT = 0.8          # mm into the spoilboard on through cuts (as gcodile/package.py; CLAUDE.md "Through cuts")
TAB = Tabs(count=4, width=6.0, height=1.5)
BROKEN, CLASH = "job.ops.plugin_broken", "job.ops.plugin_clash"


@dataclass(frozen=True)
class Param:
    """One parameter of an operation kind, as a form shows it. `default` None with `required` means the user must
    give it; with `nullable`, None (JSON null) is a value of its own, its meaning said in the description."""
    type: str                              # TYPES; "tool" names a cutter of the machine's library
    description: str
    unit: str | None = None                # "mm", "mm/min", "rpm", "deg", ...
    minimum: float | None = None
    exclusive_minimum: float | None = None
    maximum: float | None = None
    step: float | None = None              # a hint for a spin button
    default: Any = None
    enum: tuple[Any, ...] | None = None    # the allowed values, in the order a form lists them
    tool_type: str | None = None           # "tool": the cutter type it must be (TOOL_TYPES)
    required: bool = False
    nullable: bool = False

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type, "description": self.description}
        for key, value in (("unit", self.unit), ("minimum", self.minimum), ("exclusiveMinimum", self.exclusive_minimum),
                           ("maximum", self.maximum), ("step", self.step), ("tool_type", self.tool_type)):
            if value is not None:
                d[key] = value
        if self.enum is not None:
            d["enum"] = list(self.enum)
        if self.default is not None or self.nullable:
            d["default"] = self.default
        d["required"] = self.required
        d["nullable"] = self.nullable
        return d

    def check(self, name: str, value: Any) -> Any:
        """`value` as this parameter takes it, or InputError naming the parameter."""
        if value is None:
            if self.nullable or not self.required:
                return None
            raise InputError(f"'{name}' is missing")
        if self.type in ("number", "integer"):
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise InputError(f"'{name}' must be a number, not {value!r}")
            if self.type == "integer" and value != int(value):
                raise InputError(f"'{name}' must be a whole number, not {value!r}")
            unit = f" {self.unit}" if self.unit else ""
            if self.minimum is not None and value < self.minimum:
                raise InputError(f"'{name}' must be at least {self.minimum:g}{unit}, not {value:g}")
            if self.exclusive_minimum is not None and value <= self.exclusive_minimum:
                raise InputError(f"'{name}' must be above {self.exclusive_minimum:g}{unit}, not {value:g}")
            if self.maximum is not None and value > self.maximum:
                raise InputError(f"'{name}' must be at most {self.maximum:g}{unit}, not {value:g}")
            value = int(value) if self.type == "integer" else float(value)
        elif self.type == "boolean" and not isinstance(value, bool):
            raise InputError(f"'{name}' must be true or false, not {value!r}")
        elif self.type in ("string", "tool") and not isinstance(value, str):
            raise InputError(f"'{name}' must be text, not {value!r}")
        if self.enum is not None and value not in self.enum:
            raise InputError(f"'{name}' must be one of {', '.join(map(str, self.enum))}, not {value!r}")
        return value


@dataclass(frozen=True)
class OpInput:
    """What a factory gets besides the operation itself: the job's cutter (the flat end mill), the stock thickness,
    and the job's options."""
    cutter: str
    thickness: float
    tabs: bool = True
    overcut: float = OVERCUT


Factory = Callable[[Mapping[str, Any], OpInput], list[Any]]
"""(the operation dict with every parameter checked and its default filled in, OpInput) -> op objects, in cutting
order. An op object has `generate(job) -> Toolpath` or `plan(job)` (gcodile/ops.py)."""


@dataclass(frozen=True)
class OpKind:
    name: str
    title: str                             # the words a menu shows
    machine: str                           # MACHINES
    geometry: str                          # GEOMETRIES: the keys it reads from the operation
    description: str
    params: Mapping[str, Param]
    factory: Factory
    since: int = 3                         # the first job document version that holds this kind
    source: str = "builtin"                # "builtin", or "plugin:<distribution>" (set by the loader)

    def spec(self) -> dict[str, Any]:
        """The description of this kind for `capabilities.ops` (gcodile/data/schemas/opkind.schema.json)."""
        return {"title": self.title, "machine": self.machine, "geometry": self.geometry,
                "description": self.description, "since": self.since, "source": self.source,
                "params": {n: p.as_dict() for n, p in self.params.items()}}

    def values(self, op: Mapping[str, Any]) -> dict[str, Any]:
        """The operation with its parameters checked and defaults filled in; InputError names the bad one."""
        label = op.get("label") or op.get("id") or self.name
        out = dict(op)
        for name, p in self.params.items():
            value = op.get(name)
            try:
                out[name] = p.check(name, p.default if value is None and not p.nullable else value)
            except InputError as e:
                raise InputError(f"{label}: {self.title}: {e}") from None
        return out

    def build(self, op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
        """The op objects for one operation dict of the job document."""
        values = self.values(op)
        if self.source == "builtin":
            return self.factory(values, ctx)
        try:   # a plugin's own bug becomes one plain sentence, never a traceback in the user's face
            ops = self.factory(values, ctx)
        except InputError:
            raise
        except Exception as e:
            raise InputError(f"{_label(op)}: the operation kind '{self.name}' ({self.source}) failed: "
                             f"{type(e).__name__}: {e}") from e
        if not isinstance(ops, list):
            raise InputError(f"the operation kind '{self.name}' ({self.source}) returned no list of operations")
        return ops


def spec_problems(spec: Mapping[str, Any]) -> list[str]:
    """What is wrong with one kind's description, as opkind.schema.json judges it (no jsonschema at runtime):
    the plugin loader refuses a kind that has any. The schema and this function agree (tests/test_opkinds.py)."""
    out: list[str] = []
    keys = {"title", "machine", "geometry", "description", "since", "source", "params"}
    if set(spec) != keys:
        out.append(f"keys must be {sorted(keys)}, not {sorted(spec)}")
    if not isinstance(spec.get("title"), str) or not spec.get("title"):
        out.append("title must be non-empty text")
    if not isinstance(spec.get("description"), str):
        out.append("description must be text")
    if spec.get("machine") not in MACHINES:
        out.append(f"machine must be one of {', '.join(MACHINES)}")
    if spec.get("geometry") not in GEOMETRIES:
        out.append(f"geometry must be one of {', '.join(GEOMETRIES)}")
    since = spec.get("since")
    if isinstance(since, bool) or not isinstance(since, int) or since < 1:
        out.append("since must be a job document version (1 or more)")
    if not isinstance(spec.get("source"), str) or not re.fullmatch(r"builtin|plugin:.+", spec.get("source", "")):
        out.append("source must be 'builtin' or 'plugin:<distribution>'")
    params = spec.get("params")
    if not isinstance(params, Mapping):
        return [*out, "params must be an object"]
    for name, p in params.items():
        out += [f"parameter '{name}': {t}" for t in _param_problems(name, p)]
    return out


def _param_problems(name: str, p: Any) -> list[str]:
    if not NAME.fullmatch(str(name)):
        return ["the name must be lower case letters, digits and _"]
    if not isinstance(p, Mapping):
        return ["must be an object"]
    out = []
    known = {"type", "description", "unit", "minimum", "exclusiveMinimum", "maximum", "step", "default", "enum",
             "tool_type", "required", "nullable"}
    if set(p) - known:
        out.append(f"unknown keys {sorted(set(p) - known)}")
    if not {"type", "description", "required", "nullable"} <= set(p):
        return [*out, "type, description, required and nullable are needed"]
    t = p["type"]
    if t not in TYPES:
        return [*out, f"type must be one of {', '.join(TYPES)}"]
    if not isinstance(p["required"], bool) or not isinstance(p["nullable"], bool):
        out.append("required and nullable must be true or false")
    if t == "tool" and p.get("tool_type") not in TOOL_TYPES:
        out.append(f"a tool parameter needs tool_type, one of {', '.join(TOOL_TYPES)}")
    if t != "tool" and "tool_type" in p:
        out.append("tool_type only goes with type tool")
    limits = [k for k in ("minimum", "exclusiveMinimum", "maximum", "step") if k in p]
    if limits and t not in ("number", "integer"):
        out.append(f"{', '.join(limits)} only go with a number")
    for k in limits:
        if isinstance(p[k], bool) or not isinstance(p[k], int | float):
            out.append(f"{k} must be a number")
    if "unit" in p and not isinstance(p["unit"], str):
        out.append("unit must be text")
    if out:
        return out
    if "enum" in p and (not isinstance(p["enum"], list) or not p["enum"]):
        out.append("enum must be a non-empty list")
    if "default" in p:
        try:
            Param(t, "", minimum=p.get("minimum"), exclusive_minimum=p.get("exclusiveMinimum"),
                  maximum=p.get("maximum"), enum=tuple(p["enum"]) if "enum" in p else None, required=True,
                  nullable=p["nullable"]).check(name, p["default"])
        except InputError as e:
            out.append(f"the default does not fit: {e}")
    return out


# ---------------------------------------------------------------- the built-in kinds

def _label(op: Mapping[str, Any]) -> str:
    return str(op.get("label") or op.get("id") or "")


def _shape(op: Mapping[str, Any]) -> Polygon:
    return Polygon(op.get("outer") or [], op.get("holes") or [])


def _tabs(shape: Polygon) -> Tabs:
    """About one tab per 60 mm of outline, 2 to 6 (as gcodile/package.py)."""
    return Tabs(count=max(2, min(6, round(shape.exterior.length / 60))), width=TAB.width, height=TAB.height)


def _cut_out(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    shape, label, through = _shape(op), _label(op), ctx.thickness + ctx.overcut
    out: list[Any] = [Profile(Polygon(shape.exterior), ctx.cutter, through, side="outside",
                              tabs=_tabs(shape) if ctx.tabs else None, label=label)]
    # holes drawn inside a cut-out's own outline are cut as holes too: the cutter cannot reach them otherwise
    for i, ring in enumerate(shape.interiors):
        inner = Polygon(ring)
        out.append(Profile(inner, ctx.cutter, through, side="inside", tabs=_tabs(inner) if ctx.tabs else None,
                           label=f"{label} hole {i + 1}"))
    return out


def _cut_hole(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    shape = _shape(op)
    return [Profile(Polygon(shape.exterior), ctx.cutter, ctx.thickness + ctx.overcut, side="inside",
                    tabs=_tabs(shape) if ctx.tabs else None, label=_label(op))]


def _pocket(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    return [Pocket(_shape(op), ctx.cutter, op["depth"], label=_label(op))]


def _engrave(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    lines = [LineString(ln) for ln in op.get("lines") or [] if len(ln) >= 2]
    return [Trace(lines, ctx.cutter, op["depth"], label=_label(op))]


def _vcarve(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    region: BaseGeometry = Polygon()
    for ring in op.get("rings") or []:
        if len(ring) >= 3:
            region = region.symmetric_difference(Polygon(ring))   # even-odd: a ring inside another is a hole
    clear = op["clear"]
    return [VCarve(region, op["bit"], op["depth"], label=_label(op), clearing=(ctx.cutter,) if clear else (),
                   clear_floor=clear)]


def _drill(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    depth = ctx.thickness + ctx.overcut if op["through"] else op["depth"]
    return [Drill([tuple(p) for p in op.get("points") or []], ctx.cutter, depth, peck=op["peck"], label=_label(op))]


# the depth spin button of the Inkscape Machining window (inkscape/gcodile_machining.py): 0.1 mm steps up to 100,
# 3 mm when a shape has none; the engine refuses 0 and below, and a depth as deep as the board or deeper
def _depth(text: str) -> Param:
    return Param("number", text, unit="mm", exclusive_minimum=0, maximum=100, step=0.1, default=3.0, required=True)


THROUGH = (f"Cut through: to the board's thickness plus {OVERCUT:g} mm into the spoilboard, with holding tabs when "
           "the job's option `tabs` is on (about one per 60 mm of outline).")

BUILTIN: dict[str, OpKind] = {k.name: k for k in (
    OpKind("cut_out", "Cut out", "mill", "polygon",
           "Cut the shape free along the outside of its outline. " + THROUGH + " Holes in the shape are cut as "
           "holes first.", {}, _cut_out, since=1),
    OpKind("cut_hole", "Cut hole", "mill", "polygon",
           "Cut out the inside of the outline, the cutter inside the line. " + THROUGH, {}, _cut_hole, since=1),
    OpKind("pocket", "Pocket", "mill", "polygon",
           "Clear the inside of the shape to a flat depth; holes in the shape stay standing as islands.",
           {"depth": _depth("How deep the floor lies below the board's top, less than the board's thickness.")},
           _pocket, since=1),
    OpKind("engrave", "Engrave along the line", "mill", "lines",
           "Follow the lines with the cutter's centre to a depth: a groove as wide as the cutter.",
           {"depth": _depth("How deep the groove goes, less than the board's thickness.")}, _engrave, since=1),
    OpKind("vcarve", "V-carve", "mill", "rings",
           "A V-bit carves the filled area of the rings (even-odd: a ring inside another is a hole), deeper where "
           "the area is wider, at most `depth`.",
           {"depth": _depth("The deepest the V-bit goes, at most what it cuts (the handshake's `usable_depth`) and "
                            "less than the board's thickness."),
            "bit": Param("tool", "The V-bit of the cutter library.", tool_type="vbit", required=True),
            "clear": Param("boolean", "The job's flat cutter clears the floor where the area is wider than the "
                           "V-bit reaches.", default=True)},
           _vcarve, since=2),
    OpKind("drill", "Drill", "mill", "points",
           "Plunge the job's cutter straight down at each point: holes as wide as the cutter, in pecks that lift "
           "it out to clear the chips.",
           {"depth": _depth("How deep each hole goes (ignored with `through`)."),
            "through": Param("boolean", f"Drill through: the board's thickness plus {OVERCUT:g} mm into the "
                             "spoilboard.", default=False),
            "peck": Param("number", "The most the cutter goes down before it lifts out; null: the cutter's "
                          "stepdown, 0: one plunge.", unit="mm", minimum=0, maximum=100, step=0.1, nullable=True)},
           _drill, since=3),
)}


# ---------------------------------------------------------------- the registry with the plugins

@dataclass
class _Plugins:
    kinds: dict[str, OpKind] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)


_loaded: _Plugins | None = None


def _load_plugins() -> _Plugins:
    found = _Plugins()
    try:
        eps = sorted(entry_points(group=GROUP), key=lambda ep: ep.name)
    except Exception as e:   # a broken installation's metadata: the built-in kinds still work
        found.findings.append(Finding("WARNING", f"The operation plugins could not be listed ({e}).", BROKEN))
        return found
    for ep in eps:
        dist = getattr(getattr(ep, "dist", None), "name", None) or ep.value
        where = f"the operation plugin '{ep.name}' ({dist})"
        if ep.name in BUILTIN or ep.name in found.kinds:
            found.findings.append(Finding("WARNING", f"{where.capitalize()} is left out: the operation kind "
                                          f"'{ep.name}' is already there and is not replaced.", CLASH))
            continue
        try:
            obj = ep.load()
            kind = obj if isinstance(obj, OpKind) else obj() if callable(obj) else obj
            if not isinstance(kind, OpKind):
                raise TypeError(f"it gives {type(kind).__name__}, not an OpKind")
            if kind.name != ep.name:
                raise ValueError(f"it names the kind '{kind.name}', the entry point '{ep.name}'")
            if not NAME.fullmatch(kind.name):
                raise ValueError("the kind's name must be lower case letters, digits and _")
            if not callable(kind.factory):
                raise TypeError("its factory cannot be called")
            kind = replace(kind, source=f"plugin:{dist}")
            problems = spec_problems(kind.spec())
            if problems:
                raise ValueError("; ".join(problems))
        except Exception as e:   # anything a third-party module does on import or in its description
            found.findings.append(Finding("WARNING", f"{where.capitalize()} is left out: {type(e).__name__}: {e}",
                                          BROKEN))
            continue
        found.kinds[kind.name] = kind
    return found


def _plugins() -> _Plugins:
    global _loaded
    if _loaded is None:
        _loaded = _load_plugins()
    return _loaded


def reload() -> None:
    """Forget the loaded plugins: the next question loads them again (tests, a session after an install)."""
    global _loaded
    _loaded = None


def kinds(machine_kind: str | None = None) -> dict[str, OpKind]:
    """Every operation kind, the built-in ones first in their order, then the plugins' by name; with
    `machine_kind`, only those for that kind of machine."""
    every = {**BUILTIN, **_plugins().kinds}
    return {n: k for n, k in every.items() if machine_kind is None or k.machine == machine_kind}


def get(name: str) -> OpKind:
    """The kind called `name`; UnknownName names the kinds there are."""
    every = kinds()
    if name not in every:
        raise UnknownName(f"unknown operation kind '{name}' (known: {', '.join(every)})")
    return every[name]


def plugin_findings() -> list[Finding]:
    """What went wrong loading the `gcodile.ops` plugins: one WARNING each, empty when all is well."""
    return list(_plugins().findings)


def capabilities(machine_kind: str | None = None) -> dict[str, dict[str, Any]]:
    """`capabilities.ops` of `engine.hello`: each kind this engine runs, by name, with its description
    (gcodile/data/schemas/opkind.schema.json)."""
    return {n: k.spec() for n, k in kinds(machine_kind).items()}


def build(op: Mapping[str, Any], ctx: OpInput) -> list[Any]:
    """The op objects for one operation dict of the job document, by its `kind`."""
    return get(str(op.get("kind"))).build(op, ctx)
