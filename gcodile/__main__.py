"""CLI.

  gcodile build projects/heart                              # build a project
  gcodile check file.nc --stock 100x95x6 --tool flat-4mm-2f \\
          [--material wood] [--machine shapeoko-flka] [--preview p.png]   # check any .nc
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from . import gcode, sim
from .check import check
from .config import DEFAULT_MACHINE, Stock, load_machine, load_tools
from .job import build


def _load_job(project: Path):
    spec = importlib.util.spec_from_file_location(f"project_{project.name}", project / "job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.job()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gcodile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build a project: G-code, checks, preview, setup sheet")
    b.add_argument("project", type=Path)
    c = sub.add_parser("check", help="check and simulate any .nc file (e.g. from Estlcam)")
    c.add_argument("nc", type=Path)
    c.add_argument("--stock", required=True, help="WxDxT in mm, e.g. 100x95x6")
    c.add_argument("--tool", required=True)
    c.add_argument("--material", default="wood")
    c.add_argument("--machine", default=DEFAULT_MACHINE)
    c.add_argument("--preview", type=Path)
    a = ap.parse_args(argv)

    if a.cmd == "build":
        outputs = build(_load_job(a.project), a.project / "out")
        findings = [f for o in outputs for f in o.findings]
        for o in outputs:
            print(f"== {o.nc}")
            for f in o.findings:
                print(f"  {f}")
        print(f"Setup sheet: {a.project / 'out' / 'SETUP.md'}")
    else:
        sx, sy, sz = (float(v) for v in a.stock.lower().split("x"))
        stock = Stock(sx, sy, sz, a.material)
        machine = load_machine(a.machine)
        tool = load_tools(machine.tools)[a.tool]
        prog = gcode.parse(a.nc.read_text(encoding="utf-8", errors="replace"))
        findings = check(prog, machine, stock, tool, tool.presets.get(a.material))
        for f in findings:
            print(f)
        if a.preview:
            heights, extent = sim.simulate(prog, stock, tool)
            sim.render(prog, stock, heights, extent, a.preview, a.nc.name)
            print(f"Preview: {a.preview}")
    return 1 if any(f.level == "ERROR" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
