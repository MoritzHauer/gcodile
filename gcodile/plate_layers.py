"""Layered pieces on the plate workbench: several sheets back to front, moving parts, one stack.

`Plate.mode = "layers"` turns the plate into a picture frame (stock width x length, X0 Y0 front-left, Y up) with
layers in it, back to front (`Plate.layers`). Every object is on one layer (`PlateObject.layer`), and each layer is
made like a plate of its own from the objects on it, with the same colours = operations: the cut-out colour gives
its outline (none: the back layer's, or the whole frame on the back layer itself), holes its holes, pockets and top
levels its recesses. A laser layer (`PlateLayer.laser`) is cut on the laser instead: its outline, holes and laser cuts
are cut, its laser fill and line colours engraved. A layer `beside` the one before it shares its plane (a disc
turning in its frame).

The layers become a gcodile.stack.Stack, the same as a layered code project: the stack works out what the motions
need (the cut-outs they sweep, axles, pin holes, tracks), builds each layer from its own piece, nests them on boards
(PLAN.md) and writes STACK.md with the assembly.

Motions (`PlateLayer.motion`), drawn at position 0:
  rotary    {"kind": "rotary", "x", "y": the axle's centre, "axle": dowel diameter, "seat": the layer (id) in
            another plane the axle is glued into}
  linear    {"kind": "linear", "dx", "dy": the travel in mm}
  pintrack  {"kind": "pintrack", "path": [[x, y], ...] the track's centre line, "start": mm along it to the first
            pin, "spacing": mm along it to the second, "travel": mm the first pin moves, "pin": dowel diameter,
            "depth": a groove this deep in the seat, or null for a slot through it, "seat": the layer (id) just
            behind or in front}

Grooves and single-stroke lines are not made on a layer yet: the checks say so (ERROR).
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field, replace
from typing import cast

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from . import settings
from .config import load_machine, load_materials
from .laser.layers import lines
from .ops import Pocket
from .plate import (
    KIND,
    LASER_LINE,
    OPS,
    Plate,
    PlateLayer,
    PlateObject,
    Resolved,
    _log,
    _num,
    _rel,
    _state_hash,
    _tool_of,
    laser_ids,
    laser_machine,
    resolve,
)
from .plate import check as plate_check
from .plate import job as plate_job
from .problems import Finding, InputError
from .raster import polygons
from .stack import Layer, Linear, PinTrack, Rotary, Stack
from .workflow import WorkflowError, _jsonable, slug

MOTIONS = ("rotary", "linear", "pintrack")
MOTION_KEYS = {"rotary": ("x", "y", "axle", "seat"), "linear": ("dx", "dy"),
               "pintrack": ("path", "start", "spacing", "travel", "pin", "depth", "seat")}
NOTHING = "nothing to make: give objects a colour with an operation"
GROOVE = 3.0                        # mm, a new track's groove depth: hidden in the seat (ESTIMATE)
DOWEL = 8.0                         # mm, the default axle and pin dowel (ESTIMATE: a common hardware-store size)


# ---------------------------------------------------------------- state

def layer(p: Plate, lid: str) -> PlateLayer:
    for ly in p.layers:
        if ly.id == lid:
            return ly
    raise WorkflowError(f"no layer {lid!r} (layers: {', '.join(ly.id for ly in p.layers) or 'none'})")


def layer_of(p: Plate, o: PlateObject) -> PlateLayer | None:
    """The layer an object is on: its own, or the first ("" or a layer that is gone)."""
    return next((ly for ly in p.layers if ly.id == o.layer), p.layers[0] if p.layers else None)


def planes(p: Plate) -> list[list[PlateLayer]]:
    """The layers by plane, back to front: a layer `beside` the one before shares its plane."""
    out: list[list[PlateLayer]] = []
    for ly in p.layers:
        if ly.beside and out:
            out[-1].append(ly)
        else:
            out.append([ly])
    return out


def set_mode(p: Plate, mode) -> None:
    """One plate, or layers. The first switch to layers makes the plate the back layer, every object on it."""
    if mode not in ("plate", "layers"):
        raise WorkflowError(f"mode: plate or layers, not {mode!r}")
    if mode == "layers" and not p.layers:
        p.layers.append(PlateLayer("L1", "back", p.stock.thickness, p.stock.measured))
    if mode == "plate" and p.layers:
        used = {cast(PlateLayer, layer_of(p, o)).id for o in p.objects}  # p.layers is not empty here
        if len(used) > 1:
            raise WorkflowError(f"objects are on {len(used)} layers: put them on one layer (or remove the others' "
                                f"objects) before going back to one plate")
    p.mode = mode


def _seat_default(p: Plate, ly: PlateLayer) -> str:
    """The layer just behind (or, for the back plane, just in front) in another plane."""
    ps = planes(p)
    i = next(k for k, pl in enumerate(ps) if ly in pl)
    other = ps[i - 1] if i > 0 else ps[i + 1] if i + 1 < len(ps) else []
    return other[0].id if other else ""


def _motion_defaults(p: Plate, ly: PlateLayer, kind: str) -> dict:
    """Starting values for a motion, from where the layer's objects are."""
    res = resolve(sub_plate(p, ly))
    g = unary_union(list(res.geoms.values()) or [res.stock])
    x0, y0, x1, y1 = g.bounds
    w = x1 - x0
    if kind == "rotary":
        c = g.centroid
        return {"kind": kind, "x": round(c.x, 1), "y": round(c.y, 1), "axle": DOWEL, "seat": _seat_default(p, ly)}
    if kind == "linear":
        return {"kind": kind, "dx": 40.0, "dy": 0.0}
    # the pins go on the widest straight run through the material (with 1 mm around the dowels), lower half first
    inner = (res.part or g).buffer(-(DOWEL / 2 + 1))
    best = (0.0, y0 + 0.3 * (y1 - y0), x0 + 0.25 * w, x0 + 0.75 * w)
    for i in range(1, 20):
        yy = y0 + i / 20 * (y1 - y0)
        run = inner.intersection(LineString([(x0 - 1, yy), (x1 + 1, yy)]))
        for seg in getattr(run, "geoms", [run]):
            if not seg.is_empty and seg.length * (1.2 if i <= 10 else 1) > best[0]:
                sx0, _, sx1, _ = seg.bounds
                best = (seg.length * (1.2 if i <= 10 else 1), yy, sx0 + 0.1 * seg.length, sx1 - 0.1 * seg.length)
    _, y, a, b = best
    y, a, b = round(y, 1), round(a, 1), round(b, 1)
    travel = round(min(60.0, max(10.0, p.stock.width - x1 - 10)), 1)
    seat = _seat_default(p, ly)
    deep = layer(p, seat).thickness / 2 if seat else 3.0
    return {"kind": kind, "path": [[a, y], [round(b + travel, 1), y]], "start": 0.0, "spacing": round(b - a, 1),
            "travel": travel, "pin": DOWEL, "depth": round(min(GROOVE, deep), 1), "seat": seat}


