"""`gcodile inlay pair.json --out <folder>`: both boards of a V-carve inlay, made and checked as one (docs/inlay.md).

Everything is made in a hidden folder next to the result first: the files are planned, written, read back,
checked one by one (`check.check`, strict), timed, and checked for fit as a pair (`inlay_fit`). Only a pair
that passed all of it is moved into the folder, `result.json` last. A pair that failed leaves no router file,
no picture and no setup sheet behind, of this run or of an earlier one: only `result.json`, which says why.
Files in the folder that are not from this command are left alone. A run that is cancelled or crashes leaves
nothing of the pair (protocol-v3.md "Output on refusal, cancel and crash"); the next run removes a staging folder
that a killed one left.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import check, gcode
from .inlay import InlayPlan, plan_pair
from .inlay_fit import FitReport, Preview, verify_pair
from .inlay_model import Depths, InlayProblem, InlaySpec, duration, mm, read_inlay
from .medial import backends, polygons
from .model import cancel as cancels
from .model.cancel import NEVER, CancelToken
from .model.findings import canonical_code
from .mpl import agg, locked
from .problems import InputError

VONLY_LIMIT = 90.0      # minutes a pair cut with the V-bit alone may take
LONG_JOB = 120.0        # minutes above which a pair is only made on request
MADE, NOT_MADE = "Inlay pair made and checked", "Inlay pair not made"
REZERO = "Re-zero Z on an untouched part of this board's original top, never the pocket floor."
MEASURE = "The check uses the cutter sizes entered. Measure the actual bits and cut a small wood sample first."
FINE = "Fine details are shallower than the main pocket. Their fit was checked."
TIMES = ("Times are estimates (ESTIMATE) of the cutting alone: without cutter changes, clamping, zeroing, "
         "spindle start and gluing.")
ZERO = "X0 Y0 on the front-left corner of the board, Z0 on the top of the board"
FIXED = ("pair.json", "result.json", "checks.json", "SETUP.md", "pocket_milled.png", "plug_milled.png", "fit.png",
         "pair_preview.png", "plug_trim.svg")
NC_NAME = re.compile(r".+_0[1-4]_(pocket|plug)_.+\.nc")
STAGING = ".gcodile-stage-pair-"    # protocol v3's `out_dir/.gcodile-stage-*`, the pair's own
OLD_STAGING = ".inlay-"             # what earlier versions staged in
BASE_WOOD, PLUG_WOOD = "#d9b382", "#8a5a33"


@dataclass
class InlayFile:
    name: str
    board: str              # "pocket" (the base board) | "plug" (the inlay board)
    cutter: str
    rpm: int
    minutes: float
    descent_minutes: float  # of `minutes`: going down at plunge feed through space that is already cut
    deepest: float          # mm below the board's top
    sha256: str

    def as_dict(self) -> dict:
        return {"name": self.name, "board": self.board, "cutter": self.cutter, "rpm": self.rpm,
                "minutes": round(self.minutes, 1), "descent_minutes": round(self.descent_minutes, 1),
                "deepest_mm": round(self.deepest, 3), "sha256": self.sha256}


@dataclass
class InlayResult:
    ok: bool
    out: Path
    problems: list[InlayProblem] = field(default_factory=list)
    files: list[InlayFile] = field(default_factory=list)
    depths: dict = field(default_factory=dict)
    fit: FitReport | None = None
    notes: list[str] = field(default_factory=list)
    pictures: list[str] = field(default_factory=list)
    manifest: dict[str, str] = field(default_factory=dict)      # every file of the pair: name -> sha256
    machine: str = ""
    checker: str = ""       # the checker(s) that judged the pair's files (ADR 0015), `check.checker_names`
    setup: str = ""         # same setup sheet as on disk, for frontends to show the command's instructions

    @property
    def title(self) -> str:
        return MADE if self.ok else NOT_MADE

    def minutes(self, board: str | None = None) -> float:
        return sum(f.minutes for f in self.files if board in (None, f.board))

    def as_dict(self) -> dict:
        fit = None
        if self.fit is not None:
            fit = {k: v for k, v in self.fit.as_dict().items() if k not in ("sections", "problems")}
        return {
            "ok": self.ok, "title": self.title, "problems": [p.as_dict() for p in self.problems],
            "machine": self.machine, "depths": self.depths, "files": [f.as_dict() for f in self.files],
            "minutes": {"total": round(self.minutes(), 1), "pocket": round(self.minutes("pocket"), 1),
                        "plug": round(self.minutes("plug"), 1), "note": TIMES},
            "fit": fit, "notes": self.notes, "pictures": self.pictures, "zero_point": ZERO,
            "manifest": self.manifest, "folder": str(self.out),
            "setup": self.setup if self.ok else "",
        }

    def summary(self) -> str:
        """What the command prints."""
        lines = [self.title, ""]
        if not self.ok:
            lines += [p.text for p in self.problems]
            if any(p.code == "INLAY_LONG_JOB" for p in self.problems):
                lines.append("On the command line: add --allow-long-job.")
            if self.files:
                lines += ["", *(f"  {f.name}: about {duration(f.minutes)}" for f in self.files)]
            return "\n".join(lines) + "\n"
        d = self.depths
        lines += [f"Pocket {mm(d['pocket_mm'])} mm deep{' (automatic)' if d['automatic'] else ''}, plug cut "
                  f"{mm(d['plug_cut_mm'])} mm deep, glue space {mm(d['glue_gap_mm'])} mm.", ""]
        for n, (board, head) in enumerate((("pocket", "Cut the pocket"), ("plug", "Cut the mirrored plug")), 1):
            lines.append(f"{n} {head}: about {duration(self.minutes(board))}")
            lines += [f"    {f.name}   {f.cutter}   {f.minutes:.1f} min" for f in self.files if f.board == board]
        assert self.fit is not None
        lines += ["", "Fit check", f"    {self.fit.sentence}", f"    {self.fit.floor_sentence}",
                  *(f"    {t}" for t in self.notes), "",
                  f"About {duration(self.minutes())} of cutting in all. {TIMES}", MEASURE,
                  f"Read SETUP.md in {self.out} before you cut."]
        return "\n".join(lines) + "\n"


def owned(out: Path) -> list[Path]:
    """The files in `out` that this command made: by its fixed names, its router file names and the list an
    earlier run left in result.json."""
    names = set(FIXED)
    with contextlib.suppress(OSError, ValueError, AttributeError):
        names |= set(json.loads((out / "result.json").read_text(encoding="utf-8")).get("manifest", {}))
    found = [out / n for n in sorted(names) if Path(n).name == n and (out / n).is_file()]
    found += [p for p in sorted(out.glob("*.nc")) if NC_NAME.fullmatch(p.name) and p not in found]
    return found


def clear(out: Path) -> None:
    """Remove this command's files from `out` and what an interrupted run left; nothing else."""
    for p in owned(out):
        p.unlink(missing_ok=True)
    for prefix in (STAGING, OLD_STAGING):
        for p in out.glob(prefix + "*"):
            shutil.rmtree(p, ignore_errors=True)


