"""Layered laser projects (shadow boxes): a folder with one cut SVG per sheet, file order = stack order (00 = back).

Every sheet must be one piece: material that does not reach the edge of the document floats and falls out.
connect() gives each floating piece the shortest straight strut to the edge (up, down, left or right) whose new
material is completely hidden behind the sheets in front of it, and writes the sheet's cut paths again with the
struts merged in. A piece with no hidden route is reported, not changed.

The rules of the retired stack_check.py and connect.py scripts (archive/laser/, ADR 0007), on shapely geometry
instead of a 5 px/mm raster: struts are tried every 0.2 mm, as that raster's pixels were.
Locations are in mm from the top-left corner of the sheet.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
import shapely.affinity
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..formats.svg import CUT, _color, _style, document, read_svg
from ..problems import Finding, InputError
from ..raster import polygons

EDGE = 0.2       # mm: material this close to the edge of the document reaches it
MIN_AREA = 0.2   # mm²: smaller pieces are slivers at sharp tips, not parts
STEP = 0.2       # mm between the strut positions tried
SVG_NS = "http://www.w3.org/2000/svg"


@dataclass
class Sheet:
    path: Path
    width: float
    height: float
    parts: BaseGeometry                      # the material, mm, Y up
    struts: list[Polygon] = field(default_factory=list)


def sheets(folder: Path, cut_color: str = CUT) -> list[Sheet]:
    files = sorted(Path(folder).glob("*.svg"))
    if not files:
        raise InputError(f"{folder}: no SVG files (one cut SVG per sheet, 00 = back)")
    out = []
    for p in files:
        f = read_svg(p, cut_color)
        if f.problems:
            raise InputError(f"{p}: {f.problems[0]}")
        out.append(Sheet(p, f.width, f.height, f.parts()))
    return out


def floating(s: Sheet) -> list[Polygon]:
    """The pieces of a sheet that do not reach the edge of its document."""
    inner = shapely.box(EDGE, EDGE, s.width - EDGE, s.height - EDGE)
    return [p for p in polygons(s.parts) if p.area >= MIN_AREA and inner.contains(p)]


def _where(s: Sheet, p: BaseGeometry) -> str:
    c = p.centroid
    return f"({c.x:.0f}, {s.height - c.y:.0f}) mm"


def check(stack: list[Sheet]) -> list[Finding]:
    out = []
    for s in stack:
        isl = floating(s)
        for p in isl:
            out.append(Finding("ERROR", f"{s.path.name}: floating piece {p.area:.0f} mm² at {_where(s, p)}"))
        if not isl:
            out.append(Finding("INFO", f"{s.path.name}: one piece"))
    return out


def _bottom(isl: Polygon, x: float, y0: float, y1: float) -> float | None:
    """The lowest point of the island on the vertical line at x, or None if the line misses it."""
    hit = isl.intersection(LineString([(x, y0 - 1), (x, y1 + 1)]))
    return None if hit.is_empty else hit.bounds[1]


def _top(isl: Polygon, x: float, y0: float, y1: float) -> float | None:
    hit = isl.intersection(LineString([(x, y0 - 1), (x, y1 + 1)]))
    return None if hit.is_empty else hit.bounds[3]


def best_strut(isl: Polygon, own: BaseGeometry, cover: BaseGeometry, width: float, w: float, h: float
               ) -> Polygon | None:
    """The straight strut from the island to the edge of the w x h sheet that adds the least material, all of it
    behind `cover`. It attaches over its full width and starts at the island's edge (so it never crosses the
    island's own holes)."""
    best: tuple[float, Polygon] | None = None
    for axis in (0, 1):  # 0: vertical struts, 1: horizontal ones (the same search on the mirrored sheet)
        flip = (lambda g: shapely.affinity.affine_transform(g, [0, 1, 1, 0, 0, 0])) if axis else (lambda g: g)
        I, O, C = flip(isl), flip(own), flip(cover)
        H = w if axis else h  # the sheet's extent along the strut
        x0, y0, x1, y1 = I.bounds
        for x in np.arange(x0, x1 - width + 1e-9, STEP):
            cols = np.linspace(x, x + width, 5)
            lows = [_bottom(I, c, y0, y1) for c in cols]
            highs = [_top(I, c, y0, y1) for c in cols]
            if None in lows:
                continue  # it must attach over its full width
            for strut in (shapely.box(x, 0, x + width, max(v for v in lows if v is not None) + 0.05),
                          shapely.box(x, min(v for v in highs if v is not None) - 0.05, x + width, H)):
                new = strut.difference(O)
                if new.area > 1e-6 and new.difference(C).area < 1e-3 and (best is None or new.area < best[0]):
                    best = (new.area, flip(strut))
    return None if best is None else best[1]


