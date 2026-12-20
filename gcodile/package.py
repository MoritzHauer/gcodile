"""Make a router file from a plain `job.json`, as written by the Inkscape extension (`inkscape/`).

The file holds only plain data (outlines in mm, depths, ids), no gcodile types, so the engine behind it
can be swapped. The contract, both versions, is `gcodile/data/job.schema.json` (ADR 0006). Version 1:

    {"format": "gcodile-job", "version": 1, "units": "mm", "name": "sign",
     "stock": {"width": 200, "height": 120, "thickness": 8},
     "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
     "options": {"tabs": true, "air_frame": false},
     "operations": [{"kind": "cut_out" | "cut_hole" | "pocket" | "engrave", "depth": 3 (pocket, engrave),
                     "id": "path12", "label": "Outline", "open": false,
                     "outer": [[x, y], ...], "holes": [[[x, y], ...], ...],  (cut_out, cut_hole, pocket)
                     "lines": [[[x, y], ...], ...]}]}                        (engrave)

Version 2 is version 1 plus the V-carve operation; the extension writes it only for a job that holds one:

    {"kind": "vcarve", "id": "word", "label": "Name", "depth": 2.5 (the deepest the V-bit goes),
     "bit": "v-60deg-1f", "clear": true (the job's cutter clears the floor), "open": false,
     "rings": [[[x, y], ...], ...]}   (every closed ring of the shape; even-odd: a ring inside another is a hole)

`gcodile engine` prints which versions this engine reads, as one JSON line (the handshake, `handshake()`).
With `--progress`, `package` writes what it does now to stderr, one `gcodile-progress {...}` line per step.

X0 Y0 is the front-left stock corner, Y points to the back, Z0 is the stock top. Problems with the drawing
are refused with a plain sentence naming the object; nothing is repaired silently.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import medial, opkinds, settings
from .check import checker_names
from .config import Stock, Tool, load_machine, load_tools, machine_ids
from .job import Built, Job, Progress, build_job, resolved
from .model.cancel import NEVER, Cancelled, CancelToken
from .model.vprofile import VProfile
from .ops import Pocket, Profile, Tabs, Trace
from .problems import InputError
from .vcarve import VCarve

FORMAT, VERSION = "gcodile-job", 2
READS = (1, 2)         # the job.json versions this engine reads; version 2 adds "vcarve"
PROGRESS = "gcodile-progress "   # the prefix of a progress line on stderr (`package --progress`)
OVERCUT = 0.8          # mm into the spoilboard on through cuts (CLAUDE.md: slightly too deep beats not through)
TAB = Tabs(count=4, width=6.0, height=1.5)
KINDS = {"cut_out": "Cut out", "cut_hole": "Cut hole", "pocket": "Pocket", "engrave": "Engrave along the line"}
KINDS_2 = {**KINDS, "vcarve": "V-carve"}
KINDS_3 = {**KINDS_2, "drill": "Drill"}   # job v3 (protocol-v3.md): drill (`opkinds`, `ops.Drill`) too
# kinds the protocol names that this engine does not run in a job; refused with a finding
NOT_HERE = ("laser_cut", "laser_engrave")
ZERO = ("X0 Y0 on the front-left corner of the board (the bottom-left corner of the Inkscape page), "
        "Z0 on the top of the board")


class JobFileError(InputError):
    """The job.json itself is unusable (not a drawing problem)."""


@dataclass
class Problem:
    text: str
    label: str = ""
    code: str = ""          # its canonical finding code (`gcodile.model.findings`); v1/v2 answers do not print it
    op: int | None = None   # the index of the operation it is about, in the job's `operations`
    neutral: str = ""       # the sentence without the Inkscape extension's words, when `text` has them (see below)

    def as_dict(self) -> dict:
        return {"text": self.text, "label": self.label}

    @property
    def v3_text(self) -> str:
        """The sentence for a protocol v3 finding: no host UI (protocol-v3.md "Results and findings"). `text` stays
        today's sentence, menu paths and "page" included, for `gcodile package` and the v2 fields the unchanged
        extension shows; the Inkscape adapter's hint for the code is data (`gcodile/data/hints/inkscape.json`)."""
        return self.neutral or self.text


@dataclass
class Result:
    ok: bool
    errors: list[Problem] = field(default_factory=list)
    warnings: list[Problem] = field(default_factory=list)
    zero_point: str = ZERO
    minutes: float | None = None
    files: dict[str, str] = field(default_factory=dict)
    router: list[dict] | None = None   # version 2: every router file in the order to run it, with its cutter and time
    checker: str = ""   # the checker that judged the files (ADR 0015), e.g. "gcodile-verify 0.1.0"; "" when none ran
    backends: dict[str, str] | None = None   # ADR 0016: the geometry and Voronoi engines the job used
    built: Built | None = field(default=None, repr=False, compare=False)   # for the v3 answer; never printed

    def as_dict(self) -> dict:
        d = {"ok": self.ok, "errors": [p.as_dict() for p in self.errors],
             "warnings": [p.as_dict() for p in self.warnings], "zero_point": self.zero_point,
             "minutes": None if self.minutes is None else round(self.minutes, 1), "files": self.files,
             "checker": self.checker}
        if self.router is not None:
            d["router"] = self.router
        if self.backends is not None:
            d["backends"] = self.backends
        return d


