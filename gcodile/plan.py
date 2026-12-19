"""Project plan: what a project needs before anyone switches the mill on.

parts (a Job is one part, a Stack has one per layer) -> grouped by material and thickness ->
nested onto sheets -> one job per sheet load, one G-code file per tool -> bill of materials,
sheet loads, tool changes, run time, and what is not in stock or not owned.

A plain Job is not nested unless asked for (`gcodile build --sheet`): it is milled from its own stock,
and its plan lists that job's files instead of sheet loads (`Plan.own`).

A board that is larger than the machine is first sawn to a blank that fits: each axis is
limited by the work area and the clamping area of the machine profile.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from shapely.geometry import box
from shapely.ops import unary_union

from .config import Machine, Material, Stock, Tool, load_materials
from .job import Built, Job, resolved
from .nest import Part, Sheet, check_spacing, nest
from .ops import Profile
from .problems import Finding

if TYPE_CHECKING:
    from .stack import Stack

DEFAULT_SHEET = (600.0, 1000.0)   # mm, when the material library does not know the material


@dataclass
class Group:
    """All parts of one material and thickness, nested."""
    material: str
    thickness: float
    board: tuple[float, float]        # the sheet as bought
    blank: tuple[float, float]        # what goes on the machine
    sheets: list[Sheet]
    unplaced: list[Part]
    info: Material | None = None

    @property
    def title(self) -> str:
        return self.info.title if self.info else self.material

    @property
    def label(self) -> str:
        return f"{self.title} {self.thickness:g} mm"

    @property
    def used(self) -> float:
        return sum(s.used for s in self.sheets)

    @property
    def waste(self) -> float:
        """Share of the blanks that does not end up in parts (the free rest of the last sheet included)."""
        area = len(self.sheets) * self.blank[0] * self.blank[1]
        return 1 - self.used / area if area else 0.0


@dataclass
class Load:
    """One sheet on the machine: one job, one G-code file per tool."""
    number: int
    group: Group
    sheet: Sheet
    job: Job
    built: Built | None = None

    @property
    def minutes(self) -> float:
        return self.built.minutes if self.built else 0.0


@dataclass
class Plan:
    name: str
    machine: Machine
    parts: list[Part]
    groups: list[Group]
    loads: list[Load]
    tools: dict[str, Tool]
    margin: float
    web: float
    findings: list[Finding] = field(default_factory=list)
    elsewhere: list[str] = field(default_factory=list)   # parts made on another machine (a laser), one line each
    hardware: list[str] = field(default_factory=list)    # parts to buy, one line each
    own: Built | None = None    # a plain Job that was not nested: milled from its own stock, no sheet loads

    @property
    def files(self) -> list:
        if self.own is not None:
            return list(self.own.outputs)
        return [o for ld in self.loads if ld.built for o in ld.built.outputs]

    @property
    def tool_changes(self) -> int:
        """Cutter swaps in milling order (the first cutter is put in, not changed)."""
        seq = [o.tool.id for o in self.files]
        return sum(a != b for a, b in zip(seq, seq[1:]))

    @property
    def minutes(self) -> float:
        return self.own.minutes if self.own is not None else sum(ld.minutes for ld in self.loads)

    @property
    def file_findings(self) -> list[Finding]:
        """What the checks found in the files this plan lists: its sheet loads', or the own job's."""
        built = [self.own] if self.own is not None else [ld.built for ld in self.loads if ld.built]
        return [f for b in built for f in [*(f for o in b.outputs for f in o.findings),
                                           *(b.milled.findings if b.milled else [])]]

    def tools_used(self) -> dict[str, list[str]]:
        """Tool id -> the parts that need it."""
        used: dict[str, list[str]] = {}
        for p in self.parts:
            for op in p.ops:
                for tid in (*getattr(op, "clearing", ()), op.tool):     # a V-carving's end mills, too
                    used.setdefault(tid, [])
                    if p.name not in used[tid]:
                        used[tid].append(p.name)
        return used


def machine_blank(board: tuple[float, float], machine: Machine) -> tuple[float, float]:
    """The largest piece of the board the machine can clamp and reach, in either orientation."""
    clamp = machine.as_mill().clamp_area if machine.mill else ()
    limits = [lim[:2] for lim in (machine.work_area, clamp) if len(lim) >= 2]
    best = board
    for k, (w, h) in enumerate((board, board[::-1])):
        for lx, ly in limits:
            w, h = min(w, lx), min(h, ly)
        if k == 0 or w * h > best[0] * best[1] + 1e-6:
            best = (w, h)
    return best


def parts_of_job(job: Job) -> list[Part]:
    """A plain job is one part: its drawn parts (or its whole stock) with all its operations."""
    shape = unary_union(job.parts) if job.parts else box(*job.stock.bounds)
    outlines = [op for op in job.operations if isinstance(op, Profile) and op.side == "outside"]
    kerf = max((job.tool(op.tool).diameter for op in outlines or job.operations), default=0.0)
    return [Part(job.name, job.stock.material, job.stock.thickness, shape, list(job.operations), kerf)]


def parts_of_stack(stack: Stack, planes) -> list[Part]:
    """One part per milled layer and per layer of a loose piece, in the coordinates of its own job.
    Laser layers are not milled: see `laser_parts`."""
    parts, number = [], 0
    jobs = []
    for plane in planes:
        for layer in plane:
            number += 1
            if not stack.lasered(layer):
                jobs.append((layer, stack.layer_job(layer, number)[0]))
    jobs += [(layer, stack.piece_job(pc, layer)[0]) for pc in stack.pieces for layer in pc.layers]
    for layer, job in jobs:
        parts.append(Part(job.name, job.stock.material, layer.thickness, stack.to_stock(layer, layer.shape),
                          list(job.operations), job.tool(stack.cut_tool).diameter))
    return parts


def laser_parts(stack: Stack, planes) -> list[str]:
    """The layers made on a laser, one line each for the plan: they need sheet material too."""
    out, number = [], 0
    for plane in planes:
        for layer in plane:
            number += 1
            if stack.lasered(layer):
                minx, miny, maxx, maxy = layer.shape.bounds
                out.append(f"{number:02d}-{layer.name}: {layer.material or stack.material} {layer.thickness:g} mm, "
                           f"{maxx - minx:.0f} x {maxy - miny:.0f} mm, on the {stack.machine_of(layer).title} "
                           f"(see {number:02d}-{layer.name}/SETUP.md)")
    return out


def make_plan(name: str, machine: Machine, parts: list[Part], tools: dict[str, Tool],
              board: tuple[float, float] | None = None, margin: float = 15.0, web: float = 4.0,
              materials: dict[str, Material] | None = None, air_frame: bool = False, arcs: bool = False,
              nest_parts: bool = True) -> Plan:
    """Group, nest and turn every sheet into a job (not built yet). `board` overrides the sheet size
    of every material, e.g. for an offcut. `air_frame`: every file traces its outer bound at Z3 first.
    `arcs`: runs of short cuts on an arc become G2/G3.
    `nest_parts=False`: group only (material, stock and cutter checks), no sheets and no sheet loads."""
    materials = load_materials() if materials is None else materials
    found: list[Finding] = []
    keys = sorted({(p.material, p.thickness) for p in parts}, key=lambda k: (k[0], k[1]))
    groups, loads = [], []
    for mat, t in keys:
        info = materials.get(mat)
        size = board or (info.sheet if info else DEFAULT_SHEET)
        blank = machine_blank(size, machine)
        sheets, unplaced = (nest([p for p in parts if (p.material, p.thickness) == (mat, t)], blank, margin, web)
                            if nest_parts else ([], []))
        g = Group(mat, t, (size[0], size[1]), blank, sheets, unplaced, info)
        groups.append(g)
        for p in unplaced:
            w, h = p.size
            found.append(Finding("ERROR", f"{p.name} ({w:.0f} x {h:.0f} mm) does not fit a {blank[0]:g} x {blank[1]:g} mm "
                                          f"blank with {margin:g} mm margin: it needs its own, larger stock"))
        for s in sheets:
            for problem in check_spacing(s, margin, web):
                found.append(Finding("ERROR", f"nesting: {problem}"))
        if tuple(blank) != tuple(size) and sheets:
            found.append(Finding("INFO", f"{g.label}: a {size[0]:g} x {size[1]:g} mm board does not fit the machine; "
                                         f"saw it to {blank[0]:g} x {blank[1]:g} mm first"))
    n = 0
    for g in groups:
        for k, s in enumerate(g.sheets, 1):
            n += 1
            loads.append(Load(n, g, s, _sheet_job(name, n, k, g, s, machine, tools, margin, air_frame,
                                                   arcs, materials)))
    plan = Plan(name, machine, parts, groups, loads, tools, margin, web, found)
    plan.findings += inventory(plan, materials)
    return plan


def inventory(plan: Plan, materials: dict[str, Material]) -> list[Finding]:
    """What the project needs that is not in the libraries: sheets not in stock, cutters not owned."""
    out = []
    for g in plan.groups:
        if g.info is None:
            out.append(Finding("WARNING", f"material '{g.material}' ({g.thickness:g} mm) is not in "
                                          f"gcodile/data/tools/materials.toml: stock not checked, "
                                          f"{g.board[0]:g} x {g.board[1]:g} mm boards assumed"))
        elif not g.info.in_stock(g.thickness):
            have = ", ".join(f"{v:g}" for v in g.info.thicknesses) or "none"
            out.append(Finding("WARNING", f"needs {g.label}: not in stock (in stock: {have} mm)"))
    for mat in sorted({g.material for g in plan.groups}):
        if mat in materials and materials[mat].verify:
            out.append(Finding("INFO", f"{materials[mat].title}: VERIFY {materials[mat].verify}"))
    owned = sorted(t for t, tool in plan.tools.items() if tool.owned)
    for tid, where in plan.tools_used().items():
        if not plan.tools[tid].owned:
            out.append(Finding("WARNING", f"needs the cutter {tid} for {', '.join(where)}: not owned "
                                          f"(owned: {', '.join(owned) or 'none'})"))
    return out


def _sheet_job(name: str, n: int, k: int, g: Group, sheet: Sheet, machine: Machine, tools, margin,
               air_frame: bool = False, arcs: bool = False,
               materials: dict[str, Material] | None = None) -> Job:
    """The job for one sheet: all pockets first, then the cuts part by part, smallest first, so a part
    inside another one's window is out before that window is cut. Within a phase, cutters that the
    cuts do not need go first, so every file with through cuts comes last."""
    order = sorted(sheet.placements, key=lambda p: p.part.outline.area)
    first = [op for p in order for op in p.ops() if not isinstance(op.op, Profile)]
    cuts = [op for p in order for op in p.ops() if isinstance(op.op, Profile)]
    cut_tools = {op.tool for op in cuts}
    first.sort(key=lambda op: op.tool in cut_tools)
    bw, bh = g.blank
    board = (f"saw the {g.board[0]:g} x {g.board[1]:g} mm board to {bw:g} x {bh:g} mm first"
             if tuple(g.blank) != tuple(g.board) else f"a whole {bw:g} x {bh:g} mm board")
    notes = [f"Sheet load {n} of the project '{name}': {g.label}, {board}. See ../../PLAN.md.",
             "Parts on this sheet: " + ", ".join(f"{p.part.name}" + (f" (turned {p.rotation} deg)" if p.rotation else "")
                                                 for p in sheet.placements) + ".",
             "Mill it FRONT FACE UP: the face that is seen in the finished piece.",
             f"Screw or clamp the sheet in its outer {margin:g} mm only: the parts start there."]
    return resolved(Job(name=f"S{n}-{g.material}-{g.thickness:g}mm", machine=machine,
                        stock=Stock(bw, bh, g.thickness, g.material), operations=first + cuts, notes=notes, tools=tools,
                        parts=[p.shape for p in sheet.placements], air_frame=air_frame, arcs=arcs,
                        materials=materials))


def plan_sheet(plan: Plan) -> str:
    """PLAN.md: the bill of materials and the milling order."""
    found = plan.findings + plan.file_findings
    errors = sum(f.level == "ERROR" for f in found)
    warnings = [f for f in found if f.level == "WARNING"]
    accel = "with acceleration" if plan.machine.as_mill().acceleration else "without acceleration, expect longer"
    files = plan.files
    lines = [
        f"# Plan: {plan.name}",
        "",
        "_Generated - do not edit by hand. Change `job.py` and rebuild. Open `viewer.html` for all of it with pictures._",
        "",
        "**Status:** " + ("DO NOT RUN - see the errors below" if errors else
                          f"no errors, {_n(len(warnings), 'warning')}" if warnings else
                          "ready: everything in stock, all checks passed"),
        "",
        f"**Machine:** {plan.machine.title} (`{plan.machine.id}`)",
        "",
        "## At a glance",
        "",
        f"- **{_n(len(plan.parts), 'part')}** on **{_n(len(plan.loads), 'sheet load')}** (each load is one job: "
        f"clamp a sheet, zero, mill), **{_n(len(plan.groups), 'kind')} of sheet** (material and thickness)"
        if plan.own is None else
        f"- **{_n(len(plan.parts), 'part')}**, milled from its own stock as `SETUP.md` says (one job: clamp the "
        f"stock, zero, mill); not nested onto a board",
        f"- **{_n(len(files), 'G-code file')}**, **{_n(plan.tool_changes, 'tool change')}**, "
        f"Z zeroed {_n(len(files), 'time')}",
        f"- Milling time **{minutes(plan.minutes)}** (ESTIMATE, {accel}; air cuts, clamping and zeroing come on top)",
    ]
    if plan.own is not None:
        return "\n".join(lines + _own_sheet(plan, plan.own))
    lines += [
        "",
        "## Material",
        "",
        "| Material | Thickness | In stock | Boards | Blank on the machine | Parts | Parts area | Waste of the blanks "
        "| Free on the last sheet |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for g in plan.groups:
        stock = "-" if g.info is None else "yes" if g.info.in_stock(g.thickness) else "**no**"
        last = g.sheets[-1] if g.sheets else None
        free = (f"{g.blank[0]:g} x {g.blank[1] - last.top - plan.margin:.0f} mm strip"
                if last and g.blank[1] - last.top - plan.margin > 50 else "-")
        lines.append(f"| {g.title} | {g.thickness:g} mm | {stock} | {len(g.sheets)} x {g.board[0]:g} x {g.board[1]:g} mm "
                     f"| {g.blank[0]:g} x {g.blank[1]:g} mm | {sum(len(s.placements) for s in g.sheets)} "
                     f"| {g.used / 1e6:.3f} m² | {100 * g.waste:.0f} % | {free} |")
    lines += ["", "## Sheet loads, in milling order", "",
              "| Load | Material | Parts | Files (cutter) | Milling time |", "|---|---|---|---|---|"]
    for ld in plan.loads:
        names = ", ".join(p.part.name for p in ld.sheet.placements)
        fl = ", ".join(f"`sheets/{ld.job.name}/{o.nc.name}` ({o.tool.id})" for o in (ld.built.outputs if ld.built else []))
        lines.append(f"| {ld.number} `{ld.job.name}` | {ld.group.label} | {names} | {fl} | {ld.minutes:.1f} min |")
    lines += ["", "## Parts", "", "| Part | Material | Size | Area | Load | Turned |", "|---|---|---|---|---|---|"]
    where = {id(p.part): (ld, p) for ld in plan.loads for p in ld.sheet.placements}
    for part in plan.parts:
        hit = where.get(id(part))
        load, p = hit if hit else (None, None)
        w, h = part.size
        lines.append(f"| {part.name} | {part.material} {part.thickness:g} mm | {w:.0f} x {h:.0f} mm "
                     f"| {part.shape.area / 100:.0f} cm² | {load.number if load else '**none**'} "
                     f"| {f'{p.rotation} deg' if p and p.rotation else '-'} |")
    lines += _cutters(plan)
    if plan.elsewhere:
        lines += ["", "## Not on the mill", "", "These parts need sheet material too, but are made on another machine:",
                  "", *[f"- {e}" for e in plan.elsewhere]]
    if plan.hardware:
        lines += ["", "## Parts to buy", "", *[f"- {h}" for h in plan.hardware]]
    lines += ["", "## Findings", "", *[f"- {f}" for f in plan.findings]] if plan.findings else []
    lines += [
        "",
        "## How the sheets were planned",
        "",
        f"Parts are nested by their real outline (rotations 0/90/180/270, never mirrored, grain ignored), "
        f"{plan.margin:g} mm from the sheet edge, and at least both cutters plus a {plan.web:g} mm web apart, "
        "so the holding tabs hold. Smaller parts are cut first. A greedy heuristic, not an optimum: "
        "try `gcodile build <project> --sheet WxH` for an offcut.",
        "",
    ]
    return "\n".join(lines)


def _own_sheet(plan: Plan, own: Built) -> list[str]:
    """PLAN.md's body for a plain job that was not nested: its stock, its files in milling order, cutters."""
    st = own.job.stock
    lines = ["", "## Material", "", "| Material | Thickness | In stock | Own stock |", "|---|---|---|---|"]
    for g in plan.groups:
        stock = "-" if g.info is None else "yes" if g.info.in_stock(g.thickness) else "**no**"
        lines.append(f"| {g.title} | {g.thickness:g} mm | {stock} | {st.size_x:g} x {st.size_y:g} mm |")
    lines += ["", "## Files, in milling order", "", "| File | Cutter | Milling time |", "|---|---|---|"]
    lines += [f"| `{o.nc.name}` | {o.tool.id} | {o.minutes:.1f} min |" for o in own.outputs]
    lines += ["", "## Parts", "", "| Part | Material | Size | Area |", "|---|---|---|---|"]
    for part in plan.parts:
        w, h = part.size
        lines.append(f"| {part.name} | {part.material} {part.thickness:g} mm | {w:.0f} x {h:.0f} mm "
                     f"| {part.shape.area / 100:.0f} cm² |")
    lines += _cutters(plan)
    lines += ["", "## Findings", "", *[f"- {f}" for f in plan.findings]] if plan.findings else []
    lines += ["", "## On a board", "",
              "Not nested: this job is milled from its own stock. `gcodile build <project> --sheet` also nests it "
              "onto a board of the material library (`--sheet WxH` for an offcut) and adds that sheet load in "
              "`sheets/`.", ""]
    return lines


def _cutters(plan: Plan) -> list[str]:
    lines = ["", "## Cutters", "", "| Cutter | Owned | Used for |", "|---|---|---|"]
    for tid, used in plan.tools_used().items():
        t = plan.tools[tid]
        lines.append(f"| {tid} (D {t.diameter:g} mm, flute {t.flute_length:g} mm) | {'yes' if t.owned else '**no**'} "
                     f"| {', '.join(used)} |")
    return lines


def minutes(m: float) -> str:
    return f"{m:.1f} min" if m < 10 else f"{m:.0f} min"


def _n(k: int, word: str) -> str:
    return f"{k} {word}" + ("" if k == 1 else "s")
