"""Post-processor: Toolpaths -> G-code text (ASCII only, mm, absolute) in the machine's controller dialect.

The words that tell one controller from another (preamble, postamble, end word, dwell, spindle commands, comment
style, default decimals, line limit, whether arcs can be written) come from the dialect file the machine profile
names (`mill.dialect`, `gcodile/dialect.py`, ADR 0013). What the writer decides stays here: the tolerances, the
arc fit, the air frame and the number format.

With the optional native extension installed, `to_gcode` runs the same writer in Rust (`gcodile-post`, kernel
`post`, ADR 0014); `GCODILE_NATIVE=0` or `GCODILE_NATIVE_DISABLE=post` keeps it in Python. With arcs off both write
the same bytes; with arcs on the fitted path and the checker's verdict are the same (ADR 0013).
"""
from __future__ import annotations

import functools
import math
import textwrap
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from . import _native
from .dialect import Dialect, load_dialect, parse_dialect_toml
from .problems import InputError
from .toolpath import Move, Toolpath

if TYPE_CHECKING:
    from .job import Job
    from .model.types import Tool

_GRBL = load_dialect("grbl")


def _num(v: float, places: int = 3) -> str:
    s = f"{v:.{places}f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _short(line: str, d: Dialect = _GRBL) -> list[str]:
    """A comment longer than the dialect's line limit wrapped at word boundaries onto several comment lines, each
    its own comment (a single longer word is split). Lines are built with parenthesised comments; a dialect with
    `comment = "semicolon"` gets `; text` instead. Parentheses inside a comment would end it early: brackets
    instead. Other lines as they are."""
    if not (line.startswith("(") and line.endswith(")")):
        return [line]
    text = line[1:-1].replace("(", "[").replace(")", "]")
    if d.format.comment == "semicolon":
        if len(text) + 2 <= d.format.max_line:
            return [f"; {text}"]
        return [f"; {part}" for part in textwrap.wrap(text, d.format.max_line - 2, break_on_hyphens=False)]
    if len(text) + 2 <= d.format.max_line:
        return [f"({text})"]
    return [f"({part})" for part in textwrap.wrap(text, d.format.max_line - 2, break_on_hyphens=False)]


def _dwell(d: Dialect, seconds: float) -> str:
    """The dialect's dwell word for `seconds`, in its unit (`G4 P3` on Grbl, `G4 P3000` with unit = "ms")."""
    return d.dwell.word.replace("{t}", _num(d.dwell.seconds(seconds), d.format.decimals))


FRAME_Z = 3.0     # mm above the stock top: the air frame cuts nothing
FRAME_WAIT = 3    # s after the air frame, to press stop before the job starts


def air_frame(toolpaths: list[Toolpath], safe_z: float, spindle_by_gcode: bool = False,
              dialect: Dialect = _GRBL) -> list[str]:
    """One pass around the XY bounding rectangle of the cutting moves (tool centre), FRAME_Z above the stock,
    then back to safe Z and a FRAME_WAIT s pause. Empty when nothing is cut. With G-code spindle control the
    spindle starts after the frame; switched by hand, it may already run during it."""
    places = dialect.format.decimals
    xs: list[float] = []
    ys: list[float] = []
    feed = first = None
    pos: tuple[float, float] | None = None
    for tp in toolpaths:
        for m in tp.moves:
            if not m.rapid:
                xs.append(m.x)
                ys.append(m.y)
                if pos is not None:
                    xs.append(pos[0])
                    ys.append(pos[1])
                    if feed is None and abs(m.x - pos[0]) + abs(m.y - pos[1]) > 5e-4:
                        feed = m.feed  # the first cut along the stock, not a plunge
                first = first or m.feed
            pos = (m.x, m.y)
    feed = feed or first
    if not xs or feed is None:
        return []
    x0, y0 = _num(min(xs), places), _num(min(ys), places)
    x1, y1 = _num(max(xs), places), _num(max(ys), places)
    spindle = ("spindle off (it starts after the frame)" if spindle_by_gcode else
               "the spindle runs if it was switched on, the tip stays above the stock")
    return [
        f"(AIR FRAME: one pass around the outer bound of this file's cuts, {_num(FRAME_Z, places)} mm above the "
        f"stock, {spindle}.)",
        f"(Watch that it stays on the stock and clear of the clamps. If not: press STOP now, the job starts "
        f"{FRAME_WAIT} s after the frame.)",
        f"G0 X{x0} Y{y0}",
        f"G0 Z{_num(FRAME_Z, places)}",
        f"G1 X{x1} F{_num(feed, places)}",
        f"G1 Y{y1}",
        f"G1 X{x0}",
        f"G1 Y{y0}",
        f"G0 Z{_num(safe_z, places)}",
        _dwell(dialect, FRAME_WAIT),
        "(AIR FRAME done: the job starts)",
    ]