SETTINGS = 1   # the `gcodile settings` command this engine has (the Inkscape Settings window asks for it)


def handshake() -> dict:
    """What this engine reads, for an extension to ask before it writes a newer job.json: the versions, whether
    `package --progress` exists, the `gcodile settings` command's version, and the V-bits of the mill machines'
    cutter libraries (in library order) with the depth each cuts at most."""
    bits: dict[str, dict] = {}
    for mid in machine_ids():
        m = load_machine(mid)
        if m.mill is None:
            continue
        for t in load_tools(m.mill.tools).values():
            if t.type == "vbit" and t.id not in bits:
                with contextlib.suppress(InputError):   # a V-bit this version cannot carve with is not offered
                    bits[t.id] = _vbit(t)
    return {"format": FORMAT, "reads": list(READS), "progress": True, "settings": SETTINGS,
            "vbits": list(bits.values())}


def _vbit(t: Tool) -> dict:
    p = VProfile.from_tool(t)
    return {"id": t.id, "angle": t.angle, "flutes": t.flutes, "tip": t.tip_flat, "diameter": t.diameter,
            "usable_depth": round(p.usable_depth, 3)}


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise JobFileError(f"cannot read {path}: {e}") from e
    if data.get("format") != FORMAT or data.get("version") not in READS:
        raise JobFileError(f"{path} is not a {FORMAT} file of version {' or '.join(map(str, READS))}")
    if data.get("units") != "mm":
        raise JobFileError("units must be mm")
    return data


