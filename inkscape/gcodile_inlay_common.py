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
OUTLINE = inkex.addNS("outline-of", "gcodile")   # on an outline: the id of the drawing it was made from
OUTLINE_COLOUR = "#e6007e"
OUTLINE_MADE, OUTLINE_NOT_MADE = "V-inlay outline added", "No V-inlay outline added"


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


def _selected(svg, selection, outline=False):
    """[(selected source element, its regions)] in document order, groups opened, without changing `svg`."""
    if not selection:
        raise gc.Refused("Select the filled drawing first. Its holes will remain base wood.")
    # inkex's CSS lookup may assign IDs. Keep all such bookkeeping off the source document,
    # while retaining the complete parent/style context for the selected objects.
    copied = deepcopy(svg)
    elements = dict(zip(svg.iter(), copied.iter()))
    originals = {c: o for o, c in elements.items()}
    page = gc.page_mm(copied)
    shapes, problems = gc.shapes_in([elements[el] for el in selection], not_path)
    shapes = list(dict.fromkeys(shapes))
    if outline:
        # An outline inside a selected group is made again from its drawing; one selected itself is refused.
        made = [el for el in shapes if el.get(OUTLINE) is not None]
        chosen = {elements[el] for el in selection}
        shapes = [el for el in shapes if el not in made]
        problems += [already_outline(el) for el in made if el in chosen or not shapes]
    else:
        problems += both_selected(shapes)
    found = []
    for el in shapes:
        try:
            found.append((originals[el], filled_regions(el, page)))
        except gc.Refused as e:
            problems += e.reasons
    if problems:
        raise gc.Refused(*problems)
    if not any(regions for _, regions in found):
        raise gc.Refused("Select the filled drawing first. Its holes will remain base wood.")
    return found


def both_selected(shapes):
    """An outline and the drawing it was made from must not go into one pair together."""
    ids = {el.get("id") for el in shapes if el.get("id")}
    return [{"text": f"'{gc.label(el)}' and the drawing it was made from are both selected. Select only one of "
                     "them: the original or its outline.", "label": gc.label(el)}
            for el in shapes if el.get(OUTLINE) and el.get(OUTLINE) in ids]


def already_outline(el):
    return {"text": f"'{gc.label(el)}' is already a V-inlay outline. Select the original drawing to make its "
                    "outline again, or make the pair from this outline.", "label": gc.label(el)}


def _pair(svg, regions, settings):
    page = gc.page_mm(svg)
    clear = settings.get("clear_tool", "flat-4mm-2f") if settings.get("clearing", True) else None
    # "Around the plug": cut it out (needs clearing; without it the plug is trimmed by hand), clear 10 mm
    # around it, or clear the whole board (refused by gcodile without clearing, as is the facing)
    around = settings.get("around_plug") or ("cut_out" if settings.get("cut_carrier", True) else "clear_around")
    return {"format": "gcodile-inlay", "version": 1, "name": settings.get("name", "inlay"),
            "machine": settings.get("machine", "shapeoko-3-xxl"), "stock_xy": [page[0], page[1]],
            "base_thickness": settings["base_thickness"], "plug_thickness": settings["plug_thickness"],
            "vbit": settings.get("vbit", "v-30deg-1f"), "clear_tool": clear,
            "cut_carrier": bool(clear and around == "cut_out"), "clear_outside": around == "clear_board",
            "plug_face_depth": settings.get("plug_face_depth", 0),
            "pocket_depth": settings.get("pocket_depth", 0), "glue_gap": settings.get("glue_gap", 0.2),
            "backing_gap": settings.get("backing_gap", 1.0), "regions": regions}


def inlay_data(svg, selection, settings):
    """Make the version 1 input without reading machining metadata or changing the SVG."""
    if any(not math.isfinite(float(settings.get(k, 0))) or float(settings.get(k, 0)) <= 0
           for k in ("base_thickness", "plug_thickness")):
        raise gc.Refused(THICKNESS)
    found = _selected(svg, selection)
    return _pair(svg, [r for _, regions in found for r in regions], settings)


def outline_data(svg, selection, settings):
    """(The input for `gcodile inlay --outline`, {key: selected source element}). Board thicknesses are not
    needed. Each source's regions carry a key of their own as `source_id`, also for sources without an id."""
    found = _selected(svg, selection, outline=True)
    sources, regions = {}, []
    for n, (el, mine) in enumerate(found):
        sources[f"s{n}"] = el
        regions += [{**r, "source_id": f"s{n}"} for r in mine]
    settings = {**settings, "base_thickness": settings.get("base_thickness") or 0,
                "plug_thickness": settings.get("plug_thickness") or 0}
    return _pair(svg, regions, settings), sources


