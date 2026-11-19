"""Shared by the G-Codile Inkscape extensions: the stored machining, page size, outlines in mm, job.json.

Uses only inkex (shipped with Inkscape 1.2 and newer). The attributes in the G-Codile namespace are the
truth about what an object is machined as; the stroke colour is only a hint for the eye.
"""
import json
import os
import re
import shutil

import inkex
from inkex import bezier

NS = "https://github.com/MoritzHauer/cnc-gcodile/inkscape"
inkex.NSS["gcodile"] = NS
KIND = inkex.addNS("kind", "gcodile")
DEPTH = inkex.addNS("depth", "gcodile")

# kind: (plain name, stroke colour hint, needs a depth)
KINDS = {
    "cut_out": ("Cut out", "#d40000", False),
    "cut_hole": ("Cut hole", "#ff6600", False),
    "pocket": ("Pocket", "#0044aa", True),
    "engrave": ("Engrave along the line", "#008000", True),
}
NONE_COLOUR = "#999999"
FLAT = 0.05     # mm: curves become straight pieces at most this far from the curve
CLOSE = 0.01    # mm: a path whose end is this close to its start counts as closed
MM = {"mm": 1.0, "cm": 10.0, "q": 0.25, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96}
NOT_A_PATH = (inkex.TextElement, inkex.FlowRoot, inkex.Image, inkex.Use)


class Refused(Exception):
    """Drawing problems, said in plain words: `reasons` holds them as strings or {"text", "label"}."""

    def __init__(self, *reasons):
        super().__init__(*reasons)
        self.reasons = list(reasons)


def label(el) -> str:
    return el.get(inkex.addNS("label", "inkscape")) or el.get("id") or "(no name)"


def page_mm(svg):
    """(width mm, height mm, mm per user unit x, mm per user unit y, viewBox x, viewBox y)."""
    size = []
    for attr in ("width", "height"):
        value = (svg.get(attr) or "").strip()
        m = re.fullmatch(r"([0-9.]+(?:[eE][-+]?[0-9]+)?)\s*([a-zA-Z]+)", value)
        if not m or m.group(2).lower() not in MM:
            raise Refused("The drawing has no real-world size: its page width and height have no unit. Open "
                          "File > Document Properties and set the page size in mm.")
        size.append(float(m.group(1)) * MM[m.group(2).lower()])
    vb = (svg.get("viewBox") or "").replace(",", " ").split()
    vx, vy, vw, vh = [float(v) for v in vb] if len(vb) == 4 else (0.0, 0.0, size[0] / MM["px"], size[1] / MM["px"])
    return size[0], size[1], size[0] / vw, size[1] / vh, vx, vy


def shapes_in(elements, refusal=None):
    """(shape elements, sentences for objects that must become a path first) of the selection, groups opened."""
    shapes, refused = [], []
    for el in elements:
        if isinstance(el, NOT_A_PATH):
            refused.append(refusal(el) if refusal else reason({
                "text": "A text, image or clone. Convert it to a path first (Path > Object to "
                        "Path), then set its machining again.", "label": label(el)}))
        elif isinstance(el, inkex.Group):
            s, r = shapes_in(list(el), refusal)
            shapes += s
            refused += r
        elif isinstance(el, inkex.ShapeElement) and hasattr(el, "path"):
            shapes.append(el)
    return shapes, refused


def set_machining(el, kind: str, depth: float, width: str = "0.5") -> None:
    """Store the machining on the element. The stroke colour becomes the hint; a shape without a visible stroke
    gets one `width` wide (user units), a visible stroke keeps its width."""
    style = el.style
    if style.get("stroke") in (None, "", "none"):
        style["stroke-width"] = width
    if kind == "none":
        el.attrib.pop(KIND, None)
        el.attrib.pop(DEPTH, None)
        style["stroke"] = NONE_COLOUR
        return
    el.set(KIND, kind)
    if KINDS[kind][2]:
        el.set(DEPTH, f"{depth:g}")
    else:
        el.attrib.pop(DEPTH, None)
    style["stroke"] = KINDS[kind][1]


# the choices of the Machining window, in its order and wording: (kind, wording, colour hint, needs a depth)
CHOICES = [
    ("cut_out", "Cut out (outside of the shape, goes through)", KINDS["cut_out"][1], False),
    ("cut_hole", "Cut hole (inside of the shape, goes through)", KINDS["cut_hole"][1], False),
    ("pocket", "Pocket (clear the inside to a depth)", KINDS["pocket"][1], True),
    ("engrave", "Engrave along the line (to a depth)", KINDS["engrave"][1], True),
    ("none", "Not machined", NONE_COLOUR, False),
]


