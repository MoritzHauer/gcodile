"""Views of a project for the app and the command line."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from shapely.geometry.base import BaseGeometry

from .. import motifs
from ..config import ROOT, load_machine, load_materials, load_tools, machine_ids
from ..raster import polygons
from .build import _jsonable, _rel, describe, last_report
from .checks import check
from .geometry import make, object_geom, resolve
from .state import (
    FACE_EFFECTS,
    ROLES,
    ROOTS,
    SHEET_EFFECTS,
    STATE,
    ObjectSpec,
    Project,
    WorkflowError,
    get_trace,
    trace_signature,
)
from .suggest import suggestions


def library() -> dict:
    machines: list[dict[str, Any]] = []
    for mid in machine_ids():
        m = load_machine(mid)
        machines.append({"id": mid, "title": m.title, "kind": m.kind, "work_area": list(m.work_area),
                         "tools": m.as_mill().tools if m.mill else None})
    tools = {}
    for lib in sorted({m["tools"] for m in machines if m["tools"]}):
        tools.update({t.id: {"id": t.id, "diameter": t.diameter, "type": t.type, "owned": t.owned,
                             "presets": {k: asdict(v) for k, v in t.presets.items()}} for t in load_tools(lib).values()})
    mats = [{"id": m.id, "title": m.title, "preset": m.preset, "thicknesses": list(m.thicknesses), "sheet": list(m.sheet),
             "verify": m.verify, "color": m.color} for m in load_materials().values()]
    return {"machines": machines, "tools": list(tools.values()), "materials": mats, "roles": list(ROLES)}


def view(p: Project) -> dict:
    """Everything the app shows for a project: state, shapes, resolved layers, quick checks, suggestions,
    previews as SVG path data (picture coordinates, Y up) and the last build report."""
    trace = get_trace(p)
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    on: dict[int, list] = {}
    for r in layers:
        for role, ids in r.ids.items():
            for i in ids:
                on.setdefault(i, []).append([r.index, role])
    state = asdict(p)
    del state["folder"]
    state["history"] = state["history"][-30:]
    zpath = p.out / f"{p.slug}-files.zip"  # from the last export, if nothing was built after it
    moves = p.shapes if p.shapes_trace == trace_signature(p) else {}
    return _jsonable({
        "folder": _project_ref(p.folder),
        "state": state,
        "image": p.image,
        "trace": None if trace is None else {
            "width": trace.width, "height": trace.height, "thresholds": trace.thresholds, "colors": trace.colors,
            "levels": trace.levels},
        "shapes": [] if trace is None else [
            {"id": s.id, "level": s.level, "area": round(s.area, 1), "d": path_d(s.geom), "on": on.get(s.id, []),
             "moved": moves[str(s.id)].get("why", "moved by hand") if str(s.id) in moves else None}
            for s in trace.shapes],
        "layers": [{"index": r.index, "name": r.spec.name, "label": r.label, "kind": r.kind, "ids": r.ids,
                    "describe": describe(p, r, m), "findings": f, "drawn": r.drawn, "offset": r.spec.offset,
                    "size": _size(m.sheet), "sheet": path_d(m.sheet), "pocket": path_d(m.pocket),
                    "engrave": path_d(m.engrave), "top": [[path_d(g), c] for g, c in m.top]}
                   for r, m, f in zip(layers, made, per)],
        "findings": general,
        "objects": [_object_view(p, o) for o in p.objects],
        "motifs": [{k: v for k, v in m.items() if k != "geom"} | ({"d": path_d(m["geom"])} if "geom" in m else {})
                   for m in motifs.listing()],
        "effects": {"sheet": list(SHEET_EFFECTS), "face": list(FACE_EFFECTS)},
        "suggestions": suggestions(p, trace),
        "library": library(),
        "report": last_report(p),
        "zip": _rel(p, zpath) if zpath.exists() and (p.out / "report.json").exists()
        and zpath.stat().st_mtime >= (p.out / "report.json").stat().st_mtime else None,
    })


def _object_view(p: Project, o: ObjectSpec) -> dict:
    v = asdict(o)
    try:
        g = object_geom(p, o)
        v.update(d=path_d(g), dims=_size(g), error=None)
    except WorkflowError as e:
        v.update(d="", dims=[0, 0], error=str(e))
    return v


def _size(g: BaseGeometry) -> list[float]:
    if g.is_empty:
        return [0, 0]
    minx, miny, maxx, maxy = g.bounds
    return [round(maxx - minx, 1), round(maxy - miny, 1)]


def path_d(g: BaseGeometry, tol: float = 0.05) -> str:
    """SVG path data of polygons in picture coordinates (draw it with transform scale(1,-1))."""
    out = []
    for whole in polygons(g):
        for poly in polygons(whole.simplify(tol)):
            for ring in (poly.exterior, *poly.interiors):
                out.append("M" + " ".join(f"{x:.2f},{y:.2f}" for x, y in ring.coords[:-1]) + "Z")
    return "".join(out)


def _project_ref(folder: Path) -> str:
    try:
        return folder.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(folder)


def _kind_of(state: Path) -> str:
    try:
        return json.loads(state.read_text(encoding="utf-8")).get("kind") or "image"
    except (ValueError, OSError, AttributeError):
        return "image"


def projects(root: Path = ROOT) -> list[dict]:
    """Image (workflow) projects under projects/ and private/."""
    out = []
    for where in ROOTS:
        for state in sorted((root / where).glob(f"*/{STATE}")):
            # a job.py makes it a code project (gcodile.code); "kind": "plate" a plate project (gcodile.plate)
            if not (state.parent / "job.py").exists() and _kind_of(state) != "plate":
                out.append({"folder": f"{where}/{state.parent.name}", "name": state.parent.name,
                            "private": where == "private", "kind": "image"})
    return out


def summary(p: Project) -> str:
    """The project as text: for the command line and for an agent to read."""
    trace = get_trace(p)
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    lines = [f"Project {p.name} ({_project_ref(p.folder)})"]
    if trace is None:
        lines.append("  1 image: none yet")
    else:
        lines.append(f"  1 image {p.image}: {trace.width:g} x {trace.height:.0f} mm, {trace.levels} levels "
                     f"(thresholds {', '.join(f'{t:.2f}' for t in trace.thresholds)}"
                     f"{'' if p.trace.thresholds else ', automatic'}), {len(trace.shapes)} shapes; preview out/trace.png")
        for lv in range(0 if p.trace.board else 1, trace.levels + 1):
            ids = [s.id for s in trace.shapes if s.level == lv]
            lines.append(f"      level {lv} ({trace.colors[lv]}): shapes {', '.join(map(str, ids)) or '-'}")
    lines.append(f"  2-4 layers, back to front ({len(layers)}):")
    for r, m, f in zip(layers, made, per):
        roles = "; ".join(f"{role} {', '.join(map(str, ids))}" for role, ids in r.ids.items() if ids) or "no shapes"
        lines.append(f"    {r.index}: {r.spec.name} - {r.spec.machine or 'no machine'} ({r.kind or '?'}), "
                     f"{r.spec.material} {r.spec.thickness:g} mm, levels {r.spec.levels}")
        lines.append(f"       shapes: {roles}")
        lines.append(f"       makes: {describe(p, r, m)}")
        if r.drawn or any(r.spec.offset):
            lines.append("       " + "; ".join(([f"REDRAWN ({r.spec.drawn})"] if r.drawn else [])
                                               + ([f"moved {r.spec.offset[0]:g} mm right, {r.spec.offset[1]:g} mm up"]
                                                  if any(r.spec.offset) else [])))
        lines += [f"       {x}" for x in f if x.level != "INFO"]
    if p.shapes and p.shapes_trace == trace_signature(p):
        lines.append("  shape moves: " + ", ".join(f"{k} -> {v.get('layer') or 'none'}"
                                                   + (f" ({v.get('role')})" if v.get("layer") else "")
                                                   for k, v in p.shapes.items()))
    if p.objects:
        lines.append("  objects (placed on the layers):")
        for o in p.objects:
            face = "+".join(o.face)
            what = " + ".join(x for x in ((o.sheet or "") and f"sheet {o.sheet}", face and f"face {face}") if x)
            lines.append(f"    {o.id}: {o.source} on {o.layer} at x {o.x:g}, y {o.y:g} mm, scale {o.scale:g}, "
                         f"turned {o.rotate:g} deg{', mirrored' if o.mirror else ''}: {what or 'no effect'}")
    lines += [f"  {x}" for x in general]
    rep = last_report(p)
    if rep:
        lines.append(f"  5-6 last build {rep['built_at']}: {rep['errors']} errors, {rep['warnings']} warnings"
                     + (" (OUTDATED: the project changed since)" if rep["stale"] else "") + f"; {rep['project_md']}")
    else:
        lines.append("  5-6 not built yet: `gcodile workflow simulate`")
    return "\n".join(lines)
