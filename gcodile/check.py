"""Safety checks on parsed G-code against machine, stock and tool data.

Levels: ERROR = do not run this file, WARNING = look at it, INFO = facts.
"""
from __future__ import annotations

import math

import numpy as np

from . import heightmap, sweep
from .dialect import load_dialect
from .gcode import Program
from .model.types import Machine, Preset, StockData, Tool
from .model.vprofile import vbit_usable_depth
from .problems import Finding, InputError

__all__ = ["ENGAGE_CELL", "ENGAGE_TOL", "MIN_FLOOR", "XY_TOL", "check", "estimate_minutes", "vbit_engagement"]

XY_TOL = 0.001   # mm: X or Y below -XY_TOL is below the zero
MIN_FLOOR = 0.5  # mm: a pocket floor thinner than this breaks through when the sheet is a little thinner


def estimate_minutes(prog: Program, machine: Machine) -> float:
    """Run time in minutes (ESTIMATE). With `acceleration` in the profile it plans the moves like
    Grbl does: corner speeds from the junction deviation, then trapezoidal speed profiles with
    full look-ahead. Without it, distance / feed. Spindle spin-up and dwells are not counted."""
    m = machine.as_mill()
    segs = [s for s in prog.segments if s.start != s.end]
    if not segs:
        return 0.0
    d = np.array([np.subtract(s.end, s.start) for s in segs], dtype=float)
    length = np.linalg.norm(d, axis=1)
    u = d / length[:, None]
    rate_xyz = np.array([m.rapid_feed, m.rapid_feed, m.rapid_feed_z or m.rapid_feed]) / 60.0  # mm/s per axis
    feed = np.array([m.rapid_feed if s.rapid else (s.feed or m.max_feed) for s in segs]) / 60.0
    with np.errstate(divide="ignore"):
        vmax = np.minimum(feed, np.min(rate_xyz / np.abs(u), axis=1))  # rapids: no axis beyond its own rate
    if not m.acceleration:
        return float(np.sum(length / vmax)) / 60.0
    acc_xyz = np.array([m.acceleration, m.acceleration, m.z_acceleration or m.acceleration])
    with np.errstate(divide="ignore"):
        acc = np.min(acc_xyz / np.abs(u), axis=1)
    # highest speed through the corner between segment i-1 and i (Grbl's junction deviation model)
    v_junction = np.zeros(len(segs) + 1)  # v_junction[i]: speed entering segment i; ends at rest
    cos_t = -np.sum(u[1:] * u[:-1], axis=1)
    sin_half = np.sqrt(np.clip(0.5 * (1 - cos_t), 0, 1))
    with np.errstate(divide="ignore", invalid="ignore"):
        v2 = np.where(sin_half > 0.999999, np.inf,
                      np.minimum(acc[1:], acc[:-1]) * (m.junction_deviation or 0.01) * sin_half / (1 - sin_half))
    v_junction[1:-1] = np.sqrt(np.minimum(v2, np.minimum(vmax[1:], vmax[:-1]) ** 2))
    v_junction[1:-1][cos_t > 0.999999] = 0.0  # full reversal: stop
    for i in range(len(segs) - 1, -1, -1):    # backward: able to brake in time
        v_junction[i] = min(v_junction[i], np.sqrt(v_junction[i + 1] ** 2 + 2 * acc[i] * length[i]))
    for i in range(len(segs)):                # forward: able to speed up in time
        v_junction[i + 1] = min(v_junction[i + 1], np.sqrt(v_junction[i] ** 2 + 2 * acc[i] * length[i]))
    v0, v1 = v_junction[:-1], v_junction[1:]
    d_acc = (vmax ** 2 - v0 ** 2) / (2 * acc)
    d_dec = (vmax ** 2 - v1 ** 2) / (2 * acc)
    cruise = d_acc + d_dec <= length
    peak = np.where(cruise, vmax, np.sqrt(np.clip((2 * acc * length + v0 ** 2 + v1 ** 2) / 2, 0, None)))
    t = (peak - v0) / acc + (peak - v1) / acc + np.where(cruise, (length - d_acc - d_dec) / vmax, 0.0)
    return float(np.sum(t)) / 60.0


ENGAGE_CELL = 0.1     # mm: grid of the V-bit engagement check (exact heights at its points)
ENGAGE_TOL = 0.02     # mm above the stepdown that still counts as one stepdown


