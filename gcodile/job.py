"""A Job = machine + stock + operations. `build()` runs the whole pipeline:
operations -> toolpaths -> G-code -> (re-parse) -> checks -> simulation -> milled result -> setup sheet.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from shapely.geometry.base import BaseGeometry

from . import check as checks
from . import gcode, sim
from . import milled as milled_mod
from .config import Machine, Material, Stock, Tool, load_machine, load_materials, load_tools
from .design import design_of
from .milled import Milled
from .model import cancel as cancels
from .model.cancel import NEVER, Cancelled, CancelToken
from .ops import prepare_pockets
from .post import to_gcode
from .problems import Finding, InputError, UnknownName, Unsupported
from .report import setup_sheet, write_svg
from .toolpath import Toolpath


@dataclass
class Job:
    name: str
    machine: Machine                                          # a Machine, or its id in machines/ (`resolved` loads it)
    stock: Stock
    operations: list = field(default_factory=list)
    parts: list[BaseGeometry] = field(default_factory=list)  # exported as SVG
    notes: list[str] = field(default_factory=list)            # shown on the setup sheet
    tools: dict[str, Tool] | None = None                      # default: the machine's library (`resolved` loads it)
    air_frame: bool = False                                   # every file traces its outer bound at Z3 first, then waits 3 s
    arcs: bool = False                                        # runs of short cuts on an arc as G2/G3 (post.fit_arcs)
    tool_order: tuple[str, ...] = ()                          # files of these cutters first, in this order; the
                                                              # others follow in the order the operations first use them
    materials: Mapping[str, Material] | None = None          # default: the materials library (`resolved` loads it)

    # A Job is plain data: it reads no file. `resolved(job)` fills in what it leaves to the libraries, and
    # `build_job` calls it first.

    def tool(self, tool_id: str) -> Tool:
        machine = None if isinstance(self.machine, str) else self.machine   # an id until `resolved` loads it
        if self.tools is None:
            if machine is not None:
                machine.as_mill()   # a laser has no cutters: say so
            raise InputError("the job's cutters are not loaded: call resolved(job), or pass `tools=`")
        if tool_id not in self.tools:
            where = f" (see gcodile/data/tools/{machine.as_mill().tools}.toml)" if machine is not None else ""
            raise UnknownName(f"unknown tool '{tool_id}'{where}")
        return self.tools[tool_id]

    @property
    def preset(self) -> str:
        """Key into the tool presets: a library material names its preset, anything else is one."""
        if self.materials is None:
            raise InputError("the job's materials are not loaded: call resolved(job), or pass `materials=`")
        return self.stock.resolve_preset(self.materials)


def resolved(job: Job) -> Job:
    """The job with what it leaves to the libraries filled in: the machine from its id, the machine's tool
    library, the materials. A job that has all of it is returned as it is. This is the file reading."""
    machine = load_machine(job.machine) if isinstance(job.machine, str) else job.machine
    tools = job.tools
    if tools is None and machine.mill:
        tools = load_tools(machine.as_mill().tools)
    materials = job.materials if job.materials is not None else load_materials()
    if machine is job.machine and tools is job.tools and materials is job.materials:
        return job
    return replace(job, machine=machine, tools=tools, materials=materials)


@dataclass
class Output:
    nc: Path
    tool: Tool
    rpm: int
    findings: list[Finding]
    minutes: float
    preview: Path
    checker: str = ""   # the checker that judged this file (`check.checked`, ADR 0015)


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


Progress = Callable[[str, str | None], None]
"""Told what a build does now: (the step in plain words, the cutter's id or None). Only for showing progress."""


def toolpaths_of(job: Job, progress: Progress | None = None,
                 cancel: CancelToken = NEVER) -> tuple[list[Toolpath], list[str]]:
    """The toolpaths of a job's operations in order, and the notes they add. An operation with several cutters
    (a V-carving with clearing end mills) has a `plan(job)` that gives its toolpaths in cutting order and notes.
    `cancel` (`gcodile.model.cancel`) is checked between the operations and inside their long loops; once it is
    set, `Cancelled` is raised."""
    toolpaths: list[Toolpath] = []
    notes: list[str] = []
    with cancels.using(cancel):
        for op in job.operations:
            if progress:
                progress(f"Planning the cutter's path: {getattr(op, 'label', type(op).__name__)}",
                         getattr(op, "tool", None))
            cancels.check()
            plan = getattr(op, "plan", None)
            if plan is None:
                toolpaths.append(op.generate(job))
                continue
            p = plan(job)
            toolpaths += p.toolpaths
            notes += p.notes
    return toolpaths, notes


def _clear_nc(out_dir: Path, name: str) -> None:
    """Remove the job's G-code files and their previews from `out_dir`."""
    ours = re.compile(rf"{re.escape(name)}(_\d+_.+)?")
    for old in out_dir.glob(f"{name}*.nc"):
        if ours.fullmatch(old.stem):
            old.unlink()
            old.with_suffix(".png").unlink(missing_ok=True)


def build_job(job: Job, out_dir: Path, view3d: bool = True, progress: Progress | None = None,
              cancel: CancelToken = NEVER) -> Built:
    """`progress`, when given, is told each step as it starts; it changes nothing the build makes.

    `cancel` (`gcodile.model.cancel.CancelToken`) is checked after every progress step and between the steps of
    the long loops (offset levels, the medial walk, the simulation and the checker), and before and after each
    native kernel call, which cannot be interrupted. Once it is set the build raises `Cancelled` and leaves no
    G-code file of this job in `out_dir`. With `NEVER` (the default) nothing changes."""
    with cancels.using(cancel):
        try:
            return _build_job(job, out_dir, view3d, progress)
        except Cancelled:
            if out_dir.is_dir():
                _clear_nc(out_dir, job.name)
            raise


def _build_job(job: Job, out_dir: Path, view3d: bool, progress: Progress | None) -> Built:
    job = resolved(job)
    if job.machine.kind != "mill":
        raise Unsupported(f"machine kind '{job.machine.kind}' has no pipeline yet")

    def tell(step: str, cutter: str | None) -> None:
        if progress:
            progress(step, cutter)
        cancels.check()

    out_dir.mkdir(parents=True, exist_ok=True)
    job = prepare_pockets(job)
    cancels.check()
    toolpaths, notes = toolpaths_of(job, progress)
    if notes:
        job = replace(job, notes=[*job.notes, *notes])

    # one file per tool, in operation order (tool change = new file, new Z zero)
    by_tool: dict[str, list] = {t: [] for t in job.tool_order}
    for tp in toolpaths:
        by_tool.setdefault(tp.tool_id, []).append(tp)
    by_tool = {t: tps for t, tps in by_tool.items() if tps}   # a listed cutter with nothing to cut has no file
    # G-code of an earlier build with other tools must not stay next to the new files
    _clear_nc(out_dir, job.name)
    files = []
    for n, (tool_id, tps) in enumerate(by_tool.items(), 1):
        tell(f"Writing file {n} of {len(by_tool)}", tool_id)
        suffix = f"_{n}_{tool_id}" if len(by_tool) > 1 else ""
        nc = out_dir / f"{job.name}{suffix}.nc"
        nc.write_text(to_gcode(job, tps), encoding="ascii")
        cancels.check()
        prog = gcode.parse(nc.read_text(encoding="ascii"), dialect=job.machine.as_mill().dialect)
        files.append((nc, suffix, job.tool(tool_id), tps[0].rpm, prog))
    # the files run one after the other on the same stock: each preview shows the stock after its file
    if files:
        tell("Simulating the board", None)
    steps, extent, res = (sim.simulate_files([(prog, tool) for *_, tool, _, prog in files], job.stock)
                          if files else ([], None, None))
    outputs = []
    for n, ((nc, suffix, tool, rpm, prog), heights) in enumerate(zip(files, steps)):
        tell(f"Checking file {n + 1} of {len(files)}", tool.id)
        preset = tool.presets.get(job.preset)
        before = [(p, t) for *_, t, _, p in files[:n]]
        # what the operations tell about their own toolpaths (a V-carving's uncut strokes), then the checks
        findings = [f for tp in by_tool[tool.id] for f in tp.findings]
        found, checker = checks.checked(prog, job.machine, job.stock, tool, preset, before=before, rpm=rpm)
        findings += found
        cancels.check()
        preview = nc.with_suffix(".png")
        sim.render(prog, job.stock, heights, extent, preview, f"{job.name}{suffix} - {tool.id}",
                   result="Simulation: result" if len(files) == 1 else "Simulation: stock after this file")
        outputs.append(Output(nc, tool, rpm, findings, checks.estimate_minutes(prog, job.machine), preview,
                              checker))

    if steps:
        tell("Checking the milled board", None)
    milled = (milled_mod.analyse(design_of(job), steps[-1], extent, res, out_dir, view3d)
              if steps and extent is not None and res is not None else None)
    if job.parts:
        write_svg(job.parts, job.stock, out_dir / f"{job.name}.svg")
    (out_dir / "SETUP.md").write_text(setup_sheet(job, outputs, milled), encoding="utf-8")
    return Built(job, outputs, milled)