def to_job(data: dict) -> tuple[Job | None, list[Problem]]:
    """The Job for a job.json, or None and the reasons it cannot be made. Version 3 (the engine's job methods,
    `gcodile.engine.job`) adds a `cutter` per operation and refuses the kinds this engine does not run."""
    st = data["stock"]
    w, h, t = float(st["width"]), float(st["height"]), float(st["thickness"])
    problems: list[Problem] = []
    if w <= 0 or h <= 0:
        return None, [Problem("The page has no size. Set the page size in mm (File > Document Properties).",
                              code="job.stock.size", neutral="The stock has no size: its width and height must be "
                                                             "above 0 mm.")]
    if t <= 0:
        return None, [Problem("Enter the material thickness in mm (measure the board).", code="job.stock.thickness")]
    opts = data.get("options", {})
    v3 = data.get("version") == 3
    job = resolved(Job(name=_name(data.get("name", "router")), machine=data["machine"],
                       stock=Stock(w, h, t), air_frame=bool(opts.get("air_frame"))))
    cutter = data.get("cutter") or ""
    tools: dict[str, Tool] = {}

    def tool_of(cid: str, label: str = "", i: int | None = None) -> Tool | None:
        """The flat cutter `cid` with its preset for the board, or None with the reason added to `problems`."""
        if cid not in tools:
            try:
                tool = job.tool(cid)
                tool.preset(job.preset)
            except KeyError as e:
                problems.append(Problem(str(e).strip("'\""), label, "job.cutter.unknown", i))
                return None
            tools[cid] = tool
        return tools[cid]

    if not v3 or cutter:   # v3: the job's cutter may be left out when every operation names its own
        try:
            tools[cutter] = job.tool(cutter)
            tools[cutter].preset(job.preset)
        except KeyError as e:
            return None, [Problem(str(e).strip("'\""), code="job.cutter.unknown")]
    page = box(0, 0, w, h)
    through = t + OVERCUT
    ops = data.get("operations", [])
    if not ops:
        return None, [Problem("Nothing is set to be machined. Select shapes and use "
                              "Extensions > G-Codile > 1 Set machining for selection.", code="job.empty",
                              neutral="Nothing is set to be machined: the job has no operations.")]

    engrave: list[Trace] = []
    pockets: list[Pocket] = []
    holes: list[Profile] = []
    outs: list[Profile] = []
    carves: list[VCarve] = []
    drills: list = []
    at: dict[int, int] = {}   # id of a cut-out's Profile -> its operation's index
    kinds = KINDS_3 if v3 else KINDS_2 if data.get("version") == 2 else KINDS
    for i, op in enumerate(ops):
        kind, label = op["kind"], op.get("label") or op.get("id", "")
        what = kinds.get(kind)
        if what is None:
            if v3 and (kind in NOT_HERE or kind in opkinds.kinds()):   # a registered kind (a plugin's) not run here
                problems.append(Problem(f"This engine cannot run '{kind}' in a job.", label, "job.op.unsupported", i))
            else:
                problems.append(Problem(f"Unknown machining '{kind}'.", label, "job.op.unknown", i))
            continue
        own = (op.get("cutter") or cutter) if v3 else cutter
        tool = tool_of(own, label, i)
        if tool is None:
            continue
        r = tool.radius
        if kind == "drill":
            drill = _drill(op, label, own, r, t, page, problems, i)
            if drill is not None:
                drills.append(drill)
            continue
        if kind == "vcarve":
            carve = _vcarve(op, label, job, own, page, problems, i)
            if carve is not None:
                carves.append(carve)
            continue
        if kind == "engrave":
            lines = [LineString(ln) for ln in op.get("lines", []) if len(ln) >= 2]
            depth = float(op.get("depth") or 0)
            if not lines:
                problems.append(Problem("This line has no length.", label, "job.line.empty", i))
            elif depth <= 0:
                problems.append(Problem("Engrave needs a depth above 0 mm.", label, "job.depth.missing", i))
            elif depth >= t:
                problems.append(Problem(f"Engrave depth {depth:g} mm is as deep as the material ({t:g} mm) or "
                                        f"deeper. Use Cut out or Cut hole to cut through.", label,
                                        "job.depth.too_deep", i))
            elif not page.covers(unary_union(lines).buffer(r)):
                problems.append(Problem("The line runs off the page, or the cutter would. Keep it at least "
                                        f"{r:g} mm inside the page.", label, "job.region.off_stock", i,
                                        f"The line runs off the stock, or the cutter would. Keep it at least {r:g} "
                                        "mm inside the stock."))
            else:
                engrave.append(Trace(lines, own, depth, label=label))
            continue
        if op.get("open"):
            problems.append(Problem(f"{what} needs a closed shape, but this one is open. Close it "
                                    "(Path > Join or draw it closed), or use Engrave along the line.", label,
                                    "job.region.open", i, f"{what} needs a closed shape, but this one is open. "
                                    "Close it, or engrave along the line instead."))
            continue
        try:   # a ring of fewer than three points (a closed back-and-forth line, a dot) is no shape: refuse it
            shape: Polygon | None = Polygon(op["outer"], op.get("holes", []))
        except (ValueError, TypeError, IndexError):
            shape = None
        if shape is None or not shape.is_valid or shape.area <= 0:
            problems.append(Problem("The shape crosses itself or its parts overlap. Redraw it so the outline "
                                    "never crosses itself (Path > Union can help).", label, "job.region.invalid", i,
                                    "The shape crosses itself or its parts overlap. Redraw it so the outline never "
                                    "crosses itself."))
            continue
        if kind == "pocket":
            depth = float(op.get("depth") or 0)
            if depth <= 0:
                problems.append(Problem("Pocket needs a depth above 0 mm.", label, "job.depth.missing", i))
            elif depth >= t:
                problems.append(Problem(f"Pocket depth {depth:g} mm is as deep as the material ({t:g} mm) or "
                                        f"deeper. Use Cut hole to go through, or make the pocket shallower.", label,
                                        "job.depth.too_deep", i))
            elif not page.covers(shape):
                problems.append(Problem("The pocket lies partly outside the page. Move it onto the page.", label,
                                        "job.region.off_stock", i, "The pocket lies partly outside the stock."))
            elif (p := _narrow(shape, r)):
                problems.append(Problem(p, label, "job.region.narrow", i))
            else:
                pockets.append(Pocket(shape, own, depth, label=label))
            continue
        side = "outside" if kind == "cut_out" else "inside"
        if kind == "cut_out" and not page.covers(shape.buffer(r)):
            problems.append(Problem(f"The cutter would leave the page. Leave at least {r:g} mm between the shape "
                                    "and the page edge (more for clamps), or make the page bigger.", label,
                                    "job.region.off_stock", i, f"The cutter would leave the stock. Leave at least "
                                    f"{r:g} mm between the shape and the stock edge (more for clamps), or make the "
                                    "stock bigger."))
            continue
        if kind == "cut_hole" and not page.covers(shape):
            problems.append(Problem("The hole lies partly outside the page. Move it onto the page.", label,
                                    "job.region.off_stock", i, "The hole lies partly outside the stock."))
            continue
        lane = shape.buffer(r) if side == "outside" else shape.buffer(-r)
        if lane.is_empty or lane.geom_type != "Polygon":
            problems.append(Problem(f"The hole is narrower than the cutter ({tool.diameter:g} mm). Make it "
                                    "bigger or pick a smaller cutter.", label, "job.region.narrow", i))
            continue
        if side == "outside" and (p := _closed_gap(shape, r)):
            problems.append(Problem(p, label, "job.region.gap", i))
            continue
        if side == "inside" and (p := _narrow(shape, r, hole=True)):
            problems.append(Problem(p, label, "job.region.narrow", i))
            continue
        profile = Profile(Polygon(shape.exterior), own, through, side=side,
                          tabs=_tabs(shape) if opts.get("tabs", True) else None, label=label)
        (outs if kind == "cut_out" else holes).append(profile)
        at[id(profile)] = i
        # holes drawn inside a cut-out's own outline are cut as holes too: the cutter cannot reach them otherwise
        for k, ring in enumerate(shape.interiors):
            inner = Polygon(ring)
            if inner.buffer(-r).is_empty:
                problems.append(Problem(f"A hole in this shape is narrower than the cutter ({tool.diameter:g} mm).",
                                        label, "job.region.narrow", i))
            elif kind == "cut_out":
                holes.append(Profile(inner, own, through, side="inside",
                                     tabs=_tabs(inner) if opts.get("tabs", True) else None,
                                     label=f"{label} hole {k + 1}"))
    problems += _too_close(outs, {cid: tl.diameter for cid, tl in tools.items()}, at)
    if problems:
        return None, problems
    # cut free last: the part stays held while it is worked. A V-carving's floor clearing goes into the cutter's
    # file before the cut-outs; each V-bit gets a file of its own after it, the V-bits in library order.
    order = list(job.tools or {})
    carves.sort(key=lambda c: order.index(c.tool))
    job.operations = [*engrave, *drills, *pockets, *carves, *holes, *outs]
    flats = _flat_order(job.operations)
    if carves or len(flats) > 1:
        job.tool_order = (*flats, *dict.fromkeys(c.tool for c in carves))
    job.parts = [op.shape for op in outs]
    job.notes = [f"Through cuts go {OVERCUT:g} mm into the spoilboard."]
    if opts.get("tabs", True) and (outs or holes):
        job.notes.append("Holding tabs keep the parts in the board. Cut them with a knife or saw and sand them flush.")
    return job, []


