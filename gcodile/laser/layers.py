"""LightBurn's colour layers, and a hand-off SVG with one colour per layer.

LightBurn puts every vector of one colour on one layer, and the layer says what the laser does with it: Fill
(scan the area), Line (follow the path) or a cut (a line run slowly enough to go through). Power and speed are set
per layer in LightBurn, never here. T1 and T2 are tool layers: they are shown, never burnt.

The palette is LightBurn's default colours for the layers named here (VERIFY against your LightBurn: Edit >
Settings, or the colour buttons under the canvas).
"""
from __future__ import annotations

from pathlib import Path

from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry

from ..raster import polygons

PALETTE = {  # layer -> colour, VERIFY: LightBurn's defaults
    "00": "#000000", "01": "#0000ff", "02": "#ff0000", "03": "#00e000", "04": "#d0d000", "05": "#ff8000",
    "06": "#00e0e0", "07": "#ff00ff", "08": "#b4b4b4", "09": "#0000a0", "T1": "#f36926", "T2": "#0c96d9",
}
TOOL_LAYERS = ("T1", "T2")
MODES = ("fill", "line", "cut")  # what the layer does: Fill, Line, or a Line that cuts through
HAIRLINE = 0.1                   # mm stroke width of line and cut paths


def lines(g: BaseGeometry | None) -> list[LineString]:
    """The single-stroke lines in a geometry (its areas left out), like raster.polygons for areas."""
    if g is None or g.is_empty:
        return []
    if isinstance(g, LineString):
        return [g] if g.length > 0 else []
    return [ln for part in getattr(g, "geoms", []) for ln in lines(part)]


def write_layers(path: Path, width: float, height: float, layers: list[tuple[str, str, BaseGeometry]],
                 name: str = "") -> Path:
    """`layers`: (layer, mode, geometry) in mm, Y up, inside 0..width x 0..height. Fill areas are filled paths,
    line and cut areas their outlines as hairlines, lines (single strokes) open hairline paths."""
    def xy(coords) -> str:
        return " L ".join(f"{x:.3f},{height - y:.3f}" for x, y in coords)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.3f}mm" height="{height:.3f}mm" '
           f'viewBox="0 0 {width:.3f} {height:.3f}" data-name="{name}">']
    for layer, mode, g in layers:
        if g is None or g.is_empty:
            continue
        rgb = PALETTE[layer]
        out.append(f'  <g id="layer-{layer}" data-mode="{mode}">')
        areas = polygons(g)
        if mode == "fill" and areas:
            d = " ".join("M " + xy(r.coords[:-1]) + " Z" for q in areas for r in (q.exterior, *q.interiors))
            out.append(f'    <path d="{d}" fill="{rgb}" fill-rule="evenodd" stroke="none"/>')
        elif areas:
            out += [f'    <path d="M {xy(r.coords[:-1])} Z" fill="none" stroke="{rgb}" stroke-width="{HAIRLINE}"/>'
                    for q in areas for r in (q.exterior, *q.interiors)]
        out += [f'    <path d="M {xy(ln.coords)}" fill="none" stroke="{rgb}" stroke-width="{HAIRLINE}"/>'
                for ln in lines(g)]
        out.append("  </g>")
    out += ["</svg>", ""]
    path.write_text("\n".join(out), encoding="utf-8")
    return path
