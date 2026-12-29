"""The milling guide's facts (`gcodile/data/guide/milling.toml`) with the owner's own numbers: what `/api/guide`
serves to the page `guide.html` of `gcodile app`.

The guide explains; it sets nothing. Chip ranges are general values with their source and a VERIFY mark, and the
cutters, speeds and feeds come from the machine profiles and tool libraries, local settings included.
"""
from __future__ import annotations

from .config import guide_data, load_machine, load_materials, load_tools, machine_ids
from .model.types import Preset, Tool

TOPICS = ("chip", "depth", "cutters", "materials", "direction", "wear", "faults")   # the sections of guide.html


def chip_per_tooth(tool: Tool, preset: Preset) -> float:
    """Chip thickness per tooth in mm: feed / (rpm x teeth)."""
    return preset.feed / (preset.rpm * tool.flutes)


def facts() -> dict:
    """`milling.toml`; every chip range, and each other table named in `[provenance]`, with its note and flag."""
    data, prov = guide_data()
    return {**data, "provenance": {k: {"note": p.note, "flag": p.flag} for k, p in prov.items()}}


def view() -> dict:
    """Everything the page shows: the facts, and the flat and ball cutters of every mill with a chip thickness per
    preset and the range it belongs to (`range` = None where no source gives one)."""
    data = facts()
    mills = []
    for mid in machine_ids():
        m = load_machine(mid)
        if m.mill is None:
            continue
        cutters = []
        for t in load_tools(m.mill.tools).values():
            if t.type == "vbit":   # the pictures and the bending ratio are for cylindrical cutters
                continue
            for key, p in t.presets.items():
                name = next((n for n, r in data["chip"].items() if r["preset"] == key and t.diameter <= r["up_to"]), None)
                cutters.append({"id": t.id, "diameter": t.diameter, "flutes": t.flutes, "flute_length": t.flute_length,
                                "owned": t.owned, "preset": key, "rpm": p.rpm, "feed": p.feed, "stepdown": p.stepdown,
                                "chip": round(chip_per_tooth(t, p), 4), "range": name,
                                **data["cutters"].get(t.id, {})})
        cutters.sort(key=lambda c: not c["owned"])   # the owner's cutters first, else the library's order
        mills.append({"id": m.id, "title": m.title, "spindle_rpm": list(m.mill.spindle_rpm), "cutters": cutters})
    stock = load_materials()
    for mat in data["materials"].values():
        mat["in_stock"] = list(stock[mat["stock"]].thicknesses) if mat.get("stock") in stock else []
    return {**data, "mills": mills}
