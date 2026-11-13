"""Selected filled drawing -> pair.json; command result -> the shared result window.

Only inkex and the standard library: geometry/depth/fit planning belongs to `gcodile inlay`.
"""
import json
import math
import os
import re
from copy import deepcopy

import gcodile_common as gc
import inkex

MADE = "Inlay pair made and checked"
NOT_MADE = "Inlay pair not made"
THICKNESS = "Enter the measured thickness of both boards. No router files were made."
FIXED = ("pair.json", "result.json", "checks.json", "SETUP.md", "pocket_milled.png", "plug_milled.png", "fit.png",
         "pair_preview.png", "plug_trim.svg")
NC_NAME = re.compile(r".+_0[1-4]_(pocket|plug)_.+\.nc")


def invalid(el):
    name = gc.label(el)
    return {"text": f"'{name}' must be a closed filled path without crossing edges. Close or simplify it before "
                    "making an inlay.", "label": name}


def not_path(el):
    name = gc.label(el)
    if isinstance(el, (inkex.TextElement, inkex.FlowRoot)):
        text = f"'{name}' is still text. In Inkscape choose Path → Object to Path, then try again."
    else:
        text = f"'{name}' must be converted to a path. In Inkscape choose Path → Object to Path, then try again."
    return {"text": text, "label": name}


def _touch(a, b, c, d):
    """Whether closed segments meet, including collinear overlap and an edge touching another edge."""
    if max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0]):
        return False
    if max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1]):
        return False

    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0


def filled_regions(el, page):
    """Resolve nonzero/evenodd nested rings, holes, islands and disjoint outlines, without repairing paths."""
    name, source_id = gc.label(el), el.get("id") or ""
    rings = gc.rings_mm(el, page, flat=0.002, close=0.000001, precision=6)
    if not rings or el.specified_style().get("fill", "black") == "none":
        raise gc.Refused(invalid(el))
    edges = []
    for n, (pts, closed) in enumerate(rings):
        if not closed or len(pts) < 3 or abs(gc._area(pts)) < 1e-12:
            raise gc.Refused(invalid(el))
        for i, (a, b) in enumerate(zip(pts, pts[1:] + pts[:1])):
            for m, j, c, d in edges:
                if n == m and (i == j + 1 or (i == len(pts) - 1 and j == 0)):
                    continue
                if _touch(a, b, c, d):
                    raise gc.Refused(invalid(el))
            edges.append((n, i, a, b))
    rings.sort(key=lambda r: -abs(gc._area(r[0])))
    evenodd = el.specified_style().get("fill-rule", "nonzero") == "evenodd"
    states, regions = [], []
    for i, (pts, _) in enumerate(rings):
        parents = [j for j in range(i) if gc._inside(pts[0], rings[j][0])]
        parent = parents[-1] if parents else None
        winding, owner = states[parent] if parent is not None else (0, None)
        inside_before = winding % 2 != 0 if evenodd else winding != 0
        next_winding = winding + (1 if gc._area(pts) > 0 else -1)
        inside_after = next_winding % 2 != 0 if evenodd else next_winding != 0
        if inside_after and not inside_before:
            owner = len(regions)
            regions.append({"label": name, "source_id": source_id, "outer": pts, "holes": []})
        elif inside_before and not inside_after:
            regions[owner]["holes"].append(pts)
        states.append((next_winding, owner))
    return regions


def inlay_data(svg, selection, settings):
    """Make the version 1 input without reading machining metadata or changing the SVG."""
    if any(not math.isfinite(float(settings.get(k, 0))) or float(settings.get(k, 0)) <= 0
           for k in ("base_thickness", "plug_thickness")):
        raise gc.Refused(THICKNESS)
    if not selection:
        raise gc.Refused("Select the filled drawing first. Its holes will remain base wood.")
    # inkex's CSS lookup may assign IDs. Keep all such bookkeeping off the source document,
    # while retaining the complete parent/style context for the selected objects.
    copied = deepcopy(svg)
    elements = dict(zip(svg.iter(), copied.iter()))
    selection = [elements[el] for el in selection]
    svg = copied
    page = gc.page_mm(svg)
    shapes, problems = gc.shapes_in(selection, not_path)
    regions, seen = [], set()
    for el in shapes:
        if el in seen:
            continue
        seen.add(el)
        try:
            regions += filled_regions(el, page)
        except gc.Refused as e:
            problems += e.reasons
    if problems:
        raise gc.Refused(*problems)
    if not regions:
        raise gc.Refused("Select the filled drawing first. Its holes will remain base wood.")
    clear = settings.get("clear_tool", "flat-4mm-2f") if settings.get("clearing", True) else None
    return {"format": "gcodile-inlay", "version": 1, "name": settings.get("name", "inlay"),
            "machine": settings.get("machine", "shapeoko-3-xxl"), "stock_xy": [page[0], page[1]],
            "base_thickness": settings["base_thickness"], "plug_thickness": settings["plug_thickness"],
            "vbit": settings.get("vbit", "v-30deg-1f"), "clear_tool": clear,
            "cut_carrier": bool(clear and settings.get("cut_carrier", True)),
            "pocket_depth": settings.get("pocket_depth", 0), "glue_gap": settings.get("glue_gap", 0.2),
            "backing_gap": settings.get("backing_gap", 1.0), "regions": regions}


def clear(out):
    """Match the command's owned-file contract on a refusal before it can be called. Never remove other files."""
    names = set(FIXED)
    try:
        with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
            names.update(json.load(f).get("manifest", {}))
    except (OSError, ValueError, AttributeError):
        pass
    if os.path.isdir(out):
        names.update(n for n in os.listdir(out) if NC_NAME.fullmatch(n))
    for name in names:
        if os.path.basename(name) == name:
            path = os.path.join(out, name)
            if os.path.isfile(path):
                os.remove(path)


def result_report(result, out):
    """Show the command's words (including its setup instructions and fit sentences) without deriving anything."""
    if not result["ok"]:
        rows = [gc.reason(p) for p in result["problems"]]
        return NOT_MADE, None, [("Fix these and try again", rows)]
    sections, current = [], None
    for line in result["setup"].splitlines():
        if line.startswith("## "):
            current = (line[3:], [])
            sections.append(current)
        elif current is not None and line.strip():
            current[1].append(line.removeprefix("- ").replace("**", "").replace("`", ""))
    wanted = ("1 Cut the pocket", "2 Cut the mirrored plug", "3 Remove tabs and glue", "3 Trim and glue",
              "Fit check", "Boards", "Zero point", "Cutters", "Depths", "Times", "At the machine")
    ordered = [s for name in wanted for s in sections if s[0] == name]
    if result.get("machine"):
        ordered.append(("Machine", [result["machine"]]))
    ordered.append(("Files", [f"Folder: {out}", *sorted(set(result["manifest"]) | {"result.json"}),
                              "Read SETUP.md before you cut."]))
    picture = os.path.join(out, "pair_preview.png") if "pair_preview.png" in result["pictures"] else None
    return MADE, picture, ordered