def machining_of(el):
    """(kind, depth) as set_machining stored it: kind is a KINDS key, "none" for a shape set to Not machined (no
    kind, grey hint) or None when nothing is set; depth is a number for Pocket and Engrave, else None."""
    kind = el.get(KIND)
    if kind in KINDS:
        if not KINDS[kind][2]:
            return kind, None
        try:
            depth = float(el.get(DEPTH))
        except (TypeError, ValueError):
            depth = None
        return kind, depth if depth and depth > 0 else None
    if kind is None and _colour(el.style.get("stroke")) == NONE_COLOUR:
        return "none", None
    return None, None


def _colour(value) -> str:
    """A stroke colour as #rrggbb ("#999" too), or "" when it is none or not a plain colour."""
    try:
        return str(inkex.Color(value)).lower() if value else ""
    except (inkex.colors.ColorError, ValueError, TypeError):
        return ""


def describe(kind, depth) -> str:
    """What a shape is set to now, in the Machining window's words."""
    if kind is None:
        return "Not set"
    if kind == "none":
        return "Not machined"
    if KINDS[kind][2]:
        return f"{KINDS[kind][0]}, {depth:g} mm deep" if depth else f"{KINDS[kind][0]}, no depth"
    return KINDS[kind][0]


def targets(current, kind=None, depth=None, fallback=3.0):
    """What Apply sets on each shape: (kind, depth), or None to leave the shape as it is.

    `current` holds each shape's (kind, depth) from machining_of. `kind` and `depth` are what the user changed in
    the window, None for unchanged: an unchanged kind keeps each shape's own kind, an unchanged depth keeps each
    shape's own depth. A shape that gets a depth kind but has no depth of its own gets `fallback`, the depth the
    window shows. A shape whose setting would stay the same is left alone, and so is a shape that is not set when
    no kind was chosen."""
    out = []
    for own_kind, own_depth in current:
        new_kind = kind or own_kind
        if new_kind is None:
            out.append(None)
            continue
        new_depth = None
        if new_kind != "none" and KINDS[new_kind][2]:
            new_depth = depth if depth is not None else own_depth if own_depth is not None else fallback
        out.append(None if (new_kind, new_depth) == (own_kind, own_depth) else (new_kind, new_depth))
    return out


def rings_mm(el, page, flat=None, close=CLOSE, precision=4):
    """The object's outlines in mm, page bottom-left = 0,0, Y up: list of (points, closed)."""
    _, h, sx, sy, vx, vy = page
    path = el.path.to_absolute().transform(el.composed_transform())
    if flat is not None:
        # Inlay accuracy is in physical mm, after *all* transforms (also unequal page scales).
        path = path.transform(inkex.Transform(f"matrix({sx},0,0,{-sy},{-vx * sx},{h + vy * sy})"))
    csp = path.to_superpath()
    bezier.cspsubdiv(csp, FLAT / min(sx, sy) if flat is None else flat)
    out = []
    for i, sub in enumerate(csp):
        pts = []
        for node in sub:
            x, y = node[1]
            p = (round((x - vx) * sx, precision), round(h - (y - vy) * sy, precision)) if flat is None else (
                round(x, precision), round(y, precision))   # SVG Y down -> router Y up, exactly once
            if not pts or p != pts[-1]:
                pts.append(p)
        if len(pts) < 2:
            continue
        closed = _closed(path, i) or _dist(pts[0], pts[-1]) <= close
        if closed and _dist(pts[0], pts[-1]) <= close:
            pts = pts[:-1]
        out.append((pts, closed))
    return out


def _closed(path, index: int) -> bool:
    """Whether the index-th subpath ends with Z."""
    n, last = -1, False
    for seg in path:
        if seg.letter in "Mm":
            if n == index:
                return last
            n += 1
            last = False
        else:
            last = seg.letter in "Zz"
    return last if n == index else False


def _dist(a, b) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _area(pts) -> float:
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))


def _inside(pt, ring) -> bool:
    x, y, hit = pt[0], pt[1], False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def operations(svg, page):
    """The job.json operations of every machined object in the drawing, and refusals for objects it can't use."""
    ops, problems = [], []
    for el in svg.descendants():
        kind = el.get(KIND)
        if kind is None or kind not in KINDS:
            continue
        if isinstance(el, NOT_A_PATH):
            problems.append({"text": "A text, image or clone. Convert it to a path first (Path > Object to Path).",
                             "label": label(el)})
            continue
        if not hasattr(el, "path"):
            continue
        rings = rings_mm(el, page)
        op = {"kind": kind, "id": el.get("id"), "label": label(el)}
        if KINDS[kind][2]:
            op["depth"] = float(el.get(DEPTH) or 0)
        if not rings:
            problems.append({"text": "The shape is empty.", "label": label(el)})
            continue
        if kind == "engrave":
            op["lines"] = [pts + pts[:1] if closed else pts for pts, closed in rings]
        else:
            rings.sort(key=lambda r: -abs(_area(r[0])))
            outer = rings[0][0]
            op["open"] = not all(closed for _, closed in rings)
            op["outer"] = outer
            op["holes"] = [pts for pts, _ in rings[1:]]
            if any(not _inside(p[0], outer) for p in op["holes"]):
                problems.append({"text": "It holds several separate shapes. Split it (Path > Break Apart) and "
                                         "set the machining on each.", "label": label(el)})
                continue
        ops.append(op)
    return ops, problems


