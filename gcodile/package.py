"""Make a router file from a plain `job.json`, as written by the Inkscape extension (`inkscape/`).

The file holds only plain data (outlines in mm, depths, ids), no gcodile types, so the engine behind it
can be swapped. Format, version 1:

    {"format": "gcodile-job", "version": 1, "units": "mm", "name": "sign",
     "stock": {"width": 200, "height": 120, "thickness": 8},
     "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
     "options": {"tabs": true, "air_frame": false},
     "operations": [{"kind": "cut_out" | "cut_hole" | "pocket" | "engrave", "depth": 3 (pocket, engrave),
                     "id": "path12", "label": "Outline", "open": false,
                     "outer": [[x, y], ...], "holes": [[[x, y], ...], ...],  (cut_out, cut_hole, pocket)
                     "lines": [[[x, y], ...], ...]}]}                        (engrave)

X0 Y0 is the front-left stock corner, Y points to the back, Z0 is the stock top. Problems with the drawing
are refused with a plain sentence naming the object; nothing is repaired silently.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import Stock
from .job import Built, Job, build_job
from .ops import Pocket, Profile, Tabs, Trace
from .problems import InputError

FORMAT, VERSION = "gcodile-job", 1
OVERCUT = 0.8          # mm into the spoilboard on through cuts (CLAUDE.md: slightly too deep beats not through)
TAB = Tabs(count=4, width=6.0, height=1.5)
KINDS = {"cut_out": "Cut out", "cut_hole": "Cut hole", "pocket": "Pocket", "engrave": "Engrave along the line"}
ZERO = ("X0 Y0 on the front-left corner of the board (the bottom-left corner of the Inkscape page), "
        "Z0 on the top of the board")


class JobFileError(InputError):
    """The job.json itself is unusable (not a drawing problem)."""


@dataclass
class Problem:
    text: str
    label: str = ""

    def as_dict(self) -> dict:
        return {"text": self.text, "label": self.label}


@dataclass
class Result:
    ok: bool
    errors: list[Problem] = field(default_factory=list)
    warnings: list[Problem] = field(default_factory=list)
    zero_point: str = ZERO
    minutes: float | None = None
    files: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": [p.as_dict() for p in self.errors],
                "warnings": [p.as_dict() for p in self.warnings], "zero_point": self.zero_point,
                "minutes": None if self.minutes is None else round(self.minutes, 1), "files": self.files}


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise JobFileError(f"cannot read {path}: {e}") from e
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        raise JobFileError(f"{path} is not a {FORMAT} file of version {VERSION}")
    if data.get("units") != "mm":
        raise JobFileError("units must be mm")
    return data


def to_job(data: dict) -> tuple[Job | None, list[Problem]]:
    """The Job for a job.json, or None and the reasons it cannot be made."""
    st = data["stock"]
    w, h, t = float(st["width"]), float(st["height"]), float(st["thickness"])
    problems: list[Problem] = []
    if w <= 0 or h <= 0:
        return None, [Problem("The page has no size. Set the page size in mm (File > Document Properties).")]
    if t <= 0:
        return None, [Problem("Enter the material thickness in mm (measure the board).")]
    opts = data.get("options", {})
    job = Job(name=_name(data.get("name", "router")), machine=data["machine"],
              stock=Stock(w, h, t), air_frame=bool(opts.get("air_frame")))
    cutter = data["cutter"]
    try:
        tool = job.tool(cutter)
        tool.preset(job.stock.preset)
    except KeyError as e:
        return None, [Problem(str(e).strip("'\""))]
    r = tool.radius
    page = box(0, 0, w, h)
    through = t + OVERCUT
    ops = data.get("operations", [])
    if not ops:
        return None, [Problem("Nothing is set to be machined. Select shapes and use "
                              "Extensions > G-Codile > 1 Set machining for selection.")]

    engrave: list[Trace] = []
    pockets: list[Pocket] = []
    holes: list[Profile] = []
    outs: list[Profile] = []
    for op in ops:
        kind, label = op["kind"], op.get("label") or op.get("id", "")
        what = KINDS.get(kind)
        if what is None:
            problems.append(Problem(f"Unknown machining '{kind}'.", label))
            continue
        if kind == "engrave":
            lines = [LineString(ln) for ln in op.get("lines", []) if len(ln) >= 2]
            depth = float(op.get("depth") or 0)
            if not lines:
                problems.append(Problem("This line has no length.", label))
            elif depth <= 0:
                problems.append(Problem("Engrave needs a depth above 0 mm.", label))
            elif depth >= t:
                problems.append(Problem(f"Engrave depth {depth:g} mm is as deep as the material ({t:g} mm) or "
                                        f"deeper. Use Cut out or Cut hole to cut through.", label))
            elif not page.covers(unary_union(lines).buffer(r)):
                problems.append(Problem("The line runs off the page, or the cutter would. Keep it at least "
                                        f"{r:g} mm inside the page.", label))
            else:
                engrave.append(Trace(lines, cutter, depth, label=label))
            continue
        if op.get("open"):
            problems.append(Problem(f"{what} needs a closed shape, but this one is open. Close it "
                                    "(Path > Join or draw it closed), or use Engrave along the line.", label))
            continue
        shape = Polygon(op["outer"], op.get("holes", []))
        if not shape.is_valid or shape.area <= 0:
            problems.append(Problem("The shape crosses itself or its parts overlap. Redraw it so the outline "
                                    "never crosses itself (Path > Union can help).", label))
            continue
        if kind == "pocket":
            depth = float(op.get("depth") or 0)
            if depth <= 0:
                problems.append(Problem("Pocket needs a depth above 0 mm.", label))
            elif depth >= t:
                problems.append(Problem(f"Pocket depth {depth:g} mm is as deep as the material ({t:g} mm) or "
                                        f"deeper. Use Cut hole to go through, or make the pocket shallower.", label))
            elif not page.covers(shape):
                problems.append(Problem("The pocket lies partly outside the page. Move it onto the page.", label))
            elif (p := _narrow(shape, r)):
                problems.append(Problem(p, label))
            else:
                pockets.append(Pocket(shape, cutter, depth, label=label))
            continue
        side = "outside" if kind == "cut_out" else "inside"
        if kind == "cut_out" and not page.covers(shape.buffer(r)):
            problems.append(Problem(f"The cutter would leave the page. Leave at least {r:g} mm between the shape "
                                    "and the page edge (more for clamps), or make the page bigger.", label))
            continue
        if kind == "cut_hole" and not page.covers(shape):
            problems.append(Problem("The hole lies partly outside the page. Move it onto the page.", label))
            continue
        lane = shape.buffer(r) if side == "outside" else shape.buffer(-r)
        if lane.is_empty or lane.geom_type != "Polygon":
            problems.append(Problem(f"The hole is narrower than the cutter ({tool.diameter:g} mm). Make it "
                                    "bigger or pick a smaller cutter.", label))
            continue
        if side == "outside" and (p := _closed_gap(shape, r)):
            problems.append(Problem(p, label))
            continue
        if side == "inside" and (p := _narrow(shape, r, hole=True)):
            problems.append(Problem(p, label))
            continue
        profile = Profile(Polygon(shape.exterior), cutter, through, side=side,
                          tabs=_tabs(shape) if opts.get("tabs", True) else None, label=label)
        (outs if kind == "cut_out" else holes).append(profile)
        # holes drawn inside a cut-out's own outline are cut as holes too: the cutter cannot reach them otherwise
        for i, ring in enumerate(shape.interiors):
            inner = Polygon(ring)
            if inner.buffer(-r).is_empty:
                problems.append(Problem(f"A hole in this shape is narrower than the cutter ({tool.diameter:g} mm).",
                                        label))
            elif kind == "cut_out":
                holes.append(Profile(inner, cutter, through, side="inside",
                                     tabs=_tabs(inner) if opts.get("tabs", True) else None,
                                     label=f"{label} hole {i + 1}"))
    problems += _too_close(outs, tool.diameter)
    if problems:
        return None, problems
    job.operations = [*engrave, *pockets, *holes, *outs]   # cut free last: the part stays held while it is worked
    job.parts = [op.shape for op in outs]
    job.notes = [f"Through cuts go {OVERCUT:g} mm into the spoilboard."]
    if opts.get("tabs", True) and (outs or holes):
        job.notes.append("Holding tabs keep the parts in the board. Cut them with a knife or saw and sand them flush.")
    return job, []


# every file a packaged build writes for a drawing; removed before a new run, and after a refusal
def outputs(name: str) -> list[str]:
    return [f"{name}.nc", f"{name}.png", f"{name}.svg", f"{name}_milled.png", f"{name}_milled.jpg", "SETUP.md"]


def clear(out: Path, name: str, keep: tuple[str, ...] = ()) -> None:
    """Remove exactly the files this tool writes for `name` in `out` (except `keep`), nothing else."""
    for f in outputs(name):
        if f not in keep:
            (out / f).unlink(missing_ok=True)


def package(path: Path, out: Path) -> Result:
    data = load(path)
    name = _name(data.get("name", "router"))
    clear(out, name)   # nothing of an earlier run may look current next to this one's answer
    job, problems = to_job(data)
    if job is None:
        return Result(False, errors=problems)
    try:
        built = build_job(job, out, view3d=False)
    except InputError as e:   # a toolpath that cannot be made (the operation's label is in the message)
        clear(out, name)
        return Result(False, errors=[Problem(e.finding().text)])
    res = Result(True, minutes=built.minutes)
    for o in built.outputs:
        for f in o.findings:
            if f.level == "ERROR":
                res.errors.append(Problem(f.text))
            elif f.level == "WARNING":
                res.warnings.append(Problem(f.text))
    for f in built.milled.findings if built.milled else []:
        (res.errors if f.level == "ERROR" else res.warnings if f.level == "WARNING" else []).append(Problem(f.text))
    res.ok = not res.errors
    pictures = [f"{name}_milled.png", f"{name}.png"]
    if not res.ok:
        # nothing that failed a check is left to run by mistake; this run's pictures show what went wrong
        clear(out, name, keep=(*pictures, f"{name}_milled.jpg"))
    else:
        res.files["nc"] = str(built.outputs[0].nc)
        (out / "SETUP.md").write_text(setup_sheet(data, built, res), encoding="utf-8")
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
    rows = [f"| {op.get('label') or op.get('id')} | {KINDS.get(op['kind'], op['kind'])} | "
            + (f"{op['depth']:g} mm" if op['kind'] in ('pocket', 'engrave') else f"through ({st.thickness + OVERCUT:g} mm)")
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


def _too_close(outs: list[Profile], d: float) -> list[Problem]:
    found = []
    for i, a in enumerate(outs):
        for b in outs[i + 1:]:
            gap = a.shape.distance(b.shape)
            if gap < d:
                found.append(Problem(f"Only {gap:.1f} mm between '{a.label}' and '{b.label}': the cutter "
                                     f"({d:g} mm) needs more. Move them further apart.", a.label))
    return found


def main(job_file: Path, out: Path) -> int:
    try:
        res = package(job_file, out)
    except InputError as e:   # an unusable job.json, or input no toolpath can be made of
        res = Result(False, errors=[Problem(e.finding().text)])
    print(json.dumps(res.as_dict(), indent=1))
    return 0 if res.ok else 1
