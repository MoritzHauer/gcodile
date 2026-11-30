"""A Job = machine + stock + operations. `build()` runs the whole pipeline:
operations -> toolpaths -> G-code -> (re-parse) -> checks -> simulation -> milled result -> setup sheet.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from shapely.geometry.base import BaseGeometry

from . import check as checks
from . import gcode, sim
from . import milled as milled_mod
from .config import Machine, Stock, Tool, load_machine, load_tools
from .milled import Milled
from .ops import prepare_pockets
from .post import to_gcode
from .problems import UnknownName, Unsupported
from .report import setup_sheet, write_svg
from .toolpath import Toolpath


@dataclass
class Job:
    name: str
    machine: Machine                                          # a Machine, or its id in machines/ (loaded on creation)
    stock: Stock
    operations: list = field(default_factory=list)
    parts: list[BaseGeometry] = field(default_factory=list)  # exported as SVG
    notes: list[str] = field(default_factory=list)            # shown on the setup sheet
    tools: dict[str, Tool] | None = None                      # default: the machine's library
    air_frame: bool = False                                   # every file traces its outer bound at Z3 first, then waits 3 s
    arcs: bool = False                                        # runs of short cuts on an arc as G2/G3 (post.fit_arcs)

    def __post_init__(self):
        if isinstance(self.machine, str):
            self.machine = load_machine(self.machine)
        if self.tools is None and self.machine.mill:
            self.tools = load_tools(self.machine.as_mill().tools)

    def tool(self, tool_id: str) -> Tool:
        if self.tools is None or tool_id not in self.tools:
            raise UnknownName(f"unknown tool '{tool_id}' (see gcodile/data/tools/{self.machine.as_mill().tools}.toml)")
        return self.tools[tool_id]


@dataclass
class Output:
    nc: Path
    tool: Tool
    rpm: int
    findings: list[checks.Finding]
    minutes: float
    preview: Path


@dataclass
class Built:
    """A built job: its files, and the simulated stock after all of them (None without moves)."""
    job: Job
    outputs: list[Output]
    milled: Milled | None = None

    @property
    def minutes(self) -> float:
        return sum(o.minutes for o in self.outputs)


def build(job: Job, out_dir: Path) -> list[Output]:
    return build_job(job, out_dir).outputs


def toolpaths_of(job: Job) -> tuple[list[Toolpath], list[str]]:
    """The toolpaths of a job's operations in order, and the notes they add. An operation with several cutters
    (a V-carving with clearing end mills) has a `plan(job)` that gives its toolpaths in cutting order and notes."""
    toolpaths: list[Toolpath] = []
    notes: list[str] = []
    for op in job.operations:
        plan = getattr(op, "plan", None)
        if plan is None:
            toolpaths.append(op.generate(job))
            continue
        p = plan(job)
        toolpaths += p.toolpaths
        notes += p.notes
    return toolpaths, notes


def build_job(job: Job, out_dir: Path, view3d: bool = True) -> Built:
    if job.machine.kind != "mill":
        raise Unsupported(f"machine kind '{job.machine.kind}' has no pipeline yet")
    out_dir.mkdir(parents=True, exist_ok=True)
    job = prepare_pockets(job)
    toolpaths, notes = toolpaths_of(job)
    if notes:
        job = replace(job, notes=[*job.notes, *notes])

    # one file per tool, in operation order (tool change = new file, new Z zero)
    by_tool: dict[str, list] = {}
    for tp in toolpaths:
        by_tool.setdefault(tp.tool_id, []).append(tp)
    # G-code of an earlier build with other tools must not stay next to the new files
    ours = re.compile(rf"{re.escape(job.name)}(_\d+_.+)?")
    for old in out_dir.glob(f"{job.name}*.nc"):
        if ours.fullmatch(old.stem):
            old.unlink()
            old.with_suffix(".png").unlink(missing_ok=True)
    files = []
    for n, (tool_id, tps) in enumerate(by_tool.items(), 1):
        suffix = f"_{n}_{tool_id}" if len(by_tool) > 1 else ""
        nc = out_dir / f"{job.name}{suffix}.nc"
        nc.write_text(to_gcode(job, tps), encoding="ascii")
        files.append((nc, suffix, job.tool(tool_id), tps[0].rpm, gcode.parse(nc.read_text(encoding="ascii"))))
    # the files run one after the other on the same stock: each preview shows the stock after its file
    steps, extent, res = (sim.simulate_files([(prog, tool) for *_, tool, _, prog in files], job.stock)
                          if files else ([], None, None))
    outputs = []
    for n, ((nc, suffix, tool, rpm, prog), heights) in enumerate(zip(files, steps)):
        preset = tool.presets.get(job.stock.preset)
        before = [(p, t) for *_, t, _, p in files[:n]]
        # what the operations tell about their own toolpaths (a V-carving's uncut strokes), then the checks
        findings = [f for tp in by_tool[tool.id] for f in tp.findings]
        findings += checks.check(prog, job.machine, job.stock, tool, preset, before=before)
        lo_rpm, hi_rpm = job.machine.as_mill().spindle_rpm
        if not lo_rpm <= rpm <= hi_rpm:
            findings.insert(0, checks.Finding(
                "ERROR", f"{rpm} rpm outside the spindle range {lo_rpm}..{hi_rpm}"))
        preview = nc.with_suffix(".png")
        sim.render(prog, job.stock, heights, extent, preview, f"{job.name}{suffix} - {tool.id}",
                   result="Simulation: result" if len(files) == 1 else "Simulation: stock after this file")
        outputs.append(Output(nc, tool, rpm, findings, checks.estimate_minutes(prog, job.machine), preview))

    milled = milled_mod.analyse(job, steps[-1], extent, res, out_dir, view3d) if steps else None
    if job.parts:
        write_svg(job.parts, job.stock, out_dir / f"{job.name}.svg")
    (out_dir / "SETUP.md").write_text(setup_sheet(job, outputs, milled), encoding="utf-8")
    return Built(job, outputs, milled)
