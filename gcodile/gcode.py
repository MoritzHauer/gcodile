"""Minimal G-code reader for checking and simulating any .nc file (ours or Estlcam's).

Understands G0/G1/G2/G3 (XY plane, I/J centres), G20/G21, G90/G91, F, S.
Everything it does not understand is reported, never silently ignored.

What a controller dialect allows (the strict lists, the G-words the lenient reading passes, the letters it drops)
comes from its dialect file (`gcodile/dialect.py`, ADR 0013); what a word means for the checker stays here. With the
optional native extension installed, `parse` runs the same reader in Rust (`gcodile-dialect`, kernel `parse`);
`GCODILE_NATIVE=0` or `GCODILE_NATIVE_DISABLE=parse` keeps it in Python.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import _native
from .dialect import WORD, Dialect, load_dialect

_GRBL = load_dialect("grbl")    # gcodile/data/dialects/grbl.toml
# characters per line, comments included: gcodile writes no longer line, the checker flags one (Grbl's limit)
MAX_LINE = _GRBL.format.max_line
STRICT_G = _GRBL.strict.g       # the strict reading of the grbl dialect
STRICT_M = _GRBL.strict.m


@dataclass
class Segment:
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    rapid: bool
    feed: float | None
    line: int


@dataclass
class Program:
    segments: list[Segment] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)   # things that make the file unsafe to judge
    notes: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)         # modal codes seen, e.g. "G21"
    spindle: list[float] = field(default_factory=list)
    lengths: list[int] = field(default_factory=list)    # characters of every line as read, comments included

    def points(self) -> np.ndarray:
        if not self.segments:
            return np.zeros((0, 3))
        return np.array([self.segments[0].start] + [s.end for s in self.segments])


def _strict(no: int, raw: str, line: str, words: list[tuple[str, str]], prog: Program, state: dict,
            d: Dialect) -> None:
    """The extra rules of `parse(strict=True)` for one line."""
    bad = lambda why: prog.problems.append(f"line {no}: {why}: '{raw.strip()[:40]}'")
    if state["ended"]:
        bad(f"command after the program end ({d.program.end})")
        return
    if line == "%":
        bad("not allowed here")
        return
    codes = {(letter, float(val)) for letter, val in words}
    for letter, val in words:
        v = float(val)
        if letter == "G" and v not in d.strict.g:
            bad(f"G{v:g} is not allowed")
        elif letter == "M" and v not in d.strict.m:
            bad(f"M{v:g} is not allowed")
        elif letter == "P" and ("G", 4.0) not in codes:
            bad("P is only allowed with G4")
        elif letter not in d.strict.letters:
            bad(f"word {letter}{val} is not allowed")
    for code, key in ((21.0, "G21"), (90.0, "G90")):
        if ("G", code) in codes:
            state[key] = True
    if any(letter in "XYZ" for letter, _ in words) and not (state.get("G21") and state.get("G90")):
        bad("move before G21 and G90 are set")
    if state["end"] in codes:
        state["ended"] = True


def _dialect(dialect: str | Dialect | None) -> Dialect:
    if dialect is None:
        return _GRBL
    return load_dialect(dialect) if isinstance(dialect, str) else dialect


def parse(text: str, strict: bool = False, dialect: str | Dialect | None = None) -> Program:
    """Read G-code. `strict` is for files that must be checkable to the last word (the V-inlay pair): only the
    dialect's strict G and M codes (Grbl: G0 G1 G4 G17 G21 G90 G94, M2 M3 M5) and word letters (X Y Z F S, P with
    G4), G21 and G90 before the first move, and exactly one end word (M2) with nothing after it. Everything else
    becomes a problem. `dialect`: a shipped dialect's id or a `Dialect`; None is "grbl"."""
    d = _dialect(dialect)
    # a replaced `_arc` (a finer linearisation, tests and the bench) is only seen by the Python reader, and the
    # native one needs the dialect's TOML text (a `Dialect` built by hand has none)
    native = _native.kernel("parse") if _arc is _ARC and d.source else None
    if native is not None:
        return _from_native(native(text, strict, d.source))
    return _parse(text, strict, d)


def _from_native(raw: Any) -> Program:
    """The native kernel's plain tuples as a `Program`."""
    segments, problems, notes, seen, spindle, lengths = raw
    return Program([Segment(a, b, rapid, feed, line) for a, b, rapid, feed, line in segments], list(problems),
                   list(notes), set(seen), list(spindle), list(lengths))


