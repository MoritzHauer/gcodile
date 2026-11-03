"""Checks on a parsed laser SVG (laser/laser_check.py's cut and engrave rules, on shapely geometry).

Levels as in gcodile.check: ERROR = do not run this file, WARNING = look at it, INFO = facts.
Locations are given in mm from the bottom-left corner of the document.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree

from ..check import Finding
from ..config import Machine
from ..raster import polygons
from .svg import SvgFile


@dataclass
class Limits:
    spot: float = 0.1           # mm, beam spot
    min_gap: float = 1.0        # mm between cut lines: closer is a fragile bridge or heat damage
    min_feature: float = 1.0    # mm, the smallest sensible cut shape
    dup_tol: float = 0.05       # mm: lines closer than this lie on each other
    sample: float = 0.2         # mm along cut paths


def check_svg(f: SvgFile, machine: Machine | None = None, limits: Limits | None = None) -> list[Finding]:
    lim = limits or Limits()
    out: list[Finding] = []
    err = lambda t: out.append(Finding("ERROR", t))
    warn = lambda t: out.append(Finding("WARNING", t))
    info = lambda t: out.append(Finding("INFO", t))
    for p in f.problems:
        err(p)
    for w in dict.fromkeys(f.warnings):
        warn(w)
    for n in dict.fromkeys(f.notes):
        info(n)
    info(f"Document {f.width:.1f} x {f.height:.1f} mm")
    if machine is not None:
        if len(machine.work_area) >= 2:
            bw, bh = machine.work_area[:2]
            if (f.width > bw or f.height > bh) and (f.width > bh or f.height > bw):
                err(f"document {f.width:.0f} x {f.height:.0f} mm is larger than the work area {bw:g} x {bh:g} mm")
            elif f.width > bw or f.height > bh:
                warn(f"document {f.width:.0f} x {f.height:.0f} mm fits the {bw:g} x {bh:g} mm work area only turned "
                     "by 90 degrees")
        else:
            info(f"{machine.id}: work area unknown (VERIFY in the profile): size not checked")
    _engrave(f, lim, out)
    _cuts(f, lim, out)
    return out


def _grown(g, d: float) -> Polygon:
    x0, y0, x1, y1 = g.bounds
    return shapely.box(x0 - d, y0 - d, x1 + d, y1 + d)


def _at(x: float, y: float) -> str:
    return f" at ({x:.1f}, {y:.1f}) mm"


def _engrave(f: SvgFile, lim: Limits, out: list[Finding]) -> None:
    thin = [s for s, w, _ in f.lines if 0 < w < lim.spot]
    if thin:
        out.append(Finding("WARNING", f"{len(thin)} engrave lines thinner than the beam ({lim.spot:g} mm): they burn "
                                      f"at beam width, or vanish in fill mode" + _at(*thin[0].points[0])))
    open_fills = [s for subs, _ in f.fills for s in subs if not s.closed and len(s.points) > 2
                  and Polygon(s.points).area > 1]
    if open_fills:
        out.append(Finding("WARNING", f"{len(open_fills)} filled shapes are open paths: fill mode ignores or mis-fills "
                                      f"them" + _at(*open_fills[0].points[0])))
    if f.white:
        out.append(Finding("INFO", "white fills used for hiding: that only works when engraving as an image"))
    fill = f.engrave()
    if not fill.is_empty:
        colors = sorted({c for _, c in f.fills} | {c for *_, c in f.lines})
        out.append(Finding("INFO", f"Engraved area {fill.area:.0f} mm² ({', '.join(colors)})"))
        r = lim.spot / 2
        lost = fill.difference(fill.buffer(-r).buffer(r))
        if fill.area and lost.area / fill.area > 0.05:
            p = lost.representative_point()
            out.append(Finding("WARNING", f"{100 * lost.area / fill.area:.0f} % of the engraved detail is thinner "
                                          f"than the beam ({lim.spot:g} mm): it will blur or vanish" + _at(p.x, p.y)))
    elif f.lines:
        out.append(Finding("INFO", f"{len(f.lines)} engraved lines"))


class _Spots:
    """Findings of one kind gathered, so a file with many narrow spots gets one line with a count."""

    def __init__(self):
        self.kinds: dict[tuple[str, str], list[tuple[str, tuple[float, float]]]] = {}

    def add(self, level: str, what: str, detail: str, x: float, y: float) -> None:
        self.kinds.setdefault((level, what), []).append((detail, (x, y)))

    def findings(self, show: int = 3) -> list[Finding]:
        out = []
        for (level, what), items in self.kinds.items():
            where = ", ".join(f"({x:.1f}, {y:.1f})" for _, (x, y) in items[:show]) + (" ..." if len(items) > show else "")
            detail = f" ({items[0][0]})" if items[0][0] else ""
            if len(items) == 1:
                out.append(Finding(level, f"{what}{detail} at {where} mm"))
            else:
                out.append(Finding(level, f"{len(items)} x {what}{' (first: ' + items[0][0] + ')' if detail else ''} "
                                          f"at {where} mm"))
        return out


def _cuts(f: SvgFile, lim: Limits, out: list[Finding]) -> None:
    subs = [s for s in f.cuts if len(s.points) >= 2]
    if not subs:
        out.append(Finding("WARNING", "no cut lines in red (#ff0000): nothing will be cut"))
        return
    lines = [LineString(np.vstack([s.points, s.points[:1]]) if s.closed else s.points) for s in subs]
    total = sum(l.length for l in lines)
    out.append(Finding("INFO", f"Cut {len(subs)} paths, {total:.0f} mm"))
    spots = _Spots()

    for s, line in zip(subs, lines):
        x0, y0, x1, y1 = line.bounds
        if not s.closed:
            spots.add("ERROR", "open cut path: gap between start and end", f"{line.length:.1f} mm long", *s.points[0])
        elif max(x1 - x0, y1 - y0) < lim.min_feature:
            spots.add("WARNING", f"tiny cut shape, under {lim.min_feature:g} mm: burns away or falls through the grid",
                      f"{x1 - x0:.2f} x {y1 - y0:.2f} mm", x0, y0)
        if x0 < -0.01 or y0 < -0.01 or x1 > f.width + 0.01 or y1 > f.height + 0.01:
            spots.add("ERROR", "cut path extends outside the document", "", x0, y0)

    tree = STRtree(lines)
    # duplicates: samples of one path lying on another path
    near = []
    partner: list[set[int]] = [set() for _ in lines]
    for k, line in enumerate(lines):
        pts = shapely.line_interpolate_point(line, np.arange(0, line.length + 1e-9, lim.sample))
        hit = np.zeros(len(pts), bool)
        for j in tree.query(_grown(line, lim.dup_tol)):
            if j != k:
                close = shapely.distance(pts, lines[j]) < lim.dup_tol
                if close.any():
                    hit |= close
                    partner[k].add(int(j))
        near.append((float(hit.mean()) if len(hit) else 0.0, pts[hit] if hit.any() else None))
    for k, (share, hits) in enumerate(near):
        if share > 0.9 and any(p < k for p in partner[k]):
            continue  # pair already reported from the other side
        if share > 0.9:
            spots.add("ERROR", "duplicate cut path: it gets cut twice (char and fire risk)",
                      f"{share:.0%} on another path", *subs[k].points[0])
        elif share > 0.02 and hits is not None:
            spots.add("WARNING", "overlapping cut lines, a shared edge: merge or delete one", f"{share:.0%} of a path",
                      hits[0].x, hits[0].y)

    # narrow gaps between different paths
    for k, line in enumerate(lines):
        for j in tree.query(_grown(line, lim.min_gap)):
            if j <= k:
                continue
            d = line.distance(lines[j])
            if lim.dup_tol <= d <= lim.min_gap + 1e-9:  # as laser_check.py: at the limit counts
                mid = shapely.shortest_line(line, lines[j]).interpolate(0.5, normalized=True)
                spots.add("WARNING", f"cut lines closer than {lim.min_gap:g} mm: fragile bridge or heat damage",
                          f"{d:.2f} mm", mid.x, mid.y)
    # narrow parts within one path: necks of material and slits narrower than min_gap
    r = lim.min_gap / 2
    for s in subs:
        if not s.closed or len(s.points) < 3:
            continue
        poly = Polygon(s.points).buffer(0)
        for what, lost in (("neck", poly.difference(poly.buffer(-r).buffer(r))),
                           ("slit", poly.buffer(r).buffer(-r).difference(poly))):
            big = [p for p in polygons(lost) if p.area > 0.5 * lim.min_gap ** 2]
            if big:
                p = max(big, key=lambda q: q.area).representative_point()
                spots.add("WARNING", f"{what} narrower than {lim.min_gap:g} mm in one cut path: fragile or burnt", "",
                          p.x, p.y)
    out += spots.findings()