def _path(v) -> list[list[float]]:
    """A track's centre line: [[x, y], ...], or text like "20,40 80,52 140,40"."""
    if isinstance(v, str):
        try:
            v = json.loads(v) if v.strip().startswith("[") else [pt.split(",") for pt in v.split()]
        except ValueError:
            raise WorkflowError(f"path: points like 20,40 80,52 140,40, not {v!r}") from None
    try:
        pts = [[float(x), float(y)] for x, y in v]
    except (TypeError, ValueError):
        raise WorkflowError(f"path: points like 20,40 80,52 140,40, not {v!r}") from None
    if len(pts) < 2 or LineString(pts).length < 1:
        raise WorkflowError("path: at least two points, apart")
    return pts


def _set_layer(p: Plate, ly: PlateLayer, changes: dict) -> list[str]:
    done = []
    for k, v in sorted(changes.items(), key=lambda kv: kv[0] != "motion"):  # the motion first, then its values
        if k == "name":
            name = slug(str(v))[:30]
            if not name:
                raise WorkflowError("name: empty")
            if any(o.name == name for o in p.layers if o is not ly):
                raise WorkflowError(f"there is a layer {name!r} already: layer names must be unique")
            ly.name = name
        elif k == "thickness":
            ly.thickness = _num(k, v, 1.0)
        elif k == "measured":
            ly.measured = _num(k, v, 0.5, none=True)
        elif k == "material":
            if v and v not in load_materials():
                raise WorkflowError(f"unknown material {v!r} "
                                    f"(gcodile/data/tools/materials.toml: {', '.join(load_materials())})")
            ly.material = v or ""
        elif k in ("laser", "beside"):
            setattr(ly, k, v in (True, "true", "yes", "on", 1, "1"))
        elif k == "index":
            n = int(_num(k, v, 0))
            p.layers.remove(ly)
            p.layers.insert(min(n, len(p.layers)), ly)
        elif k == "motion":
            if v in (None, "", "none"):
                ly.motion = {}
            elif v not in MOTIONS:
                raise WorkflowError(f"motion: {', '.join(MOTIONS)} or none, not {v!r}")
            elif ly.motion.get("kind") != v:
                ly.motion = _motion_defaults(p, ly, v)
        elif ly.motion and k in MOTION_KEYS[ly.motion["kind"]]:
            if k == "seat":
                if v and v not in [o.id for o in p.layers]:
                    raise WorkflowError(f"seat: no layer {v!r}")
                ly.motion[k] = v or ""
            elif k == "path":
                ly.motion[k] = _path(v)
            elif k == "depth":
                ly.motion[k] = _num(k, v, 0.5, none=True)
            elif k in ("x", "y", "dx", "dy"):
                ly.motion[k] = _num(k, v, -1e6)
            else:  # axle, pin, start, spacing, travel
                ly.motion[k] = _num(k, v, 0.0 if k == "start" else 1.0)
        else:
            where = (f" for a {ly.motion['kind']} layer" if ly.motion else
                     " (set a motion first)" if k in sum(MOTION_KEYS.values(), ()) else "")
            raise WorkflowError(f"no layer setting {k!r}" + where)
        done.append(f"{k}={v}")
    if ly is p.layers[0]:
        ly.beside = False  # the back plane starts the stack
    return done