def _flat_order(ops: list) -> tuple[str, ...]:
    """The flat cutters' files in the order to run them: the cutter whose last operation comes latest runs last, so
    the cut-outs (last of all operations) free the part in the last flat file. One cutter: just that one."""
    last: dict[str, int] = {}
    for n, op in enumerate(ops):
        for cid in op.clearing if isinstance(op, VCarve) else (op.tool,):
            last[cid] = n
    return tuple(sorted(last, key=last.__getitem__))


def _drill(op: dict, label: str, cutter: str, r: float, t: float, page: BaseGeometry, problems: list[Problem],
           i: int) -> object | None:
    """The drilling of a version 3 operation (built by `opkinds`), or None with the reason added to `problems`."""
    points = op.get("points") or []
    through = bool(op.get("through"))
    depth = float(op.get("depth") or 0)
    if not points:
        problems.append(Problem("Drill needs at least one point.", label, "job.region.empty", i))
    elif not through and depth <= 0:
        problems.append(Problem("Drill needs a depth above 0 mm.", label, "job.depth.missing", i))
    elif not through and depth >= t:
        problems.append(Problem(f"Drill depth {depth:g} mm is as deep as the material ({t:g} mm) or deeper. Use "
                                "through to drill through.", label, "job.depth.too_deep", i))
    elif not all(page.covers(Point(p).buffer(r)) for p in points):
        problems.append(Problem(f"A hole runs off the page. Keep every point at least {r:g} mm inside the page.",
                                label, "job.region.off_stock", i,
                                f"A hole runs off the stock. Keep every point at least {r:g} mm inside the stock."))
    else:
        try:
            [drill] = opkinds.build({**op, "label": label}, opkinds.OpInput(cutter, t, overcut=OVERCUT))
        except InputError as e:   # a parameter out of its range (the peck)
            problems.append(Problem(e.finding().text, label, "job.input", i))
            return None
        return drill
    return None


def _vcarve(op: dict, label: str, job: Job, cutter: str, page: BaseGeometry, problems: list[Problem],
            i: int | None = None) -> VCarve | None:
    """The V-carving of a version 2 operation, or None with the reason added to `problems`."""
    t = job.stock.thickness
    if op.get("open"):
        problems.append(Problem("V-carve needs a closed shape, but this one is open. Close it (Path > Join or draw it "
                                "closed), or use Engrave along the line.", label, "job.region.open", i,
                                "V-carve needs a closed shape, but this one is open. Close it, or engrave along the "
                                "line instead."))
        return None
    bit = op.get("bit") or ""
    tool = (job.tools or {}).get(bit)
    if tool is None or tool.type != "vbit":
        problems.append(Problem(f"V-carve needs a V-bit of the cutter library; '{bit}' is none. Set the machining "
                                "again and pick a V-bit.", label, "job.vcarve.bit", i,
                                f"V-carve needs a V-bit of the cutter library; '{bit}' is none."))
        return None
    depth = float(op.get("depth") or 0)
    usable = VProfile.from_tool(tool).usable_depth
    region: BaseGeometry = Polygon()
    for ring in op.get("rings", []):
        if len(ring) < 3:
            continue
        p = Polygon(ring)
        if not p.is_valid:
            region = Polygon([(0, 0), (1, 1), (1, 0), (0, 1)])   # crossing: refused below
            break
        region = region.symmetric_difference(p)
    if depth <= 0:
        problems.append(Problem("V-carve needs a depth above 0 mm.", label, "job.depth.missing", i))
    elif depth >= t:
        problems.append(Problem(f"V-carve depth {depth:g} mm is as deep as the material ({t:g} mm) or deeper. "
                                "Make it shallower.", label, "job.depth.too_deep", i))
    elif depth > usable + 1e-9:
        problems.append(Problem(f"V-carve depth {depth:g} mm is deeper than {bit} cuts ({usable:.2f} mm at most). "
                                "Make it shallower or pick a V-bit that cuts deeper.", label, "job.depth.vbit", i))
    elif not region.is_valid or region.area <= 0:
        problems.append(Problem("The shape crosses itself or has no area. Redraw it so no outline crosses "
                                "itself (Path > Union can help).", label, "job.region.invalid", i,
                                "The shape crosses itself or has no area. Redraw it so no outline crosses itself."))
    elif not page.covers(region):
        problems.append(Problem("The V-carving lies partly outside the page. Move it onto the page.", label,
                                "job.region.off_stock", i, "The V-carving lies partly outside the stock."))
    else:
        clear = bool(op.get("clear", True))
        return VCarve(region, bit, depth, label=label, clearing=(cutter,) if clear else (), clear_floor=clear)
    return None


