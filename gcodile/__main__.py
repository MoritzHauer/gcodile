"""CLI.

  gcodile build projects/heart [--sheet 600x1000]           # build a project (a Job or a Stack), plan, viewer;
                                                             # a workflow project (project.json): all its files
  gcodile check file.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f \\
          [--material wood] [--preview p.png]                     # check any .nc
  gcodile app [projects/<name>] [--port 8765]                     # the workflow in the browser
  gcodile workflow <step> <project> ...                           # the same workflow steps from the shell
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from . import gcode, sim
from . import workflow as wf
from .check import check
from .config import Stock, load_machine, load_tools, machine_ids
from .plan import minutes
from .project import build_project
from .stack import Stack


def _load_job(project: Path):
    spec = importlib.util.spec_from_file_location(f"project_{project.name}", project / "job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.job()


def _ids(text: str) -> list[int]:
    return [int(v) for v in text.replace(" ", "").split(",") if v]


def _workflow_parser(sub) -> None:
    w = sub.add_parser("workflow", help="the image-to-machine-files workflow, step by step (same as `gcodile app`)",
                       description="Each step changes the project's project.json and prints the project. "
                                   "Steps: new, image, trace, suggest, layer, add-layer, remove-layer, move-layer, assign, "
                                   "reset, settings, simulate, export, show.")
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
    p = ws.add_parser("settings", help="4: mill and laser settings, e.g. --mill feed=700 --laser power=0.4")
    proj(p)
    p.add_argument("--mill", nargs="*", default=[], metavar="KEY=VALUE")
    p.add_argument("--laser", nargs="*", default=[], metavar="KEY=VALUE")
    proj(ws.add_parser("simulate", help="5: build every file, check and simulate it"))
    proj(ws.add_parser("export", help="6: the machine files, setup sheets, plans and a zip"))


def _workflow(a) -> int:
    by = "cli"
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
                                              "engrave_depth", "tool") if getattr(a, k) is not None}
        given = {r: getattr(a, r) for r in wf.ROLES if getattr(a, r) is not None}
        if given:
            levels = dict(p.layer(a.layer).levels)
            levels.update({r: _ids(v) for r, v in given.items()})
            changes["levels"] = levels
        r = wf.set_layer(p, a.layer, by=by, **changes)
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
        pairs = lambda items: dict(i.split("=", 1) for i in items)
        r = wf.set_settings(p, mill=pairs(a.mill), laser=pairs(a.laser), by=by)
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
            print(f"Plan {m['machine']}: {p.folder / m['plan']}" + (f", viewer: {p.folder / m['viewer']}" if m["viewer"] else ""))
        return 1 if rep["errors"] else 0
    print(f"{a.step}: {r['message']}")
    print(wf.summary(p))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gcodile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build a project: G-code, checks, previews, setup sheets, plan, viewer")
    b.add_argument("project", type=Path)
    b.add_argument("--sheet", help="WxH in mm: nest onto boards of this size (e.g. an offcut) instead of the "
                                   "material library's")
    b.add_argument("--no-viewer", action="store_true", help="skip viewer.html")
    sub.add_parser("machines", help="list machine profiles")
    c = sub.add_parser("check", help="check and simulate any .nc file (e.g. from Estlcam)")
    c.add_argument("nc", type=Path)
    c.add_argument("--stock", required=True, help="WxDxT in mm, e.g. 100x95x6")
    c.add_argument("--tool", required=True)
    c.add_argument("--material", default="wood")
    c.add_argument("--machine", required=True, choices=machine_ids())
    c.add_argument("--preview", type=Path)
    s = sub.add_parser("app", help="the workflow in the browser: image -> layers -> material -> process -> "
                                   "simulation -> machine files")
    s.add_argument("project", nargs="?", help="open this project, e.g. projects/waves")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="do not open a browser")
    _workflow_parser(sub)
    a = ap.parse_args(argv)

    if a.cmd == "machines":
        for mid in machine_ids():
            mm = load_machine(mid)
            area = " x ".join(f"{v:g}" for v in mm.work_area) or "?"
            print(f"{mid:20} {mm.kind:6} {area:>16} mm  {mm.title}")
        return 0
    if a.cmd == "workflow":
        try:
            return _workflow(a)
        except wf.WorkflowError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    if a.cmd == "app":
        from .app import serve
        server = serve(a.port)
        url = f"http://127.0.0.1:{server.server_address[1]}/" + (f"?project={a.project.strip('/')}#image" if a.project else "")
        print(f"gcodile workflow app: {url}  (Ctrl+C stops it)")
        if not a.no_browser:
            import webbrowser
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if a.cmd == "build" and not (a.project / "job.py").exists() and (a.project / wf.STATE).exists():
        if a.sheet:
            print("--sheet is not used for workflow projects: their boards come from tools/materials.toml")
        return _workflow(argparse.Namespace(step="export", project=a.project))
    if a.cmd == "build":
        project, out = _load_job(a.project), a.project / "out"
        board = tuple(float(v) for v in a.sheet.lower().split("x")) if a.sheet else None
        pb = build_project(project, out, board=board, viewer=not a.no_viewer)
        if pb.stack:
            print("== stack")
            for f in pb.stack.derived:
                print(f"  {f}")
        builds = ([pb.own] if pb.own else [b for _, b, _ in pb.stack.layers]) + [ld.built for ld in pb.plan.loads]
        for b in builds:
            for o in b.outputs:
                print(f"== {o.nc}")
                for f in o.findings:
                    print(f"  {f}")
            for f in b.milled.findings if b.milled else []:
                print(f"  {f}")
        for _, lb, _ in pb.stack.lasered if pb.stack else []:
            print(f"== {lb.svg} ({lb.job.machine.id})")
            for f in lb.findings:
                print(f"  {f}")
        p = pb.plan
        print("== plan")
        for f in p.findings:
            print(f"  {f}")
        print(f"  parts {len(p.parts)}, sheet loads {len(p.loads)}, files {len(p.files)}, tool changes {p.tool_changes}, "
              f"milling {minutes(p.minutes)} (ESTIMATE)")
        findings = pb.findings
        print(f"Setup sheet: {out / ('STACK.md' if isinstance(project, Stack) else 'SETUP.md')}")
        print(f"Plan: {out / 'PLAN.md'}")
        if pb.viewer:
            print(f"Viewer: {pb.viewer}")
    else:
        sx, sy, sz = (float(v) for v in a.stock.lower().split("x"))
        stock = Stock(sx, sy, sz, a.material)
        machine = load_machine(a.machine)
        tool = load_tools(machine.mill.tools)[a.tool]
        prog = gcode.parse(a.nc.read_text(encoding="utf-8", errors="replace"))
        findings = check(prog, machine, stock, tool, tool.presets.get(stock.preset))
        for f in findings:
            print(f)
        if a.preview:
            heights, extent = sim.simulate(prog, stock, tool)
            sim.render(prog, stock, heights, extent, a.preview, a.nc.name)
            print(f"Preview: {a.preview}")
    return 1 if any(f.level == "ERROR" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
