"""Simulate and export: every machine file built, checked and simulated, the report and PROJECT.md."""
from __future__ import annotations

import datetime
import hashlib
import json
import shutil
import zipfile
from dataclasses import asdict
from itertools import groupby
from pathlib import Path

from shapely import affinity

from ..config import Machine, load_machine, load_tools, machine_ids
from ..nest import Part
from ..ops import Pocket
from ..plan import make_plan, minutes, plan_sheet
from ..problems import Finding
from ..project_build import ProjectBuild
from ..raster import polygons
from ..stack import Layer, Stack, StackBuild, render_stack, write_layer_svg, write_picture_svg
from ..trace import Trace
from .checks import check
from .geometry import Made, Resolved, make, resolve
from .state import ENGRAVED, Project, WorkflowError, get_trace, image_path, slug


def preview_layers(p: Project, layers: list[Resolved], made: list[Made]) -> list[Layer]:
    """Every layer as a stack Layer for the previews: its colour, two levels and engraving painted."""
    out = []
    for r, m in zip(layers, made):
        if m.sheet.is_empty:
            continue
        paint = [(g, c) for g, c in m.top if not g.is_empty]
        if not m.engrave.is_empty:
            paint.append((m.engrave, ENGRAVED))
        pockets = [Pocket(m.pocket, p.mill.cut_tool, r.spec.pocket_depth, label="pocket")] if not m.pocket.is_empty else []
        out.append(Layer(r.label, r.spec.thickness, m.sheet, r.spec.color, pockets=pockets, paint=paint,
                         material=r.spec.material))
    return out