def add_layer(p: Plate, by: str = "python", **changes) -> dict:
    """One more layer in front, as thick as the one before; objects placed next go onto it in the app."""
    if p.mode != "layers":
        set_mode(p, "layers")
    n = max([int(ly.id[1:]) for ly in p.layers if ly.id[1:].isdigit()] or [0]) + 1
    taken = {ly.name for ly in p.layers}
    name = next(f"layer-{k}" for k in range(n, n + 100) if f"layer-{k}" not in taken)
    ly = PlateLayer(f"L{n}", name, p.layers[-1].thickness if p.layers else p.stock.thickness)
    p.layers.append(ly)
    done = _set_layer(p, ly, changes)
    _log(p, "layers", f"added {ly.id}" + (f": {', '.join(done)}" if done else ""), by)
    p.save()
    return {"step": "layers", "message": f"added layer {ly.id} ({ly.name})", "id": ly.id}


def set_layer(p: Plate, id: str, by: str = "python", **changes) -> dict:
    """Change a layer: name, thickness, measured, material ("" = the plate's), laser, beside, index (its place,
    0 = back), motion (rotary, linear, pintrack or none) and the motion's values (see the module's docstring)."""
    ly = layer(p, id)
    done = _set_layer(p, ly, changes)
    _log(p, "layers", f"{id}: " + ", ".join(done), by)
    p.save()
    return {"step": "layers", "message": f"layer {id} changed"}


