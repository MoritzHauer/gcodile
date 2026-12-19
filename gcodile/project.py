"""Build a whole project: its own job or its layers, the plan with the nested sheet loads, the viewer.

out/
  SETUP.md, *.nc, ...           a plain Job, milled from its own stock
  NN-<layer>/                   a Stack: each layer from its own piece (STACK.md lists the sizes)
  sheets/S<n>-<material>-<t>mm/ the nested sheet loads, one job each (G-code per tool, SETUP.md); a plain Job
                                is nested only when asked for (`sheet`, or a `board` size): it is one part, and
                                its own files already make it
  PLAN.md                       material, sheet loads, tool changes, run time, stock and cutter warnings
  viewer.html                   everything above with pictures, in one file for the browser
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import load_tools
from .job import Built, Job, build_job
from .job import resolved as resolved_job
from .parallel import start
from .plan import Plan, make_plan, parts_of_job, plan_sheet
from .problems import Finding
from .stack import Stack, StackBuild, build_stack_layers, laser_parts, parts_of_stack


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
        sheets = [] if self.plan.own is not None else self.plan.file_findings   # the own files are counted once
        return (self.stack.findings if self.stack else []) + own + self.plan.findings + sheets


def build_project(project: Job | Stack, out: Path, board: tuple[float, float] | None = None,
                  viewer: bool = True, sheet: bool = False) -> ProjectBuild:
    """A Stack is always nested onto sheets. A plain Job is one part on its own stock: it is nested onto a
    board only with `sheet` or a `board` size, otherwise its plan lists its own files (`Plan.own`)."""
    out.mkdir(parents=True, exist_ok=True)
    sheets = out / "sheets"
    if sheets.exists():
        shutil.rmtree(sheets)  # an older plan may have had more sheets
    if isinstance(project, Job):
        project = resolved_job(project)   # reads the machine's tool library and the materials
    # the plan needs only the geometry: its sheet loads are milled in workers while the layers are built
    if isinstance(project, Stack):
        resolved = project.resolve()
        tools = {**load_tools(project.machine.as_mill().tools), **project.tools}
        plan = make_plan(project.name, project.machine, parts_of_stack(project, resolved[0]), tools,
                         board=board, margin=project.margin, air_frame=project.air_frame, arcs=project.arcs)
        loads = start([(ld.job, sheets / ld.job.name, False) for ld in plan.loads])
        sb = build_stack_layers(project, out, resolved)
        plan.elsewhere, plan.hardware = laser_parts(project, sb.planes), sb.bought
        pb = ProjectBuild(project.name, out, project, plan, stack=sb)
    else:
        nested = sheet or board is not None
        plan = make_plan(project.name, project.machine, parts_of_job(project),
                         project.tools or load_tools(project.machine.as_mill().tools), board=board,
                         air_frame=project.air_frame, arcs=project.arcs, nest_parts=nested)
        loads = start([(ld.job, sheets / ld.job.name, False) for ld in plan.loads])
        own = build_job(project, out)
        if not nested:
            plan.own = own
        pb = ProjectBuild(project.name, out, project, plan, own=own)
    for ld, built in zip(plan.loads, loads.results()):
        ld.built = built
    (out / "PLAN.md").write_text(plan_sheet(plan), encoding="utf-8")
    if viewer:
        from .viewer import write_viewer
        pb.viewer = write_viewer(pb, out / "viewer.html")
    return pb