def build(p: Project) -> dict:
    """Build everything into out/ and return the report (also written to out/report.json)."""
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no image yet (step 1)")
    layers = resolve(p, trace)
    made = [make(p, r, trace) for r in layers]
    general, per = check(p, trace, layers, made)
    out = p.out
    out.mkdir(parents=True, exist_ok=True)
    for mid in machine_ids():
        shutil.rmtree(out / mid, ignore_errors=True)
    previews = preview_layers(p, layers, made)
    planes = [(l,) for l in previews]
    stack_png, picture = out / f"{p.slug}_stack.png", out / f"{p.slug}.svg"
    if planes:
        render_stack(p.name, planes, (0.0,), stack_png)
        write_picture_svg(planes, picture)
    depth, z = 0.0, {}
    for r, m in zip(layers, made):
        z[r.index] = depth
        depth += r.spec.thickness if not m.sheet.is_empty else 0.0

    report: dict = {"built_at": datetime.datetime.now().isoformat(timespec="seconds"), "state": _state_hash(p),
                    "previews": {"stack": _rel(p, stack_png), "picture": _rel(p, picture)} if planes else {},
                    "depth": depth, "layers": [], "machines": []}
    rows = {r.index: {"index": r.index, "name": r.spec.name, "label": r.label, "machine": r.spec.machine, "kind": r.kind,
                      "findings": per[i], "previews": [], "files": []} for i, r in enumerate(layers)}
    buildable = [(r, m) for r, m in zip(layers, made) if r.machine is not None and not m.sheet.is_empty]
    key = lambda rm: (rm[0].kind, rm[0].machine.id)
    started = []  # every machine's files are made in workers at the same time; then collected in order
    for (kind, mid), same in groupby(sorted(buildable, key=key), key=key):
        group = list(same)
        if kind == "mill":
            started.append(_build_mill(p, mid, group, rows, planes, stack_png, picture, depth, z))
        elif kind == "laser":
            started.append(_build_laser(p, mid, group, rows))
    report["machines"] = [finish() for finish in started]
    report["layers"] = [rows[i] for i in sorted(rows)]
    report["findings"] = general + [f for m in report["machines"] for f in m["findings"]]
    everything = report["findings"] + [f for row in report["layers"] for f in row["findings"]] \
        + [f for m in report["machines"] for ld in m["loads"] for f in ld["findings"]]
    report["errors"] = sum(f.level == "ERROR" for f in everything)
    report["warnings"] = sum(f.level == "WARNING" for f in everything)
    (out / "PROJECT.md").write_text(project_sheet(p, trace, layers, made, report), encoding="utf-8")
    report["project_md"] = _rel(p, out / "PROJECT.md")
    report = _jsonable(report)
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def _build_mill(p: Project, mid: str, group, rows, planes, stack_png: Path, picture: Path, depth: float, z):
    """Start the mill's layer jobs and sheet loads in workers; returns finish() -> the machine's report."""
    machine = load_machine(mid)
    tools = load_tools(machine.as_mill().tools)
    out = p.out / mid
    stack = Stack(p.name, machine, [], material="multiplex", cut_tool=p.mill.cut_tool, overcut=p.mill.overcut,
                  stepdown=p.mill.stepdown, feed=p.mill.feed, plunge=p.mill.plunge, rpm=p.mill.rpm, margin=p.mill.margin,
                  direction=p.mill.direction, air_frame=p.mill.air_frame)
    parts, todo = [], []
    cut_r = tools[p.mill.cut_tool].radius if p.mill.cut_tool in tools else 2.0
    for r, m in group:
        row = rows[r.index]
        layer = Layer(slug(r.spec.name), r.spec.thickness, m.sheet, r.spec.color, material=r.spec.material,
                      paint=[(g, c) for g, c in m.top] + ([(m.engrave, ENGRAVED)] if not m.engrave.is_empty else []))
        tool = r.spec.tool or p.mill.cut_tool
        for g, depth_, label in ((m.pocket, r.spec.pocket_depth, "pocket"), (m.engrave, r.spec.engrave_depth, "engrave")):
            if g.is_empty:
                continue
            tr = tools[tool].radius if tool in tools else cut_r
            if g.buffer(-tr).is_empty:
                row["findings"].append(Finding("WARNING", f"the {label} is narrower than {tool} everywhere: skipped "
                                                          f"({g.area:.0f} mm²)"))
                continue
            layer.pockets.append(Pocket(g, tool, depth_, stepdown=p.mill.stepdown, feed=p.mill.feed,
                                        plunge=p.mill.plunge, rpm=p.mill.rpm, direction=p.mill.direction, label=label))
        try:
            job, (dx, dy) = stack.layer_job(layer, r.number)
            for op in job.operations:
                job.tool(op.tool)  # every cutter known before the jobs leave for the workers
        except (ValueError, KeyError) as e:
            row["findings"].append(Finding("ERROR", f"cannot make the mill job: {e.args[0] if e.args else e}"))
            continue
        todo.append((r, layer, job, dx, dy))
        parts.append(Part(job.name, job.stock.material, layer.thickness, affinity.translate(layer.shape, dx, dy),
                          list(job.operations), job.tool(p.mill.cut_tool).diameter))
    plan = make_plan(p.name, machine, parts, tools, margin=p.mill.margin, air_frame=p.mill.air_frame)
    from ..parallel import start
    layer_builds = start([(t[2], out / t[2].name, True) for t in todo])
    load_builds = start([(ld.job, out / "sheets" / ld.job.name, False) for ld in plan.loads])
    return lambda: _finish_mill(p, machine, stack, plan, todo, layer_builds, load_builds, rows, planes, stack_png,
                                picture, depth, z, out)


def _finish_mill(p: Project, machine, stack, plan, todo, layer_builds, load_builds, rows, planes, stack_png, picture,
                 depth, z, out) -> dict:
    built = []
    for (r, layer, job, dx, dy), b in zip(todo, layer_builds.results()):
        row = rows[r.index]
        write_layer_svg(layer, job.stock, (dx, dy), out / job.name / f"{job.name}.svg")
        built.append((layer, b, z[r.index]))
        row["findings"] += [f for o in b.outputs for f in o.findings] + (b.milled.findings if b.milled else [])
        row["files"] += [_rel(p, o.nc) for o in b.outputs] + [_rel(p, out / job.name / "SETUP.md")]
        row["previews"] += ([{"path": _rel(p, b.milled.figure), "caption": "Milled result (simulated from the G-code): "
                                                                            "top view, red = not reached; 3D view"}]
                            if b.milled else [])
        row["previews"] += [{"path": _rel(p, o.preview), "caption": f"{o.nc.name}: toolpath and the stock after it"}
                            for o in b.outputs]
        row["minutes"] = b.minutes
        row["stock"] = [job.stock.size_x, job.stock.size_y, job.stock.thickness]
    for ld, b in zip(plan.loads, load_builds.results()):
        ld.built = b
    (out / "PLAN.md").write_text(plan_sheet(plan), encoding="utf-8")
    sb = StackBuild([pl for pl in planes], built, [], stack_png, picture, depth)
    pb = ProjectBuild(p.name, out, stack, plan, stack=sb)
    from ..viewer import write_viewer
    pb.viewer = write_viewer(pb, out / "viewer.html")
    return mill_summary(lambda f: _rel(p, f), machine, plan, out, pb.viewer)