def remove_layer(p: Plate, id: str, by: str = "python") -> dict:
    ly = layer(p, id)
    if len(p.layers) == 1:
        raise WorkflowError("the last layer stays: switch to one plate instead")
    on = [o.id for o in p.objects if layer_of(p, o) is ly]
    if on:
        raise WorkflowError(f"layer {id} has objects ({', '.join(on)}): move them to another layer or remove them first")
    seats = [o.id for o in p.layers if o.motion.get("seat") == id]
    if seats:
        raise WorkflowError(f"layer {id} holds the axle or track of {', '.join(seats)}: give them another seat first")
    p.layers.remove(ly)
    p.layers[0].beside = False
    _log(p, "layers", f"removed {id}", by)
    p.save()
    return {"step": "layers", "message": f"layer {id} removed"}


# ---------------------------------------------------------------- the stack

def sub_plate(p: Plate, ly: PlateLayer) -> Plate:
    """The layer as a plate of its own: the objects on it, its sheet. On a laser layer the laser cuts take the
    cut-out colour's part (they make the outline and holes)."""
    objects = [o for o in p.objects if layer_of(p, o) is ly]
    colours = [replace(c, op="mill-cut") if ly.laser and c.op == "laser-cut" else c for c in p.colours]
    stock = replace(p.stock, thickness=ly.thickness, measured=ly.measured, material=ly.material or p.stock.material)
    return replace(p, objects=objects, colours=colours, stock=stock, laser=replace(p.laser, marks=False),
                   mode="plate", layers=[])


@dataclass
class Made:
    """The layered plate worked out: per layer its own plate and what it resolves to, and the stack."""
    subs: dict[str, tuple[Plate, Resolved]]     # layer id -> (its plate, resolved)
    stack: Stack | None                         # None: it cannot be made (see findings)
    planes: list = field(default_factory=list)  # the stack's resolved planes
    derived: list[Finding] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    fixes: list[dict] = field(default_factory=list)


def _motion(ly: PlateLayer, names: dict[str, str]):
    m = ly.motion
    kind = m.get("kind")
    if not kind:
        return None
    seat = names.get(m.get("seat", ""), "") if kind != "linear" else ""
    if kind == "rotary":
        return Rotary((m["x"], m["y"]), m["axle"], seat)
    if kind == "linear":
        return Linear((m["dx"], m["dy"]))
    line = LineString(m["path"])
    a = m["start"]
    if a + m["spacing"] + m["travel"] > line.length + 1e-6:
        raise InputError(f"{ly.name}: the track is {line.length:.0f} mm long, the pins need {a:g} + {m['spacing']:g} "
                         f"+ {m['travel']:g} mm (start + spacing + travel): lengthen the path or shorten the travel")
    pins = tuple(line.interpolate(d).coords[0] for d in (a, a + m["spacing"]))
    return PinTrack(line, pins, m["travel"], seat, pin=m["pin"], depth=m.get("depth"))