# every file a packaged build writes for a drawing; removed before a new run, and after a refusal
def outputs(name: str) -> list[str]:
    return [f"{name}.nc", f"{name}.png", f"{name}.svg", f"{name}_milled.png", f"{name}_milled.jpg", "SETUP.md"]


# the router file and picture of each cutter when a job has several: <name>_<n>_<cutter id>.nc and .png
PER_CUTTER = r"_[0-9]+_[A-Za-z0-9-]+\.(nc|png)"


def clear(out: Path, name: str, keep: tuple[str, ...] = ()) -> None:
    """Remove exactly the files this tool writes for `name` in `out` (except `keep`), nothing else."""
    for f in outputs(name):
        if f not in keep:
            (out / f).unlink(missing_ok=True)
    each = re.compile(re.escape(name) + PER_CUTTER)
    for path in out.glob(f"{name}_*") if out.is_dir() else []:
        if each.fullmatch(path.name) and path.name not in keep:
            path.unlink(missing_ok=True)


def reporter(stream=None) -> Progress:
    """Progress as lines on `stream` (stderr): `gcodile-progress {"step": ..., "cutter": ..., "seconds": ...}`."""
    start = time.monotonic()

    def tell(step: str, cutter: str | None) -> None:
        out = stream or sys.stderr
        out.write(PROGRESS + json.dumps({"step": step, "cutter": cutter,
                                         "seconds": round(time.monotonic() - start, 1)}) + "\n")
        out.flush()
    return tell


def package(path: Path, out: Path, progress: Progress | None = None, cancel: CancelToken = NEVER) -> Result:
    """Build the job.json at `path` into `out`. `cancel` (`gcodile.model.cancel`) is passed on to `build_job`;
    once it is set, `Cancelled` is raised and nothing of this job is left in `out`."""
    tell: Progress = progress or (lambda _step, _cutter: None)
    tell("Reading the drawing", None)
    return make(load(path), out, progress, cancel=cancel)


