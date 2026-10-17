"""CLI.

  gcodile build projects/heart [--sheet 600x1000]           # build a project (a Job or a Stack), plan, viewer
  gcodile check file.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f \\
          [--material wood] [--preview p.png]                     # check any .nc
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from . import gcode, sim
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
    a = ap.parse_args(argv)

    if a.cmd == "machines":
        for mid in machine_ids():
            mm = load_machine(mid)
            area = " x ".join(f"{v:g}" for v in mm.work_area) or "?"
            print(f"{mid:20} {mm.kind:6} {area:>16} mm  {mm.title}")
        return 0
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