def make(p: Plate) -> Made:
    """Every layer as its own plate, checked like one, and the stack of them."""
    machine = load_machine(p.machine)
    mats = load_materials()
    tool_ids = sorted({p.mill.cut_tool} | {_tool_of(p, c) for c in p.colours if OPS[c.op][0] == "mill"})
    general = settings.findings(p.machine, tool_ids)
    skip = {(f.level, f.text) for f in general} | {("WARNING", NOTHING)}
    subs, fixes, layers = {}, [], {}
    by_text: dict[tuple[str, str, str], list[str]] = {}  # the same finding on several layers is said once
    names = {ly.id: ly.name for ly in p.layers}
    laser = laser_machine(p)
    back = None  # the back layer's outline: a layer without one of its own takes it
    for ly in p.layers:
        sp = sub_plate(p, ly)
        res = resolve(sp)
        subs[ly.id] = (sp, res)
        fs, fx = _laser_layer_checks(sp, res, laser) if ly.laser else plate_check(sp, res)
        if not ly.laser and res.lasered:
            fs.append(Finding("ERROR", "laser colours on a milled layer. Tick 'laser' for the layer, or give those "
                                       "objects a mill colour"))
        if ly.laser and any(not g.is_empty for _, g in res.pockets):
            fs.append(Finding("ERROR", "pockets need the mill. Engrave them with a laser colour, or mill the layer"))
        if any(not g.is_empty for _, g in res.grooves) or res.traces:
            fs.append(Finding("ERROR", "grooves and single-stroke lines are not made on a layer yet. Use a pocket "
                                       "colour (or engrave them on a laser layer)"))
        if not res.cut:
            fs.append(Finding("INFO", "no cut-out outline, so the layer has the back layer's" if back else
                              f"no cut-out outline, so the layer is the whole {p.stock.width:g} x {p.stock.length:g} mm "
                              f"frame"))
        for f in fs:
            if (f.level, f.text) not in skip:
                by_text.setdefault((f.level, f.text, f.code), []).append(ly.name)
        fixes += [x for x in fx if x["op"] != "plate"]
        shape = res.part if res.cut else back or res.stock
        back = back or shape
        mat = mats.get(sp.stock.material)
        color = mat.color if mat else "#e2cfa8"
        if ly.laser:
            fills = [g for c, g in res.lasers if c.op != "mill-cut"]
            engrave = unary_union([q for g in fills for q in polygons(g)]
                                  + [ln.buffer(LASER_LINE / 2) for g in fills for ln in lines(g)] or [Polygon()])
            layers[ly.id] = Layer(ly.name, sp.thickness, shape, color=color, material=sp.stock.material,
                                  engrave=None if engrave.is_empty else engrave, machine=laser.id if laser else None)
        else:
            ops = plate_job(sp, res).operations if machine.kind == "mill" else []
            layers[ly.id] = Layer(ly.name, sp.thickness, shape, color=color, material=sp.stock.material,
                                  pockets=[op for op in ops if isinstance(op, Pocket)])
    found = [Finding(level, f"layer{'s' * (len(on) > 1)} {', '.join(on)}: {text}", code)
             for (level, text, code), on in by_text.items()]
    try:
        for ly in p.layers:
            layers[ly.id] = replace(layers[ly.id], motion=_motion(ly, names))
        stack = Stack(p.slug, machine, [tuple(layers[ly.id] for ly in pl) for pl in planes(p)],
                      material=p.stock.material, cut_tool=p.mill.cut_tool, overcut=p.mill.overcut,
                      stepdown=p.mill.stepdown, feed=p.mill.feed, plunge=p.mill.plunge, rpm=p.mill.rpm,
                      direction=p.mill.direction, tab_spacing=p.mill.tab_spacing, air_frame=p.mill.air_frame,
                      notes=["Made on the plate workbench: change it in the app (`gcodile app`) or with "
                             "`gcodile plate`, then build again."])
        resolved, derived = stack.resolve()
    except (ValueError, KeyError) as e:
        return Made(subs, None, findings=found + general + [Finding("ERROR", f"the stack: {e}")], fixes=fixes)
    return Made(subs, stack, resolved, derived, found + general, fixes)


def _laser_layer_checks(sp: Plate, res: Resolved, laser) -> tuple[list[Finding], list[dict]]:
    """A laser layer's own checks: the laser build checks the file itself."""
    found = list(res.errors)
    if laser is None:
        found.append(Finding("ERROR", "no laser profile (machines/) to cut it on"))
    mat = load_materials().get(sp.stock.material)
    if mat is not None and not mat.in_stock(sp.stock.thickness):
        found.append(Finding("WARNING", f"{mat.title} {sp.stock.thickness:g} mm is not in stock"))
    if sp.stock.measured is None:
        found.append(Finding("INFO", f"thickness not measured (nominal {sp.stock.thickness:g} mm): the stack "
                                     f"depth follows it"))
    for o in sp.objects:
        g = res.geoms.get(o.id)
        if g is not None and not g.within(res.stock.buffer(0.01)):
            found.append(Finding("WARNING", f"{o.id} is partly off the frame: only the part on it is made"))
    return found, []


def check(p: Plate) -> tuple[list[Finding], list[dict]]:
    m = make(p)
    return m.findings + m.derived, m.fixes


