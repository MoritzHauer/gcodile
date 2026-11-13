"""Grbl post-processor: Toolpaths -> G-code text (ASCII only, mm, absolute)."""
from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from .gcode import MAX_LINE
from .toolpath import Toolpath

if TYPE_CHECKING:
    from .job import Job


def _num(v: float, places: int = 3) -> str:
    s = f"{v:.{places}f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _short(line: str) -> list[str]:
    """A comment longer than MAX_LINE wrapped at word boundaries onto several comment lines, each in its own
    parentheses (a single longer word is split). Parentheses inside a comment would end it early: brackets
    instead. Other lines as they are."""
    if not (line.startswith("(") and line.endswith(")")):
        return [line]
    text = line[1:-1].replace("(", "[").replace(")", "]")
    if len(text) + 2 <= MAX_LINE:
        return [f"({text})"]
    return [f"({part})" for part in textwrap.wrap(text, MAX_LINE - 2, break_on_hyphens=False)]


FRAME_Z = 3.0     # mm above the stock top: the air frame cuts nothing
FRAME_WAIT = 3    # s after the air frame, to press stop before the job starts


def air_frame(toolpaths: list[Toolpath], safe_z: float, spindle_by_gcode: bool = False) -> list[str]:
    """One pass around the XY bounding rectangle of the cutting moves (tool centre), FRAME_Z above the stock,
    then back to safe Z and a FRAME_WAIT s pause. Empty when nothing is cut. With G-code spindle control the
    spindle starts after the frame; switched by hand, it may already run during it."""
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
    x0, y0, x1, y1 = _num(min(xs)), _num(min(ys)), _num(max(xs)), _num(max(ys))
    spindle = ("spindle off (it starts after the frame)" if spindle_by_gcode else
               "the spindle runs if it was switched on, the tip stays above the stock")
    return [
        f"(AIR FRAME: one pass around the outer bound of this file's cuts, {_num(FRAME_Z)} mm above the stock, "
        f"{spindle}.)",
        f"(Watch that it stays on the stock and clear of the clamps. If not: press STOP now, the job starts "
        f"{FRAME_WAIT} s after the frame.)",
        f"G0 X{x0} Y{y0}",
        f"G0 Z{_num(FRAME_Z)}",
        f"G1 X{x1} F{_num(feed)}",
        f"G1 Y{y1}",
        f"G1 X{x0}",
        f"G1 Y{y0}",
        f"G0 Z{_num(safe_z)}",
        f"G4 P{FRAME_WAIT}",
        "(AIR FRAME done: the job starts)",
    ]


def to_gcode(job: Job, toolpaths: list[Toolpath], precision: int = 3) -> str:
    """`precision` = decimals of X, Y and Z (3 = 1 um; the V-inlay pair writes 5)."""
    tool_ids = {tp.tool_id for tp in toolpaths}
    if len(tool_ids) != 1:
        raise ValueError("one G-code file per tool (tool changes are manual)")
    tool = job.tool(toolpaths[0].tool_id)
    st, mill, rpm = job.stock, job.machine.as_mill(), toolpaths[0].rpm
    by_gcode = mill.spindle_control == "gcode"
    lines = [
        f"(Job: {job.name})",
        f"(Material: {st.material}, {_num(st.size_x)} x {_num(st.size_y)} x {_num(st.thickness)} mm)",
        f"(Tool: {tool.id}, D={_num(tool.diameter)} mm)",
        f"(Spindle: {rpm} rpm, set by G-code)" if by_gcode else f"(Switch spindle on BY HAND: {rpm} rpm)",
        f"(Zero: X0 Y0 = {st.zero}, Z0 = stock top)",
        "G21 G90 G17 G94",
        # the tool may still sit on Z0 after zeroing: lift straight up before any XY move
        f"G0 Z{_num(mill.safe_z)}",
    ]
    state: dict[str, float | None] = {"X": None, "Y": None, "Z": mill.safe_z, "F": None}
    frame = air_frame(toolpaths, mill.safe_z, by_gcode) if job.air_frame else []
    if frame:
        lines += frame
        state.update(X=None, Y=None, F=None)  # the next move names every axis and its feed again
    if by_gcode:
        lines += [f"M3 S{rpm}", "G4 P3"]  # spin up before the first cut
    for tp in toolpaths:
        lines.append(f"({tp.label})")
        for m in tp.moves:
            g = 0 if m.rapid else 1
            words = []
            for axis, v in (("X", m.x), ("Y", m.y), ("Z", m.z)):
                last = state[axis]
                if last is None or abs(last - v) > 0.5 * 10.0 ** -precision:
                    words.append(f"{axis}{_num(v, precision)}")
                    state[axis] = v
            if not words:
                continue
            if m.feed is not None and state["F"] != m.feed:
                words.append(f"F{_num(m.feed)}")
                state["F"] = m.feed
            lines.append(f"G{g} " + " ".join(words))
    lines += ["G0 X0 Y0", *(["M5"] if by_gcode else []), "M2", ""]
    return "\n".join(part for line in lines for part in _short(line))
