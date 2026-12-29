"""CLI.

  gcodile build projects/heart [--sheet [600x1000]]         # build a project (a Job or a Stack), plan, viewer;
                                                             # a workflow project (project.json): all its files
  gcodile check file.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f \\
          [--material wood] [--preview p.png]                     # check any .nc
  gcodile app [projects/<name>] [--port 8765]                     # image and code projects in the browser
  gcodile workflow <step> <project> ...                           # the image workflow's steps from the shell
  gcodile code <step> <project> ...                               # a code project's settings and redrawn objects
  gcodile plate <step> <project> ...                              # a plate: objects, colours = operations, files
  gcodile laser check|burn|stack FILE ...                         # laser files: check, burn simulation, stacks
"""
from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

from . import code, plate, plate_layers, plate_service, sim
from . import workflow as wf
from .config import MissingData, Stock, load_machine, load_tools, machine_ids
from .plan import minutes
from .problems import InputError, UnknownName
from .project import build_project
from .stack import Stack


def _load_job(project: Path):
    """job.py's project, with the settings and redrawn objects of its params.json."""
    cp = code.load(project)
    loaded = code.run_job(cp)
    project_ = loaded.require()
    if cp.values or cp.objects or loaded.session.problems:
        print("== params")
        for k, v in cp.values.items():
            print(f"  {k} = {v}")
        for k in cp.objects:
            print(f"  {k}: redrawn ({cp.objects[k]['file']})")
        for t in loaded.session.problems:
            print(f"  [WARNING] {t}")
    return project_


def _numbers(option: str, text: str, sep: str) -> list[float]:
    try:
        return [float(v) for v in text.lower().split(sep)]
    except ValueError:
        raise InputError(f"{option}: numbers in mm separated by '{sep}' expected, not {text}") from None


def _ids(text: str) -> list[int]:
    try:
        return [int(v) for v in text.replace(" ", "").split(",") if v]
    except ValueError:
        raise InputError(f"shape ids like 3,4,5 expected, not {text}") from None