Step = Callable[[str, "str | None"], None]
"""`step(what, cutter)`: told before each step of making a pair; may raise to stop it (a cancel)."""


def _no_step(what: str, cutter: str | None = None) -> None:
    return None


def write_result(res: InlayResult) -> None:
    (res.out / "result.json").write_text(json.dumps(res.as_dict(), indent=1) + "\n", encoding="utf-8")


def refuse(out: Path, problem: InputError, machine: str = "") -> InlayResult:
    """A pair that could not even be read: clear the folder of the pair's files and say why in result.json."""
    out.mkdir(parents=True, exist_ok=True)
    clear(out)
    res = InlayResult(False, out, problems=[InlayProblem.of(problem)], machine=machine)
    write_result(res)
    return res


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def changed_files(out: Path) -> list[str]:
    """The pair's files in `out` that are missing or no longer what was checked (result.json lists them)."""
    try:
        manifest = json.loads((out / "result.json").read_text(encoding="utf-8"))["manifest"]
    except (OSError, ValueError, KeyError):
        return ["result.json"]
    return [n for n, sha in manifest.items() if not (out / n).is_file() or _sha(out / n) != sha]


def make_inlay_package(spec: InlaySpec, out: Path, allow_long_job: bool = False, step: Step = _no_step,
                       cancel: CancelToken = NEVER) -> InlayResult:
    """Make the pair `spec` describes in `out`. The result says what was made or why nothing was;
    `allow_long_job` accepts a pair that takes more than two hours and nothing else. `step` is told what the run
    does next; whatever it raises (a cancel) or any other exception stops the run and leaves nothing of the pair.
    `cancel` (`gcodile.model.cancel`) is checked through planning, checking and the fit check; once it is set,
    `Cancelled` is raised and nothing of the pair is left in `out` (no result.json either)."""
    out.mkdir(parents=True, exist_ok=True)
    clear(out)      # nothing of an earlier pair may look current next to this run's answer
    res = InlayResult(False, out, machine=spec.machine)
    stage = Path(tempfile.mkdtemp(prefix=STAGING, dir=out))
    try:
        try:
            with cancels.using(cancel):
                _make(spec, stage, res, allow_long_job, step)
        except InputError as e:
            res.problems.append(InlayProblem.of(e))
        res.ok = not res.problems
        if res.ok:
            step("Writing the files", None)
            names = sorted(p.name for p in stage.iterdir())
            res.manifest = {n: _sha(stage / n) for n in names}
            for n in sorted(names, key=lambda n: n == "SETUP.md"):   # the setup sheet last (protocol-v3.md)
                os.replace(stage / n, out / n)
            if changed_files_of(res.manifest, out):
                res.ok = False
                res.problems.append(InlayProblem("INLAY_CHECK_FAILED", why="The files could not be written completely."))
                clear(out)
        if not res.ok:
            res.manifest, res.pictures = {}, []
        write_result(res)
    except BaseException:
        clear(out)      # stopped or crashed, perhaps halfway through moving the files in: nothing of it may stay
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return res


