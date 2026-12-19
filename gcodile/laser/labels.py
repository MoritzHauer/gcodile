"""The depth of each pocket as text to engrave: one SVG next to a milled layer's G-code.

The labels come from the same Pocket objects the G-code is made from, so they cannot disagree with it. The milled
shapes are in the file as a reference in their own group, never as cuts. Coordinates are those of the stock as
milled (X0 Y0 = front-left corner). The text is outlines, ready for a laser without any font.
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import quoteattr

from shapely import affinity
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from ..formats.svg import ENGRAVE
from ..raster import polygons
from ..shapes import text

REFERENCE = "#1f6feb"


def depth_text(depth: float) -> str:
    return f"{depth:g} mm"


def label_glyphs(layer, pocket, height: float | None = None) -> BaseGeometry:
    """The pocket's depth as outlines, centred on where the label sits, in picture coordinates."""
    glyphs = text(depth_text(pocket.depth), height or layer.depth_labels)
    x0, y0, x1, y1 = glyphs.bounds
    c = Point(pocket.label_at) if pocket.label_at else pocket.shape.intersection(layer.shape).representative_point()
    return affinity.translate(glyphs, c.x - (x0 + x1) / 2, c.y - (y0 + y1) / 2)


def write_depth_labels(layer, stock, matrix: list[float], path: Path) -> Path:
    """`matrix` moves picture coordinates into the job's G-code coordinates (Stack.placement), `stock.origin`
    then onto the stock: the SVG's origin is the stock's corner. The face that is up gets the labels;
    a mirrored layer gets mirrored positions, but text that reads."""
    h = stock.size_y
    ox, oy = stock.origin

    def d(geom: BaseGeometry) -> str:
        return " ".join("M " + " L ".join(f"{x + ox:.3f},{h - y - oy:.3f}" for x, y in ring.coords[:-1]) + " Z"
                        for p in polygons(geom) for ring in (p.exterior, *p.interiors))

    move = lambda g: affinity.affine_transform(g, matrix)
    pockets = layer.back_pockets or layer.pockets
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{stock.size_x:.3f}mm" height="{h:.3f}mm" '
           f'viewBox="0 0 {stock.size_x:.3f} {h:.3f}" data-name={quoteattr(layer.name)}>',
           '  <title>Depth labels: engrave the group depth-labels; the group milled-reference is for lining up only</title>',
           f'  <g id="milled-reference" data-operation="reference" fill="none" stroke="{REFERENCE}" stroke-width="0.1">',
           f'    <path id="outline" d="{d(move(layer.shape))}"/>']
    for p in pockets:
        out.append(f'    <path id={quoteattr("milled-" + p.label)} data-depth-mm="{p.depth:g}" '
                   f'd="{d(move(p.shape.intersection(layer.shape)))}"/>')
    out += ["  </g>", f'  <g id="depth-labels" data-operation="engrave" fill="{ENGRAVE}" stroke="none">']
    for p in pockets:
        c = Point(p.label_at) if p.label_at else p.shape.intersection(layer.shape).representative_point()
        at = move(c)
        glyphs = affinity.translate(label_glyphs(layer, p), at.x - c.x, at.y - c.y)
        out.append(f'    <path id={quoteattr("depth-" + p.label)} data-depth-mm="{p.depth:g}" '
                   f'data-text={quoteattr(depth_text(p.depth))} fill-rule="evenodd" d="{d(glyphs)}"/>')
    out += ["  </g>", "</svg>", ""]
    path.write_text("\n".join(out), encoding="utf-8")
    return path