ARC_TOL = 0.002              # mm: an arc stays this close to the moves it replaces (Grbl's own $12 default)
ARC_MAX_SWEEP = math.pi / 2  # one arc turns at most a quarter circle
ARC_MIN_MOVES = 3            # an arc replaces at least this many moves
ARC_MAX_R = 1000.0           # mm: flatter runs stay lines
ARC_RADIUS_MISMATCH = 0.002  # mm: start and end radius as written may differ this much (Grbl refuses > 0.005)
ARC_MIN_CHORD = 0.01         # mm between start and end as written: one that ends where it starts is a full circle


@dataclass(frozen=True)
class Arc:
    """A G2/G3 that replaces `moves` (cutting moves at one feed): it ends where the last of them ends, around
    the centre (cx, cy), clockwise or not, with Z linear along it."""
    moves: tuple[Move, ...]
    cx: float
    cy: float
    clockwise: bool

    @property
    def end(self) -> Move:
        return self.moves[-1]


def _arc_through(pts: np.ndarray, tol: float = ARC_TOL) -> tuple[float, float, bool] | None:
    """The arc that follows the polyline `pts` (k + 1 points, x y z) within `tol`, or None. Every point lies
    within the tolerance of the circle, every move's chord bulges from it by little enough that the two add up
    to at most `tol`, the points turn one way round the centre by at most ARC_MAX_SWEEP, and Z changes linearly
    with the angle (within `tol`). Returns (centre x, centre y, clockwise)."""
    a, m, b = pts[0, :2], pts[len(pts) // 2, :2], pts[-1, :2]
    # the circle through the first, middle and last point
    ab, am = b - a, m - a
    den = 2 * (ab[0] * am[1] - ab[1] * am[0])
    if abs(den) < 1e-12:
        return None
    sb, sm = ab @ ab, am @ am
    cx = a[0] + (am[1] * sb - ab[1] * sm) / den
    cy = a[1] + (ab[0] * sm - am[0] * sb) / den
    rel = pts[:, :2] - (cx, cy)
    dist = np.hypot(rel[:, 0], rel[:, 1])
    r = float(dist[0])
    if r > ARC_MAX_R:
        return None
    radial = float(np.max(np.abs(dist - r)))
    if radial > tol:
        return None
    ang = np.arctan2(rel[:, 1], rel[:, 0])
    step = (np.diff(ang) + np.pi) % (2 * np.pi) - np.pi
    clockwise = den > 0  # the middle point lies right of the chord on an arc that turns left
    turn = -step if clockwise else step
    if np.any(turn <= 1e-9) or turn.sum() > ARC_MAX_SWEEP:
        return None
    half = np.hypot(np.diff(pts[:, 0]), np.diff(pts[:, 1])) / 2
    bulge = float(np.max(r - np.sqrt(np.maximum(r * r - half * half, 0.0))))
    if radial + bulge > tol:
        return None
    along = np.concatenate([[0.0], np.cumsum(turn)]) / turn.sum()
    if np.max(np.abs(pts[0, 2] + (pts[-1, 2] - pts[0, 2]) * along - pts[:, 2])) > tol:
        return None
    return float(cx), float(cy), bool(clockwise)


def fit_arcs(start: Move | None, moves: list[Move], tol: float = ARC_TOL) -> list[Move | Arc]:
    """`moves` with runs of at least ARC_MIN_MOVES cutting moves at one feed that lie on an arc (`_arc_through`)
    replaced by that arc. `start` = where the tool is before the first move (None: unknown)."""
    out: list[Move | Arc] = []
    pts = np.array([(m.x, m.y, m.z) for m in ([start] if start else []) + moves], dtype=float).reshape(-1, 3)
    off = 1 if start else 0  # pts[i + off] is where moves[i] ends; pts[i + off - 1] where it starts
    # moves[i:run[i]] all cut at the feed of moves[i]
    run = list(range(1, len(moves) + 1))
    for k in range(len(moves) - 2, -1, -1):
        if moves[k].feed is not None and moves[k + 1].feed == moves[k].feed:
            run[k] = run[k + 1]
    i = 0
    while i < len(moves):
        # an arc needs cutting moves at one feed and a known point before moves[i]
        j = run[i]
        if moves[i].feed is None or i + off == 0 or j - i < ARC_MIN_MOVES:
            out.append(moves[i])
            i += 1
            continue
        fits = lambda n, i=i: _arc_through(pts[i + off - 1:i + off + n], tol)
        best = fits(ARC_MIN_MOVES)
        if best is None:
            out.append(moves[i])
            i += 1
            continue
        # grow the run while it fits: doubling, then halving the step between the last fit and the first miss
        good, bad = ARC_MIN_MOVES, None
        while bad is None:
            n = min(2 * good, j - i)
            if n == good:
                break
            got = fits(n)
            if got is None:
                bad = n
            else:
                good, best = n, got
        while bad is not None and bad - good > 1:
            n = (good + bad) // 2
            got = fits(n)
            if got is None:
                bad = n
            else:
                good, best = n, got
        out.append(Arc(tuple(moves[i:i + good]), *best))
        i += good
    return out


def _arc_words(arc: Arc, state: dict[str, float | None], precision: int, decimals: int = 3) -> str | None:
    """The G2/G3 line of `arc` from where the machine is (`state`, updated), or None when it does not hold as
    written: the start unknown, start and end too close (ARC_MIN_CHORD), their radii apart by more than
    ARC_RADIUS_MISMATCH once rounded, or the turn not the fitted one."""
    x0, y0 = state["X"], state["Y"]
    if x0 is None or y0 is None or state["Z"] is None:
        return None
    rd = lambda v: float(_num(v, precision))
    x0, y0, e = rd(x0), rd(y0), arc.end
    ex, ey, i, j = rd(e.x), rd(e.y), rd(arc.cx - x0), rd(arc.cy - y0)
    if math.hypot(ex - x0, ey - y0) < ARC_MIN_CHORD:
        return None
    if abs(math.hypot(i, j) - math.hypot(ex - x0 - i, ey - y0 - j)) > ARC_RADIUS_MISMATCH:
        return None
    # the turn as written: the same way round and no further than the fit
    sweep = math.atan2(-i * (ey - y0 - j) + j * (ex - x0 - i), -i * (ex - x0 - i) - j * (ey - y0 - j))
    if (sweep >= 0) == arc.clockwise or abs(sweep) > ARC_MAX_SWEEP + 1e-6:
        return None
    words = [f"G{2 if arc.clockwise else 3}", f"X{_num(e.x, precision)}", f"Y{_num(e.y, precision)}"]
    state["X"], state["Y"] = e.x, e.y
    if abs(state["Z"] - e.z) > 0.5 * 10.0 ** -precision:
        words.append(f"Z{_num(e.z, precision)}")
        state["Z"] = e.z
    words += [f"I{_num(i, precision)}", f"J{_num(j, precision)}"]
    if e.feed is not None and state["F"] != e.feed:
        words.append(f"F{_num(e.feed, decimals)}")
        state["F"] = e.feed
    return " ".join(words)


def to_gcode(job: Job, toolpaths: list[Toolpath], precision: int | None = None, arcs: bool | None = None) -> str:
    """`precision` = decimals of X, Y and Z (default: the dialect's `decimals`, 3 = 1 um on Grbl; the V-inlay pair
    writes 5). `arcs` (default: the job's `arcs`) writes runs of short cutting moves that lie on an arc as G2/G3
    (`fit_arcs`); only for a machine whose profile says its controller runs them and whose dialect can write
    them. The controller's words come from the dialect the profile names (`mill.dialect`)."""
    arcs = job.arcs if arcs is None else arcs
    tool_ids = {tp.tool_id for tp in toolpaths}
    if len(tool_ids) != 1:
        raise ValueError("one G-code file per tool (tool changes are manual)")
    tool = job.tool(toolpaths[0].tool_id)
    st, mill, rpm = job.stock, job.machine.as_mill(), toolpaths[0].rpm
    d = load_dialect(mill.dialect)
    native = _native.kernel("post") if _native_fits(d, rpm, precision) else None
    if native is not None:
        try:
            return str(native(
                job_name=job.name, machine_id=job.machine.id, material=st.material,
                size=(st.size_x, st.size_y, st.thickness), zero=st.zero, tool_id=tool.id,
                tool_diameter=tool.diameter, rpm=rpm, safe_z=mill.safe_z,
                spindle_by_gcode=mill.spindle_control == "gcode", machine_arcs=bool(mill.arcs),
                air_frame=bool(job.air_frame), toolpaths=[(tp.label, tp.moves) for tp in toolpaths],
                dialect_toml=d.source, precision=precision, arcs=bool(arcs)))
        except ValueError as e:  # what the Rust writer refuses: the same message as in `_to_gcode`
            raise InputError(str(e)) from None
    return _to_gcode(job, toolpaths, tool, d, precision, bool(arcs))


@functools.lru_cache(maxsize=8)
def _from_source(source: str) -> Dialect:
    return parse_dialect_toml(source)


def _native_fits(d: Dialect, rpm: object, precision: object) -> bool:
    """Whether the native writer (kernel `post`, crate `gcodile-post`) writes what `_to_gcode` would: it reads
    the dialect from its TOML text (a `Dialect` built or changed by hand has none, or a stale one), the rpm as a
    64-bit integer and at most 100 decimals; anything else stays in Python."""
    if not d.source:
        return False
    if not isinstance(rpm, int) or isinstance(rpm, bool) or not -(2 ** 63) <= rpm < 2 ** 63:
        return False
    if precision is not None and (not isinstance(precision, int) or isinstance(precision, bool)
                                  or not -(2 ** 63) <= precision <= 100):
        return False
    try:
        return _from_source(d.source) == d
    except InputError:
        return False


def _to_gcode(job: Job, toolpaths: list[Toolpath], tool: Tool, d: Dialect, precision: int | None,
              arcs: bool) -> str:
    """`to_gcode` in Python: the reference the native writer matches byte for byte with arcs off."""
    st, mill, rpm = job.stock, job.machine.as_mill(), toolpaths[0].rpm
    places = d.format.decimals
    precision = places if precision is None else precision
    if precision < 1:
        raise InputError(f"G-code precision: {precision} decimals, at least 1 are needed")
    by_gcode = mill.spindle_control == "gcode"
    if arcs and not mill.arcs:
        raise InputError(f"arc output: the profile of {job.machine.id} does not say that its controller runs "
                         f"G2/G3 (arcs = true)")
    if arcs and not d.arcs.expressible:
        raise InputError(f"arc output: the dialect {d.id} of {job.machine.id} cannot write G2/G3 "
                         f"(arcs.expressible = false)")
    lines = [
        f"(Job: {job.name})",
        f"(Material: {st.material}, {_num(st.size_x, places)} x {_num(st.size_y, places)} x "
        f"{_num(st.thickness, places)} mm)",
        f"(Tool: {tool.id}, D={_num(tool.diameter, places)} mm)",
        f"(Spindle: {rpm} rpm, set by G-code)" if by_gcode else f"(Switch spindle on BY HAND: {rpm} rpm)",
        f"(Zero: X0 Y0 = {st.zero}, Z0 = stock top)",
        *d.program.preamble,
        # the tool may still sit on Z0 after zeroing: lift straight up before any XY move
        f"G0 Z{_num(mill.safe_z, places)}",
    ]
    state: dict[str, float | None] = {"X": None, "Y": None, "Z": mill.safe_z, "F": None}
    frame = air_frame(toolpaths, mill.safe_z, by_gcode, d) if job.air_frame else []
    if frame:
        lines += frame
        state.update(X=None, Y=None, F=None)  # the next move names every axis and its feed again
    if by_gcode:
        # spin up before the first cut (no dwell at all for a controller that waits by itself: spin_up_s = 0)
        lines.append(d.spindle.on.replace("{rpm}", f"{rpm}"))
        if d.spindle.spin_up_s > 0:
            lines.append(_dwell(d, d.spindle.spin_up_s))
    half = 0.5 * 10.0 ** -precision
    last: Move | None = None
    for tp in toolpaths:
        lines.append(f"({tp.label})")
        for m in fit_arcs(last, tp.moves) if arcs else tp.moves:
            if isinstance(m, Arc):
                arc = _arc_words(m, state, precision, places)
                if arc is not None:
                    lines.append(arc)
                    last = m.end
                    continue
                todo = list(m.moves)  # the arc does not hold once written: its moves as lines
            else:
                todo = [m]
            for mv in todo:
                last = mv
                g = 0 if mv.rapid else 1
                words = []
                for axis, v in (("X", mv.x), ("Y", mv.y), ("Z", mv.z)):
                    prev = state[axis]
                    if prev is None or abs(prev - v) > half:
                        words.append(f"{axis}{_num(v, precision)}")
                        state[axis] = v
                if not words:
                    continue
                if mv.feed is not None and state["F"] != mv.feed:
                    words.append(f"F{_num(mv.feed, places)}")
                    state["F"] = mv.feed
                lines.append(f"G{g} " + " ".join(words))
    lines += [*d.program.postamble, *([d.spindle.off] if by_gcode else []), d.program.end, ""]
    out = [part for line in lines for part in _short(line, d)]
    # comments are wrapped to the limit; a longer command line would overrun the controller's buffer
    for no, line in enumerate(out, 1):
        if len(line) > d.format.max_line:
            raise InputError(f"G-code line {no} is {len(line)} characters long, the {d.id} dialect allows "
                             f"{d.format.max_line}: '{line[:40]}'")
    return "\n".join(out)
