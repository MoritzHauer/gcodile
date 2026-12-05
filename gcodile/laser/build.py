"""Laser jobs: one sheet on the laser bed, its parts cut and their faces engraved.

build_laser() writes the hand-off SVG (red hairline = cut, black fill = engrave), then reads that file back
and judges it like any other file: the checker (check.py) and the burn simulation (burn.py) see what the
laser software will import. Then the burn preview and SETUP.md.

plan_laser() nests the parts of a project onto boards (gcodile.nest, as for the mill), grouped by material
and thickness, a board limited by the laser's work area. One laser job per sheet load.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..check import Finding
from ..config import Machine, Material, load_machine, load_materials
from ..nest import Part, Sheet, check_spacing, nest
from ..plan import DEFAULT_SHEET, machine_blank
from ..problems import InputError
from ..raster import polygons, rasterize
from .burn import CHAR, BurnSettings, burn_image, burn_line, similarity, to_wood
from .check import Limits, check_svg
from .svg import SvgFile, read_svg, write_svg

BED = (58, 63, 68)   # the honeycomb under the sheet, where material is cut away


@dataclass
class LaserJob:
    name: str
    machine: Machine                    # a Machine, or its id in machines/ (loaded on creation)
    size: tuple[float, float]               # mm, the piece of sheet on the bed
    material: str                           # gcodile/data/tools/materials.toml id
    thickness: float
    cut: BaseGeometry                       # the parts: every outline and hole is cut (Y up, on the sheet)
    engrave: BaseGeometry | None = None     # areas engraved on the face
    notes: list[str] = field(default_factory=list)

    def __post_init__(self):
        if isinstance(self.machine, str):
            self.machine = load_machine(self.machine)
        if self.machine.kind != "laser":
            raise InputError(f"{self.name}: {self.machine.id} is a {self.machine.kind}, not a laser")


@dataclass
class LaserBuilt:
    job: LaserJob
    svg: Path
    findings: list[Finding]
    burn: Path | None
    cut_length: float                       # mm, from the file
    engrave_area: float                     # mm², from the file
    similarity: float | None = None         # burn preview against the design, 1 = identical
    black: float | None = None              # how dark the design's black areas burn, 0..1


def build_laser(job: LaserJob, out_dir: Path, burn: BurnSettings | None = None, limits: Limits | None = None,
                burn_preview: bool = True) -> LaserBuilt:
    out_dir.mkdir(parents=True, exist_ok=True)
    burn = burn or BurnSettings()
    limits = limits or Limits(spot=burn.beam)
    svg = write_svg(out_dir / f"{job.name}.svg", *job.size, job.cut, job.engrave, job.name)
    parsed = read_svg(svg)
    findings = check_svg(parsed, job.machine, limits)
    if job.machine.as_laser().handoff != "lightburn":
        findings.append(Finding("WARNING", f"{job.machine.id} takes '{job.machine.as_laser().handoff}' files (VERIFY in the "
                                           "profile): this SVG follows LightBurn's colour layers; check that "
                                           f"{job.machine.software or 'its software'} reads it the same way"))
    cut_length = sum(np.sum(np.hypot(*np.diff(np.vstack([s.points, s.points[:1]] if s.closed else [s.points]),
                                              axis=0).T)) for s in parsed.cuts)
    engrave = parsed.engrave()
    built = LaserBuilt(job, svg, findings, None, float(cut_length), float(engrave.area))
    if burn_preview:
        built.burn = out_dir / f"{job.name}_burn.png"
        built.similarity, built.black = render_burn(parsed, burn, built.burn)
        if built.black is not None:
            findings.append(Finding("INFO", f"Burn preview ({burn.mode}, beam {burn.beam:g} mm, {burn.dpi:g} dpi, "
                                            f"{burn.max_power:.0%} power, burn factor {burn.burn:g}, SIMULATED): "
                                            f"black areas burn {built.black:.0%} dark, similarity {built.similarity:.2f}"))
    (out_dir / "SETUP.md").write_text(setup_sheet(built, burn), encoding="utf-8")
    return built


def build_layer(layer, machine: Machine, out_dir: Path, material: str, margin: float = 10.0,
                notes: list[str] | None = None, burn: BurnSettings | None = None) -> LaserBuilt:
    """A layer of a mill stack made on the laser (`Layer(machine=<a laser>)`): its outline and holes are cut,
    `layer.engrave` is engraved into its front face (front face up, unmirrored). One laser job on a piece of
    sheet `margin` mm larger all round; written to out_dir (named after it) like any laser job."""
    if layer.pockets or layer.back_pockets:
        raise InputError(f"{layer.name}: pockets need the mill; on the laser use `engrave`")
    minx, miny, maxx, maxy = layer.shape.bounds
    size = (float(round(maxx - minx + 2 * margin)), float(round(maxy - miny + 2 * margin)))
    move = lambda g: affinity.translate(g, (size[0] - (maxx - minx)) / 2 - minx, (size[1] - (maxy - miny)) / 2 - miny)
    sheet = move(layer.shape)
    engrave = move(layer.engrave).intersection(sheet) if layer.engrave is not None else None
    notes = [*(notes or []),
        "Holes that must fit (axles): the cut runs on the line, so the kerf widens them. Cut a test hole in scrap "
        "first and set an offset in the laser software if it is too loose.",
        "Large engraved areas: mask the face with paper tape against smoke stains, keep the air assist on."]
    job = LaserJob(out_dir.name, machine, size, material, layer.thickness, sheet, engrave, notes)
    return build_laser(job, out_dir, burn)


def preview_res(width: float, height: float, pitch: float, max_px: int = 2400) -> float:
    """Pixels per mm for a whole-sheet preview: a power of two times the line interval, so every scan line
    lands on whole pixel rows (no moire), and the long side at most `max_px` (but 1 px/mm at least)."""
    res = 2 / pitch
    while res > 1 and max(width, height) * res > max_px:
        res /= 2
    return res


def _burn(f: SvgFile, engrave: BaseGeometry, s: BurnSettings, window: tuple[float, float, float, float]):
    """Design darkness and burn dose on `window` (x0, y0, x1, y1 mm of the document) at s.res px/mm."""
    x0, y0, x1, y1 = window
    w, h = x1 - x0, y1 - y0
    design = rasterize(affinity.translate(engrave, -x0, -y0), w, h, s.res)
    if s.mode != "line":
        return design, burn_image(design, s.mode, s.beam, s.dpi, s.max_power, s)[0]
    img = Image.fromarray(np.zeros_like(design))
    draw = ImageDraw.Draw(img)
    for sub in [x for subs, _ in f.fills for x in subs] + [x for x, *_ in f.lines]:
        pts = [((x - x0) * s.res, (y1 - y) * s.res) for x, y in sub.points]
        draw.line(pts + (pts[:1] if sub.closed else []), fill=1.0, width=1)
    return design, burn_line(np.asarray(img, dtype=np.float32), s.beam, s.max_power, s)[0]


def render_burn(f: SvgFile, s: BurnSettings, path: Path, crop: float = 12.0,
                engrave: BaseGeometry | None = None) -> tuple[float | None, float | None]:
    """The sheet after the job: wood, engraving burnt in, cut parts outlined, cut-away areas show the bed.
    The whole sheet is drawn at a preview resolution; the numbers come from a `crop` mm square on the edge of
    the largest engraving at the model's own resolution (s.res), as `gcodile laser burn` computes them.
    `engrave`: what burns, if not the file's filled areas (lines traced at beam width, say).
    Returns (similarity, black) of the engraving, or (None, None) without engraving."""
    w, h = f.width, f.height
    a = replace(s, res=preview_res(w, h, 25.4 / s.dpi))
    engrave = f.engrave() if engrave is None else engrave
    design, dose = _burn(f, engrave, a, (0, 0, w, h))
    b, rgb = to_wood(dose, s.burn)
    # the parts in wood colour, the rest of the sheet dimmed, what drops out of holes shows the bed
    parts = f.parts()
    if not parts.is_empty:
        holes = unary_union([Polygon(r) for q in polygons(parts) for r in q.interiors] or [Polygon()])
        waste = rasterize(parts, w, h, a.res) < 0.5
        rgb[waste] = (rgb[waste] * 0.72).astype(np.uint8)
        rgb[rasterize(holes.difference(parts), w, h, a.res) > 0.5] = BED
    img = Image.fromarray(rgb)
    draw = ImageDraw.Draw(img)
    for sub in f.cuts:
        pts = [(x * a.res, (h - y) * a.res) for x, y in sub.points]
        draw.line(pts + (pts[:1] if sub.closed else []), fill=tuple(int(c) for c in CHAR),
                  width=max(1, round(s.beam * a.res)))
    img.save(path)
    if engrave.is_empty:
        return None, None
    c = max(polygons(engrave), key=lambda q: q.area).exterior.interpolate(0.125, normalized=True)  # an edge
    x0, y0 = min(max(c.x - crop / 2, 0), max(w - crop, 0)), min(max(c.y - crop / 2, 0), max(h - crop, 0))
    design, dose = _burn(f, engrave, s, (x0, y0, min(x0 + crop, w), min(y0 + crop, h)))
    b = to_wood(dose, s.burn)[0]
    return similarity(design, b, s), float(b[design > 0.9].mean()) if (design > 0.9).any() else 0.0


def setup_sheet(b: LaserBuilt, s: BurnSettings) -> str:
    job, m = b.job, b.job.machine
    errors = sum(f.level == "ERROR" for f in b.findings)
    w, h = job.size
    lines = [
        f"# Laser setup sheet: {job.name}",
        "",
        "_Generated - do not edit by hand. Change the project and rebuild._",
        "",
        f"**Status:** {'DO NOT RUN - see errors below' if errors else 'all checks passed'}",
        "",
        f"**Machine:** {m.title} (`{m.id}`), driven by {m.software}",
        "",
        "## Material",
        f"- {job.material}, **{job.thickness:g} mm** (measure it!), a piece of at least **{w:g} x {h:g} mm**",
        "",
        f"## File: `{b.svg.name}`",
        "- **Red hairline (#ff0000) = cut**, **black fill (#000000) = engrave** (one layer per colour in "
        f"{m.software or 'the laser software'})",
        "- Engrave first, cut last: parts that drop out of the sheet cannot be engraved any more.",
        "- Power and speed: from the laser software's material library for this material and thickness. gcodile "
        "has no laser library yet (ROADMAP phase 3); the burn preview uses relative power only.",
        f"- Cut length {b.cut_length:.0f} mm, engraved area {b.engrave_area:.0f} mm²",
    ]
    if b.burn:
        lines.append(f"- Burn preview (simulated): `{b.burn.name}`, mode {s.mode}, beam {s.beam:g} mm, "
                     f"{s.dpi:g} dpi, {s.max_power:.0%} relative power, burn factor {s.burn:g} (calibrate it with "
                     "a real test burn and `gcodile laser burn --burn 1,2,3,4,6`)")
    lines += ["", "Checks:", "", *[f"- {f}" for f in b.findings], ""]
    if job.notes:
        lines += ["## Notes", *[f"- {t}" for t in job.notes], ""]
    lines += [
        "## At the machine",
        f"Procedure and troubleshooting: `{m.docs}`." if m.docs else "No machine notes yet.",
        "",
        "**First run of a new file:** frame it (the laser head traces the outline without firing), and test "
        "power and speed on a scrap of the same sheet.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- nesting

@dataclass
class LaserGroup:
    material: str
    thickness: float
    board: tuple[float, float]
    blank: tuple[float, float]
    sheets: list[Sheet]
    unplaced: list[Part]
    info: Material | None = None

    @property
    def label(self) -> str:
        return f"{self.info.title if self.info else self.material} {self.thickness:g} mm"


@dataclass
class LaserLoad:
    number: int
    group: LaserGroup
    sheet: Sheet
    job: LaserJob
    built: LaserBuilt | None = None


@dataclass
class LaserPlan:
    name: str
    machine: Machine
    parts: list[Part]
    groups: list[LaserGroup]
    loads: list[LaserLoad]
    findings: list[Finding] = field(default_factory=list)


def plan_laser(name: str, machine: Machine, parts: list[Part], engrave: dict[str, BaseGeometry],
               board: tuple[float, float] | None = None, margin: float = 5.0, web: float = 2.0,
               materials: dict[str, Material] | None = None) -> LaserPlan:
    """Nest `parts` (engraving per part name in `engrave`, same coordinates) onto boards; one job per sheet."""
    materials = load_materials() if materials is None else materials
    found: list = []
    groups: list = []
    loads: list = []
    for mat, t in sorted({(p.material, p.thickness) for p in parts}):
        info = materials.get(mat)
        size = board or (info.sheet if info else DEFAULT_SHEET)
        blank = machine_blank(size, machine)
        sheets, unplaced = nest([p for p in parts if (p.material, p.thickness) == (mat, t)], blank, margin, web)
        g = LaserGroup(mat, t, (size[0], size[1]), blank, sheets, unplaced, info)
        groups.append(g)
        for p in unplaced:
            pw, ph = p.size
            found.append(Finding("ERROR", f"{p.name} ({pw:.0f} x {ph:.0f} mm) does not fit a {blank[0]:g} x {blank[1]:g} mm "
                                          f"sheet on the laser with {margin:g} mm margin"))
        for s in sheets:
            for problem in check_spacing(s, margin, web):
                found.append(Finding("ERROR", f"nesting: {problem}"))
        if info is None:
            found.append(Finding("WARNING", f"material '{mat}' ({t:g} mm) is not in gcodile/data/tools/materials.toml: "
                                            f"stock not checked, {size[0]:g} x {size[1]:g} mm boards assumed"))
        elif not info.in_stock(t):
            have = ", ".join(f"{v:g}" for v in info.thicknesses) or "none"
            found.append(Finding("WARNING", f"needs {g.label}: not in stock (in stock: {have} mm)"))
        sawn = sorted(blank) != sorted(size)
        if sawn and sheets:
            found.append(Finding("INFO", f"{g.label}: a {size[0]:g} x {size[1]:g} mm board does not fit the laser; "
                                         f"saw it to {blank[0]:g} x {blank[1]:g} mm first"))
        for s in sheets:
            n = len(loads) + 1
            cut = unary_union([pl.shape for pl in s.placements])
            eng = unary_union([pl.place(engrave[pl.part.name]) for pl in s.placements
                               if pl.part.name in engrave and not engrave[pl.part.name].is_empty] or [Polygon()])
            notes = [f"Sheet load {n} of the project '{name}': {g.label}, "
                     + (f"saw the {size[0]:g} x {size[1]:g} mm board to {blank[0]:g} x {blank[1]:g} mm first"
                        if sawn else f"a whole board, {blank[0]:g} x {blank[1]:g} mm on the bed") + ".",
                     "Parts on this sheet: " + ", ".join(pl.part.name + (f" (turned {pl.rotation} deg)" if pl.rotation
                                                                         else "") for pl in s.placements) + ".",
                     "Lay it FRONT FACE UP: the face that is seen in the finished piece."]
            job = LaserJob(f"L{n}-{mat}-{t:g}mm", machine, blank, mat, t, cut, eng, notes)
            loads.append(LaserLoad(n, g, s, job))
    return LaserPlan(name, machine, parts, groups, loads, found)


def laser_part(name: str, material: str, thickness: float, shape: BaseGeometry, beam: float) -> Part:
    return Part(name, material, thickness, shape, [], beam)


def sheet_size(geom: BaseGeometry, margin: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """A piece of sheet for `geom` with `margin` all round: ((w, h), (dx, dy) that moves geom onto it)."""
    minx, miny, maxx, maxy = geom.bounds
    w = math.ceil(maxx - minx + 2 * margin - 1e-6)
    h = math.ceil(maxy - miny + 2 * margin - 1e-6)
    return (w, h), ((w - (maxx - minx)) / 2 - minx, (h - (maxy - miny)) / 2 - miny)


def laser_plan_sheet(plan: LaserPlan) -> str:
    """PLAN.md for the laser: boards, sheet loads in order, cut length and engraved area, findings."""
    found = plan.findings + [f for ld in plan.loads if ld.built for f in ld.built.findings]
    errors = sum(f.level == "ERROR" for f in found)
    warnings = sum(f.level == "WARNING" for f in found)
    lines = [
        f"# Laser plan: {plan.name}",
        "",
        "_Generated - do not edit by hand. Change the project and rebuild._",
        "",
        "**Status:** " + ("DO NOT RUN - see the errors below" if errors else
                          f"no errors, {warnings} warnings" if warnings else "ready: all checks passed"),
        "",
        f"**Machine:** {plan.machine.title} (`{plan.machine.id}`)",
        "",
        "## Material",
        "",
        "| Material | Thickness | In stock | Boards | Sheet on the bed | Parts |",
        "|---|---|---|---|---|---|",
    ]
    for g in plan.groups:
        stock = "-" if g.info is None else "yes" if g.info.in_stock(g.thickness) else "**no**"
        lines.append(f"| {g.info.title if g.info else g.material} | {g.thickness:g} mm | {stock} | {len(g.sheets)} x "
                     f"{g.board[0]:g} x {g.board[1]:g} mm | {g.blank[0]:g} x {g.blank[1]:g} mm "
                     f"| {sum(len(s.placements) for s in g.sheets)} |")
    lines += ["", "## Sheet loads, in order", "", "| Load | Material | Parts | File | Cut | Engraved |",
              "|---|---|---|---|---|---|"]
    for ld in plan.loads:
        b = ld.built
        lines.append(f"| {ld.number} | {ld.group.label} | {', '.join(p.part.name for p in ld.sheet.placements)} "
                     f"| `sheets/{ld.job.name}/{ld.job.name}.svg` | {b.cut_length:.0f} mm | {b.engrave_area:.0f} mm² |"
                     if b else f"| {ld.number} | {ld.group.label} | - | not built | - | - |")
    if plan.findings:
        lines += ["", "## Findings", "", *[f"- {f}" for f in plan.findings]]
    lines += ["", "## How the sheets were planned", "",
              "Parts are nested by their real outline (rotations 0/90/180/270, never mirrored), the sheet limited to "
              "the laser's work area. Each sheet load has its own SVG and SETUP.md with the checks and a burn preview.",
              ""]
    return "\n".join(lines)
