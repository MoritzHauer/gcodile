"""Safety checks on parsed G-code against machine, stock and tool data.

Levels: ERROR = do not run this file, WARNING = look at it, INFO = facts.

Two checkers judge the same parsed file (ADR 0015): the rules below, and their native twin in the Rust crate
`gcodile-verify` (kernel `check`), which `check` runs when the extension provides it. The rules here stay the oracle:
the parity tests (`tests/test_verify_parity.py`) hold the native findings to them. `active_checker` names the
checker that runs, for the setup sheets.
"""
from __future__ import annotations

import dataclasses
import functools
import json
import math
from collections.abc import Iterable
from importlib import metadata
from typing import Any

import numpy as np

from . import _native, heightmap, sweep
from .dialect import Dialect, load_dialect, parse_dialect_toml
from .gcode import Program, Segment
from .model import cancel as cancels
from .model.cancel import NEVER, CancelToken
from .model.schemas import from_dict, to_dict
from .model.types import Machine, Preset, StockData, Tool
from .model.vprofile import vbit_usable_depth
from .problems import Finding, InputError

__all__ = ["ENGAGE_CELL", "ENGAGE_TOL", "MIN_FLOOR", "XY_TOL", "active_checker", "check", "checked",
           "checker_names", "estimate_minutes", "vbit_engagement"]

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


def _version() -> str:
    try:
        return metadata.version("gcodile")
    except metadata.PackageNotFoundError:
        return "0+unknown"


def _native_name() -> str:
    return f"gcodile-verify {getattr(_native.load(), 'VERIFY_VERSION', None) or _version()}"


def _python_name() -> str:
    return f"gcodile.check {_version()}"


def active_checker() -> str:
    """The checker that `check` would try first now: `gcodile-verify <version>` (native, ADR 0015) or
    `gcodile.check <version>` (the Python rules). The setup sheets name the checker that actually ran
    (`checked`, `checker_names`), since `check` still runs the Python rules for input the kernel does not take."""
    return _native_name() if _native.kernel("check") is not None else _python_name()


def checker_names(names: Iterable[str]) -> str:
    """The checkers that judged a set of files, for a setup sheet: one name, or several joined with " and " when
    some files went to the native checker and some to the Python rules; "" when none ran."""
    return " and ".join(sorted(set(n for n in names if n)))


def check(prog: Program, machine: Machine, stock: StockData, tool: Tool | None = None,
          preset: Preset | None = None, strict_inlay: bool = False,
          before: list[tuple[Program, Tool]] | None = None, faced: float = 0.0,
          rpm: int | None = None, cancel: CancelToken = NEVER) -> list[Finding]:
    """`strict_inlay` is for the files of a V-inlay pair, which only fit when cut exactly as planned: feed,
    plunge and depth per pass above the cutter's values and cuts at the stock edge are errors, not warnings.
    `before` = the files run earlier on the same stock (their cuts count for the V-bit's depth per pass).
    `faced` = mm the file itself first faces off the whole stock top: the cutting length a deeper cut needs
    counts from there.

    Runs the native checker (`gcodile-verify`, kernel `check`) when the extension provides it and the input fits
    it, else the Python rules: both give the same findings (ADR 0015). The checker only sees the parsed file.
    `checked` also says which of the two ran. `cancel` (`gcodile.model.cancel`) is checked between the checker's
    long steps and before and after the native call; once set, `Cancelled` is raised."""
    return checked(prog, machine, stock, tool, preset, strict_inlay, before, faced, rpm, cancel)[0]


def checked(prog: Program, machine: Machine, stock: StockData, tool: Tool | None = None,
            preset: Preset | None = None, strict_inlay: bool = False,
            before: list[tuple[Program, Tool]] | None = None, faced: float = 0.0,
            rpm: int | None = None, cancel: CancelToken = NEVER) -> tuple[list[Finding], str]:
    """`check`, and the name of the checker that ran (`gcodile-verify <version>` or `gcodile.check <version>`)."""
    if machine.mill is None:
        raise InputError(f"{machine.id} is not a mill; laser checks are not implemented yet")
    with cancels.using(cancel):
        fn = _native.kernel("check")
        if fn is not None:
            args = _native_args(prog, machine, stock, tool, preset, strict_inlay, before, faced, rpm)
            if args is not None:
                found = fn(**args)   # one native call: the token is checked before (`using`) and after it
                cancels.check()
                return [Finding(level, text, code, value) for level, text, code, value in found], _native_name()
        return _check_py(prog, machine, stock, tool, preset, strict_inlay, before, faced, rpm), _python_name()