def _workflow_parser(sub) -> None:
    w = sub.add_parser("workflow", help="the image-to-machine-files workflow, step by step (same as `gcodile app`)",
                       description="Each step changes the project's project.json and prints the project. "
                                   "Steps: new, image, trace, suggest, layer, add-layer, remove-layer, move-layer, assign, "
                                   "reset, export-layer, import-layer, revert-layer, object-add, object, object-remove, "
                                   "detach, motifs, motif-add, settings, simulate, export, show.")
    ws = w.add_subparsers(dest="step", required=True)
    proj = lambda p: p.add_argument("project", type=Path, help="project folder, e.g. projects/waves or private/gift")
    p = ws.add_parser("new", help="start a project folder (projects/<name> or private/<name>)")
    proj(p)
    p.add_argument("--image", type=Path)
    p.add_argument("--width", type=float, help="picture width in mm (default 200)")
    p.add_argument("--name")
    proj(ws.add_parser("show", help="print the project: shapes, layers, what each layer makes, problems"))
    p = ws.add_parser("image", help="1: take an image, trace it, suggest layers")
    proj(p)
    p.add_argument("image", type=Path)
    p = ws.add_parser("trace", help="1: trace the image again with other settings")
    proj(p)
    p.add_argument("--width", type=float)
    p.add_argument("--levels", type=int)
    p.add_argument("--thresholds", help="darkness 0..1 per level, e.g. 0.2,0.45,0.7; 'auto' for automatic")
    p.add_argument("--invert", action=argparse.BooleanOptionalAction)
    p.add_argument("--blur", type=float, help="mm")
    p.add_argument("--simplify", type=float, help="mm")
    p.add_argument("--min-area", type=float, help="mm²")
    p.add_argument("--board", action=argparse.BooleanOptionalAction, help="shape 0 = the whole picture (backing)")
    p = ws.add_parser("suggest", help="apply the tools' suggestion for a step")
    proj(p)
    p.add_argument("what", choices=["trace", "layers", "materials", "process", "settings"])
    p.add_argument("--count", type=int, help="layers: how many")
    p = ws.add_parser("layer", help="2-4: change a layer (by index, 0 = back, or name)")
    proj(p)
    p.add_argument("layer")
    p.add_argument("--name")
    p.add_argument("--color")
    for role in wf.ROLES:
        p.add_argument(f"--{role}", metavar="LEVELS", help=f"trace levels as '{role}', e.g. 2,3 ('' = none)")
    p.add_argument("--material")
    p.add_argument("--thickness", type=float)
    p.add_argument("--machine", choices=machine_ids())
    p.add_argument("--pocket-depth", type=float)
    p.add_argument("--engrave-depth", type=float)
    p.add_argument("--tool", help="mill: cutter for pockets and engraving ('' = the cut tool)")
    p.add_argument("--offset", metavar="DX,DY", help="move the layer within the picture's frame, mm right and up, "
                                                    "e.g. 0,5 (0,0 = where its shapes are)")
    p = ws.add_parser("add-layer", help="2: a new empty layer in front")
    proj(p)
    p.add_argument("--name")
    p = ws.add_parser("remove-layer", help="2: remove a layer")
    proj(p)
    p.add_argument("layer")
    p = ws.add_parser("move-layer", help="2: change the stacking order")
    proj(p)
    p.add_argument("layer")
    p.add_argument("to", type=int, help="new position, 0 = back")
    p = ws.add_parser("assign", help="2: put shapes on a layer in a role (layer 'none' leaves them out)")
    proj(p)
    p.add_argument("shapes", help="shape ids, e.g. 3,4,5")
    p.add_argument("layer")
    p.add_argument("--role", default="sheet", choices=wf.ROLES)
    p = ws.add_parser("reset", help="2: shapes follow their level again (all without ids)")
    proj(p)
    p.add_argument("shapes", nargs="?")
    p = ws.add_parser("export-layer", help="2: write a layer as SVG (mm) to redraw it in Inkscape")
    proj(p)
    p.add_argument("layer")
    p.add_argument("-o", "--output", type=Path, help="file (default out/layers/<layer>.svg)")
    p = ws.add_parser("import-layer", help="2: a redrawn layer from an SVG replaces its shapes")
    proj(p)
    p.add_argument("layer")
    p.add_argument("svg", type=Path)
    p = ws.add_parser("revert-layer", help="2: the layer takes its shapes again")
    proj(p)
    p.add_argument("layer")
    def object_options(p):
        p.add_argument("--layer")
        for k in ("x", "y", "scale", "rotate", "outline", "size"):
            p.add_argument(f"--{k}", type=float)
        p.add_argument("--mirror", action=argparse.BooleanOptionalAction)
        p.add_argument("--sheet", choices=["add", "cut", "none"], help="add material, cut it out, or leave the sheet")
        p.add_argument("--face", help="also on the face, e.g. engrave or top+engrave or outline ('' = nothing)")
        p.add_argument("--color")
    p = ws.add_parser("object-add", help="2: place a motif (shared/cloud, private/<name>) or text (text:Name) on a layer")
    proj(p)
    p.add_argument("source")
    p.add_argument("on", metavar="LAYER")
    object_options(p)
    p = ws.add_parser("object", help="2: change a placed object (position, scale, turn, mirror, effects, layer)")
    proj(p)
    p.add_argument("id")
    object_options(p)
    p = ws.add_parser("object-remove", help="2: take a placed object away")
    proj(p)
    p.add_argument("id")
    p = ws.add_parser("detach", help="2: take a traced shape out of its level as an object, to move or turn it")
    proj(p)
    p.add_argument("shape", type=int)
    ws.add_parser("motifs", help="list the shared and the private motif library")
    p = ws.add_parser("motif-add", help="put an SVG into a motif library")
    p.add_argument("library", choices=["shared", "private"])
    p.add_argument("name")
    p.add_argument("svg", type=Path)
    p = ws.add_parser("settings", help="4: mill and laser settings, e.g. --mill feed=700 --laser power=0.4")
    proj(p)
    p.add_argument("--mill", nargs="*", default=[], metavar="KEY=VALUE")
    p.add_argument("--laser", nargs="*", default=[], metavar="KEY=VALUE")
    proj(ws.add_parser("simulate", help="5: build every file, check and simulate it"))
    proj(ws.add_parser("export", help="6: the machine files, setup sheets, plans and a zip"))


def _code_parser(sub) -> None:
    c = sub.add_parser("code", help="a code project (job.py): its settings and redrawn objects (same as `gcodile app`)",
                       description="Settings and redrawn objects are kept in params.json and overrides/ next to job.py; "
                                   "job.py is never changed. Steps: show, set, reset, export, import, revert, simulate, "
                                   "files.")
    cs = c.add_subparsers(dest="step", required=True)
    proj = lambda p: p.add_argument("project", type=Path, help="project folder with job.py, e.g. projects/fish")
    proj(cs.add_parser("show", help="settings, objects, layers, what the checks find"))
    p = cs.add_parser("set", help="set settings, e.g. water_line=62 travel=50")
    proj(p)
    p.add_argument("values", nargs="+", metavar="NAME=VALUE")
    p = cs.add_parser("reset", help="settings back to job.py's defaults (all without names)")
    proj(p)
    p.add_argument("names", nargs="*")
    p = cs.add_parser("export", help="write an object as SVG (mm) to redraw it in Inkscape")
    proj(p)
    p.add_argument("object")
    p.add_argument("-o", "--output", type=Path, help="file (default out/objects/<object>.svg)")
    p = cs.add_parser("import", help="use a redrawn object from an SVG (red = the object)")
    proj(p)
    p.add_argument("object")
    p.add_argument("svg", type=Path)
    p = cs.add_parser("revert", help="use the generated object again")
    proj(p)
    p.add_argument("object")
    proj(cs.add_parser("simulate", help="build every file, check and simulate it (like `gcodile build`)"))
    proj(cs.add_parser("files", help="the machine files, setup sheets, plan and a zip"))


