"""The tools' suggestions: layers, material, process and settings."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ..config import load_machine, load_materials, machine_ids
from ..trace import Trace, auto_thresholds, darkness, load_image
from .state import SMALL, THIN, LaserSettings, LayerSpec, MillSettings, Project, get_trace, image_path


def suggest_layers(p: Project, trace: Trace, count: int | None = None) -> tuple[list[LayerSpec], dict[str, dict]]:
    """One layer per tone level, back to front (the board first). With fewer layers than levels the front
    levels share a sheet: the first is the sheet, the rest stay at full height (a two-level mill sheet).
    Details (shapes too thin or too small to cut out) are engraved on the layer behind them."""
    levels = list(range(0 if p.trace.board else 1, trace.levels + 1))
    n = len(levels)
    count = max(1, min(int(count or n), n))
    sizes = [n // count + (1 if i >= count - n % count else 0) for i in range(count)]
    layers, k = [], 0
    for size in sizes:
        group = levels[k:k + size]
        k += size
        name = ("back" if group[0] == 0 and size == 1 else f"level {group[0]}" if size == 1
                else f"levels {group[0]}-{group[-1]}")
        lv = {"sheet": [group[0]]}
        if size > 1:
            lv["top"] = group[1:]
        layers.append(LayerSpec(name=name, levels=lv, color=trace.colors[group[0]]))
    _unique_names(layers)
    for l in layers:
        _suggest_material(l)
        _suggest_process(l, trace)

    # details: engraved on the front-most layer whose sheet holds them, or nowhere if a detail of a lower
    # level already engraves that spot
    # details: engraved on the front-most layer whose sheet holds them (another level's shapes: those of one
    # level never overlap), or on no layer if a detail of a lower level already engraves that spot
    moves: dict[str, dict] = {}
    details = [s for s in trace.shapes if s.level and (s.area < SMALL or s.geom.buffer(-THIN / 2).is_empty)]
    by_level = {lv: unary_union([s.geom for s in trace.shapes if s.level == lv]) for lv in levels}
    engraved: list[BaseGeometry] = []
    for s in sorted(details, key=lambda s: s.level):
        near: Any = STRtree(engraved).query(s.geom) if engraved else []
        if any(engraved[i].intersection(s.geom).area > 0.5 * s.area for i in near):
            moves[str(s.id)] = {"layer": None, "role": "sheet", "why": "detail, engraved with the one below"}
            continue
        target = None
        for l in layers:
            held = [by_level[lv].intersection(s.geom).area for lv in l.levels.get("sheet", []) if lv != s.level]
            if max(held, default=0.0) > 0.9 * s.area:
                target = l.name
        moves[str(s.id)] = {"layer": target, "role": "engrave", "why": "detail, too thin or small to cut out"}
        engraved.append(s.geom)
    return layers, moves


def _unique_names(layers: list[LayerSpec]) -> None:
    seen: set[str] = set()
    for l in layers:
        base, n = l.name, 2
        while l.name in seen:
            l.name = f"{base} {n}"
            n += 1
        seen.add(l.name)


def _suggest_material(l: LayerSpec) -> None:
    """Plywood from the library; the thickest sheet in stock for two levels or pockets, else the thinnest."""
    mats = load_materials()
    mat = "multiplex" if "multiplex" in mats else next(iter(mats), l.material)
    l.material = mat
    stock = sorted(mats[mat].thicknesses) if mat in mats else [l.thickness]
    deep = bool(l.levels.get("top") or l.levels.get("pocket"))
    l.thickness = stock[-1] if deep else stock[0]


def _suggest_process(l: LayerSpec, trace: Trace | None = None) -> None:
    """A mill for two levels and pockets; the laser for flat sheets it can cut (up to 6 mm) and that fit
    its work area; the mill for everything else."""
    machines = [load_machine(m) for m in machine_ids()]
    mills = [m for m in machines if m.kind == "mill"]
    lasers = [m for m in machines if m.kind == "laser" and len(m.work_area) >= 2]
    deep = bool(l.levels.get("top") or l.levels.get("pocket"))
    w, h = (trace.width, trace.height) if trace else (0, 0)
    fits = lambda m: (w <= m.work_area[0] and h <= m.work_area[1]) or (h <= m.work_area[0] and w <= m.work_area[1])
    laser = next((m for m in lasers if fits(m)), None)
    if not deep and laser and l.thickness <= 6:
        l.machine = laser.id
    elif mills:
        l.machine = mills[0].id
    elif lasers:
        l.machine = lasers[0].id
    l.pocket_depth = max(0.5, min(3.0, round(l.thickness * 0.4 * 2) / 2))
    l.engrave_depth = 0.5
    l.tool = ""


def suggestions(p: Project, trace: Trace | None = None) -> dict:
    """What the tools suggest for every step, without changing anything."""
    trace = trace if trace is not None else get_trace(p)
    out: dict = {}
    img = image_path(p)
    if img is not None and img.exists():
        rgb = load_image(img)
        dark = darkness(rgb)
        out["trace"] = {"thresholds": auto_thresholds(1 - dark if p.trace.invert else dark, p.trace.levels),
                        "width": p.trace.width, "aspect": rgb.shape[0] / rgb.shape[1]}
    if trace is not None:
        layers, moves = suggest_layers(p, trace)
        out["layers"] = {"count": len(layers), "layers": [asdict(l) for l in layers], "shapes": moves}
    mats, procs = [], []
    for l in p.layers:
        c = LayerSpec(**asdict(l))
        _suggest_material(c)
        mats.append({"material": c.material, "thickness": c.thickness})
        c = LayerSpec(**asdict(l))
        _suggest_process(c, trace)
        procs.append({"machine": c.machine, "pocket_depth": c.pocket_depth, "engrave_depth": c.engrave_depth,
                      "tool": c.tool})
    out["materials"], out["process"] = mats, procs
    out["mill"], out["laser"] = asdict(MillSettings()), asdict(LaserSettings())
    return out
