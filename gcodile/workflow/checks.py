"""Problems that show before anything is built, per project and per layer."""
from __future__ import annotations

from ..config import load_materials
from ..problems import Finding
from ..trace import Trace
from .geometry import Made, Resolved, _mill_tools, make, object_geom, picture_frame, resolve
from .state import Project, WorkflowError, get_trace, trace_signature


def check(p: Project, trace: Trace | None = None, layers: list[Resolved] | None = None,
          made: list[Made] | None = None) -> tuple[list[Finding], list[list[Finding]]]:
    """Problems that show before anything is built: (for the project, per layer)."""
    trace = trace if trace is not None else get_trace(p)
    layers = layers if layers is not None else resolve(p, trace)
    made = made if made is not None else [make(p, r, trace) for r in layers]
    general: list[Finding] = []
    if trace is None:
        general.append(Finding("ERROR", "no image yet (step 1)"))
    elif not p.layers:
        general.append(Finding("ERROR", "no layers yet (step 2)"))
    if trace is not None:
        used = {i for r in layers for ids in r.ids.values() for i in ids} | {o.shape for o in p.objects}
        unused = [s.id for s in trace.shapes if s.id not in used]
        if unused:
            general.append(Finding("INFO", f"{len(unused)} shapes are on no layer: "
                                           + ", ".join(map(str, unused[:20])) + (" ..." if len(unused) > 20 else "")))
        if p.shapes and p.shapes_trace != trace_signature(p):
            general.append(Finding("WARNING", "the single shape moves belong to an older trace and are ignored"))
    names = {l.name for l in p.layers}
    for o in p.objects:
        if o.layer not in names:
            general.append(Finding("WARNING", f"object {o.id} is on layer '{o.layer}', which is gone: left out"))
    mats = load_materials()
    per = []
    for r, m in zip(layers, made):
        l, f = r.spec, list(m.findings)
        if r.machine is None:
            f.append(Finding("ERROR", f"no machine: '{l.machine}' is not in machines/" if l.machine
                             else "no machine chosen"))
        if m.sheet.is_empty:
            f.append(Finding("ERROR", "no sheet: give the layer shapes as 'sheet'"))
        if l.drawn and not r.drawn:
            f.append(Finding("WARNING", f"its drawing {l.drawn} is missing: the layer takes its shapes"))
        elif r.drawn:
            f.append(Finding("INFO", f"redrawn ({l.drawn}): the drawing replaces the layer's shapes"))
        if any(l.offset):
            f.append(Finding("INFO", f"moved {l.offset[0]:g} mm right and {l.offset[1]:g} mm up within the picture"))
        f += _object_checks(p, r, trace)
        if l.material not in mats:
            f.append(Finding("WARNING", f"material '{l.material}' is not in gcodile/data/tools/materials.toml"))
        elif not mats[l.material].in_stock(l.thickness):
            have = ", ".join(f"{t:g}" for t in mats[l.material].thicknesses)
            f.append(Finding("WARNING", f"{mats[l.material].title} {l.thickness:g} mm is not in stock "
                                        f"(in stock: {have} mm)"))
        if l.thickness <= 0:
            f.append(Finding("ERROR", "thickness must be above 0 mm"))
        if not m.sheet.is_empty and r.machine is not None:
            minx, miny, maxx, maxy = m.sheet.bounds
            size = (maxx - minx, maxy - miny)
            area = r.machine.work_area[:2] if len(r.machine.work_area) >= 2 else None
            if r.kind == "mill":
                area = r.machine.as_mill().clamp_area[:2]
                size = (size[0] + 2 * p.mill.margin, size[1] + 2 * p.mill.margin)
            if area and not ((size[0] <= area[0] and size[1] <= area[1]) or (size[1] <= area[0] and size[0] <= area[1])):
                f.append(Finding("ERROR", f"{size[0]:.0f} x {size[1]:.0f} mm does not fit the {r.machine.id} "
                                          f"({area[0]:g} x {area[1]:g} mm)"))
        if r.kind == "mill":
            f += _mill_checks(p, r, m)
        per.append(f)
    return general, per


def _object_checks(p: Project, r: Resolved, trace: Trace | None) -> list[Finding]:
    """The layer's objects: can they be found, do they fit the frame, can the cutter make them."""
    f = []
    frame = picture_frame(trace)
    radius = None
    if r.kind == "mill":
        tools = _mill_tools(r)
        radius = tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else None
    for o in (o for o in p.objects if o.layer == r.spec.name):
        try:
            g = object_geom(p, o)
        except WorkflowError as e:
            f.append(Finding("WARNING", f"{e}: left out"))
            continue
        out = g.difference(frame).area if frame is not None else 0.0
        if out > 1.0:
            f.append(Finding("INFO", f"object {o.id}: {out:.0f} mm² lie outside the picture's frame and are cut off"))
        if radius and (o.sheet or {"top", "pocket"} & set(o.face)):
            lost = g.difference(g.buffer(-radius).buffer(radius)).area
            if lost > max(2.0, 0.08 * g.area):
                f.append(Finding("WARNING", f"object {o.id}: {lost:.0f} mm² of it are narrower than the "
                                            f"{2 * radius:g} mm cutter: scale it up, or engrave it on a laser layer"))
        if radius and "outline" in o.face and o.outline < 2 * radius:
            f.append(Finding("WARNING", f"object {o.id}: a {o.outline:g} mm outline is narrower than the "
                                        f"{2 * radius:g} mm cutter: on the mill it is skipped (make it at least "
                                        f"{2 * radius:g} mm, or use a laser layer)"))
    return f


def _mill_checks(p: Project, r: Resolved, m: Made) -> list[Finding]:
    l, f = r.spec, []
    tools = _mill_tools(r)
    library = r.machine.as_mill().tools if r.machine else "?"
    preset_key = load_materials()[l.material].preset if l.material in load_materials() else l.material
    used = [(p.mill.cut_tool, "cut tool")]
    if l.tool and l.tool != p.mill.cut_tool and not (m.pocket.is_empty and m.engrave.is_empty):
        used.append((l.tool, "pocket tool"))
    for tid, what in used:
        if tid not in tools:
            f.append(Finding("ERROR", f"{what} '{tid}' is not in gcodile/data/tools/{library}.toml"))
            continue
        if not tools[tid].owned:
            f.append(Finding("WARNING", f"{what} {tid} is not owned"))
        if preset_key not in tools[tid].presets:
            f.append(Finding("ERROR", f"{what} {tid} has no preset for '{preset_key}'"))
            continue
        pre = tools[tid].presets[preset_key]
        for k, lim in (("feed", pre.feed), ("plunge", pre.plunge), ("stepdown", pre.stepdown)):
            if getattr(p.mill, k) > lim + 1e-9:
                f.append(Finding("WARNING", f"{k} {getattr(p.mill, k):g} is above the library for {tid} ({lim:g}): "
                                            f"only on the owner's explicit request"))
    if not m.pocket.is_empty and l.pocket_depth > l.thickness - 1.0:
        f.append(Finding("ERROR", f"pocket depth {l.pocket_depth:g} mm leaves less than 1 mm of the "
                                  f"{l.thickness:g} mm sheet"))
    if not m.engrave.is_empty and l.engrave_depth > l.thickness - 1.0:
        f.append(Finding("ERROR", f"engrave depth {l.engrave_depth:g} mm leaves less than 1 mm of the sheet"))
    return f