def make(data: dict, out: Path, progress: Progress | None = None, job: Job | None = None,
         cancel: CancelToken = NEVER) -> Result:
    """Build a read job.json into `out`: what `package` does after reading the file, shared with the engine's
    `job.package` (which builds into a staging folder). `job`: the result of `to_job(data)` when the caller has it.
    `progress` is told each step; an exception it raises (the engine's cancel) ends the build there."""
    tell: Progress = progress or (lambda _step, _cutter: None)
    name = _name(data.get("name", "router"))
    clear(out, name)   # nothing of an earlier run may look current next to this one's answer
    if job is None:
        job, problems = to_job(data)
        if job is None:
            return Result(False, errors=problems)
    v2 = data.get("version") in (2, 3)   # version 3 answers with the router list and checks the holding, as 2
    carved = [op.label for op in job.operations if isinstance(op, VCarve)]
    try:
        built = build_job(job, out, view3d=False, progress=progress, cancel=cancel)
    except InputError as e:   # a toolpath that cannot be made (the operation's label is in the message)
        clear(out, name)
        code = e.code if e.code != InputError.code else "build.toolpath"
        return Result(False, errors=[_labelled(e.finding().text, carved, code)])
    except Cancelled:   # protocol v3: a cancel leaves nothing of this job
        clear(out, name)
        raise
    res = Result(True, minutes=built.minutes, checker=checker_names(o.checker for o in built.outputs), built=built)
    if carved:   # ADR 0016: which engines drew the V-carving
        res.backends = medial.backends()
    for o in built.outputs:
        for f in o.findings:
            if f.level == "ERROR":
                res.errors.append(_labelled(f.text, carved, f.code or "build.toolpath"))
            elif f.level == "WARNING":
                res.warnings.append(_labelled(f.text, carved, f.code or "build.toolpath"))
    for f in built.milled.findings if built.milled else []:
        (res.errors if f.level == "ERROR" else res.warnings if f.level == "WARNING" else []).append(
            _labelled(f.text, carved, f.code or "build.milled"))
    if v2 and (held := held_by_tabs(data, built)):
        res.warnings.append(Problem(held, code="build.hold.tabs"))
    for f in settings.findings(job.machine.id, [o.tool.id for o in built.outputs]):
        if f.level == "WARNING":   # a preset raised above the shipped library, in the local settings
            res.warnings.append(Problem(f.text, code=f.code or "job.settings.raised"))
    res.ok = not res.errors
    pictures = [f"{name}_milled.png", f"{name}.png"]
    if v2:
        res.router = [{"nc": str(o.nc), "cutter": o.tool.id, "minutes": round(o.minutes, 1),
                       "preview": str(o.preview) if o.preview else ""} for o in built.outputs]
    if not res.ok:
        # nothing that failed a check is left to run by mistake; this run's pictures show what went wrong
        keep = (*pictures, f"{name}_milled.jpg", *(Path(r["preview"]).name for r in res.router or [] if r["preview"]))
        clear(out, name, keep=keep)
        if res.router is not None:
            res.router = [{**r, "nc": ""} for r in res.router]
    else:
        tell("Writing the setup sheet", None)
        res.files["nc"] = str(built.outputs[0].nc)
        one = len(built.outputs) == 1 and (data.get("version") == 1 or (data.get("version") == 3 and not carved))
        sheet = setup_sheet(data, built, res) if one else setup_sheets(data, built, res)
        (out / "SETUP.md").write_text(sheet, encoding="utf-8")
        res.files["setup"] = str(out / "SETUP.md")
    if (out / pictures[0]).exists():
        res.files["milled"] = str(out / pictures[0])
    if (out / pictures[1]).exists():
        res.files["preview"] = str(out / pictures[1])
    return res


def setup_sheet(data: dict, built: Built, res: Result) -> str:
    """The setup sheet of a packaged file: self-contained, it names nothing outside the output folder."""
    job, [o] = built.job, built.outputs
    st, mill = job.stock, job.machine.as_mill()
    by_hand = mill.spindle_control != "gcode"
    rows = [f"| {op.get('label') or op.get('id')} | {KINDS_3.get(op['kind'], op['kind'])} | "
            + (f"{op['depth']:g} mm" if _to_depth(op) else f"through ({st.thickness + OVERCUT:g} mm)")
            + " |" for op in data["operations"]]
    lines = [
        f"# Setup sheet: {job.name}",
        "",
        "_Made by the G-Codile Inkscape extension. Change the drawing and make the router file again; do not edit "
        "this file._",
        "",
        "**Status:** all checks passed",
        "",
        f"**Machine:** {job.machine.title}",
        *engine_lines(res.backends),
        *(["", f"**Checked by:** `{res.checker}`"] if res.checker else []),
        "",
        "## Board",
        f"- **{st.size_x:g} x {st.size_y:g} mm** (the Inkscape page), thickness **{st.thickness:g} mm**: measure it. "
        "If it differs, make the file again with the measured thickness.",
        "- Clamp it outside the cutter paths (see the pictures).",
        "",
        "## Zero point",
        f"- {ZERO[0].upper()}{ZERO[1:]}. Touch Z off on the top of the board with a sheet of paper.",
        "",
        "## Cutter",
        f"- **{o.tool.id}**: flat, {o.tool.diameter:g} mm, {o.tool.flutes} flutes",
        f"- Spindle: **{o.rpm} rpm**" + (" (**set it by hand** and switch the spindle on before you start)"
                                         if by_hand else " (set by the file)"),
        "",
        "## What the file does",
        "| Shape | Machining | Depth |",
        "|---|---|---|",
        *rows,
        "",
        f"- File: `{o.nc.name}`, about **{res.minutes:.1f} minutes** (an estimate)",
        f"- `{job.name}_milled.png`: the simulated board after the file (top view). Blue: your drawing's lines, red: "
        "where no cutter reaches.",
        f"- `{job.name}.png`: the cutter's path from above (left) and the simulated result (right).",
        "",
    ]
    if job.air_frame:
        lines += [
            "## Air frame",
            "- The file first moves around the outer bound of its cuts **3 mm above the board** (nothing is cut), "
            "then waits **3 s** before the job starts. "
            + ("The spindle turns during the frame if you switched it on." if by_hand else
               "The spindle starts after the frame."),
            "- Watch that the frame stays on the board and clear of the clamps. If not: **press stop** during the "
            "frame or the 3 s wait.",
            "",
        ]
    if res.warnings:
        lines += ["## Look at these before you start", *[f"- {p.text}" for p in res.warnings], ""]
    lines += [
        "## At the machine",
        "1. Clamp the board, put in the cutter named above.",
        "2. Set the zero point as above.",
        "3. Run the file and stay at the machine.",
    ]
    if job.notes:
        lines += ["", "## Notes", *[f"- {t}" for t in job.notes]]
    return "\n".join(lines) + "\n"