def mill_summary(rel, machine: Machine, plan, out: Path, viewer: Path | None) -> dict:
    """A mill's plan for the report: boards, sheet loads in order with files and findings, time. `out` holds
    PLAN.md and sheets/; `rel` turns a path into the one the report shows. A plain code job that was not nested
    (`own_stock`) has no boards and no sheet loads: its files are in its layer row."""
    loads = []
    for ld in plan.loads:
        b = ld.built
        loads.append({"name": ld.job.name, "material": ld.group.label, "parts": [pl.part.name for pl in ld.sheet.placements],
                      "files": [rel(o.nc) for o in b.outputs] + [rel(out / "sheets" / ld.job.name / "SETUP.md")],
                      "tools": [o.tool.id for o in b.outputs], "minutes": b.minutes,
                      "preview": rel(b.milled.figure) if b.milled else None,
                      "findings": [f for o in b.outputs for f in o.findings] + (b.milled.findings if b.milled else [])})
    return {"machine": machine.id, "title": machine.title, "kind": "mill", "plan": rel(out / "PLAN.md"),
            "viewer": rel(viewer) if viewer else None, "loads": loads, "findings": plan.findings,
            "boards": [{"material": g.label, "count": len(g.sheets), "board": list(g.board), "blank": list(g.blank),
                        "in_stock": bool(g.info and g.info.in_stock(g.thickness))} for g in plan.groups
                       if plan.own is None],
            "own_stock": plan.own is not None,
            "minutes": plan.minutes, "tool_changes": plan.tool_changes, "files": len(plan.files)}


def _build_laser(p: Project, mid: str, group, rows):
    """Start the laser's layer files and sheet loads in workers; returns finish() -> the machine's report."""
    from ..laser import BurnSettings, LaserJob, Limits, build_laser, plan_laser
    from ..laser.build import sheet_size
    from ..parallel import call
    machine = load_machine(mid)
    out = p.out / mid
    s = p.laser
    burn = BurnSettings(mode=s.mode, beam=s.beam, dpi=s.dpi, max_power=s.power, burn=s.burn)
    limits = Limits(spot=s.beam, min_gap=s.min_gap)
    parts, engr, jobs = [], {}, []
    for r, m in group:
        (w, h), (dx, dy) = sheet_size(m.sheet, s.margin)
        move = lambda g, dx=dx, dy=dy: affinity.translate(g, dx, dy)
        jobs.append((r, LaserJob(r.label, machine, (w, h), r.spec.material, r.spec.thickness, move(m.sheet),
                                 move(m.engrave), notes=[f"Layer {r.number} of '{p.name}' on its own piece; the nested "
                                                         f"sheets are in ../sheets/."]), w, h))
        parts.append(Part(r.label, r.spec.material, r.spec.thickness, move(m.sheet), [], s.beam))
        engr[r.label] = move(m.engrave)
    plan = plan_laser(p.name, machine, parts, engr, margin=s.margin)
    layer_builds = call([(build_laser, (job, out / r.label, burn, limits), {}) for r, job, _, _ in jobs])
    load_builds = call([(build_laser, (ld.job, out / "sheets" / ld.job.name, burn, limits), {}) for ld in plan.loads])
    return lambda: _finish_laser(p, machine, plan, jobs, layer_builds, load_builds, rows, out)