def _raised(prog: gcode.Program, dz: float) -> gcode.Program:
    """The file with every height `dz` higher: a file zeroed on the original top, seen from the faced one.
    The facing itself then runs on that surface and cuts nothing the pair is checked on."""
    if not dz:
        return prog
    lift = lambda p: (p[0], p[1], p[2] + dz)
    return dataclasses.replace(prog, segments=[dataclasses.replace(s, start=lift(s.start), end=lift(s.end))
                                               for s in prog.segments])


def changed_files_of(manifest: dict[str, str], out: Path) -> list[str]:
    return [n for n, sha in manifest.items() if not (out / n).is_file() or _sha(out / n) != sha]


def depths_of(d: Depths) -> dict:
    """The depths as result.json names them."""
    return {"pocket_mm": round(d.pocket, 4), "insertion_mm": round(d.insertion, 4),
            "plug_cut_mm": round(d.plug_cut, 4), "glue_gap_mm": d.glue_gap, "backing_gap_mm": d.backing_gap,
            "automatic": d.automatic}


def _make(spec: InlaySpec, stage: Path, res: InlayResult, allow_long_job: bool, step: Step = _no_step) -> None:
    step("Planning both boards", None)
    plan = plan_pair(spec)
    machine, d = plan.config.machine, plan.depths
    res.machine = machine.title
    res.depths = depths_of(d)
    res.notes = list(plan.notes)
    # the files as they are on disk are what gets checked: written, read back, parsed strictly
    parsed = []
    before: dict[str, list] = {}
    for f in plan.files:
        path = stage / f.name
        path.write_text(f.text, encoding="ascii", newline="\n")
        prog = gcode.parse(path.read_text(encoding="ascii"), strict=True, dialect=machine.as_mill().dialect)
        preset = f.tool.preset("wood")
        cutting = [s for s in prog.segments if not s.rapid]
        deepest = -min((min(s.start[2], s.end[2]) for s in cutting), default=0.0)
        res.files.append(InlayFile(f.name, f.role, f.tool.id, preset.rpm, check.estimate_minutes(prog, machine),
                                   f.descent / preset.plunge, deepest, _sha(path)))
        # the plug's files as the pair is planned: from the faced surface, if the board is faced
        parsed.append((f, prog, preset, _raised(prog, f.raised)))
    # time first: it needs no long check to refuse a pair nobody wants to wait for
    total = res.minutes()
    if spec.clear_tool is None and total > VONLY_LIMIT:
        raise InlayProblem("INLAY_VONLY_TOO_LONG", time=duration(total))
    if total > LONG_JOB and not allow_long_job:
        raise InlayProblem("INLAY_LONG_JOB", total=duration(total), pocket=duration(res.minutes("pocket")),
                           plug=duration(res.minutes("plug")))
    findings: list[dict] = []
    checkers: list[str] = []
    for f, prog, preset, planned in parsed:
        step(f"Checking {f.name}", f.tool.id)
        stock = f.stock or (plan.base if f.role == "pocket" else plan.board)
        found, checker = check.checked(prog, machine, stock, f.tool, preset, strict_inlay=True,
                                       before=before.get(f.role), faced=f.raised)
        checkers.append(checker)
        for x in found:
            findings.append({"file": f.name, "level": x.level, "text": x.text})
            if x.level != "ERROR":
                continue
            code = canonical_code(x.code)
            if code == "check.gcode.unchecked":
                res.problems.append(InlayProblem("INLAY_UNCHECKED_CODE", line=x.text))
            elif code == "check.cut.too_deep" and x.value is not None:
                res.problems.append(InlayProblem("INLAY_CUT_TOO_DEEP", depth=mm(x.value), limit=mm(preset.stepdown)))
            else:
                res.problems.append(InlayProblem("INLAY_CHECK_FAILED", why=f"{f.name}: {x.text}"))
        before.setdefault(f.role, []).append((planned, f.tool))
    res.checker = check.checker_names(checkers)
    if res.problems:
        return
    step("Checking the fit of the pair", None)
    fit = verify_pair(spec, [(f.role, planned, f.tool) for f, _, _, planned in parsed])
    res.fit = fit
    res.problems += fit.problems
    if res.problems:
        return
    if plan.fine_details:
        res.notes.append(FINE)
    for made in res.files:      # nothing touched the files between reading and now
        if _sha(stage / made.name) != made.sha256:
            raise InlayProblem("INLAY_CHECK_FAILED", why=f"{made.name} changed while it was checked.")
    assert fit.preview is not None
    step("Drawing the pictures", None)
    res.pictures = pictures(plan, fit, fit.preview, stage)
    if not spec.cut_carrier and not spec.clear_outside:
        (stage / "plug_trim.svg").write_text(trim_svg(plan), encoding="utf-8")
    (stage / "pair.json").write_text(json.dumps(spec.data, indent=1) + "\n", encoding="utf-8")
    (stage / "checks.json").write_text(json.dumps({"fit": fit.as_dict(), "files": findings}, indent=1) + "\n",
                                       encoding="utf-8")
    res.setup = setup_sheet(plan, res)
    (stage / "SETUP.md").write_text(res.setup, encoding="utf-8")