def _plate_parser(sub) -> None:
    c = sub.add_parser("plate", help="a plate: icons, letters and shapes on one board, one operation per colour "
                                     "(same as `gcodile app`)",
                       description="Every colour is one operation for the whole plate (pocket, top level, engrave line, "
                                   "hole, cut out, laser fill, laser line, laser cut, off), like LightBurn's "
                                   "layers. Laser colours go to a LightBurn layer in a hand-off SVG. With mode=layers the "
                                   "plate is a layered piece: several sheets back to front, moving parts, one stack. "
                                   "Steps: new, show, set, colour, add-colour, remove-colour, place, object, object-remove, "
                                   "layer-add, layer, layer-remove, simulate, export.")
    cs = c.add_subparsers(dest="step", required=True)
    proj = lambda p: p.add_argument("project", type=Path, help="plate folder, e.g. projects/sign or private/sign")
    pairs = lambda p, what: p.add_argument("values", nargs="*", metavar="KEY=VALUE", help=what)
    p = cs.add_parser("new", help="start a plate (an outline 10 mm inside the stock comes with it)")
    proj(p)
    p.add_argument("--name")
    p.add_argument("--machine", help="a mill profile (default shapeoko-3-xxl)")
    p.add_argument("--width", type=float, help="stock X in mm (default 300)")
    p.add_argument("--length", type=float, help="stock Y in mm (default 200)")
    p.add_argument("--material", help="from gcodile/data/tools/materials.toml (default multiplex)")
    p.add_argument("--thickness", type=float, help="nominal thickness in mm (default 8)")
    p.add_argument("--no-outline", action="store_true", help="no cut-out outline")
    proj(cs.add_parser("show", help="the plate, its colours, objects, job steps and what the checks find"))
    p = cs.add_parser("set", help="plate settings, e.g. measured=8.15 width=250 cut_tool=flat-4mm-2f feed=")
    proj(p)
    pairs(p, "name, machine, width, length, material, thickness, measured, cut_tool, stepdown, feed, plunge, "
             "overcut, tab_spacing (empty = the tool's preset), direction (conventional, climb), "
             "laser_machine (empty = the first LightBurn laser), "
             "order (mill-first, laser-first), squared, marks (yes/no), mode (plate, layers)")
    p = cs.add_parser("colour", help="a colour's operation, e.g. C02 op=mill-pocket depth=3")
    proj(p)
    p.add_argument("id")
    pairs(p, f"op ({', '.join(plate.OPS)}), depth, rgb, name, tool, output, layer (a LightBurn layer for a "
             f"laser colour: {', '.join(plate.LAYERS)}; empty = by its mode)")
    p = cs.add_parser("add-colour", help="one more colour")
    proj(p)
    pairs(p, "op, depth, rgb, name")
    p = cs.add_parser("remove-colour", help="take an unused colour away")
    proj(p)
    p.add_argument("id")
    p = cs.add_parser("place", help="place a motif or icon (shared/star, phosphor/cat), text (text:Hello) or a "
                                    "shape (shape:circle)")
    proj(p)
    p.add_argument("source")
    pairs(p, "x, y (centre, mm), scale, rotate, mirror, colour, size (text cap height), font (sans, stencil, "
             "stroke), width, height, radius, layer (layered mode: its id, default the first)")
    p = cs.add_parser("import", help="put an SVG of your own on the plate, split by its colours")
    proj(p)
    p.add_argument("svg", type=Path)
    pairs(p, "x, y, scale, rotate, mirror, colour (for its largest colour)")
    p = cs.add_parser("object", help="change a placed object, e.g. star x=80 y=120 colour=C03, or logo "
                                     "part:#ff0000=C04 (that colour of its SVG goes to colour C04)")
    proj(p)
    p.add_argument("id")
    pairs(p, "x, y, scale, rotate, mirror, colour, size, width, height, radius, text, font, part:<rgb>, layer")
    p = cs.add_parser("object-remove", help="take a placed object away")
    proj(p)
    p.add_argument("id")
    layer_keys = ("name, thickness, measured, material (empty = the plate's), laser, beside (yes/no: same plane as "
                  "the layer before), index (0 = back), motion (rotary, linear, pintrack, none); rotary: x, y, axle, "
                  "seat (a layer id); linear: dx, dy; pintrack: path (20,40 80,52 140,40), start, spacing, travel, "
                  "pin, depth (empty = a slot), seat")
    p = cs.add_parser("layer-add", help="layered mode: one more layer in front (switches the plate to layers)")
    proj(p)
    pairs(p, layer_keys)
    p = cs.add_parser("layer", help="layered mode: change a layer, e.g. L2 thickness=4 motion=rotary seat=L1")
    proj(p)
    p.add_argument("id")
    pairs(p, layer_keys)
    p = cs.add_parser("layer-remove", help="layered mode: take an empty layer away")
    proj(p)
    p.add_argument("id")
    proj(cs.add_parser("simulate", help="build the files, check and simulate them"))
    proj(cs.add_parser("export", help="the machine files, setup sheet, plan and a zip"))


