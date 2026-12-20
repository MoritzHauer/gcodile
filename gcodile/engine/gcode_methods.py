"""The gcode family: `gcode.check` and `gcode.simulate`, the independent checker on any G-code text (ADR 0001).

    gcode.check {"text", "machine", "tool", "stock": {"width", "height", "thickness"}, "material"?: "wood",
                 "origin"?: [x, y]}
      -> the v3 result: findings with `check.*` codes, `minutes` (ESTIMATE), `checker` (which checker ran)
    gcode.simulate: the same params, plus "previews"?: ["removal"] for the heightmap inline and "name"?;
      with `out_dir` it also writes `<name>.png` (the picture `gcodile check --preview` draws)

`ok` is false when a finding is an error (what `gcodile check` answers with exit code 1). `inspect` is the one code
path for both: `gcodile check` calls it too.
"""
from __future__ import annotations

import base64
import math
from dataclasses import dataclass
from typing import Any

from .. import gcode
from ..check import checked, estimate_minutes
from ..config import Machine, Stock, Tool, load_machine, load_materials, load_tools, machine_ids
from ..gcode import Program
from ..model.errors import Finding, InputError, UnknownName
from . import BadRequest, Context, method
from .results import digest, from_model, result

DEFAULT_CODE = "check.gcode.unchecked"


@dataclass
class Inspected:
    prog: Program
    machine: Machine
    stock: Stock
    tool: Tool
    findings: list[Finding]
    checker: str


def inspect(text: str, machine: Machine, stock: Stock, tool_id: str) -> Inspected:
    """Parse `text` in the machine's dialect and run the checker with the tool's preset for the stock's material.
    An unknown tool is an `InputError`."""
    tools = load_tools(machine.as_mill().tools)
    if tool_id not in tools:
        raise UnknownName(f"unknown tool '{tool_id}' (see tools/{machine.as_mill().tools}.toml)")
    tool = tools[tool_id]
    prog = gcode.parse(text, dialect=machine.as_mill().dialect)
    findings, checker = checked(prog, machine, stock, tool, tool.presets.get(stock.resolve_preset(load_materials())))
    return Inspected(prog, machine, stock, tool, findings, checker)


def load(machine_id: str) -> Machine:
    if machine_id not in machine_ids():
        raise UnknownName(f"unknown machine {machine_id!r} (known: {', '.join(machine_ids())})")
    return load_machine(machine_id)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _request(params: dict, verb: str) -> tuple[str, str, Stock, str]:
    text, mid, tid = params.get("text"), params.get("machine"), params.get("tool")
    for name, v in (("text", text), ("machine", mid), ("tool", tid)):
        if not isinstance(v, str) or (name != "text" and not v):
            raise BadRequest(f"gcode.{verb}: {name} must be given as text")
    st = params.get("stock")
    if not isinstance(st, dict) or not all(_number(st.get(k)) and st[k] > 0 for k in ("width", "height", "thickness")):
        raise BadRequest(f"gcode.{verb}: stock must be {{\"width\", \"height\", \"thickness\"}} in mm, each above 0")
    origin = params.get("origin", [0, 0])
    if not (isinstance(origin, list) and len(origin) == 2 and all(_number(v) for v in origin)):
        raise BadRequest(f"gcode.{verb}: origin must be [x, y] in mm (where the file's X0 Y0 lies on the stock)")
    material = params.get("material", "wood")
    if not isinstance(material, str) or not material:
        raise BadRequest(f"gcode.{verb}: material must be text, e.g. \"wood\" or a material id")
    stock = Stock(float(st["width"]), float(st["height"]), float(st["thickness"]), material,
                  origin=(float(origin[0]), float(origin[1])))
    assert isinstance(text, str) and isinstance(mid, str) and isinstance(tid, str)
    return text, mid, stock, tid


def _inspect(params: dict, verb: str, ctx: Context) -> Inspected:
    text, mid, stock, tid = _request(params, verb)
    ctx.progress("Checking the G-code", tid)
    try:
        return inspect(text, load(mid), stock, tid)
    except InputError as e:
        raise BadRequest(f"gcode.{verb}: {e}", [from_model(e.finding(), "job.input")]) from None


def _answer(ins: Inspected, params: dict, **extra: Any) -> dict:
    findings = [from_model(f, DEFAULT_CODE) for f in ins.findings]
    return result(not any(f.level == "ERROR" for f in ins.findings), findings,
                  minutes=round(estimate_minutes(ins.prog, ins.machine), 2), input_digest=digest(params),
                  checker=ins.checker, **extra)


@method("gcode.check")
def check(params: dict, ctx: Context) -> dict:
    return _answer(_inspect(params, "check", ctx), params)


@method("gcode.simulate")
def simulate(params: dict, ctx: Context) -> dict:
    from .. import sim
    wanted = params.get("previews", [])
    if not isinstance(wanted, list) or any(p != "removal" for p in wanted):
        raise BadRequest("gcode.simulate: previews must be a list of preview names; this engine has \"removal\"")
    name = params.get("name", "gcode")
    if not isinstance(name, str) or not name or any(c in name for c in "/\\:\x00") or name.startswith("."):
        raise BadRequest("gcode.simulate: name must be a plain file name without a folder")
    ins = _inspect(params, "simulate", ctx)
    ctx.cancel.check()
    ctx.progress("Simulating the cut", ins.tool.id)
    res = sim.auto_res(ins.stock)
    heights, extent = sim.simulate(ins.prog, ins.stock, ins.tool, res)
    ctx.cancel.check()
    previews: dict = {}
    if "removal" in wanted:
        x0, _x1, y0, _y1 = extent
        previews["removal"] = {"cell": res, "nx": int(heights.shape[1]), "ny": int(heights.shape[0]),
                               "origin": [float(x0), float(y0)], "encoding": "float32-le-base64",
                               "z": base64.b64encode(heights.astype("<f4").tobytes()).decode("ascii")}
    artefacts = []
    if ctx.out_dir is not None:
        ctx.progress("Drawing the picture", ins.tool.id)
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        sim.render(ins.prog, ins.stock, heights, extent, ctx.out_dir / f"{name}.png", name)
        artefacts.append({"role": "preview", "name": f"{name}.png", "cutter": ins.tool.id})
    return _answer(ins, params, previews=previews, artefacts=artefacts)