# ---------------------------------------------------------------- setup sheet

def setup_sheet(plan: InlayPlan, res: InlayResult) -> str:
    """Self-contained: it names nothing outside the output folder."""
    spec, d, fit = plan.spec, plan.depths, res.fit
    assert fit is not None
    mill = plan.config.machine.as_mill()
    by_hand = mill.spindle_control != "gcode"
    tools = {f.cutter: plan.config.tools[f.cutter] for f in res.files}
    carrier = plan.mirror(plan.carrier).bounds
    face = next((f.raised for f in plan.files if f.raised > 0), 0.0)
    faced = ("the top of the drawing itself, the only part of the faced surface that is left" if spec.clear_outside
             else "an untouched part of the faced surface")
    backing = spec.plug_board - d.plug_cut

    def cutter(t) -> str:
        if t.type == "vbit":
            return (f"**{t.id}**: V-bit, {t.angle:g} degrees, {t.flutes} flute{'s' if t.flutes != 1 else ''}, flat tip "
                    f"{mm(t.tip_flat)} mm, largest cutting diameter {mm(t.diameter, 3)} mm, cutting length "
                    f"{mm(t.flute_length)} mm" + (f". **VERIFY:** {t.verify}" if t.verify else ""))
        return f"**{t.id}**: flat, {mm(t.diameter, 3)} mm, {t.flutes} flutes"

    def steps(board: str) -> list[str]:
        rows = []
        for f in res.files:
            if f.board != board:
                continue
            spin = f"set **{f.rpm} rpm** by hand and switch the spindle on" if by_hand else f"{f.rpm} rpm, set by the file"
            rows.append(f"- `{f.name}` with **{f.cutter}** ({spin}): about **{f.minutes:.1f} min**, deepest cut "
                        f"{mm(f.deepest)} mm")
        if len(rows) > 1:
            if board == "plug" and face:
                rows.append(f"- After the cutter change: re-zero Z on {faced}, not on the original top and never "
                            "on the cleared floor.")
            else:
                rows.append(f"- After the cutter change: {REZERO}")
        return rows

    if spec.clear_outside:
        holding = ["- Clamp the base board outside the cutter paths (see the pictures), on a spoilboard.",
                   "- The inlay board cannot be clamped on its top: the whole top outside the drawing is milled. Hold "
                   "it on the spoilboard with double-sided tape, or with side clamps that stay below the plug's bottom "
                   f"(lower than {mm(backing)} mm above the spoilboard)."]
    else:
        holding = ["- Clamp each board outside the cutter paths (see the pictures), on a spoilboard."]
    zero = [f"- {ZERO}, for both boards. Touch Z off on the top of the board with a sheet of paper."]
    if face:
        zero.append(f"- Inlay board: the flat cutter's file is zeroed on the original top and first faces the whole "
                    f"board {mm(face, 3)} mm down. The V-bit's file is zeroed on the faced surface: {faced}, not on "
                    "the original top.")

    engines = backends()
    lines = [
        f"# Setup sheet: inlay pair '{spec.name}'",
        "",
        f"**Status:** {MADE.lower()}. Make the pair again when anything changes; do not edit the files, and do not mix "
        "them with the files of another run.",
        "",
        f"**Machine:** {plan.config.machine.title}",
        "",
        *([f"**Checked by:** `{res.checker}`", ""] if res.checker else []),
        f"**Engines:** geometry {engines['geometry']}, Voronoi {engines['voronoi']}",   # ADR 0016
        "",
        "## Boards",
        f"- Base board (gets the pocket): **{spec.stock_x:g} x {spec.stock_y:g} mm**, thickness "
        f"**{spec.base_thickness:g} mm**.",
        f"- Inlay board (gets the plug): **{spec.stock_x:g} x {spec.stock_y:g} mm**, thickness "
        f"**{spec.plug_thickness:g} mm**. It is cut **mirrored** left to right, because it goes into the pocket face down.",
        *([f"- The inlay board's whole top is faced **{mm(face, 3)} mm** down first, which leaves it "
           f"**{mm(spec.plug_board, 3)} mm** thick."] if face else []),
        *(["- The flat cutter clears the whole inlay board outside the drawing down to the plug's bottom: the plug "
           "stands on the board, nothing is cut out."] if spec.clear_outside else []),
        "- Measure both thicknesses. If one differs, make the pair again with the measured value.",
        *holding,
        "",
        "## Zero point",
        *zero,
        "",
        "## Cutters",
        *[f"- {cutter(t)}" for t in tools.values()],
        f"- {MEASURE}",
        "",
        "## Depths",
        f"- Pocket: **{mm(d.pocket)} mm**"
        + (" (automatic: the most this bit and these boards allow)" if d.automatic else ""),
        f"- Plug: cut **{mm(d.plug_cut)} mm** deep; it goes **{mm(d.insertion)} mm** into the pocket, which leaves "
        f"**{mm(d.glue_gap)} mm** for glue under it and **{mm(d.backing_gap)} mm** between the two boards.",
        f"- Backing left on the inlay board: **{mm(backing)} mm**. "
        "Leave it on until the glue has set.",
        "",
        "## 1 Cut the pocket",
        "Base board.",
        *steps("pocket"),
        "",
        "## 2 Cut the mirrored plug",
        "Inlay board.",
        *steps("plug"),
    ]
    if spec.cut_carrier:
        lines += [
            f"- The flat cutter also cuts around the plug's plate (X {mm(carrier[0], 1)} to {mm(carrier[2], 1)}, "
            f"Y {mm(carrier[1], 1)} to {mm(carrier[3], 1)} mm), {mm(spec.plug_thickness + 0.8)} mm deep"
            + (" from the original top" if face else "") + ": through the "
            "board and 0.8 mm into the spoilboard. Four tabs, 6 mm wide and 2 mm high, hold the plate.",
            "",
            "## 3 Remove tabs and glue",
            "1. Cut the four tabs with a fine saw or a chisel and take the plate with the plug out of the board.",
        ]
    elif spec.clear_outside:
        lines += [
            "",
            "## 3 Glue",
            "1. Nothing to cut out: the whole inlay board is the plug's plate. Take it off the spoilboard.",
        ]
    else:
        lines += [
            "",
            "## 3 Trim and glue",
            f"1. Saw the plug's plate out of the board: `plug_trim.svg` shows the line (X {mm(carrier[0], 1)} to "
            f"{mm(carrier[2], 1)}, Y {mm(carrier[1], 1)} to {mm(carrier[3], 1)} mm on the inlay board). Stay outside it.",
        ]
    lines += [
        "2. Try the fit dry: the plug goes in face down and stops with a gap of about "
        f"{mm(d.backing_gap)} mm between the boards.",
        "3. Glue the pocket walls and floor, press the plug in and clamp it evenly. Let the glue cure fully.",
        "4. Remove the plate above the base board (saw, plane or a surfacing pass) and sand flush.",
        "",
        "## Fit check",
        f"- {fit.sentence} The limit is {mm(fit.limit)} mm.",
        f"- {fit.floor_sentence}",
        *[f"- {t}" for t in res.notes],
        f"- {MEASURE}",
        "",
        "## Times",
        f"- Pocket about **{duration(res.minutes('pocket'))}**, plug about **{duration(res.minutes('plug'))}**, "
        f"together about **{duration(res.minutes())}**.",
        f"- {TIMES}",
        "",
        "## Pictures",
        "- `pair_preview.png`: both boards after cutting and a cut through the glued pair.",
        "- `pocket_milled.png`, `plug_milled.png`: each board from above, as simulated from its files.",
        "- `fit.png`: the space between the boards when the plug is in, and a cut through the pair.",
        "",
        "## At the machine",
        "1. Clamp the board, put in the cutter the file names, set the zero point.",
        "2. Run the file and stay at the machine. One file per cutter, in the order of their numbers.",
        f"3. {REZERO}" + (" On the inlay board, the V-bit's file is zeroed on the faced surface." if face else ""),
    ]
    return "\n".join(lines) + "\n"


