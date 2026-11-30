"""Drawings to edit in Inkscape and read back: one shape, or a layer's areas, as an SVG in mm.

Both kinds of projects use it: a code project's named object (gcodile.code), an image project's layer
(gcodile.workflow). The page is the picture's frame plus a margin, 1 unit = 1 mm. The bottom-left corner of the page
is a point of the picture, written into the file (gcodile:origin), so the drawing comes back where it was.

Each drawn area or line has its own stroke colour (red for a single object, one colour per role for a layer);
the reader takes the paths of one colour with the laser SVG reader (gcodile.laser.svg: all path commands,
transforms, styles, curves). The rest of the picture is drawn grey on a locked layer for reference and ignored.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .laser.svg import read_svg
from .problems import InputError
from .raster import polygons

PAD = 10.0                  # mm of page around the picture
RED = "#ff0000"             # a single object (the laser files' cut colour)
REFERENCE = "#9a9a9a"
NAMES = {"#ff0000": "red", "#0000ff": "blue", "#00a000": "green", "#000000": "black"}
NS = "https://github.com/MoritzHauer/cnc-gcodile"


class DrawingError(InputError):
    """A drawing that cannot be read back (the message says why)."""


@dataclass
class Drawn:
    """One editable item of a drawing: an area (polygons) or a line, with its stroke colour."""
    id: str
    label: str
    geom: BaseGeometry
    color: str = RED


def frame_of(geoms: list[BaseGeometry]) -> tuple[float, float, float, float]:
    """The page for these shapes, picture coordinates: their bounds plus PAD, on whole mm."""
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return 0.0, 0.0, 100.0, 100.0
    x0, y0, x1, y1 = unary_union(geoms).bounds
    return (math.floor(x0 - PAD), math.floor(y0 - PAD), math.ceil(x1 + PAD), math.ceil(y1 + PAD))


def page(frame, name: str, title: str, desc: str, drawn: list[Drawn], reference: list[tuple]) -> str:
    """The SVG. `reference`: (geometry, title, dashed, colour) drawn on the locked reference layer."""
    x0, y0, x1, y1 = frame
    w, h = x1 - x0, y1 - y0

    def d(g: BaseGeometry) -> str:
        pts = lambda cs: " L ".join(f"{x - x0:.3f},{y1 - y:.3f}" for x, y in cs)
        if isinstance(g, LineString):
            return "M " + pts(g.coords)
        return " ".join("M " + pts(r.coords[:-1]) + " Z" for q in polygons(g) for r in (q.exterior, *q.interiors))

    ref = []
    for g, t, dashed, color in reference:
        if g is not None and not g.is_empty:
            dash = ' stroke-dasharray="2,1"' if dashed else ""
            ref.append(f'    <path d="{d(g)}" fill="none" stroke="{color or REFERENCE}" stroke-width="0.25"{dash}>'
                       f'<title>{x(t)}</title></path>')
    items = []
    for it in drawn:
        g = it.geom.simplify(0.02)  # fewer nodes to edit, 0.02 mm off at most
        if not g.is_empty:
            items.append(f'    <path id="{x(it.id)}" d="{d(g)}" fill="none" stroke="{it.color}" stroke-width="0.3">'
                         f'<title>{x(it.label)}</title></path>')
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
        f'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" xmlns:gcodile="{NS}" '
        f'width="{w:g}mm" height="{h:g}mm" viewBox="0 0 {w:g} {h:g}" gcodile:object="{x(name)}" '
        f'gcodile:origin="{x0:g} {y0:g}" gcodile:size="{w:g} {h:g}">',
        f"  <title>{x(title)}</title>",
        f"  <desc>{x(desc)} Keep the page as it is: its bottom-left corner is the picture's point x {x0:g}, "
        f"y {y0:g} mm. Grey is the rest of the picture for reference and is ignored when the file is loaded back."
        f"</desc>",
        '  <g inkscape:groupmode="layer" inkscape:label="reference (ignored)" sodipodi:insensitive="true" '
        'id="reference">',
        *ref,
        "  </g>",
        f'  <g inkscape:groupmode="layer" inkscape:label="{x(name)}" id="object">',
        *items,
        "  </g>",
        "</svg>",
        ""])


def x(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def origin(text: str, fallback) -> tuple[tuple[float, float], list[str]]:
    """The picture point at the page's bottom-left corner, and notes (no origin, a resized page)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise DrawingError(f"not an SVG file: {e}") from None
    if root.tag.rsplit("}", 1)[-1] != "svg":
        raise DrawingError("not an SVG file: the root element is not <svg>")
    f = read_svg(text)
    notes = []
    o = (root.get(f"{{{NS}}}origin") or root.get("data-gcodile-origin") or "").split()
    size = (root.get(f"{{{NS}}}size") or "").split()
    if len(o) == 2:
        ox, oy = (float(v) for v in o)
    else:
        ox, oy = fallback[:2]
        notes.append(f"the file names no picture origin: its bottom-left corner is taken as x {ox:g}, y {oy:g} mm "
                     f"(the page of an exported drawing)")
        size = [fallback[2] - fallback[0], fallback[3] - fallback[1]]
    if len(size) == 2 and (abs(float(size[0]) - f.width) > 0.5 or abs(float(size[1]) - f.height) > 0.5):
        notes.append(f"the page changed from {float(size[0]):g} x {float(size[1]):g} mm to {f.width:.1f} x "
                     f"{f.height:.1f} mm: positions are measured from its bottom-left corner, check where it landed")
    return (ox, oy), notes