def _finish_laser(p: Project, machine, plan, jobs, layer_builds, load_builds, rows, out) -> dict:
    from ..laser.build import laser_plan_sheet
    for (r, _job, w, h), b in zip(jobs, layer_builds.results()):
        row = rows[r.index]
        row["findings"] += b.findings
        row["files"] += [_rel(p, b.svg), _rel(p, out / r.label / "SETUP.md")]
        row["previews"].append({"path": _rel(p, b.burn), "caption": "Burn preview (simulated): engraving burnt in, "
                                                                    "dark lines = cuts, grey = cut away"})
        row["cut_length"], row["engrave_area"] = b.cut_length, b.engrave_area
        row["stock"] = [w, h, r.spec.thickness]
    loads = []
    for ld, b in zip(plan.loads, load_builds.results()):
        ld.built = b
        loads.append({"name": ld.job.name, "material": ld.group.label, "parts": [pl.part.name for pl in ld.sheet.placements],
                      "files": [_rel(p, ld.built.svg), _rel(p, ld.built.svg.parent / "SETUP.md")], "tools": [],
                      "cut_length": ld.built.cut_length, "engrave_area": ld.built.engrave_area,
                      "preview": _rel(p, ld.built.burn), "findings": ld.built.findings})
    (out / "PLAN.md").write_text(laser_plan_sheet(plan), encoding="utf-8")
    return {"machine": machine.id, "title": machine.title, "kind": "laser", "plan": _rel(p, out / "PLAN.md"), "viewer": None,
            "loads": loads, "findings": plan.findings,
            "boards": [{"material": g.label, "count": len(g.sheets), "board": list(g.board), "blank": list(g.blank),
                        "in_stock": bool(g.info and g.info.in_stock(g.thickness))} for g in plan.groups],
            "cut_length": sum(ld["cut_length"] for ld in loads), "files": len(loads)}


def simulate(p: Project, by: str = "python") -> dict:
    """Step 5: build every machine file, then check and simulate what was written: milled result per mill
    layer and sheet, burn preview per laser layer and sheet, stacked front and exploded view, nesting and
    plans. Returns the report (also in out/report.json). A build is no decision: project.json stays as it is."""
    report = build(p)
    msg = f"{report['errors']} errors, {report['warnings']} warnings"
    return {"step": "simulate", "message": msg, "report": report}


def export(p: Project, by: str = "python") -> dict:
    """Step 6: the machine files, setup sheets and plans (built again if the project changed since), and a
    zip of them for the workshop computer."""
    report = last_report(p)
    if report is None or report.get("stale"):
        report = build(p)
    zpath = p.out / f"{p.slug}-files.zip"
    skip = {zpath.name, "report.json", "trace.png"}
    files = [f for f in sorted(p.out.rglob("*")) if f.is_file() and f.name not in skip]
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.relative_to(p.out).as_posix())
    msg = (f"{report['errors']} errors: DO NOT RUN, see PROJECT.md" if report["errors"] else
           f"{len(files)} files, {report['warnings']} warnings") + f"; zip: {_rel(p, zpath)}"
    return {"step": "export", "message": msg, "report": report, "zip": _rel(p, zpath),
            "files": [_rel(p, f) for f in files]}


def last_report(p: Project) -> dict | None:
    path = p.out / "report.json"
    if not path.exists():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    report["stale"] = report.get("state") != _state_hash(p)
    return report


def _state_hash(p: Project) -> str:
    d = asdict(p)
    for k in ("folder", "history", "name"):
        d.pop(k)
    h = hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode())
    img = image_path(p)
    if img is not None and img.exists():
        h.update(img.read_bytes())
    for l in p.layers:
        if l.drawn and (p.folder / l.drawn).is_file():
            h.update((p.folder / l.drawn).read_bytes())
    for o in p.objects:
        if o.source.startswith("file:") and (p.folder / o.source[5:]).is_file():
            h.update((p.folder / o.source[5:]).read_bytes())
    return h.hexdigest()[:12]


def _rel(p: Project, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return Path(path).relative_to(p.folder).as_posix()
    except ValueError:
        return str(path)


def _jsonable(o):
    if isinstance(o, Finding):
        return {"level": o.level, "text": o.text, **({"code": o.code} if o.code else {})}
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, float):
        return round(o, 3)
    return o