def trim_svg(plan: InlayPlan) -> str:
    """The inlay board from above, in mm, with the line to saw the plug's plate out along."""
    w, h = plan.spec.stock_x, plan.spec.stock_y
    x0, y0, x1, y1 = plan.mirror(plan.carrier).bounds
    rings = []
    for poly in polygons(plan.mirror(plan.spec.shape)):
        for ring in (poly.exterior, *poly.interiors):
            rings.append("M " + " L ".join(f"{x:.3f},{h - y:.3f}" for x, y in ring.coords[:-1]) + " Z")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:g}mm" height="{h:g}mm" viewBox="0 0 {w:g} {h:g}">\n'
            f' <rect x="0" y="0" width="{w:g}" height="{h:g}" fill="none" stroke="#888888" stroke-width="0.2"/>\n'
            f' <path d="{" ".join(rings)}" fill="#dddddd" fill-rule="evenodd" stroke="none"/>\n'
            f' <rect x="{x0:.3f}" y="{h - y1:.3f}" width="{x1 - x0:.3f}" height="{y1 - y0:.3f}" fill="none" '
            f'stroke="#ff0000" stroke-width="0.2"/>\n</svg>\n')


# ---------------------------------------------------------------- pictures

def _shade(z: np.ndarray, deepest: float, step: float, color: str) -> np.ndarray:
    from matplotlib.colors import LightSource, to_rgb

    depth = np.clip(-z / max(deepest, 1e-9), 0, 1)[..., None]
    rgb = np.array(to_rgb(color)) * (1 - 0.45 * depth)
    light = LightSource(azdeg=315, altdeg=40).hillshade(z[::-1].astype(float), vert_exag=2, dx=step, dy=step)[::-1]
    return np.clip(rgb * (0.6 + 0.4 * light[..., None]), 0, 1)