def vbit_engagement(prog: Program, stock: StockData, tool: Tool, limit: float,
                    before: list[tuple[Program, Tool]] | None = None) -> tuple[float, int]:
    """The most material (mm, vertically) a V-bit file removes at once and the G-code line of that move.
    The stock is what the files in `before` really left: a depth that was only planned gives no credit."""
    c = sweep.cuts(prog, tool)
    if not len(c):
        return 0.0, 0
    reach = float(np.max(c.r - np.minimum(c.a[:, 2], c.b[:, 2]) / c.inv_t)) + ENGAGE_CELL
    lo = np.minimum(c.a[:, :2].min(axis=0), c.b[:, :2].min(axis=0)) - reach
    hi = np.maximum(c.a[:, :2].max(axis=0), c.b[:, :2].max(axis=0)) + reach
    cell = max(ENGAGE_CELL, math.sqrt(float(np.prod(hi - lo)) / 6e6))
    nx, ny = (math.ceil(v / cell) for v in (hi - lo))
    xs = lo[0] + (np.arange(nx) + 0.5) * cell
    ys = lo[1] + (np.arange(ny) + 0.5) * cell
    sx0, sy0, sx1, sy1 = stock.bounds
    inside = ((xs[None, :] >= sx0) & (xs[None, :] <= sx1) & (ys[:, None] >= sy0) & (ys[:, None] <= sy1))
    h = np.where(inside, 0.0, -1e9)   # nothing to cut beside the stock
    earlier = [sweep.cuts(p, t) for p, t in before or []]
    if any(len(e) for e in earlier):
        h = np.minimum(h, sweep.surface(sweep.join(earlier), lo[0], lo[1], cell, nx, ny))
    worst, line, _ = sweep.engagement(c, h, lo[0], lo[1], cell, limit)
    return worst, line