def _values(items: list[str], typed: bool = True) -> dict:
    """KEY=VALUE pairs from the command line: yes/no as booleans, an empty value as None (`typed`), or as
    written."""
    out: dict = {}
    for item in items:
        if "=" not in item:
            raise wf.WorkflowError(f"KEY=VALUE expected: {item}")
        k, v = item.split("=", 1)
        if not typed:
            out[k] = v
            continue
        low = v.strip().lower()
        out[k.strip()] = (True if low in ("true", "yes", "on") else False if low in ("false", "no", "off")
                          else None if low in ("", "none") else v)
    return out


def _plate(a) -> int:
    by = "cli"
    if a.step == "new":
        p = plate.create(a.project, name=a.name, machine=a.machine, width=a.width, length=a.length,
                         material=a.material, thickness=a.thickness, outline=not a.no_outline, by=by)
        print(plate_service.summary(p))
        return 0
    p = plate.load(a.project)
    if a.step == "show":
        print(plate_service.summary(p))
        return 0
    if a.step == "set":
        r = plate_service.set_plate(p, by=by, **_values(a.values))
    elif a.step == "colour":
        r = plate.set_colour(p, a.id, by=by, **_values(a.values))
    elif a.step == "add-colour":
        r = plate.add_colour(p, by=by, **_values(a.values))
    elif a.step == "remove-colour":
        r = plate.remove_colour(p, a.id, by=by)
    elif a.step == "place":
        r = plate.add_object(p, a.source, by=by, **_values(a.values))
    elif a.step == "import":
        r = plate.import_svg(p, a.svg.name, a.svg.read_text(encoding="utf-8", errors="replace"), by=by,
                             **_values(a.values))
    elif a.step == "object":
        r = plate.set_object(p, a.id, by=by, **_values(a.values))
    elif a.step == "object-remove":
        r = plate.remove_object(p, a.id, by=by)
    elif a.step == "layer-add":
        r = plate_layers.add_layer(p, by=by, **_values(a.values))
    elif a.step == "layer":
        r = plate_layers.set_layer(p, a.id, by=by, **_values(a.values))
    elif a.step == "layer-remove":
        r = plate_layers.remove_layer(p, a.id, by=by)
    else:
        r = (plate_service.simulate if a.step == "simulate" else plate_service.export)(p, by=by)
        rep = r["report"]
        for f in rep["findings"]:
            if f["level"] != "INFO":
                print(f"  [{f['level']}] {f['text']}")
        for row in rep["layers"]:
            for f in row["findings"]:
                if f["level"] != "INFO":
                    print(f"  {row['label']}: [{f['level']}] {f['text']}")
        print(f"{a.step}: {r['message']}")
        print(f"Setup sheet: {p.folder / rep['project_md']}")
        for m in rep["machines"]:
            print(f"Plan {m['machine']}: {p.folder / m['plan']}")
        return 1 if rep["errors"] else 0
    print(f"{a.step}: {r['message']}")
    print(plate_service.summary(p))
    return 0