def _outline(ax, shape, color: str) -> None:
    for poly in polygons(shape):
        for ring in (poly.exterior, *poly.interiors):
            x, y = ring.xy
            ax.plot(x, y, color=color, lw=0.7)


def _board(ax, plan: InlayPlan, p: Preview, board: str) -> None:
    ny, nx = p.pocket.shape
    x0, x1 = p.x0 - p.step / 2, p.x0 + (nx - 0.5) * p.step
    y0, y1 = p.y0 - p.step / 2, p.y0 + (ny - 0.5) * p.step
    if board == "pocket":
        ax.imshow(_shade(p.pocket, plan.depths.pocket, p.step, BASE_WOOD), origin="lower", extent=(x0, x1, y0, y1),
                  interpolation="nearest")
        _outline(ax, plan.spec.shape, "#1f5fbf")
        ax.set_title(f"Pocket in the base board, {mm(plan.depths.pocket)} mm deep")
    else:       # as it lies on the machine: mirrored left to right
        w = plan.spec.stock_x
        ax.imshow(_shade(p.plug[:, ::-1], plan.depths.plug_cut, p.step, PLUG_WOOD), origin="lower",
                  extent=(w - x1, w - x0, y0, y1), interpolation="nearest")
        _outline(ax, plan.mirror(plan.spec.shape), "#9fd0ff")
        ax.set_title(f"Plug on the inlay board (mirrored), cut {mm(plan.depths.plug_cut)} mm deep")
    ax.set_xlabel("X mm")
    ax.set_ylabel("Y mm")
    ax.set_aspect("equal")