def check(prog: Program, machine: Machine, stock: StockData, tool: Tool | None = None,
          preset: Preset | None = None, strict_inlay: bool = False,
          before: list[tuple[Program, Tool]] | None = None, faced: float = 0.0,
          rpm: int | None = None) -> list[Finding]:
    """`strict_inlay` is for the files of a V-inlay pair, which only fit when cut exactly as planned: feed,
    plunge and depth per pass above the cutter's values and cuts at the stock edge are errors, not warnings.
    `before` = the files run earlier on the same stock (their cuts count for the V-bit's depth per pass).
    `faced` = mm the file itself first faces off the whole stock top: the cutting length a deeper cut needs
    counts from there."""
    if machine.mill is None:
        raise InputError(f"{machine.id} is not a mill; laser checks are not implemented yet")
    m = machine.mill
    f: list[Finding] = []
    err = lambda t, c: f.append(Finding("ERROR", t, c))
    warn = lambda t, c: f.append(Finding("ERROR" if strict_inlay else "WARNING", t, c))
    advise = lambda t, c: f.append(Finding("WARNING", t, c))
    info = lambda t, c: f.append(Finding("INFO", t, c))

    for p in prog.problems:
        f.append(Finding("ERROR", p, "check.gcode.unchecked"))
    if not m.arcs and prog.seen & {"G2", "G3"}:
        err(f"arcs (G2/G3) in the file, but the profile of {machine.id} does not say that its controller runs "
            f"them (arcs = true)", "check.gcode.arcs_unsupported")
    d = load_dialect(m.dialect)
    long = next(((no, n) for no, n in enumerate(prog.lengths, 1) if n > d.format.max_line), None)
    if long:
        err(f"line {long[0]} is {long[1]} characters long (limit {d.format.max_line}). Senders such as CNCjs only "
            f"send a line once it fits in the receive buffer of the controller ({d.title}): a long line can stall "
            f"the job without an error message", "check.gcode.line_too_long")
    if "G21" not in prog.seen:
        err("G21 (millimetres) missing", "check.gcode.missing_g21")
    if "G20" in prog.seen:
        err("G20 (inches) in program", "check.gcode.inches_g20")
    if "G91" in prog.seen:
        err("G91 (incremental coordinates) in program - checks and simulation not reliable",
            "check.gcode.incremental_g91")
    if not prog.segments:
        err("no moves found", "check.gcode.no_moves")
        return f

    r = tool.radius if tool else 0.0
    cut = [s for s in prog.segments if not s.rapid]
    pts = prog.points()
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    info(f"Extents X {lo[0]:.1f}..{hi[0]:.1f}  Y {lo[1]:.1f}..{hi[1]:.1f}  Z {lo[2]:.2f}..{hi[2]:.2f} mm",
         "check.info.extents")

    # Below X0 or Y0: X0 Y0 must be the front-left corner of everything the cutter touches
    below = [(s.line, s.end) for s in prog.segments if s.end[0] < -XY_TOL or s.end[1] < -XY_TOL]
    if pts[0][0] < -XY_TOL or pts[0][1] < -XY_TOL:
        below.insert(0, (prog.segments[0].line, pts[0]))
    if below:
        err(f"moves go below X0 or Y0 (smallest X {lo[0]:.3f}, Y {lo[1]:.3f} mm), first on line {below[0][0]}. "
            f"With GRBL soft limits on, a zero near the machine's front-left limit stops the job with an alarm "
            f"before it moves: X0 Y0 must be the front-left corner of the cut (where the cutter reaches furthest "
            f"left and front)", "check.bounds.below_zero")

    # Machine limits
    wx, wy, *_ = machine.work_area
    if hi[0] - lo[0] + 2 * r > wx or hi[1] - lo[1] + 2 * r > wy:
        err(f"job is larger than the work area ({wx:g} x {wy:g} mm)", "check.bounds.work_area")
    cx, cy, cz = m.clamp_area
    if stock.size_x > cx or stock.size_y > cy or stock.thickness > cz:
        err(f"stock {stock.size_x:g} x {stock.size_y:g} x {stock.thickness:g} mm does not fit "
            f"the clamping area {cx:g} x {cy:g} x {cz:g} mm", "check.bounds.clamp_area")

    # Depth
    floor = -stock.thickness - m.max_spoilboard_cut
    if lo[2] < floor - 1e-6:
        err(f"cuts {-(lo[2] + stock.thickness):.2f} mm into the spoilboard "
            f"(allowed {m.max_spoilboard_cut} mm)", "check.depth.spoilboard")
    if tool and -lo[2] - faced > tool.flute_length:
        err(f"depth {-lo[2] - faced:.1f} mm > flute length {tool.flute_length} mm of {tool.id}",
            "check.depth.flute_length")
    elif tool and tool.type == "vbit" and tool.angle and -lo[2] > vbit_usable_depth(tool) + 1e-9:
        err(f"depth {-lo[2]:.2f} mm is deeper than {tool.id} cuts ({vbit_usable_depth(tool):.2f} mm with its "
            f"cutting diameter {tool.diameter:g} mm and tip {tool.tip_flat:g} mm)", "check.depth.vbit_usable")
    if lo[2] > -stock.thickness + 1e-6:
        info(f"not cut through: deepest point {lo[2]:.2f} mm, stock {stock.thickness} mm", "check.info.not_through")

    # Rapids must never touch material
    # (a straight vertical retract out of the cut is fine)
    for s in prog.segments:
        if not s.rapid:
            continue
        moves_xy = abs(s.start[0] - s.end[0]) + abs(s.start[1] - s.end[1]) > 1e-6
        if (moves_xy and min(s.start[2], s.end[2]) < 0.5) or (s.end[2] < s.start[2] and s.end[2] < 0.5):
            err(f"line {s.line}: rapid move (G0) in or just above the material", "check.rapid.in_material")
            break

    # Cutting outside the stock -> clamps, screws, tape
    in_material = [s for s in cut if min(s.start[2], s.end[2]) < 0]
    if in_material:
        xy = np.array([p for s in in_material for p in (s.start[:2], s.end[:2])])
        sx0, sy0, sx1, sy1 = stock.bounds
        over = max(sx0 - xy[:, 0].min(), sy0 - xy[:, 1].min(),
                   xy[:, 0].max() - sx1, xy[:, 1].max() - sy1)
        if over > r + 1e-6:
            err(f"tool leaves the stock by {over - r:.1f} mm (check zero point / stock size)",
                "check.bounds.outside_stock")
        elif over > 1e-6:
            warn("toolpath reaches the stock edge", "check.bounds.stock_edge")

    # Feeds
    if any(s.feed is None for s in cut):
        err("G1 without feed rate (F)", "check.feed.missing")
    feeds = [s.feed for s in cut if s.feed]
    if feeds:
        info(f"Feeds {min(feeds):.0f}..{max(feeds):.0f} mm/min", "check.info.feeds")
        if max(feeds) > m.max_feed:
            err(f"feed {max(feeds):.0f} mm/min > machine limit {m.max_feed:.0f}", "check.feed.above_machine")
        elif preset and max(feeds) > preset.feed * 1.001:
            warn(f"feed {max(feeds):.0f} mm/min above the recommended {preset.feed:.0f}", "check.feed.above_preset")
    if preset:
        plunges = [s.feed for s in cut if s.feed and s.end[2] < s.start[2] - 1e-6
                   and np.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) < 1e-6
                   and s.end[2] < 0]
        if plunges and max(plunges) > preset.plunge * 1.001:
            warn(f"plunging at {max(plunges):.0f} mm/min (recommended {preset.plunge:.0f})",
                 "check.plunge.above_preset")

    # Depth per pass, measured by carving the stock: what each move really meets
    if preset and tool and tool.type == "vbit" and tool.angle and cut:
        doc, line = vbit_engagement(prog, stock, tool, preset.stepdown + ENGAGE_TOL, before)
        if doc > preset.stepdown + ENGAGE_TOL:
            f.append(Finding("ERROR" if strict_inlay else "WARNING",
                             f"line {line}: the V-bit removes {doc:.2f} mm at once (max {preset.stepdown:g} mm)",
                             "check.cut.too_deep", doc))
        else:
            info(f"Deepest V-bit cut per pass {doc:.2f} mm (max {preset.stepdown:g} mm)",
                 "check.info.vbit_cut_depth")
    if preset and tool and tool.type in ("flat", "ball") and cut:
        (doc, line), heights, (x0, x1, y0, _) = heightmap.depth_and_surface(prog, stock, tool)
        if doc > preset.stepdown + 0.01:
            f.append(Finding("ERROR" if strict_inlay else "WARNING",
                             f"line {line}: cuts {doc:.2f} mm deep in one pass (recommended max "
                             f"{preset.stepdown:g} mm)", "check.cut.too_deep", doc))
        else:
            info(f"Deepest cut per pass {doc:.2f} mm (recommended max {preset.stepdown:g} mm)",
                 "check.info.cut_depth")
        # Floors left under pockets and grooves: too thin, and they break through on a thinner sheet.
        # Only areas count: the slopes where a cut climbs onto a holding tab are one cell wide.
        left = heights + stock.thickness
        thin = np.pad((left > 0.02) & (left < MIN_FLOOR), 1)
        thin = thin[1:-1, 1:-1] & thin[:-2, 1:-1] & thin[2:, 1:-1] & thin[1:-1, :-2] & thin[1:-1, 2:]
        res = (x1 - x0) / heights.shape[1]
        if thin.sum() * res * res > 1.0:
            iy, ix = np.unravel_index(np.argmin(np.where(thin, left, np.inf)), left.shape)
            advise(f"pocket floor only {left[iy, ix]:.2f} mm thick over {thin.sum() * res * res:.0f} mm² "
                   f"(near X {x0 + ix * res:.1f} Y {y0 + iy * res:.1f}): it breaks through if the sheet is "
                   f"thinner than {stock.thickness:g} mm", "check.floor.too_thin")
    lo_rpm, hi_rpm = m.spindle_rpm
    for s_rpm in set(prog.spindle):
        if not lo_rpm <= s_rpm <= hi_rpm:
            err(f"spindle speed S{s_rpm:.0f} outside {lo_rpm}..{hi_rpm} rpm", "check.spindle.out_of_range")
    if rpm is not None and (m.spindle_control == "manual" or not prog.spindle) and not lo_rpm <= rpm <= hi_rpm:
        err(f"{rpm} rpm outside the spindle range {lo_rpm}..{hi_rpm}", "check.spindle.out_of_range")
    if m.spindle_control == "gcode" and not prog.spindle:
        advise("spindle is G-code controlled but the program sets no speed (S)", "check.spindle.missing")

    # End
    if pts[-1][2] < m.safe_z - 1e-6:
        warn(f"program does not end at safe height (Z={pts[-1][2]:.2f})", "check.end.below_safe_z")

    info(f"Estimated run time {estimate_minutes(prog, machine):.1f} min (ESTIMATE"
         + (", with acceleration)" if m.acceleration else ", ignores acceleration)"), "check.info.runtime")
    return f
