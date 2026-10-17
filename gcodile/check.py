"""Safety checks on parsed G-code against machine, stock and tool data.

Levels: ERROR = do not run this file, WARNING = look at it, INFO = facts.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import sim
from .config import Machine, Preset, Stock, Tool
from .gcode import Program


@dataclass
class Finding:
    level: str  # "ERROR" | "WARNING" | "INFO"
    text: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.text}"


def estimate_minutes(prog: Program, machine: Machine) -> float:
    m = machine.mill
    total = 0.0
    for s in prog.segments:
        d = float(np.linalg.norm(np.subtract(s.end, s.start)))
        total += d / (m.rapid_feed if s.rapid else (s.feed or m.max_feed))
    return total


def check(prog: Program, machine: Machine, stock: Stock, tool: Tool | None = None,
          preset: Preset | None = None) -> list[Finding]:
    if machine.mill is None:
        raise ValueError(f"{machine.id} is not a mill; laser checks are not implemented yet")
    m = machine.mill
    f: list[Finding] = []
    err = lambda t: f.append(Finding("ERROR", t))
    warn = lambda t: f.append(Finding("WARNING", t))
    info = lambda t: f.append(Finding("INFO", t))

    for p in prog.problems:
        err(p)
    if "G21" not in prog.seen:
        err("G21 (millimetres) missing")
    if "G20" in prog.seen:
        err("G20 (inches) in program")
    if "G91" in prog.seen:
        err("G91 (incremental coordinates) in program - checks and simulation not reliable")
    if not prog.segments:
        err("no moves found")
        return f

    r = tool.radius if tool else 0.0
    cut = [s for s in prog.segments if not s.rapid]
    pts = prog.points()
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    info(f"Extents X {lo[0]:.1f}..{hi[0]:.1f}  Y {lo[1]:.1f}..{hi[1]:.1f}  Z {lo[2]:.2f}..{hi[2]:.2f} mm")

    # Machine limits
    wx, wy, *_ = machine.work_area
    if hi[0] - lo[0] + 2 * r > wx or hi[1] - lo[1] + 2 * r > wy:
        err(f"job is larger than the work area ({wx:g} x {wy:g} mm)")
    cx, cy, cz = m.clamp_area
    if stock.size_x > cx or stock.size_y > cy or stock.thickness > cz:
        err(f"stock {stock.size_x:g} x {stock.size_y:g} x {stock.thickness:g} mm does not fit "
            f"the clamping area {cx:g} x {cy:g} x {cz:g} mm")

    # Depth
    floor = -stock.thickness - m.max_spoilboard_cut
    if lo[2] < floor - 1e-6:
        err(f"cuts {-(lo[2] + stock.thickness):.2f} mm into the spoilboard "
            f"(allowed {m.max_spoilboard_cut} mm)")
    if tool and -lo[2] > tool.flute_length:
        err(f"depth {-lo[2]:.1f} mm > flute length {tool.flute_length} mm of {tool.id}")
    if lo[2] > -stock.thickness + 1e-6:
        info(f"not cut through: deepest point {lo[2]:.2f} mm, stock {stock.thickness} mm")

    # Rapids must never touch material
    # (a straight vertical retract out of the cut is fine)
    for s in prog.segments:
        if not s.rapid:
            continue
        moves_xy = abs(s.start[0] - s.end[0]) + abs(s.start[1] - s.end[1]) > 1e-6
        if (moves_xy and min(s.start[2], s.end[2]) < 0.5) or (s.end[2] < s.start[2] and s.end[2] < 0.5):
            err(f"line {s.line}: rapid move (G0) in or just above the material")
            break

    # Cutting outside the stock -> clamps, screws, tape
    in_material = [s for s in cut if min(s.start[2], s.end[2]) < 0]
    if in_material:
        xy = np.array([p for s in in_material for p in (s.start[:2], s.end[:2])])
        over = max(-xy[:, 0].min(), -xy[:, 1].min(),
                   xy[:, 0].max() - stock.size_x, xy[:, 1].max() - stock.size_y)
        if over > r + 1e-6:
            err(f"tool leaves the stock by {over - r:.1f} mm (check zero point / stock size)")
        elif over > 1e-6:
            warn("toolpath reaches the stock edge")

    # Feeds
    feeds = [s.feed for s in cut]
    if any(v is None for v in feeds):
        err("G1 without feed rate (F)")
    feeds = [v for v in feeds if v]
    if feeds:
        info(f"Feeds {min(feeds):.0f}..{max(feeds):.0f} mm/min")
        if max(feeds) > m.max_feed:
            err(f"feed {max(feeds):.0f} mm/min > machine limit {m.max_feed:.0f}")
        elif preset and max(feeds) > preset.feed * 1.001:
            warn(f"feed {max(feeds):.0f} mm/min above the recommended {preset.feed:.0f}")
    if preset:
        plunges = [s.feed for s in cut if s.feed and s.end[2] < s.start[2] - 1e-6
                   and np.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) < 1e-6
                   and s.end[2] < 0]
        if plunges and max(plunges) > preset.plunge * 1.001:
            warn(f"plunging at {max(plunges):.0f} mm/min (recommended {preset.plunge:.0f})")

    # Depth per pass, measured by carving the stock: what each move really meets
    if preset and tool and tool.type in ("flat", "ball") and cut:
        doc, line = sim.max_depth_of_cut(prog, stock, tool)
        if doc > preset.stepdown + 0.01:
            warn(f"line {line}: cuts {doc:.2f} mm deep in one pass (recommended max {preset.stepdown:g} mm)")
        else:
            info(f"Deepest cut per pass {doc:.2f} mm (recommended max {preset.stepdown:g} mm)")
    lo_rpm, hi_rpm = m.spindle_rpm
    for s in set(prog.spindle):
        if not lo_rpm <= s <= hi_rpm:
            err(f"spindle speed S{s:.0f} outside {lo_rpm}..{hi_rpm} rpm")
    if m.spindle_control == "gcode" and not prog.spindle:
        warn("spindle is G-code controlled but the program sets no speed (S)")

    # End
    if pts[-1][2] < m.safe_z - 1e-6:
        warn(f"program does not end at safe height (Z={pts[-1][2]:.2f})")

    info(f"Estimated run time {estimate_minutes(prog, machine):.1f} min (ignores acceleration)")
    return f