# ---------------------------------------------------------------- build, steps

def build(p: Plate) -> dict:
    """Build the stack (each layer from its own piece, the nested boards, STACK.md, PLAN.md) and return the report
    in the form the app shows for code projects (also out/report.json)."""
    import datetime

    from .code import stack_rows
    from .project import build_project
    from .workflow import mill_summary
    m = make(p)
    out = p.out
    if out.exists():
        shutil.rmtree(out)  # generated: a build in the other mode leaves nothing behind
    out.mkdir(parents=True)
    rel = lambda f: _rel(p, f)
    rows, machines, previews, depth, sheet = [], [], {}, 0.0, None
    quick = m.findings + m.derived
    if m.stack is not None and not any(f.level == "ERROR" and f.text.startswith("the stack") for f in m.findings):
        pb = build_project(m.stack, out)
        assert pb.stack is not None  # a Stack builds as one
        rows = stack_rows(rel, m.stack, pb.stack)
        machines = [mill_summary(rel, pb.plan.machine, pb.plan, out, pb.viewer)]
        previews = {"stack": rel(pb.stack.preview), "picture": rel(pb.stack.picture)}
        depth, sheet = pb.stack.depth, out / "STACK.md"
        sheet.write_text(sheet.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + "\n".join(_steps_md(p, m)) + "\n",
                         encoding="utf-8")
    else:
        quick = [*quick, Finding("ERROR", "no machine files: the stack cannot be made (see above)")]
    everything = quick + [f for r in rows for f in r["findings"]] + [f for mc in machines for f in mc["findings"]] \
        + [f for mc in machines for ld in mc["loads"] for f in ld["findings"]]
    report = {"built_at": datetime.datetime.now().isoformat(timespec="seconds"), "state": _state_hash(p),
              "kind": KIND, "mode": "layers", "previews": previews, "depth": depth, "layers": rows,
              "machines": machines, "findings": quick, "errors": sum(f.level == "ERROR" for f in everything),
              "warnings": sum(f.level == "WARNING" for f in everything), "project_md": rel(sheet) if sheet else None}
    report = _jsonable(report)
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def steps(p: Plate, m: Made | None = None) -> list[dict]:
    """The job steps: one setup per layer, back to front (each from its own piece), then the assembly."""
    m = m or make(p)
    if m.stack is None:
        return []
    stack, out = m.stack, []
    laser = laser_machine(p)
    number = 0
    for plane in m.planes:
        for ly in plane:
            number += 1
            name = f"{number:02d}-{ly.name}"
            if stack.lasered(ly):
                soft = (laser.software if laser else "") or "the laser software"
                out.append({"machine": stack.machine_of(ly).id, "title": f"Layer {number}: {ly.name} on the laser",
                            "kind": "laser", "files": [f"{name}/{name}.svg"],
                            "steps": [f"Lay a piece of {ly.material} {ly.thickness:g} mm on the bed (the size is on "
                                      f"{name}/SETUP.md)",
                                      f"Open {name}.svg in {soft}: red hairlines are cut, black areas engraved. Set "
                                      f"power and speed for {ly.material} (a test on scrap first)",
                                      "Focus on the top, frame it, start; take the part out"]})
                continue
            job, _ = stack.layer_job(ly, number)
            by_tool: dict[str, list[str]] = {}
            for op in job.operations:
                by_tool.setdefault(op.tool, []).append(f"{op.label.split(': ', 1)[-1]} ({op.depth:g} mm)")
            files, lines = [], [f"Clamp a {job.stock.size_x:g} x {job.stock.size_y:g} mm piece of {ly.material} "
                                f"{ly.thickness:g} mm" + (", back face up" if ly.back_pockets else "")
                                + f", zero X0 Y0 on the front-left corner of the cut's outer edge (where the cutter "
                                f"reaches furthest left and front: {job.stock.origin[0]:g} mm right of and "
                                f"{job.stock.origin[1]:g} mm behind the piece's front-left corner when the layer "
                                f"sits in its middle) and Z0 on its top"]
            for n, (tid, labels) in enumerate(by_tool.items(), 1):
                f = f"{name}_{n}_{tid}.nc" if len(by_tool) > 1 else f"{name}.nc"
                files.append(f"{name}/{f}")
                lines.append(f"{'Put in' if n == 1 else 'Change to'} {tid}" + (", zero Z again" if n > 1 else "")
                             + f", run {f}: " + "; ".join(labels))
            lines.append("Break the tabs, sand the edges")
            out.append({"machine": stack.machine.id, "title": f"Layer {number}: {ly.name}", "kind": "mill",
                        "files": files, "steps": lines})
    bought = stack.bought(m.planes)
    order = ", ".join(" + ".join(ly.name for ly in plane) for plane in m.planes)
    glue = [f"Buy or cut: {'; '.join(bought)}"] if bought else []
    glue += [f"Assemble back to front: {order}. Moving layers stay free: glue only what holds still, and the axles "
             f"and pins only into the layer they are glued into (STACK.md says which)",
             "Try every moving part before the glue sets"]
    out.append({"machine": "", "title": "Assembly", "kind": "assembly", "files": ["STACK.md"], "steps": glue})
    return out