def project_sheet(p: Project, trace: Trace, layers: list[Resolved], made: list[Made], report: dict) -> str:
    """PROJECT.md: the layers back to front, what each machine makes, material, files and findings."""
    errors, warnings = report["errors"], report["warnings"]
    status = ("DO NOT RUN - see the errors below" if errors else f"no errors, {warnings} warnings - read them first"
              if warnings else "all checks passed")
    lines = [f"# Project: {p.name}", "",
             "_Generated by the workflow from `project.json` - do not edit by hand. Change the project in the app "
             "(`gcodile app`) or with `gcodile workflow`, then build again._", "",
             f"**Status:** {status}", "",
             f"Picture {trace.width:g} x {trace.height:.0f} mm from `{p.image}`, {len(layers)} layers, "
             f"{report['depth']:g} mm deep. Front and exploded view: `out/{p.slug}_stack.png`; the picture in colour: "
             f"`out/{p.slug}.svg`. Paths are relative to the project folder.", "",
             "## Layers, back to front", "",
             "| # | Layer | Machine | Material | Process | Files |", "|---|---|---|---|---|---|"]
    for r, m, row in zip(layers, made, report["layers"]):
        files = ", ".join(f"`{f}`" for f in row["files"] if not f.endswith("SETUP.md")) or "-"
        lines.append(f"| {r.number} | {r.spec.name} | {r.spec.machine or '-'} | {r.spec.material} {r.spec.thickness:g} mm "
                     f"| {describe(p, r, m)} | {files} |")
    lines += ["", "## Machines, sheet loads in order", ""]
    for mc in report["machines"]:
        lines.append(f"### {mc['title']} (`{mc['machine']}`)")
        lines.append("")
        lines.append(f"Plan: `{mc['plan']}`" + (f", all of it with pictures: `{mc['viewer']}`" if mc["viewer"] else ""))
        lines.append("")
        for b in mc["boards"]:
            lines.append(f"- {b['count']} x {b['material']} board {b['board'][0]:g} x {b['board'][1]:g} mm"
                         + ("" if b["in_stock"] else " (**not in stock**)"))
        for ld in mc["loads"]:
            extra = (f", {minutes(ld['minutes'])} milling (ESTIMATE)" if mc["kind"] == "mill"
                     else f", cut {ld['cut_length']:.0f} mm, engrave {ld['engrave_area']:.0f} mm²")
            lines.append(f"- Load `{ld['name']}` ({ld['material']}): {', '.join(ld['parts'])}{extra}; files "
                         + ", ".join(f"`{f}`" for f in ld["files"]))
        lines.append("")
    found = [("project", f) for f in report["findings"]] + [(row["name"], f) for row in report["layers"]
                                                            for f in row["findings"]]
    loud = [(w, f) for w, f in found if f.level != "INFO"]
    lines += ["## Findings", ""] + ([f"- {w}: {f}" for w, f in loud] or ["- no errors or warnings"])
    lines += ["", "## Assembly", "",
              "1. Make every sheet load as its SETUP.md says (each machine's PLAN.md lists them in order). Every new "
              "file runs as an air cut or frame first.",
              "2. Break out the tabs and sand the edges. Finish (paint, stain, oil) each layer before gluing; the "
              "colours in the previews come from the image.",
              "3. Glue the layers back to front, each on the one behind it, outlines aligned as in the front view.", ""]
    return "\n".join(lines)


def describe(p: Project, r: Resolved, m: Made) -> str:
    """What the layer gets on its machine, in a few words."""
    if m.sheet.is_empty:
        return "nothing: no sheet"
    parts = polygons(m.sheet)
    holes = sum(len(q.interiors) for q in parts)
    cut = f"cut out: {len(parts)} part{'s' if len(parts) != 1 else ''}" + (f", {holes} holes" if holes else "")
    if r.kind == "laser":
        return cut + (f"; engrave {m.engrave.area:.0f} mm²" if not m.engrave.is_empty else "")
    if r.kind == "mill":
        bits = [cut.replace("cut out", "profile")]
        if not m.pocket.is_empty:
            bits.append(f"pocket {m.pocket.area:.0f} mm² {r.spec.pocket_depth:g} mm deep"
                        + (" (two levels)" if r.ids["top"] else ""))
        if not m.engrave.is_empty:
            bits.append(f"engrave {m.engrave.area:.0f} mm² {r.spec.engrave_depth:g} mm deep")
        return "; ".join(bits)
    return cut