REZERO = "Re-zero Z on an untouched part of this board's original top, never on a pocket or carved floor."


def engine_lines(backends: dict[str, str] | None) -> list[str]:
    """The setup sheet's line naming the geometry and Voronoi engines (ADR 0016), empty when none were used."""
    if not backends:
        return []
    return ["", f"**Engines:** geometry {backends['geometry']}, Voronoi {backends['voronoi']}"]


def cutter_text(t: Tool) -> str:
    """The cutter in words, for the setup sheet."""
    if t.type == "vbit":
        return (f"V-bit, {t.angle:g} degrees, {t.flutes} flute{'s' if t.flutes != 1 else ''}, flat tip {t.tip_flat:g} mm"
                + (f". **VERIFY:** {t.verify}" if t.verify else ""))
    return f"flat, {t.diameter:g} mm, {t.flutes} flutes"


def held_by_tabs(data: dict, built: Built) -> str:
    """A sentence when a V-bit file runs after the cut-outs: the part then hangs on its tabs (or on nothing)."""
    files = [o.tool for o in built.outputs]
    later = [t.id for t in files[1:] if t.type == "vbit"]
    cut = any(op["kind"] == "cut_out" for op in data["operations"])
    if not (cut and later and files[0].type != "vbit"):
        return ""
    if data.get("options", {}).get("tabs", True):
        return (f"The cut-outs are cut in file 1, before the V-bit ({', '.join(later)}): while the V-bit carves, the "
                "part is held only by its holding tabs. Check that it sits firm after file 1, and do not knock it "
                "while you change the cutter.")
    return (f"The cut-outs are cut in file 1, before the V-bit ({', '.join(later)}), and holding tabs are off: the "
            "part is loose while the V-bit carves. Hold it down (double-sided tape under the part) before you run "
            "the V-bit's file, or switch holding tabs on.")


def setup_sheets(data: dict, built: Built, res: Result) -> str:
    """The setup sheet of a job with V-carving (version 2) or several cutters: the files in the order to run them,
    the cutter change before each one and where Z is zeroed again. Self-contained, like `setup_sheet`."""
    job, outs = built.job, built.outputs
    st, mill = job.stock, job.machine.as_mill()
    by_hand = mill.spindle_control != "gcode"

    def depth(op: dict) -> str:
        if _to_depth(op):
            return f"{op['depth']:g} mm"
        if op["kind"] == "vcarve":
            return (f"up to {op['depth']:g} mm with {op['bit']}, deeper where wider; "
                    + ("floor cleared with the flat cutter" if op.get("clear", True) else "no floor clearing"))
        return f"through ({st.thickness + OVERCUT:g} mm)"

    rows = [f"| {op.get('label') or op.get('id')} | {KINDS_3.get(op['kind'], op['kind'])} | {depth(op)} |"
            for op in data["operations"]]
    lines = [
        f"# Setup sheet: {job.name}",
        "",
        "_Made by the G-Codile Inkscape extension. Change the drawing and make the router files again; do not edit "
        "these files._",
        "",
        "**Status:** all checks passed",
        "",
        f"**Machine:** {job.machine.title}",
        *engine_lines(res.backends),
        *(["", f"**Checked by:** `{res.checker}`"] if res.checker else []),
        "",
        "## Board",
        f"- **{st.size_x:g} x {st.size_y:g} mm** (the Inkscape page), thickness **{st.thickness:g} mm**: measure it. "
        "If it differs, make the files again with the measured thickness.",
        "- Clamp it outside the cutter paths (see the pictures).",
        "",
        "## Zero point",
        f"- {ZERO[0].upper()}{ZERO[1:]}. Touch Z off on the top of the board with a sheet of paper.",
        *([f"- After every cutter change: {REZERO} Keep X and Y."] if len(outs) > 1 else []),
        "",
        "## Cutters",
        *[f"- **{o.tool.id}**: {cutter_text(o.tool)}" for o in outs],
        "",
        "## What the files do",
        "| Shape | Machining | Depth |",
        "|---|---|---|",
        *rows,
        "",
        f"## Files, in this order (about **{res.minutes:.1f} minutes** together, an estimate)",
    ]
    for n, o in enumerate(outs, 1):
        spin = (f"set **{o.rpm} rpm** by hand and switch the spindle on" if by_hand else f"{o.rpm} rpm, set by the file")
        if n > 1:
            lines.append(f"{n}. **Cutter change:** put in **{o.tool.id}**. {REZERO} Keep X and Y.")
            lines.append(f"   Run `{o.nc.name}` with **{o.tool.id}** ({spin}): about **{o.minutes:.1f} min**.")
        else:
            lines.append(f"{n}. Put in **{o.tool.id}**, set the zero point. Run `{o.nc.name}` ({spin}): about "
                         f"**{o.minutes:.1f} min**.")
    lines += [
        "",
        f"- `{job.name}_milled.png`: the simulated board after all files (top view). Blue: your drawing's lines, red: "
        "where no cutter reaches.",
        *([f"- `{o.preview.name}`: the path of file {n} from above (left) and the board after it (right)."
           for n, o in enumerate(outs, 1) if o.preview]),
        "",
    ]
    if job.air_frame:
        lines += [
            "## Air frame",
            "- Every file first moves around the outer bound of its cuts **3 mm above the board** (nothing is cut), "
            "then waits **3 s** before it starts. "
            + ("The spindle turns during the frame if you switched it on." if by_hand else
               "The spindle starts after the frame."),
            "- Watch that the frame stays on the board and clear of the clamps. If not: **press stop** during the "
            "frame or the 3 s wait.",
            "",
        ]
    if (held := held_by_tabs(data, built)):
        lines += ["## Holding during the V-bit", f"- {held}", ""]
    if (look := [f"- {p.label + ': ' if p.label else ''}{p.text}" for p in res.warnings if p.text != held]):
        lines += ["## Look at these before you start", *look, ""]
    lines += [
        "## At the machine",
        "1. Clamp the board, put in the first cutter named above.",
        "2. Set the zero point as above.",
        "3. Run the files and stay at the machine. One file per cutter, in the order of their numbers.",
        *([f"4. {REZERO}"] if len(outs) > 1 else []),
    ]
    if job.notes:
        lines += ["", "## Notes", *[f"- {t}" for t in job.notes]]
    return "\n".join(lines) + "\n"