def _row(plan: InlayPlan, p: Preview) -> int:
    """The row of the pictures' grid to cut the pair along: the middle one of those with the most pocket floor."""
    deep = (p.pocket < -0.9 * plan.depths.pocket).sum(axis=1)
    if not deep.any():
        deep = (p.pocket < -1e-6).sum(axis=1)
    rows = np.flatnonzero(deep >= 0.9 * float(np.max(deep)))
    return int(rows[len(rows) // 2])


def _space(ax, plan: InlayPlan, fit: FitReport, p: Preview, j: int) -> None:
    ny, nx = p.pocket.shape
    gap = -(p.pocket + fit.insertion + p.plug)
    extent = (p.x0 - p.step / 2, p.x0 + (nx - 0.5) * p.step, p.y0 - p.step / 2, p.y0 + (ny - 0.5) * p.step)
    im = ax.imshow(np.clip(gap, 0, None), origin="lower", extent=extent, cmap="viridis", vmin=0,
                   vmax=max(2 * fit.glue_gap, 0.1), interpolation="nearest")
    ax.figure.colorbar(im, ax=ax, shrink=0.7, label="space between the boards, mm (0 = they touch)")
    y = p.y0 + j * p.step
    ax.axhline(y, color="white", lw=0.8, ls="--")
    ax.set_title(f"Plug pushed in: space between the boards (cut at Y {mm(y, 1)})")
    ax.set_xlabel("X mm")
    ax.set_ylabel("Y mm")
    ax.set_aspect("equal")


def _section(ax, plan: InlayPlan, fit: FitReport, p: Preview, j: int) -> None:
    x = p.x0 + np.arange(p.pocket.shape[1]) * p.step
    d = plan.depths
    base, under = p.pocket[j].astype(float), -fit.insertion - p.plug[j].astype(float)
    ax.fill_between(x, -d.pocket - 1.0, base, color=BASE_WOOD, lw=0, label="base board")
    ax.fill_between(x, under, d.backing_gap + 1.0, color=PLUG_WOOD, lw=0, label="plug (face down)")
    ax.plot(x, base, color="#5b4023", lw=0.6)
    ax.plot(x, under, color="#3a2412", lw=0.6)
    ax.axhline(0, color="0.5", lw=0.5, ls=":")
    ax.set_ylim(-d.pocket - 1.0, d.backing_gap + 1.0)
    ax.set_xlim(x[0], x[-1])
    ax.set_aspect(1.5)
    ax.set_title(f"Cut through the pair at Y {mm(p.y0 + j * p.step, 1)}: glue space {mm(d.glue_gap)} mm under the plug, "
                 f"{mm(d.backing_gap)} mm between the boards")
    ax.set_xlabel("X mm")
    ax.set_ylabel("Z mm (0 = top of the base board)")
    ax.legend(loc="upper right", fontsize=7)


@locked
def pictures(plan: InlayPlan, fit: FitReport, p: Preview, folder: Path) -> list[str]:
    """Write the pair's pictures into `folder`; returns their names."""
    agg()
    import matplotlib.pyplot as plt

    j = _row(plan, p)
    for board in ("pocket", "plug"):
        fig, ax = plt.subplots(figsize=(7, 5.6), constrained_layout=True, dpi=110)
        _board(ax, plan, p, board)
        fig.savefig(folder / f"{board}_milled.png")
        plt.close(fig)
    fig, (a, b) = plt.subplots(2, 1, figsize=(9, 9), constrained_layout=True, dpi=110, height_ratios=(3, 2))
    _space(a, plan, fit, p, j)
    _section(b, plan, fit, p, j)
    fig.suptitle(fit.sentence, fontsize=9)
    fig.savefig(folder / "fit.png")
    plt.close(fig)
    fig = plt.figure(figsize=(14, 9), constrained_layout=True, dpi=100)
    grid = fig.add_gridspec(2, 2, height_ratios=(3, 2))
    _board(fig.add_subplot(grid[0, 0]), plan, p, "pocket")
    _board(fig.add_subplot(grid[0, 1]), plan, p, "plug")
    _section(fig.add_subplot(grid[1, :]), plan, fit, p, j)
    fig.suptitle(f"{MADE}: {plan.spec.name}. {fit.sentence}", fontsize=10)
    fig.savefig(folder / "pair_preview.png")
    plt.close(fig)
    return ["pair_preview.png", "pocket_milled.png", "plug_milled.png", "fit.png"]


# ---------------------------------------------------------------- command

def main(pair_file: Path, out: Path, allow_long_job: bool = False, as_json: bool = False) -> int:
    try:
        try:
            data = json.loads(pair_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise InlayProblem("INLAY_FILE", why=f"Cannot read {pair_file.name}: {e}") from e
        spec = read_inlay(data)
    except InputError as e:
        res = refuse(out, e)
    else:
        res = make_inlay_package(spec, out, allow_long_job)
    print(json.dumps(res.as_dict(), indent=1) if as_json else res.summary(), end="\n" if as_json else "")
    return 0 if res.ok else 1