_U32 = 2 ** 32   # the Rust model's u32 fields (rpm, flutes): 0 <= v < _U32
_I64 = 2 ** 63   # the kernel's i64 arguments (rpm, line numbers): -_I64 <= v < _I64

_TOOL_TYPES = ("flat", "ball", "vbit")   # the closed enums of model.schema.json the Rust model reads
_MACHINE_KINDS = ("mill", "laser")
_SPINDLE_CONTROLS = ("manual", "gcode")
_LASER_SOURCES = ("co2", "fiber", "diode")
_LASER_MOTIONS = ("gantry", "galvo")


def _sweepable(t: Tool) -> bool:
    return t.type == "flat" or (t.type == "vbit" and bool(t.angle))


@functools.lru_cache(maxsize=8)
def _from_source(source: str) -> Dialect:
    return parse_dialect_toml(source)


def _native_dialect(name: str) -> Dialect | None:
    """The machine's dialect when the native kernel reads the same one from its TOML text: a `Dialect` built or
    changed by hand has no text, or a stale one (as in `post._native_fits`)."""
    try:
        d = load_dialect(name)
        return d if d.source and _from_source(d.source) == d else None
    except InputError:
        return None


_RECORDS = (Machine, StockData, Tool, Preset)


def _same_values(a: Any, b: Any) -> bool:
    """`a == b` field by field and item by item: a subclass (`config.Stock`) is its model record, a list its tuple,
    but a str is no number and a float no int."""
    if isinstance(a, tuple | list) and isinstance(b, tuple | list):
        return len(a) == len(b) and all(_same_values(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_values(a[k], b[k]) for k in a)
    if dataclasses.is_dataclass(b) and not isinstance(b, type):
        return (dataclasses.is_dataclass(a) and not isinstance(a, type)
                and all(_same_values(getattr(a, f.name), getattr(b, f.name)) for f in dataclasses.fields(b)))
    return bool(a == b)


def _record_json(obj: Any) -> str | None:
    """The `schemas.to_dict` JSON of a model record for the native kernel, or None when the Rust model would not
    read back the same record: a number JSON has no spelling for (NaN, inf, too large), or a field `to_dict`
    coerces (a str where a number belongs, a float where an int belongs)."""
    base = next((c for c in _RECORDS if isinstance(obj, c)), None)
    if base is None:
        return None
    try:
        text = json.dumps(to_dict(obj), allow_nan=False)
        same = _same_values(obj, from_dict(base, json.loads(text)))
    except (TypeError, ValueError, OverflowError, KeyError, IndexError):
        return None
    return text if same else None


def _closed_values_fit(machine: Machine, tools: list[Tool], presets: list[Preset]) -> bool:
    """The model's enums and unsigned integers hold values the Rust model reads (records that passed
    `_record_json`, so the fields have their types)."""
    m, laser = machine.mill, machine.laser
    all_presets = [*presets, *(p for t in tools for p in t.presets.values())]
    return (m is not None and machine.kind in _MACHINE_KINDS and m.spindle_control in _SPINDLE_CONTROLS
            and all(0 <= v < _U32 for v in m.spindle_rpm)
            and (laser is None or (laser.source in _LASER_SOURCES and laser.motion in _LASER_MOTIONS))
            and all(t.type in _TOOL_TYPES and 0 <= t.flutes < _U32 for t in tools)
            and all(0 <= p.rpm < _U32 for p in all_presets))


def _real(v: object) -> bool:
    """A real number (not a bool) that converts to a float64 without overflow."""
    if isinstance(v, bool | np.bool_) or not isinstance(v, int | float | np.integer | np.floating):
        return False
    try:
        float(v)
    except OverflowError:
        return False
    return True


def _count(v: object) -> bool:
    """A non-negative integer that fits in the kernel's i64 / usize (line numbers, line lengths)."""
    return isinstance(v, int | np.integer) and not isinstance(v, bool) and 0 <= int(v) < _I64


def _segments_fit(segments: list[Segment], feeds: bool) -> bool:
    return all(isinstance(s, Segment) and _count(s.line)
               and (not feeds or s.feed is None or (_real(s.feed) and not math.isnan(s.feed)))
               for s in segments)


def _native_args(prog: Program, machine: Machine, stock: StockData, tool: Tool | None, preset: Preset | None,
                 strict_inlay: bool, before: list[tuple[Program, Tool]] | None, faced: float,
                 rpm: Any) -> dict[str, Any] | None:
    """The keyword arguments of the native kernel `check` when it takes this input as it is, else None (and the
    Python rules run, and raise what they raise). It takes: model records the Rust model reads back unchanged,
    the dialect's own TOML text, an rpm that fits in an i64, a program of plain strings and numbers (feeds that are
    numbers or missing, line numbers and lengths that fit), and earlier files with a cutter the exact sweep knows."""
    m = machine.mill
    if not (isinstance(prog, Program) and isinstance(machine, Machine) and m is not None
            and isinstance(stock, StockData) and (tool is None or isinstance(tool, Tool))
            and (preset is None or isinstance(preset, Preset))):
        return None
    if rpm is not None and (isinstance(rpm, bool) or not isinstance(rpm, int | np.integer)
                            or not -_I64 <= int(rpm) < _I64):
        return None
    earlier = list(before or [])
    if not all(isinstance(e, tuple | list) and len(e) == 2 and isinstance(e[0], Program) and isinstance(e[1], Tool)
               for e in earlier):
        return None
    if not (_real(faced) and all(_sweepable(t) for _, t in earlier)
            and all(isinstance(p, str) for p in prog.problems) and all(isinstance(c, str) for c in prog.seen)
            and all(_real(v) for v in prog.spindle) and all(_count(n) for n in prog.lengths)
            and _segments_fit(prog.segments, feeds=True)
            and all(_segments_fit(p.segments, feeds=False) for p, _ in earlier)):
        return None
    machine_json, stock_json = _record_json(machine), _record_json(stock)
    tool_json = None if tool is None else _record_json(tool)
    preset_json = None if preset is None else _record_json(preset)
    before_json = [_record_json(t) for _, t in earlier]
    if (machine_json is None or stock_json is None or (tool is not None and tool_json is None)
            or (preset is not None and preset_json is None) or any(j is None for j in before_json)):
        return None
    tools = ([] if tool is None else [tool]) + [t for _, t in earlier]
    if not _closed_values_fit(machine, tools, [] if preset is None else [preset]):
        return None
    d = _native_dialect(m.dialect)
    if d is None:
        return None
    try:
        segs, lines = _segment_arrays(prog.segments)
        if segs.shape[0] != len(prog.segments):   # moves with more or fewer than 3 coordinates
            return None
        rapid = np.array([bool(s.rapid) for s in prog.segments], dtype=np.bool_)
        feed = np.array([np.nan if s.feed is None else float(s.feed) for s in prog.segments], dtype=np.float64)
        arrays = [_segment_arrays(p.segments) for p, _ in earlier]
        if any(s.shape[0] != len(p.segments) for (s, _), (p, _) in zip(arrays, earlier, strict=True)):
            return None
    except (TypeError, ValueError, OverflowError):   # coordinates that are not three plain numbers
        return None
    return {"segments": segs, "lines": lines, "rapid": rapid, "feed": feed,
            "problems": list(prog.problems), "seen": sorted(prog.seen),
            "spindle": [float(v) for v in prog.spindle], "lengths": [int(n) for n in prog.lengths],
            "machine_json": machine_json, "stock_json": stock_json, "tool_json": tool_json,
            "preset_json": preset_json, "dialect_toml": d.source, "strict_inlay": bool(strict_inlay),
            "before": [(s, ln, j) for (s, ln), j in zip(arrays, before_json, strict=True)],
            "faced": float(faced), "rpm": None if rpm is None else int(rpm)}


def _segment_arrays(segments: list[Segment]) -> tuple[np.ndarray, np.ndarray]:
    """`(K, 6)` start and end per move and the `(K,)` G-code lines, as the native kernels take them."""
    segs = np.array([(*s.start, *s.end) for s in segments], dtype=np.float64).reshape(-1, 6)
    return np.ascontiguousarray(segs), np.array([s.line for s in segments], dtype=np.int64)


def _check_py(prog: Program, machine: Machine, stock: StockData, tool: Tool | None = None,
              preset: Preset | None = None, strict_inlay: bool = False,
              before: list[tuple[Program, Tool]] | None = None, faced: float = 0.0,
              rpm: int | None = None) -> list[Finding]:
    """The checker's rules in Python, the oracle of the native checker (see `check`)."""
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
            f"(allowed {float(m.max_spoilboard_cut)} mm)", "check.depth.spoilboard")
    if tool and -lo[2] - faced > tool.flute_length:
        err(f"depth {-lo[2] - faced:.1f} mm > flute length {float(tool.flute_length)} mm of {tool.id}",
            "check.depth.flute_length")
    elif tool and tool.type == "vbit" and tool.angle and -lo[2] > vbit_usable_depth(tool) + 1e-9:
        err(f"depth {-lo[2]:.2f} mm is deeper than {tool.id} cuts ({vbit_usable_depth(tool):.2f} mm with its "
            f"cutting diameter {tool.diameter:g} mm and tip {tool.tip_flat:g} mm)", "check.depth.vbit_usable")
    if lo[2] > -stock.thickness + 1e-6:
        info(f"not cut through: deepest point {lo[2]:.2f} mm, stock {float(stock.thickness)} mm",
             "check.info.not_through")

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
    cancels.check()
    if preset and tool and tool.type == "vbit" and tool.angle and cut:
        doc, line = vbit_engagement(prog, stock, tool, preset.stepdown + ENGAGE_TOL, before)
        if doc > preset.stepdown + ENGAGE_TOL:
            f.append(Finding("ERROR" if strict_inlay else "WARNING",
                             f"line {line}: the V-bit removes {doc:.2f} mm at once (max {preset.stepdown:g} mm)",
                             "check.cut.too_deep", doc))
        else:
            f.append(Finding("INFO", f"Deepest V-bit cut per pass {doc:.2f} mm (max {preset.stepdown:g} mm)",
                             "check.info.vbit_cut_depth", doc))
    if preset and tool and tool.type in ("flat", "ball") and cut:
        (doc, line), heights, (x0, x1, y0, _) = heightmap.depth_and_surface(prog, stock, tool)
        if doc > preset.stepdown + 0.01:
            f.append(Finding("ERROR" if strict_inlay else "WARNING",
                             f"line {line}: cuts {doc:.2f} mm deep in one pass (recommended max "
                             f"{preset.stepdown:g} mm)", "check.cut.too_deep", doc))
        else:
            f.append(Finding("INFO", f"Deepest cut per pass {doc:.2f} mm (recommended max {preset.stepdown:g} mm)",
                             "check.info.cut_depth", doc))
        # Floors left under pockets and grooves: too thin, and they break through on a thinner sheet.
        # Only areas count: the slopes where a cut climbs onto a holding tab are one cell wide.
        left = heights + stock.thickness
        thin = np.pad((left > 0.02) & (left < MIN_FLOOR), 1)
        thin = thin[1:-1, 1:-1] & thin[:-2, 1:-1] & thin[2:, 1:-1] & thin[1:-1, :-2] & thin[1:-1, 2:]
        res = (x1 - x0) / heights.shape[1]
        area = float(thin.sum() * res * res)
        if area > 1.0:
            iy, ix = np.unravel_index(np.argmin(np.where(thin, left, np.inf)), left.shape)
            f.append(Finding("WARNING", f"pocket floor only {left[iy, ix]:.2f} mm thick over {area:.0f} mm² "
                             f"(near X {x0 + ix * res:.1f} Y {y0 + iy * res:.1f}): it breaks through if the sheet "
                             f"is thinner than {stock.thickness:g} mm", "check.floor.too_thin", area))
    lo_rpm, hi_rpm = m.spindle_rpm
    for s_rpm in dict.fromkeys(prog.spindle):   # each speed once, in the order the file sets them (as gcodile-verify)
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