def _to_depth(op: dict) -> bool:
    """Whether the operation goes to its own depth (else: through the board)."""
    return op["kind"] in ("pocket", "engrave") or (op["kind"] == "drill" and not op.get("through"))


def _labelled(text: str, labels: list[str], code: str = "") -> Problem:
    """A finding as a Problem, with the V-carving it names (its text starts with '<label>: ') as its label."""
    for label in sorted(labels, key=len, reverse=True):
        if text.startswith(f"{label}: "):
            return Problem(text.removeprefix(f"{label}: "), label, code)
    return Problem(text, code=code)


def _name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-") or "router"


def _tabs(shape: Polygon) -> Tabs:
    """About one tab per 60 mm of outline, 2 to 6."""
    return Tabs(count=max(2, min(6, round(shape.exterior.length / 60))), width=TAB.width, height=TAB.height)


def _narrow(shape: Polygon, r: float, hole: bool = False) -> str:
    """A sentence when part of the area is narrower than the cutter (it would stay uncut), else ''."""
    reach = shape.buffer(-r).buffer(r)
    if reach.is_empty:
        return (f"The {'hole' if hole else 'pocket'} is narrower than the cutter ({2 * r:g} mm). Make it wider "
                "or pick a smaller cutter.")
    if _uncut(shape.difference(reach), r):
        return (f"Part of the {'hole' if hole else 'pocket'} is narrower than the cutter ({2 * r:g} mm) and would "
                "stay uncut. Make it wider or pick a smaller cutter.")
    return ""


def _closed_gap(shape: Polygon, r: float) -> str:
    closed = Polygon(shape.exterior).buffer(r).buffer(-r)
    if _uncut(closed.difference(Polygon(shape.exterior)), r):
        return (f"A notch or gap in the outline is narrower than the cutter ({2 * r:g} mm): the cutter cannot "
                "get in. Make it wider or pick a smaller cutter.")
    return ""


def _uncut(left: BaseGeometry, r: float) -> bool:
    """Whether the material the cutter cannot reach is more than sharp corners leave: wider than the cutter's
    radius somewhere, or larger than 3 r^2 (a long narrow slot). Sharp V tips, like the heart's notch, pass."""
    parts = [g for g in getattr(left, "geoms", [left]) if g.area > 1e-6]
    return any(not g.buffer(-0.5 * r).is_empty or g.area > 3 * r * r for g in parts)


def _too_close(outs: list[Profile], diameter: dict[str, float], at: dict[int, int]) -> list[Problem]:
    found = []
    for i, a in enumerate(outs):
        for b in outs[i + 1:]:
            gap = a.shape.distance(b.shape)
            d = max(diameter[a.tool], diameter[b.tool])
            if gap < d:
                found.append(Problem(f"Only {gap:.1f} mm between '{a.label}' and '{b.label}': the cutter "
                                     f"({d:g} mm) needs more. Move them further apart.", a.label,
                                     "job.region.too_close", at.get(id(a))))
    return found


def main(job_file: Path, out: Path, progress: bool = False) -> int:
    try:
        res = package(job_file, out, reporter() if progress else None)
    except InputError as e:   # an unusable job.json, or input no toolpath can be made of
        res = Result(False, errors=[Problem(e.finding().text)])
    print(json.dumps(res.as_dict(), indent=1))
    return 0 if res.ok else 1