def _steps_md(p: Plate, m: Made) -> list[str]:
    out = ["## Job steps (the plate workbench)", "",
           "Each layer can also go on a nested board with the others of its material: see PLAN.md and sheets/.", ""]
    n = 0
    for setup in steps(p, m):
        out += [f"**{setup['title']}** ({', '.join(f'`{f}`' for f in setup['files'])})", ""]
        for t in setup["steps"]:
            n += 1
            out.append(f"{n}. {t}")
        out.append("")
    return out


# ---------------------------------------------------------------- views

def view(p: Plate, result) -> dict:
    """What the workbench shows in layered mode: the layers (with their plane, depth, own piece and motion), each
    layer's worked-out result (as `result` in plate mode), the stack for the 3D view, the job steps."""
    from .code import layer_views
    m = make(p)
    z, info = 0.0, []
    for k, plane in enumerate(planes(p)):
        for ly in plane:
            sp, res = m.subs[ly.id]
            info.append({**ly.__dict__, "plane": k, "z": z, "used": sp.thickness, "through": sp.through,
                         "material_used": sp.stock.material, "count": len(sp.objects), "cut": res.cut,
                         "front": ly is p.layers[-1]})
        z += max(m.subs[ly.id][0].thickness for ly in plane)
    return {"layers": info, "results": {ly.id: result(*m.subs[ly.id]) for ly in p.layers},
            "stack": layer_views(m.stack, m.planes) if m.stack is not None else [],
            "frame": [0.0, 0.0, p.stock.width, p.stock.length], "depth": z, "positions": [0.0, 0.5],
            "motions": list(MOTIONS), "lasers": laser_ids(), "steps": steps(p, m),
            "findings": m.findings + m.derived, "fixes": m.fixes}


def summary(p: Plate) -> list[str]:
    m = make(p)
    lines = [f"  layers, back to front (`gcodile plate layer {p.folder} <id> thickness=... motion=...`):"]
    for k, plane in enumerate(planes(p), 1):
        for ly in plane:
            sp, res = m.subs[ly.id]
            mo = ly.motion
            lines.append(f"    {ly.id} {ly.name}: plane {k}, {sp.stock.material} {ly.thickness:g} mm"
                         + (f", measured {ly.measured:g}" if ly.measured else ", NOT measured")
                         + (", laser" if ly.laser else ", mill") + (", beside the one before" if ly.beside else "")
                         + f", {len(sp.objects)} objects"
                         + ("" if res.cut else ", no outline (the whole frame)" if ly is p.layers[0]
                            else ", no outline (the back layer's)")
                         + (f", {mo['kind']} " + ", ".join(f"{key}={mo[key]}" for key in MOTION_KEYS[mo["kind"]])
                            if mo else ""))
    return lines