def parse(text: str, kind: str | None, fallback, color: str = RED, required: bool = True,
          what: str = "the object") -> tuple[BaseGeometry, list[str]]:
    """The paths of one stroke colour in picture coordinates, and notes for the user. `kind` is `area`, `line` or
    None (from the file: closed paths make an area). Not `required`: no path of that colour gives an empty area."""
    (ox, oy), notes = origin(text, fallback)
    f = read_svg(text, cut_color=color)
    name = f"{NAMES[color]} ({color})" if color in NAMES else color
    if f.problems:
        raise DrawingError("; ".join(f.problems))
    subs = [s for s in f.cuts if len(s.points) >= 2]
    if not subs:
        if required:
            raise DrawingError(f"no {name} path in the file: {what} is drawn with a {name} stroke")
        return Polygon(), notes
    for s in subs:  # a path whose ends meet is closed, even without Z
        if not s.closed and len(s.points) >= 3 and np.linalg.norm(s.points[0] - s.points[-1]) <= 0.2:
            s.closed = True
    if kind is None:
        kind = "line" if len(subs) == 1 and not subs[0].closed else "area"
    move = lambda g: affinity.translate(g, ox, oy)
    if kind == "line":
        if len(subs) != 1:
            raise DrawingError(f"{what} is one line: the file has {len(subs)} {NAMES.get(color, color)} paths")
        if subs[0].closed:
            raise DrawingError(f"{what} is an open line (a track): the {NAMES.get(color, color)} path is closed")
        return move(LineString(subs[0].points)), notes
    open_ = [s.where for s in subs if not s.closed]
    if open_:
        where = ", ".join(sorted(set(open_)))
        raise DrawingError(f"{len(open_)} {NAMES.get(color, color)} paths are open ({where}): an outline must "
                           f"be closed (Inkscape: select both end nodes and join them)")
    g: BaseGeometry = Polygon()
    for s in subs:  # even-odd: a closed path inside another is a hole
        if len(s.points) >= 3:
            g = g.symmetric_difference(Polygon(s.points).buffer(0))
    g = unary_union(polygons(g))
    if g.is_empty or g.area < 0.5:
        if required:
            raise DrawingError(f"the {NAMES.get(color, color)} paths enclose no area")
        return Polygon(), notes
    return move(g), notes