def _code(a) -> int:
    by = "cli"
    cp = code.load(a.project)
    if a.step == "show":
        print(code.summary(cp))
        return 0
    if a.step == "set":
        bad = [v for v in a.values if "=" not in v]
        if bad:
            raise wf.WorkflowError(f"NAME=VALUE expected: {', '.join(bad)}")
        r = code.set_params(cp, dict(v.split("=", 1) for v in a.values), by=by)
    elif a.step == "reset":
        r = code.reset_params(cp, a.names or None, by=by)
    elif a.step == "export":
        path = code.export_object(cp, a.object, a.output)
        print(f"{a.object}: {path}  (edit the red path in Inkscape, keep the page, then `gcodile code import "
              f"{a.project} {a.object} <file>`)")
        return 0
    elif a.step == "import":
        r = code.import_object(cp, a.object, a.svg, by=by)
    elif a.step == "revert":
        r = code.revert_object(cp, a.object, by=by)
    else:
        r = (code.simulate if a.step == "simulate" else code.export)(cp, by=by)
        rep = r["report"]
        for f in rep["findings"]:
            if f["level"] != "INFO":
                print(f"  [{f['level']}] {f['text']}")
        for row in rep["layers"]:
            for f in row["findings"]:
                if f["level"] != "INFO":
                    print(f"  {row['label']}: [{f['level']}] {f['text']}")
        print(f"{a.step}: {r['message']}")
        print(f"Sheet: {cp.folder / rep['project_md']}")
        for m in rep["machines"]:
            viewer = f", viewer: {cp.folder / m['viewer']}" if m["viewer"] else ""
            print(f"Plan {m['machine']}: {cp.folder / m['plan']}{viewer}")
        return 1 if rep["errors"] else 0
    print(f"{a.step}: {r['message']}")
    print(code.summary(cp))
    return 0


def _object_changes(a) -> dict:
    keys = ("layer", "x", "y", "scale", "rotate", "outline", "size", "mirror", "sheet", "face", "color")
    return {k: getattr(a, k) for k in keys if getattr(a, k, None) is not None}


