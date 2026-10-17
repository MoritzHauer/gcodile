"""Build a whole project: its own job or its layers, the plan with the nested sheet loads, the viewer.

out/
  SETUP.md, *.nc, ...           a plain Job, milled from its own stock
  NN-<layer>/                   a Stack: each layer from its own piece (STACK.md lists the sizes)
  sheets/S<n>-<material>-<t>mm/ the nested sheet loads, one job each (G-code per tool, SETUP.md)
  PLAN.md                       material, sheet loads, tool changes, run time, stock and cutter warnings
  viewer.html                   everything above with pictures, in one file for the browser
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from .check import Finding
from .job import Built, Job, build_job
from .plan import Plan, make_plan, parts_of_job, parts_of_stack, plan_sheet
from .stack import Stack, StackBuild, build_stack_layers


@dataclass
class ProjectBuild:
    name: str
    out: Path
    project: Job | Stack
    plan: Plan
    own: Built | None = None            # a plain Job on its own stock
    stack: StackBuild | None = None
    viewer: Path | None = None

    @property
    def findings(self) -> list[Finding]:
        """Everything that was found: stack, own files, plan and sheet files."""
        own = [f for o in (self.own.outputs if self.own else []) for f in o.findings]
        own += self.own.milled.findings if self.own and self.own.milled else []
        layers = [f for _, b, _ in self.stack.layers for o in b.outputs for f in o.findings] if self.stack else []
        layers += [f for _, b, _ in self.stack.layers if b.milled for f in b.milled.findings] if self.stack else []
        sheets = [f for o in self.plan.files for f in o.findings]
        sheets += [f for ld in self.plan.loads if ld.built and ld.built.milled for f in ld.built.milled.findings]
        return (self.stack.derived if self.stack else []) + own + layers + self.plan.findings + sheets


def build_project(project: Job | Stack, out: Path, board: tuple[float, float] | None = None,
                  viewer: bool = True) -> ProjectBuild:
    out.mkdir(parents=True, exist_ok=True)
    if isinstance(project, Stack):
        sb = build_stack_layers(project, out)
        tools = sb.layers[0][1].job.tools if sb.layers else {}
        plan = make_plan(project.name, project.machine, parts_of_stack(project, sb.planes), tools,
                         board=board, margin=project.margin)
        pb = ProjectBuild(project.name, out, project, plan, stack=sb)
    else:
        own = build_job(project, out)
        plan = make_plan(project.name, project.machine, parts_of_job(project), project.tools, board=board)
        pb = ProjectBuild(project.name, out, project, plan, own=own)

    sheets = out / "sheets"
    if sheets.exists():
        shutil.rmtree(sheets)  # an older plan may have had more sheets
    for ld in plan.loads:
        ld.built = build_job(ld.job, sheets / ld.job.name, view3d=False)
    (out / "PLAN.md").write_text(plan_sheet(plan), encoding="utf-8")
    if viewer:
        from .viewer import write_viewer
        pb.viewer = write_viewer(pb, out / "viewer.html")
    return pb