def job_data(svg, name, thickness, cutter, machine, tabs, air_frame):
    page = page_mm(svg)
    ops, problems = operations(svg, page)
    if problems:
        raise Refused(*problems)
    return {"format": "gcodile-job", "version": 1, "units": "mm", "name": name,
            "stock": {"width": round(page[0], 4), "height": round(page[1], 4), "thickness": thickness},
            "cutter": cutter, "machine": machine,
            "options": {"tabs": bool(tabs), "air_frame": bool(air_frame)},
            "operations": ops}


def program():
    """The gcodile program: $GCODILE, the path the install script recorded, or gcodile on the PATH."""
    if os.environ.get("GCODILE"):
        return os.environ["GCODILE"]
    conf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gcodile.conf")
    if os.path.exists(conf):
        with open(conf, encoding="utf-8") as f:
            path = f.read().strip()
        if path:
            return path
    return shutil.which("gcodile")


NOT_MADE = "Not made. Fix these and try again:"


def safe_name(text: str) -> str:
    """The file name the engine uses for a drawing (same rule as gcodile.package._name)."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-") or "router"


def outputs(name: str):
    """Every file a packaged build writes for a drawing (same list as gcodile.package.outputs)."""
    return [f"{name}.nc", f"{name}.png", f"{name}.svg", f"{name}_milled.png", f"{name}_milled.jpg", "SETUP.md"]


def clear(out_dir: str, name: str) -> None:
    """Remove exactly the files of an earlier run for this drawing, nothing else in the folder."""
    for f in outputs(name):
        path = os.path.join(out_dir, f)
        if os.path.isfile(path):
            os.remove(path)


def cutter_name(cutter_id: str) -> str:
    """flat-4mm-2f -> Flat 4 mm, 2 flutes."""
    m = re.fullmatch(r"(\w+)-([0-9.]+)mm-(\d+)f", cutter_id)
    if not m:
        return cutter_id
    flutes = int(m.group(3))
    return f"{m.group(1).capitalize()} {m.group(2)} mm, {flutes} flute{'s' if flutes != 1 else ''}"


def shape_lines(data):
    """One line per machined shape: its name, what is done, the depth."""
    out = []
    for op in data["operations"]:
        what = KINDS[op["kind"]][0]
        depth = f"{op['depth']:g} mm deep" if KINDS[op["kind"]][2] else "through the board"
        out.append(f"{op['label']}: {what}, {depth}")
    return out


def reason(p) -> str:
    """A refusal as one line, with the shape it concerns."""
    if isinstance(p, str):
        return p
    return p["text"] + (f" (shape: {p['label']})" if p.get("label") else "")


# the files of a ready run, router file first, with what each one is for
FILES = (("nc", "the router file, this one goes to the machine"), ("setup", "the setup sheet, read it at the machine"),
         ("milled", "the simulated board"), ("preview", "the cutter's path"))


def ready_report(result, data, out_dir):
    """(headline, picture, [(heading, lines)]) of a router file that is ready."""
    st, files = data["stock"], result["files"]
    sections = [
        ("Made for", [f"A board of {st['width']:g} x {st['height']:g} mm, {st['thickness']:g} mm thick "
                      "(measure your board: it must be this thick)",
                      f"Cutter: {cutter_name(data['cutter'])}"]),
        ("What the router does", shape_lines(data)),
        ("At the machine", [f"Zero point: {result['zero_point']}.",
                            f"Run time: about {result['minutes']:g} minutes (an estimate)."]),
    ]
    if result.get("warnings"):
        sections.append(("Look at these before you start", [reason(p) for p in result["warnings"]]))
    rows = [f"Folder: {out_dir}"]
    rows += [f"{os.path.basename(files[k])}: {what}" for k, what in FILES if files.get(k)]
    sections.append(("Files", rows))
    return "Router file ready", files.get("milled") or files.get("preview"), sections


def not_made_report(reasons, picture=None):
    return NOT_MADE, picture, [("", [reason(p) for p in reasons])]


def as_text(headline, picture, sections) -> str:
    """The plain message Inkscape shows when the result window cannot be opened."""
    lines = [headline]
    for heading, rows in sections:
        lines.append("")
        if heading:
            lines.append(f"{heading}:")
        lines += [f"- {r}" for r in rows]
    if picture:
        lines += ["", f"Picture: {picture}"]
    return "\n".join(lines)


def parse_result(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None