def _workflow(a) -> int:
    by = "cli"
    if a.step == "motifs":
        from . import motifs
        for m in motifs.listing():
            print(f"{m['id']:24} " + (f"{m['size'][0]:g} x {m['size'][1]:g} mm" if "size" in m else f"ERROR {m['error']}"))
        return 0
    if a.step == "motif-add":
        print(wf.add_motif(a.library, a.name, a.svg.read_bytes(), by=by)["message"])
        return 0
    if a.step == "new":
        p = wf.create(a.project, image=a.image, name=a.name, width=a.width, by=by)
        print(wf.summary(p))
        return 0
    p = wf.load(a.project)
    if a.step == "show":
        print(wf.summary(p))
        return 0
    if a.step == "image":
        r = wf.set_image(p, a.image, by=by)
    elif a.step == "trace":
        keys = ("width", "levels", "invert", "blur", "simplify", "min_area", "board")
        settings = {k: getattr(a, k) for k in keys if getattr(a, k) is not None}
        if a.thresholds is not None:
            settings["thresholds"] = None if a.thresholds == "auto" else a.thresholds
        r = wf.trace(p, by=by, **settings)
    elif a.step == "suggest":
        r = wf.suggest(p, a.what, count=a.count, by=by)
    elif a.step == "layer":
        changes = {k: getattr(a, k) for k in ("name", "color", "material", "thickness", "machine", "pocket_depth",
                                              "engrave_depth", "tool", "offset") if getattr(a, k) is not None}
        given = {r: getattr(a, r) for r in wf.ROLES if getattr(a, r) is not None}
        if given:
            levels = dict(p.layer(a.layer).levels)
            levels.update({r: _ids(v) for r, v in given.items()})
            changes["levels"] = levels
        r = wf.set_layer(p, a.layer, by=by, **changes)
    elif a.step == "export-layer":
        path = wf.export_layer(p, a.layer, a.output)
        print(f"{p.layer(a.layer).name}: {path}  (edit it in Inkscape, keep the page, then `gcodile workflow "
              f"import-layer {a.project} {a.layer} <file>`)")
        return 0
    elif a.step == "import-layer":
        r = wf.import_layer(p, a.layer, a.svg, by=by)
    elif a.step == "revert-layer":
        r = wf.revert_layer(p, a.layer, by=by)
    elif a.step == "object-add":
        changes = _object_changes(a)
        changes.pop("layer", None)
        r = wf.add_object(p, a.source, a.on, by=by, **changes)
    elif a.step == "object":
        r = wf.set_object(p, a.id, by=by, **_object_changes(a))
    elif a.step == "object-remove":
        r = wf.remove_object(p, a.id, by=by)
    elif a.step == "detach":
        r = wf.detach_shape(p, a.shape, by=by)
    elif a.step == "add-layer":
        r = wf.add_layer(p, a.name, by=by)
    elif a.step == "remove-layer":
        r = wf.remove_layer(p, a.layer, by=by)
    elif a.step == "move-layer":
        r = wf.move_layer(p, a.layer, a.to, by=by)
    elif a.step == "assign":
        r = wf.assign(p, _ids(a.shapes), None if a.layer.lower() == "none" else a.layer, a.role, by=by)
    elif a.step == "reset":
        r = wf.reset_shapes(p, _ids(a.shapes) if a.shapes else None, by=by)
    elif a.step == "settings":
        r = wf.set_settings(p, mill=_values(a.mill, typed=False), laser=_values(a.laser, typed=False), by=by)
    elif a.step in ("simulate", "export"):
        r = (wf.simulate if a.step == "simulate" else wf.export)(p, by=by)
        rep = r["report"]
        for row in rep["layers"]:
            for f in row["findings"]:
                if f["level"] != "INFO":
                    print(f"  {row['label']}: [{f['level']}] {f['text']}")
        for f in rep["findings"]:
            if f["level"] != "INFO":
                print(f"  [{f['level']}] {f['text']}")
        print(f"{a.step}: {r['message']}")
        print(f"Project sheet: {p.folder / rep['project_md']}")
        for m in rep["machines"]:
            viewer = f", viewer: {p.folder / m['viewer']}" if m["viewer"] else ""
            print(f"Plan {m['machine']}: {p.folder / m['plan']}{viewer}")
        return 1 if rep["errors"] else 0
    print(f"{a.step}: {r['message']}")
    print(wf.summary(p))
    return 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gcodile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build a project: G-code, checks, previews, setup sheets, plan, viewer")
    b.add_argument("project", type=Path)
    b.add_argument("--sheet", nargs="?", const="", metavar="WxH",
                   help="nest onto boards: a stack's layers always are, a plain job only with this option (it is "
                        "milled from its own stock otherwise). WxH in mm: boards of this size (e.g. an offcut) "
                        "instead of the material library's")
    b.add_argument("--no-viewer", action="store_true", help="skip viewer.html")
    b.add_argument("--air-frame", action="store_true",
                   help="every mill file first traces the outer bound of its cuts 3 mm above the stock (nothing is cut; "
                        "a spindle switched by hand turns if it is on, a G-code spindle starts after the frame), "
                        "then waits 3 s: time to press stop if it does not fit")
    b.add_argument("--arcs", action="store_true",
                   help="write runs of short cuts that lie on an arc as G2/G3 (within 0.002 mm, at most a quarter "
                        "circle each): smaller files. Off by default until it has run on the machine; only for a "
                        "machine whose profile has arcs = true")
    sub.add_parser("machines", help="list machine profiles")
    k = sub.add_parser("package", help="make a router file from a job.json (the Inkscape extension writes one); "
                                       "prints the result as JSON")
    k.add_argument("job", type=Path)
    k.add_argument("--out", type=Path, required=True, help="folder for the .nc, preview and SETUP.md")
    k.add_argument("--progress", action="store_true",
                   help="tell each step on stderr as it starts, one 'gcodile-progress {json}' line per step "
                        "(the result on stdout stays the same)")
    e = sub.add_parser("engine", help="print the job.json versions this engine reads, whether package has --progress, "
                                      "and the V-bits it knows, as one JSON line (the Inkscape extension asks this); "
                                      "'call' and 'serve' speak protocol v3")
    es = e.add_subparsers(dest="engine_cmd")
    ec = es.add_parser("call", help="protocol v3, one request: params from --params or stdin, the answer as one JSON "
                                    "object on stdout, progress on stderr; exit 0 ok, 1 refused, 2 bad request, "
                                    "3 engine fault, 4 cancelled")
    ec.add_argument("method", help="e.g. engine.hello, settings.get, library.list, gcode.check")
    ec.add_argument("--params", type=Path, help="a JSON file with the params (then closing stdin cancels)")
    ec.add_argument("--out", type=Path, help="folder for the files the method writes")
    ev = es.add_parser("serve", help="protocol v3 session: JSON-RPC 2.0, one JSON object per line on stdin/stdout")
    ev.add_argument("--out", type=Path, help="folder for the files the methods write (a request may name its own "
                                             "out_dir)")
    st = sub.add_parser("settings", help="the machine, cutter and material settings with your local changes, as one "
                                         "JSON line (the Inkscape Settings window asks this); set or reset one value")
    sts = st.add_subparsers(dest="action")
    sts.add_parser("show", help="print the settings (the default)")
    for action, what in (("set", "set one value in the local settings"),
                         ("reset", "put one value back to the shipped value")):
        sp = sts.add_parser(action, help=what + "; prints the settings after it, or why the value is refused")
        sp.add_argument("scope", choices=["machine", "tool", "material"])
        sp.add_argument("name", help="a machine id, <tool>@<library> (v-60deg-1f@mill) or a material id")
        sp.add_argument("key", help="the field, e.g. flute_length, presets.wood.feed, thicknesses, mill.safe_z")
        if action == "set":
            sp.add_argument("value", help="the new value as text: 5.2, true, 3 4 8")
    i = sub.add_parser("inlay", help="make both boards of a V-carve inlay from a pair.json: pocket and mirrored plug, "
                                     "checked as a pair (docs/inlay.md)")
    i.add_argument("pair", type=Path)
    i.add_argument("--out", type=Path, help="folder for the router files, pictures and SETUP.md (required unless "
                                          "--outline)")
    i.add_argument("--outline", action="store_true",
                   help="make no files: give the outline this V-bit can make of the drawing, its sharp points and "
                        "too thin parts rounded off, and what that loses (board thicknesses not needed)")
    i.add_argument("--allow-long-job", action="store_true",
                   help="make a pair that takes more than 2 hours of cutting (accepts the time, skips no check)")
    i.add_argument("--json", action="store_true", help="print the result as JSON")
    c = sub.add_parser("check", help="check and simulate any .nc file (e.g. from Estlcam)")
    c.add_argument("nc", type=Path)
    c.add_argument("--stock", required=True, help="WxDxT in mm, e.g. 100x95x6")
    c.add_argument("--origin", default="0,0", metavar="X,Y",
                   help="where the file's X0 Y0 lies on the stock, mm right of and behind its front-left corner "
                        "(default 0,0: the corner; a gcodile layer: see its SETUP.md)")
    c.add_argument("--tool", required=True)
    c.add_argument("--material", default="wood")
    c.add_argument("--machine", required=True, help="a machine profile id (gcodile machines)")
    c.add_argument("--preview", type=Path)
    s = sub.add_parser("app", help="projects in the browser: the image workflow (image -> layers -> material -> "
                                   "process -> simulation -> machine files) and code projects (settings, redrawn "
                                   "objects, simulation, files)")
    s.add_argument("project", nargs="?", help="open this project, e.g. projects/waves or projects/fish")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="do not open a browser")
    _workflow_parser(sub)
    _code_parser(sub)
    _plate_parser(sub)
    from .laser.cli import add_parser as laser_parser
    laser_parser(sub)
    return ap


