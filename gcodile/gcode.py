"""Minimal G-code reader for checking and simulating any .nc file (ours or Estlcam's).

Understands G0/G1/G2/G3 (XY plane, I/J centres), G20/G21, G90/G91, F, S.
Everything it does not understand is reported, never silently ignored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

MAX_LINE = 70  # characters per line, comments included: gcodile writes no longer line, the checker flags one
WORD = re.compile(r"([A-Z])\s*([-+]?\d*\.?\d+)")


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


STRICT_G = (0, 1, 4, 17, 21, 90, 94)
STRICT_M = (2, 3, 5)


def _strict(no: int, raw: str, line: str, words: list[tuple[str, str]], prog: Program, state: dict) -> None:
    """The extra rules of `parse(strict=True)` for one line."""
    bad = lambda why: prog.problems.append(f"line {no}: {why}: '{raw.strip()[:40]}'")
    if state["ended"]:
        bad("command after the program end (M2)")
        return
    if line == "%":
        bad("not allowed here")
        return
    codes = {(letter, float(val)) for letter, val in words}
    for letter, val in words:
        v = float(val)
        if letter == "G" and v not in STRICT_G:
            bad(f"G{v:g} is not allowed")
        elif letter == "M" and v not in STRICT_M:
            bad(f"M{v:g} is not allowed")
        elif letter == "P" and ("G", 4.0) not in codes:
            bad("P is only allowed with G4")
        elif letter not in "GMXYZFSP":
            bad(f"word {letter}{val} is not allowed")
    for code, key in ((21.0, "G21"), (90.0, "G90")):
        if ("G", code) in codes:
            state[key] = True
    if any(letter in "XYZ" for letter, _ in words) and not (state.get("G21") and state.get("G90")):
        bad("move before G21 and G90 are set")
    if ("M", 2.0) in codes:
        state["ended"] = True


def parse(text: str, strict: bool = False) -> Program:
    """Read G-code. `strict` is for files that must be checkable to the last word (the V-inlay pair): only
    G0 G1 G4 G17 G21 G90 G94, M2 M3 M5 and the words X Y Z F S (P with G4), G21 and G90 before the first move,
    and exactly one M2 with nothing after it. Everything else becomes a problem."""
    prog = Program()
    pos = [0.0, 0.0, 0.0]
    motion, feed, absolute, metric = None, None, True, None
    state: dict = {"ended": False}
    for no, raw in enumerate(text.splitlines(), 1):
        prog.lengths.append(len(raw))
        line = re.sub(r"\(.*?\)|;.*", "", raw).upper().strip()
        if strict and line:
            _strict(no, raw, line, WORD.findall(line), prog, state)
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
                elif v in (17, 94, 54, 40, 49, 80, 4):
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
            elif letter in "NT":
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
        prog.problems.append("the file does not end with M2: it may be cut short")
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