def _parse(text: str, strict: bool, d: Dialect) -> Program:
    prog = Program()
    pos = [0.0, 0.0, 0.0]
    motion, feed, absolute, metric = None, None, True, None
    state: dict = {"ended": False, "end": d.program.end_word}
    for no, raw in enumerate(text.splitlines(), 1):
        prog.lengths.append(len(raw))
        line = re.sub(r"\(.*?\)|;.*", "", raw).upper().strip()
        if strict and line:
            _strict(no, raw, line, WORD.findall(line), prog, state, d)
        if not line or line == "%":
            continue
        words = WORD.findall(line)
        leftover = WORD.sub("", line).strip()
        if leftover:
            prog.problems.append(f"line {no}: not understood: '{raw.strip()}'")
        target = list(pos)
        has_xyz, ij = False, {}
        for letter, val in words:
            v = float(val)
            if letter == "G":
                code = f"G{v:g}"
                prog.seen.add(code)
                if v in (0, 1, 2, 3):
                    motion = int(v)
                elif v == 20:
                    metric = False
                elif v == 21:
                    metric = True
                elif v == 90:
                    absolute = True
                elif v == 91:
                    absolute = False
                elif v in d.lenient.pass_g:
                    pass
                else:
                    prog.problems.append(f"line {no}: {code} is not supported by the checker")
            elif letter in "XYZ":
                i = "XYZ".index(letter)
                target[i] = v if absolute else pos[i] + v
                has_xyz = True
            elif letter in "IJ":
                ij[letter] = v
            elif letter == "F":
                feed = v
            elif letter == "S":
                prog.spindle.append(v)
            elif letter == "M":
                prog.seen.add(f"M{v:g}")
            elif letter in d.lenient.ignore_letters:
                pass
            elif letter == "R":
                prog.problems.append(f"line {no}: arcs with R are not supported")
            else:
                prog.notes.append(f"line {no}: word {letter}{val} ignored")
        if not has_xyz:
            continue
        if metric is None:
            prog.problems.append(f"line {no}: move before G21 (mm) is set")
            metric = True
        if motion is None:
            prog.problems.append(f"line {no}: move without G0/G1")
            continue
        if motion in (0, 1):
            prog.segments.append(Segment((pos[0], pos[1], pos[2]), (target[0], target[1], target[2]), motion == 0, feed, no))
        else:
            for a, b in _arc(pos, target, ij.get("I", 0.0), ij.get("J", 0.0), motion == 2):
                prog.segments.append(Segment(a, b, False, feed, no))
        pos = target
    if strict and not state["ended"]:
        prog.problems.append(f"the file does not end with {d.program.end}: it may be cut short")
    return prog


CHORD_TOL = 0.005  # mm: the most a chord of a parsed G2/G3 arc lies inside the true arc


def _arc(start, end, i, j, clockwise, step: float | None = None, tol: float = CHORD_TOL):
    """An XY arc (Z linear along it) as straight pieces whose chords stay within `tol` of the true arc, at any
    radius. `step` (mm of arc length) makes the pieces shorter still, e.g. for the bench's fine parse."""
    cx, cy = start[0] + i, start[1] + j
    r = np.hypot(start[0] - cx, start[1] - cy)
    a0 = np.arctan2(start[1] - cy, start[0] - cx)
    a1 = np.arctan2(end[1] - cy, end[0] - cx)
    sweep = a1 - a0
    if clockwise and sweep >= 0:
        sweep -= 2 * np.pi
    elif not clockwise and sweep <= 0:
        sweep += 2 * np.pi
    # a chord over the angle w lies r * (1 - cos(w / 2)) inside the arc at its middle
    w = 2 * np.arccos(max(-1.0, 1 - tol / r)) if r > 0 else 2 * np.pi
    n = max(2, int(np.ceil(abs(sweep) / w - 1e-9)))
    if step:
        n = max(n, int(np.ceil(abs(sweep) * r / step)))
    # the points where the arc is furthest left, right, front or back are samples too: the checks see its extremes
    quarter = np.pi / 2
    k0, k1 = sorted((a0 / quarter, (a0 + sweep) / quarter))
    extremes = [(k * quarter - a0) / sweep for k in range(int(np.floor(k0)) + 1, int(np.ceil(k1)))]
    t = np.unique(np.concatenate([np.linspace(0, 1, n + 1), extremes]))
    pts = [(cx + r * np.cos(a0 + sweep * k), cy + r * np.sin(a0 + sweep * k),
            start[2] + (end[2] - start[2]) * k) for k in t]
    pts[-1] = tuple(end)
    return list(zip(pts[:-1], pts[1:]))


_ARC = _arc  # the reader's own linearisation: the native kernel reproduces this one, not a replacement