def outline_d(regions, svg, parent):
    """SVG path data in `parent`'s user units for regions in mm (page bottom-left = 0,0, Y up): the inverse of
    `gc.rings_mm`, so the outline lies exactly on the drawing it was made from."""
    _, h, sx, sy, vx, vy = gc.page_mm(svg)
    to_mm = inkex.Transform(f"matrix({sx},0,0,{-sy},{-vx * sx},{h + vy * sy})") @ parent.composed_transform()
    back = -to_mm
    parts = []
    for r in regions:
        for ring in [r["outer"], *r["holes"]]:
            pts = [back.apply_to_point(p) for p in ring]
            parts.append("M " + " L ".join(f"{p.x:.6f},{p.y:.6f}" for p in pts) + " Z")
    return " ".join(parts)


def as_written(svg):
    """Remember every attribute as the file has it; calling the result puts them back.

    inkex rewrites `transform`, `style` and `class` of every element it reads them from (a transform with
    six digits only), which would move the drawing when the document is saved. The outline is computed from
    the full-precision transform, so the drawing and its outline stay where the file has them."""
    kept = [(el, dict(el.attrib)) for el in svg.iter()]

    def restore():
        for el, attrib in kept:
            el.attrib.clear()
            el.attrib.update(attrib)
    return restore


def add_outlines(svg, answer, sources, tip):
    """Put each shape's outline directly above the drawing it was made from, in the same group. An earlier
    outline of the same drawing is replaced, never kept as a duplicate. The source elements stay unchanged."""
    added = []
    for shape in answer["shapes"]:
        source = sources[shape["source_id"]]
        source_id = source.get("id") or ""
        for old in svg.xpath("//*[@gcodile:outline-of]", namespaces={"gcodile": gc.NS}):
            if old.get(OUTLINE) == source_id and (source_id or old is source.getnext()):
                old.getparent().remove(old)
        parent = source.getparent()
        el = inkex.PathElement()
        el.set("d", outline_d(shape["regions"], svg, parent))
        el.set(OUTLINE, source_id)
        el.set(inkex.addNS("label", "inkscape"), f"{shape['label']} (V-inlay outline, {tip:g} mm tip)")
        el.style = inkex.Style({"fill": OUTLINE_COLOUR, "fill-opacity": "0.6", "fill-rule": "evenodd",
                                "stroke": "none"})
        source.addnext(el)
        el.set_random_id("inlay-outline")
        added.append(el)
    return added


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


TIP_REFUSALS = ("FEATURE_TOO_THIN", "INLAY_CORNER_LOSS")
OUTLINE_HINT = ("To see what this tip can make instead, choose 'Add the outline this V-bit can make' under Apply "
                "and apply again. It adds a rounded copy above the drawing and changes nothing else.")
NEXT = ("The drawing is unchanged; the outline lies directly above it in the same group. Applying again "
        "replaces the outline. To make the pair from it, select only the outline, choose 'Make and check the "
        "pocket and plug files' and apply.")


def refusal_rows(problems):
    """The command's refusal sentences, and the way to the outline when the tip is too large for the drawing."""
    rows = [gc.reason(p) for p in problems]
    if any(isinstance(p, dict) and p.get("code") in TIP_REFUSALS for p in problems):
        rows.append(OUTLINE_HINT)
    return rows


def outline_report(answer, added):
    """(headline, picture, sections) of an outline run, in the command's words."""
    sections = []
    if answer.get("drawing"):
        sections.append(("The drawing as it is", [gc.reason(p) for p in answer["drawing"]]))
    changes = [gc.reason(n) for n in answer["notes"] if n["code"] != "OUTLINE_PASSES"]
    if changes:
        sections.append(("What the outline changes", changes))
    check = [gc.reason(p) for p in answer["problems"]]
    check += [n["text"] for n in answer["notes"] if n["code"] == "OUTLINE_PASSES"]
    if check:
        sections.append(("Check of the outline", check))
    if added:
        sections.append(("Next", [f"Added: {', '.join(added)}", NEXT]))
    return (OUTLINE_MADE if added else OUTLINE_NOT_MADE), None, sections


def result_report(result, out):
    """Show the command's words (including its setup instructions and fit sentences) without deriving anything."""
    if not result["ok"]:
        return NOT_MADE, None, [("Fix these and try again", refusal_rows(result["problems"]))]
    sections, current = [], None
    for line in result["setup"].splitlines():
        if line.startswith("## "):
            current = (line[3:], [])
            sections.append(current)
        elif current is not None and line.strip():
            current[1].append(line.removeprefix("- ").replace("**", "").replace("`", ""))
    wanted = ("1 Cut the pocket", "2 Cut the mirrored plug", "3 Remove tabs and glue", "3 Trim and glue", "3 Glue",
              "Fit check", "Boards", "Zero point", "Cutters", "Depths", "Times", "At the machine")
    ordered = [s for name in wanted for s in sections if s[0] == name]
    if result.get("machine"):
        ordered.append(("Machine", [result["machine"]]))
    ordered.append(("Files", [f"Folder: {out}", *sorted(set(result["manifest"]) | {"result.json"}),
                              "Read SETUP.md before you cut."]))
    picture = os.path.join(out, "pair_preview.png") if "pair_preview.png" in result["pictures"] else None
    return MADE, picture, ordered
