"""Laser hand-off files: SVG with one colour per operation (LightBurn convention), and a reader for them.

Writer: document size and viewBox in mm, so 1 unit = 1 mm. Cut = red hairline (#ff0000, 0.1 mm, no fill),
one closed subpath per ring. Engrave = black fill (#000000, even-odd, no stroke). LightBurn maps each
colour to a layer; power and speed come from its material library.

Reader: the checker and the burn simulation work on the parsed file, not on our geometry, so they judge
what the laser software will import, and they work for files from other software too. It understands
path (all commands), rect, circle, ellipse, line, polyline, polygon, groups with fill/stroke inheritance,
`style` attributes and transforms. What it does not understand is reported, never silently ignored.
Coordinates come back in mm with Y up (0 = bottom edge of the document), like the rest of gcodile.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from ..raster import polygons

CUT = "#ff0000"
ENGRAVE = "#000000"
UNITS = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96, "": 25.4 / 96}
SKIP = {"defs", "clipPath", "mask", "symbol", "marker", "pattern", "metadata", "title", "desc", "style",
        "linearGradient", "radialGradient", "filter"}


def write_svg(path: Path, width: float, height: float, cut: BaseGeometry, engrave: BaseGeometry | None = None,
              name: str = "") -> Path:
    """`cut` and `engrave` in mm, Y up, inside 0..width x 0..height."""
    def d(geom: BaseGeometry) -> str:
        return " ".join("M " + " L ".join(f"{x:.3f},{height - y:.3f}" for x, y in ring.coords[:-1]) + " Z"
                        for p in polygons(geom) for ring in (p.exterior, *p.interiors))
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.3f}mm" height="{height:.3f}mm" '
           f'viewBox="0 0 {width:.3f} {height:.3f}" data-name="{name}">']
    if engrave is not None and not engrave.is_empty:
        out.append(f'  <g id="engrave"><path d="{d(engrave)}" fill="{ENGRAVE}" fill-rule="evenodd" stroke="none"/></g>')
    out.append('  <g id="cut">')
    for p in polygons(cut):
        for ring in (p.exterior, *p.interiors):
            ring_d = "M " + " L ".join(f"{x:.3f},{height - y:.3f}" for x, y in ring.coords[:-1]) + " Z"
            out.append(f'    <path d="{ring_d}" fill="none" stroke="{CUT}" stroke-width="0.1"/>')
    out += ["  </g>", "</svg>", ""]
    path.write_text("\n".join(out), encoding="utf-8")
    return path


# ---------------------------------------------------------------- reading

@dataclass
class SubPath:
    points: np.ndarray      # (n, 2) mm, Y up
    closed: bool
    where: str              # element, for messages


@dataclass
class SvgFile:
    width: float            # mm
    height: float
    cuts: list[SubPath] = field(default_factory=list)                    # strokes in the cut colour
    fills: list[tuple[list[SubPath], str]] = field(default_factory=list)  # engraved fills: subpaths, colour
    lines: list[tuple[SubPath, float, str]] = field(default_factory=list)  # engraved strokes: width mm, colour
    problems: list[str] = field(default_factory=list)   # things that make the file unsafe to judge
    warnings: list[str] = field(default_factory=list)   # things the laser software may treat differently
    notes: list[str] = field(default_factory=list)
    white: int = 0                                       # white fills (hide things only in image mode)
    knockouts: list[tuple[int, list[SubPath]]] = field(default_factory=list)  # white fills: len(fills) then, subpaths
    texts: list[tuple[float, float, float]] = field(default_factory=list)  # <text>: font size mm, x, y mm (Y up)
    cut_color: str = CUT

    def engrave(self) -> BaseGeometry:
        """Filled engrave areas as polygons (even-odd within each element)."""
        out = []
        for subs, _ in self.fills:
            g: BaseGeometry = Polygon()
            for s in subs:
                if len(s.points) >= 3:
                    g = g.symmetric_difference(Polygon(s.points).buffer(0))
            out.append(g)
        return unary_union(out) if out else Polygon()

    def parts(self) -> BaseGeometry:
        """The material that stays: closed cut paths, even-odd (outlines with their holes)."""
        g: BaseGeometry = Polygon()
        for s in self.cuts:
            if s.closed and len(s.points) >= 3:
                g = g.symmetric_difference(Polygon(s.points).buffer(0))
        return g


def read_svg(source: Path | str, cut_color: str = CUT) -> SvgFile:
    text = Path(source).read_text(encoding="utf-8", errors="replace") if isinstance(source, Path) else source
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        f = SvgFile(0.0, 0.0, cut_color=cut_color.lower())
        f.problems.append(f"invalid SVG/XML: {e}")
        return f
    width, height, m, wu = document(root)
    f = SvgFile(width, height, cut_color=cut_color.lower())
    if not root.get("width") or wu in ("", "px", "pt", "%"):
        f.warnings.append(f"document size in {wu or 'no units'}: the scale depends on the importer's DPI (72 vs 96). "
                          "Use mm.")
    _walk(root, m, {"fill": "#000000", "stroke": "none", "stroke-width": "1", "display": "inline",
                    "visibility": "visible", "font-size": "16"}, f, cut_color.lower())
    clip = "clipPath/mask used: vectors are NOT clipped by laser software, hidden parts get burned"
    if clip not in f.warnings and any(el.tag.rsplit("}", 1)[-1] in ("clipPath", "mask") for el in root.iter()):
        f.warnings.append(clip)  # also one inside <defs>, which the walk skips
    return f


def document(root) -> tuple[float, float, np.ndarray, str]:
    """Width and height in mm, the matrix from user units to mm with Y up, and the unit of the width."""
    w, wu = _length(root.get("width"))
    h, hu = _length(root.get("height"))
    vb = [float(v) for v in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if v] or None
    if vb and len(vb) == 4:
        width = w * UNITS.get(wu, 25.4 / 96) if w else vb[2] * 25.4 / 96
        height = h * UNITS.get(hu, 25.4 / 96) if h else vb[3] * 25.4 / 96
        base = np.array([[width / vb[2], 0, -vb[0] * width / vb[2]],
                         [0, height / vb[3], -vb[1] * height / vb[3]], [0, 0, 1]])
    else:
        width, height = (w or 0) * UNITS.get(wu, 25.4 / 96), (h or 0) * UNITS.get(hu, 25.4 / 96)
        base = np.diag([25.4 / 96, 25.4 / 96, 1.0])
    flip = np.array([[1, 0, 0], [0, -1, height], [0, 0, 1]])  # document Y down -> Y up
    return width, height, flip @ base, wu


def _walk(el, m, style, f: SvgFile, cut_color: str) -> None:
    for child in el:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in SKIP:
            if tag in ("clipPath", "mask"):
                f.warnings.append("clipPath/mask used: vectors are NOT clipped by laser software, hidden parts get burned")
            if tag == "style":
                f.warnings.append("CSS <style> rules are not read here: colours set by classes are not checked")
            continue
        st = dict(style)
        st.update(_style(child))
        mm = m @ _transform(child.get("transform", ""), f) if child.get("transform") else m
        if st.get("display") == "none" or st.get("visibility") in ("hidden", "collapse"):
            f.warnings.append(f"hidden <{tag}>: most laser software still cuts or engraves it")
        if tag in ("g", "a", "switch", "svg"):
            _walk(child, mm, st, f, cut_color)
        elif tag == "text":
            f.warnings.append("<text> element: convert text to paths (fonts differ between machines)")
            x, y = (mm @ np.array([_number(child.get("x")), _number(child.get("y")), 1.0]))[:2]
            scale_y = float(np.hypot(mm[0, 1], mm[1, 1]))  # the font size runs along the text's y axis
            size = _number(st.get("font-size")) * scale_y
            if size > 0:  # a keyword size (medium, larger) is not judged
                f.texts.append((size, float(x), float(y)))
        elif tag == "image":
            f.notes.append("embedded raster image: engraved as an image; check it on its own")
        elif tag == "use":
            f.warnings.append("<use> clone: some importers drop clones, and this reader does not follow them; unlink it")
        elif tag in ("path", "rect", "circle", "ellipse", "line", "polyline", "polygon"):
            mm_per_unit = float(np.sqrt(abs(np.linalg.det(mm[:2, :2])))) or 1.0
            subs = _subpaths(child, tag, mm, f, mm_per_unit)
            if not subs:
                continue
            stroke, fill = _color(st.get("stroke")), _color(st.get("fill"))
            where = f"<{tag}{' id=' + child.get('id') if child.get('id') else ''}>"
            for s in subs:
                s.where = where
            sw = _number(st.get("stroke-width", "1")) * mm_per_unit
            if stroke == cut_color:
                f.cuts += subs
                if fill not in (None, "#ffffff"):
                    f.warnings.append(f"cut shape {where} also has a fill ({fill}): it may be engraved as well")
                if sw > 0.25:
                    f.notes.append(f"cut stroke {sw:.2f} mm wide in {where}: some drivers only cut hairlines (<= 0.1 mm)")
                continue
            if fill == "#ffffff":
                f.white += 1
                f.knockouts.append((len(f.fills), subs))
            elif fill and tag not in ("line", "polyline"):
                f.fills.append((subs, fill))
            if stroke:
                f.lines += [(s, sw, stroke) for s in subs]
        elif tag not in ("title", "desc"):
            f.notes.append(f"<{tag}> ignored")


def _style(el) -> dict[str, str]:
    out = {k: el.get(k) for k in ("fill", "stroke", "stroke-width", "display", "visibility", "fill-rule", "font-size")
           if el.get(k) is not None}
    for decl in (el.get("style") or "").split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _color(v: str | None) -> str | None:
    if v is None or v.strip() in ("none", "transparent", ""):
        return None
    v = v.strip()
    m = re.fullmatch(r"rgb\(\s*([\d.]+)(%?)\s*,\s*([\d.]+)(%?)\s*,\s*([\d.]+)(%?)\s*\)", v)
    if m:
        vals = [float(m.group(i)) * (2.55 if m.group(i + 1) else 1) for i in (1, 3, 5)]
        return "#" + "".join(f"{min(255, round(c)):02x}" for c in vals)
    from matplotlib.colors import to_hex

    try:
        return to_hex(v).lower()
    except ValueError:
        return v.lower()


def _length(v: str | None) -> tuple[float | None, str]:
    if not v:
        return None, ""
    m = re.fullmatch(r"\s*([-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*([a-z%]*)\s*", v)
    return (float(m.group(1)), m.group(2)) if m else (None, "")


def _number(v: str | None) -> float:
    n, unit = _length(v)
    return (n or 0.0) * (UNITS[unit] / UNITS["px"] if unit in UNITS and unit else 1.0)


def _transform(text: str, f: SvgFile) -> np.ndarray:
    m = np.eye(3)
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text):
        a = [float(v) for v in re.split(r"[\s,]+", args.strip()) if v]
        if name == "matrix" and len(a) == 6:
            t = np.array([[a[0], a[2], a[4]], [a[1], a[3], a[5]], [0, 0, 1]])
        elif name == "translate":
            t = np.array([[1, 0, a[0]], [0, 1, a[1] if len(a) > 1 else 0], [0, 0, 1]])
        elif name == "scale":
            t = np.diag([a[0], a[1] if len(a) > 1 else a[0], 1])
        elif name == "rotate":
            c, s = math.cos(math.radians(a[0])), math.sin(math.radians(a[0]))
            t = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
            if len(a) == 3:
                t = (np.array([[1, 0, a[1]], [0, 1, a[2]], [0, 0, 1]]) @ t
                     @ np.array([[1, 0, -a[1]], [0, 1, -a[2]], [0, 0, 1]]))
        elif name in ("skewX", "skewY"):
            k = math.tan(math.radians(a[0]))
            t = (np.array([[1, k, 0], [0, 1, 0], [0, 0, 1]]) if name == "skewX"
                 else np.array([[1, 0, 0], [k, 1, 0], [0, 0, 1]]))
        else:
            f.problems.append(f"transform {name}({args}) not understood")
            continue
        m = m @ t
    return m


TOKEN = re.compile(r"([MmZzLlHhVvCcSsQqTtAa])|([-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?)")


def _subpaths(el, tag: str, m: np.ndarray, f: SvgFile, mm_per_unit: float) -> list[SubPath]:
    """Flattened subpaths of one element, in mm (curves every ~0.1 mm)."""
    g = lambda k, d=0.0: _number(el.get(k)) if el.get(k) is not None else d
    step = 0.1 / mm_per_unit  # in user units
    raw: list[tuple[list, bool]] = []
    if tag == "path":
        raw = _path_d(el.get("d", ""), step, f)
    elif tag == "rect":
        x, y, w, h = g("x"), g("y"), g("width"), g("height")
        rx, ry = g("rx", -1), g("ry", -1)
        rx, ry = (ry if rx < 0 else rx), (rx if ry < 0 else ry)
        rx, ry = min(max(rx, 0), w / 2), min(max(ry, 0), h / 2)
        if rx > 0 and ry > 0:
            pts = []
            for cx, cy, a0 in ((x + w - rx, y + ry, -90), (x + w - rx, y + h - ry, 0), (x + rx, y + h - ry, 90),
                               (x + rx, y + ry, 180)):
                for t in np.linspace(math.radians(a0), math.radians(a0 + 90), 12):
                    pts.append((cx + rx * math.cos(t), cy + ry * math.sin(t)))
            raw = [(pts, True)]
        elif w > 0 and h > 0:
            raw = [([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], True)]
    elif tag in ("circle", "ellipse"):
        cx, cy = g("cx"), g("cy")
        rx = g("r") if tag == "circle" else g("rx")
        ry = g("r") if tag == "circle" else g("ry")
        n = max(16, int(2 * math.pi * max(rx, ry) / step))
        angles = np.linspace(0, 2 * math.pi, n, endpoint=False)
        raw = [(list(zip(cx + rx * np.cos(angles), cy + ry * np.sin(angles))), True)] if rx > 0 and ry > 0 else []
    elif tag == "line":
        raw = [([(g("x1"), g("y1")), (g("x2"), g("y2"))], False)]
    else:
        v = [float(n) for n in re.split(r"[\s,]+", (el.get("points") or "").strip()) if n]
        pts = list(zip(v[0::2], v[1::2]))
        raw = [(pts, tag == "polygon")] if len(pts) >= 2 else []
    out = []
    for pts, closed in raw:
        p = np.asarray(pts, dtype=float).reshape(-1, 2)
        p = (m @ np.column_stack([p, np.ones(len(p))]).T).T[:, :2]
        if not closed and len(p) > 2 and np.hypot(*(p[-1] - p[0])) < 0.05:
            closed = True  # ends on its start: closed, as a laser sees it
        if closed and len(p) > 1 and np.hypot(*(p[-1] - p[0])) < 1e-9:
            p = p[:-1]
        if len(p) >= 2:
            out.append(SubPath(p, closed, ""))
    return out


def _path_d(d: str, step: float, f: SvgFile) -> list[tuple[list, bool]]:
    toks = [(c, float(n) if n else None) for c, n in TOKEN.findall(d)]
    subs: list[tuple[list, bool]] = []
    cur: list = []
    pos = start = np.zeros(2)
    last_ctrl, cmd, i = None, None, 0

    def nums(k):
        nonlocal i
        vals = []
        while len(vals) < k:
            if i >= len(toks) or toks[i][0]:
                raise ValueError("missing numbers")
            vals.append(toks[i][1])
            i += 1
        return vals

    def flush(closed):
        nonlocal cur
        if len(cur) >= 2:
            subs.append((cur, closed))
        cur = []

    try:
        while i < len(toks):
            if toks[i][0]:
                cmd = toks[i][0]
                i += 1
            elif cmd is None:
                raise ValueError("number before a command")
            rel = cmd.islower()
            c = cmd.upper()
            if c == "Z":
                flush(True)
                pos, last_ctrl = start, None
                cur = []
                continue
            if c == "M":
                flush(False)
                p = np.array(nums(2)) + (pos if rel else 0)
                pos = start = p
                cur = [tuple(p)]
                cmd = "l" if rel else "L"  # further pairs are line-tos
                last_ctrl = None
                continue
            if not cur:
                cur = [tuple(pos)]
            if c in "LHV":
                if c == "L":
                    p = np.array(nums(2)) + (pos if rel else 0)
                elif c == "H":
                    x = nums(1)[0]
                    p = np.array([x + (pos[0] if rel else 0), pos[1]])
                else:
                    y = nums(1)[0]
                    p = np.array([pos[0], y + (pos[1] if rel else 0)])
                cur.append(tuple(p))
                pos, last_ctrl = p, None
            elif c in "CS":  # S reflects the previous C/S control point
                if c == "C":
                    v = nums(6)
                    c1, c2, p = (np.array(v[k:k + 2]) + (pos if rel else 0) for k in (0, 2, 4))
                else:
                    v = nums(4)
                    c1 = 2 * pos - last_ctrl[0] if last_ctrl and last_ctrl[1] == "c" else pos
                    c2, p = (np.array(v[k:k + 2]) + (pos if rel else 0) for k in (0, 2))
                cur += _bezier([pos, c1, c2, p], step)
                pos, last_ctrl = p, (c2, "c")
            elif c in "QT":  # T reflects the previous Q/T control point
                if c == "Q":
                    v = nums(4)
                    q, p = (np.array(v[k:k + 2]) + (pos if rel else 0) for k in (0, 2))
                else:
                    p = np.array(nums(2)) + (pos if rel else 0)
                    q = 2 * pos - last_ctrl[0] if last_ctrl and last_ctrl[1] == "q" else pos
                cur += _bezier([pos, pos + 2 / 3 * (q - pos), p + 2 / 3 * (q - p), p], step)
                pos, last_ctrl = p, (q, "q")
            elif c == "A":
                rx, ry, phi, large, sweep, x, y = nums(7)
                p = np.array([x, y]) + (pos if rel else 0)
                cur += _arc(pos, p, abs(rx), abs(ry), phi, bool(large), bool(sweep), step)
                pos, last_ctrl = p, None
            else:
                raise ValueError(f"command {cmd}")
    except ValueError as e:
        f.problems.append(f"path data not understood ({e}): '{d[:60]}'")
    flush(False)
    return subs


def _bezier(p, step):
    p = np.asarray([np.asarray(v, dtype=float) for v in p])
    n = max(4, int(np.ceil(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1)) / step)))
    n = min(n, 2000)
    t = np.linspace(0, 1, n + 1)[1:, None]
    pts = (1 - t) ** 3 * p[0] + 3 * (1 - t) ** 2 * t * p[1] + 3 * (1 - t) * t ** 2 * p[2] + t ** 3 * p[3]
    return [tuple(v) for v in pts]


def _arc(p0, p1, rx, ry, phi, large, sweep, step):
    """SVG elliptical arc (endpoint parameterisation, SVG spec F.6.5) as points after p0."""
    if rx == 0 or ry == 0 or np.allclose(p0, p1):
        return [tuple(p1)]
    c, s = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (p0 - p1) / 2
    x1, y1 = c * dx + s * dy, -s * dx + c * dy
    lam = x1 ** 2 / rx ** 2 + y1 ** 2 / ry ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx ** 2 * ry ** 2 - rx ** 2 * y1 ** 2 - ry ** 2 * x1 ** 2
    k = math.sqrt(max(0.0, num / (rx ** 2 * y1 ** 2 + ry ** 2 * x1 ** 2)))
    if large == sweep:
        k = -k
    cx1, cy1 = k * rx * y1 / ry, -k * ry * x1 / rx
    cx, cy = c * cx1 - s * cy1 + (p0[0] + p1[0]) / 2, s * cx1 + c * cy1 + (p0[1] + p1[1]) / 2
    ang = lambda ux, uy, vx, vy: math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
    t0 = ang(1, 0, (x1 - cx1) / rx, (y1 - cy1) / ry)
    dt = ang((x1 - cx1) / rx, (y1 - cy1) / ry, (-x1 - cx1) / rx, (-y1 - cy1) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = max(4, min(2000, int(abs(dt) * max(rx, ry) / step)))
    out = []
    for t in t0 + dt * np.linspace(0, 1, n + 1)[1:]:
        x, y = rx * math.cos(t), ry * math.sin(t)
        out.append((c * x - s * y + cx, s * x + c * y + cy))
    out[-1] = tuple(p1)
    return out