def main(argv=None) -> int:
    """Every subcommand. Input it cannot make (`problems.InputError`: a depth the bit cannot reach, an unknown
    tool, a workflow step that does not fit) is one `[ERROR]` line on stderr and exit code 2, no traceback;
    a file that was made but fails a check is exit code 1 (`gcodile.problems` has the whole model)."""
    try:
        ap = _parser()
        a = ap.parse_args(argv)
        try:
            return _run(a, ap)
        except InputError as e:
            print(e.finding(), file=sys.stderr)
            return 2
    except MissingData as e:   # a broken install: say so, never an empty success
        print(f"gcodile: error: {e}", file=sys.stderr)
        return 2


def _settings(a: argparse.Namespace) -> int:
    """`gcodile settings`: one JSON line, {"ok": true, "settings": {...}}, or {"ok": false, "error": sentence} and
    exit code 2 for a value that is refused (nothing is written then). Same answer as the v3 `settings.*` methods."""
    import json

    from .engine.settings_methods import answer
    data = answer(a.action or "show", getattr(a, "scope", None), getattr(a, "name", None), getattr(a, "key", None),
                  getattr(a, "value", None))
    print(json.dumps(data))
    return 0 if data["ok"] else 2


def _run(a: argparse.Namespace, ap: argparse.ArgumentParser) -> int:
    if a.cmd == "machines":
        for mid in machine_ids():
            mm = load_machine(mid)
            area = " x ".join(f"{v:g}" for v in mm.work_area) or "?"
            print(f"{mid:20} {mm.kind:6} {area:>16} mm  {mm.title}")
        return 0
    if a.cmd == "package":
        from .package import main as package_main
        return package_main(a.job, a.out, a.progress)
    if a.cmd == "engine" and a.engine_cmd == "call":
        from .engine.call import main as call_main
        return call_main(a.method, a.params, a.out)
    if a.cmd == "engine" and a.engine_cmd == "serve":
        from .engine.serve import main as serve_main
        return serve_main(a.out)
    if a.cmd == "engine":
        import json

        from .package import handshake
        print(json.dumps(handshake()))
        return 0
    if a.cmd == "settings":
        return _settings(a)
    if a.cmd == "inlay" and a.outline:
        from .inlay_outline import main as outline_main
        return outline_main(a.pair, a.json)
    if a.cmd == "inlay":
        if a.out is None:
            ap.error("inlay: --out is required (unless --outline)")
        from .inlay_package import main as inlay_main
        return inlay_main(a.pair, a.out, a.allow_long_job, a.json)
    if a.cmd == "laser":
        from .laser.cli import run as laser_main
        return laser_main(a)
    if a.cmd in ("workflow", "code", "plate"):
        return {"workflow": _workflow, "code": _code, "plate": _plate}[a.cmd](a)
    if a.cmd == "app":
        from .app import serve
        server = serve(a.port)
        url = f"http://127.0.0.1:{server.server_address[1]}/" + (f"?project={a.project.strip('/')}" if a.project else "")
        print(f"gcodile app: {url}  (Ctrl+C stops it)")
        if not a.no_browser:
            import webbrowser
            webbrowser.open(url)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
        return 0
    if a.cmd == "build" and plate.is_plate(a.project):
        if a.sheet is not None:
            print("--sheet is not used for plates: the stock is the plate")
        if a.air_frame:
            print("--air-frame is not used for plates: switch on air_frame in the plate's mill settings")
        if a.arcs:
            print("--arcs is not used for plates yet")
        return _plate(argparse.Namespace(step="export", project=a.project))
    if a.cmd == "build" and not (a.project / "job.py").exists() and (a.project / wf.STATE).exists():
        if a.sheet is not None:
            print("--sheet is not used for workflow projects: their boards come from gcodile/data/tools/materials.toml")
        if a.air_frame:
            print("--air-frame is not used for workflow projects: switch on air_frame in their mill settings")
        if a.arcs:
            print("--arcs is not used for workflow projects yet")
        return _workflow(argparse.Namespace(step="export", project=a.project))
    if a.cmd == "build":
        project, out = _load_job(a.project), a.project / "out"
        if a.air_frame:
            project.air_frame = True
        if a.arcs:
            project.arcs = True
        board = None
        if a.sheet:
            size = _numbers("--sheet", a.sheet, "x")
            if len(size) != 2:
                raise InputError(f"--sheet: width x height in mm, e.g. 600x1000 (not {a.sheet})")
            board = (size[0], size[1])
        pb = build_project(project, out, board=board, viewer=not a.no_viewer, sheet=a.sheet is not None)
        if pb.stack:
            print("== stack")
            for f in pb.stack.derived:
                print(f"  {f}")
        builds = ([pb.own] if pb.own else [built for _, built, _ in pb.stack.layers] if pb.stack else []) \
            + [ld.built for ld in pb.plan.loads if ld.built]
        for built in builds:
            for o in built.outputs:
                print(f"== {o.nc}")
                for f in o.findings:
                    print(f"  {f}")
            for f in built.milled.findings if built.milled else []:
                print(f"  {f}")
        for _, lb, _ in pb.stack.lasered if pb.stack else []:
            print(f"== {lb.svg} ({lb.job.machine.id})")
            for f in lb.findings:
                print(f"  {f}")
        p = pb.plan
        print("== plan")
        for f in p.findings:
            print(f"  {f}")
        where = "own stock (not nested: --sheet nests it)" if p.own else f"sheet loads {len(p.loads)}"
        print(f"  parts {len(p.parts)}, {where}, files {len(p.files)}, tool changes {p.tool_changes}, "
              f"milling {minutes(p.minutes)} (ESTIMATE)")
        findings = pb.findings
        print(f"Setup sheet: {out / ('STACK.md' if isinstance(project, Stack) else 'SETUP.md')}")
        print(f"Plan: {out / 'PLAN.md'}")
        if pb.viewer:
            print(f"Viewer: {pb.viewer}")
    else:
        if a.machine not in machine_ids():
            ap.error(f"check: --machine {a.machine!r} is not a machine profile (choose from {', '.join(machine_ids())})")
        size, origin = _numbers("--stock", a.stock, "x"), _numbers("--origin", a.origin, ",")
        if len(size) != 3 or len(origin) != 2:
            raise InputError(f"--stock WxDxT and --origin X,Y in mm, e.g. --stock 100x95x6 --origin 0,0 "
                             f"(not {a.stock}, {a.origin})")
        stock = Stock(size[0], size[1], size[2], a.material, origin=(origin[0], origin[1]))
        from .engine.gcode_methods import inspect  # one code path with the v3 gcode.check
        machine = load_machine(a.machine)
        if a.tool not in load_tools(machine.as_mill().tools):
            raise UnknownName(f"unknown tool '{a.tool}' (see tools/{machine.as_mill().tools}.toml)")
        try:
            text = a.nc.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise InputError(f"cannot read {a.nc}: {e.strerror or e}") from e
        ins = inspect(text, machine, stock, a.tool)
        prog, tool, findings = ins.prog, ins.tool, ins.findings
        for f in findings:
            print(f)
        if a.preview:
            heights, extent = sim.simulate(prog, stock, tool)
            sim.render(prog, stock, heights, extent, a.preview, a.nc.name)
            print(f"Preview: {a.preview}")
    return 1 if any(f.level == "ERROR" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