def connect(stack: list[Sheet], width: float = 3.0, cut_color: str = CUT) -> list[Finding]:
    """Struts for the floating pieces of every sheet, hidden by the sheets in front. Changes `stack` and writes
    every sheet that got a strut; returns what it did as findings."""
    out = []
    for k, s in enumerate(stack):
        cover = unary_union([t.parts for t in stack[k + 1:]] or [Polygon()])
        for isl in floating(s):
            strut = best_strut(isl, s.parts, cover, width, s.width, s.height)
            if strut is None:
                out.append(Finding("ERROR", f"{s.path.name}: the piece at {_where(s, isl)} has no hidden route to the "
                                            "frame: move it so a sheet in front covers a strut, or join it in the design"))
                continue
            x0, y0, x1, y1 = strut.bounds
            s.parts = s.parts.union(strut)
            s.struts.append(strut)
            out.append(Finding("INFO", f"{s.path.name}: piece at {_where(s, isl)} -> {x1 - x0:.1f} x {y1 - y0:.1f} mm "
                                       "strut, hidden"))
        if s.struts:
            write_cuts(s.path, s.parts, cut_color)
    return out


def write_cuts(path: Path, parts: BaseGeometry, cut_color: str = CUT) -> None:
    """Replace the cut paths of an SVG by the outlines of `parts` (mm, Y up), one closed red hairline per ring.
    Everything else in the file stays."""
    for prefix, uri in {m.group(1): m.group(2) for m in
                        re.finditer(r'xmlns:(\w+)="([^"]+)"', path.read_text(encoding="utf-8"))}.items():
        ET.register_namespace(prefix, uri)
    ET.register_namespace("", SVG_NS)
    tree = ET.parse(path)
    root = tree.getroot()
    _drop_cuts(root, {"stroke": "none"}, cut_color.lower())
    _, _, m, _ = document(root)
    inv = np.linalg.inv(m)  # mm, Y up -> user units

    def d(ring) -> str:
        c = np.asarray(ring.coords)[:-1]
        u = (inv @ np.column_stack([c, np.ones(len(c))]).T).T[:, :2]
        return "M " + " L ".join(f"{x:.3f},{y:.3f}" for x, y in u) + " Z"

    stroke = 0.1 / float(np.sqrt(abs(np.linalg.det(m[:2, :2]))))  # 0.1 mm in user units
    g = ET.SubElement(root, f"{{{SVG_NS}}}g", {"id": "cut"})
    for p in polygons(parts.simplify(0)):  # tolerance 0: only points on a straight line go
        for ring in (p.exterior, *p.interiors):
            ET.SubElement(g, f"{{{SVG_NS}}}path", {"d": d(ring), "fill": "none", "stroke": cut_color,
                                                   "stroke-width": f"{stroke:.4g}"})
    tree.write(path, encoding="utf-8", xml_declaration=True)


def _drop_cuts(el, style: dict, cut_color: str) -> None:
    for child in list(el):
        st = {**style, **_style(child)}
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in ("g", "a", "switch"):
            _drop_cuts(child, st, cut_color)
        elif tag in ("path", "rect", "circle", "ellipse", "line", "polyline", "polygon") and \
                _color(st.get("stroke")) == cut_color:
            el.remove(child)
