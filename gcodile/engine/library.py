"""The library family: `library.list` and `library.get` (protocol-v3.md "Message families").

What the engine works with, with the local settings laid over the shipped values (as every build sees them), and
the provenance of every field that has one (ADR 0012: `VERIFY` = an assumption, `ESTIMATE` = a rough number;
`owned` = the owner has this cutter). Strict schema: `gcodile/data/schemas/library.schema.json`.

    library.list {"kinds"?: ["machines", "cutters", "materials", "dialects"]}
      -> {"ok": true, "machines": [...], "cutters": [...], "materials": [...], "dialects": [...]}
         each entry a summary with "flags": {"VERIFY": n, "ESTIMATE": n}
    library.get {"kind": "machine" | "cutter" | "material" | "dialect", "id", "library"?}
      -> {"ok": true, "kind", "id", "title", "library"?, "owned"?, "data": {...}, "provenance": {"<field>": {...}}}

A cutter's `library` is its tool library (`mill`); `library.get` finds a cutter in any library when none is given.
Field names in `provenance` are relative to the entry (`diameter`, `presets.wood`, `mill.max_feed`).
"""
from __future__ import annotations

import tomllib
from typing import Any

from ..config import (
    load_machine,
    machine_data,
    machine_ids,
    machine_provenance,
    tool_libraries,
    tools_data,
    tools_provenance,
)
from ..dialect import dialect_toml, list_dialects, load_dialect
from ..model.errors import InputError
from ..model.types import Provenance
from . import BadRequest, Context, method

KINDS = {"machines": "machine", "cutters": "cutter", "materials": "material", "dialects": "dialect"}
MATERIALS = "materials"   # the material library in gcodile/data/tools/ (as `settings.MATERIALS`)
FLAGS = ("VERIFY", "ESTIMATE")


def _prov(p: dict[str, Provenance], prefix: str = "") -> dict[str, dict]:
    out: dict[str, dict] = {}
    for key, v in p.items():
        if prefix and not key.startswith(prefix):
            continue
        entry: dict[str, Any] = {"note": v.note}
        if v.flag:
            entry["flag"] = v.flag
        out[key[len(prefix):]] = entry
    return out


def _flags(prov: dict[str, dict]) -> dict[str, int]:
    return {f: sum(1 for v in prov.values() if v.get("flag") == f) for f in FLAGS}


def cutter_libraries() -> list[str]:
    return [lib for lib in tool_libraries() if lib != MATERIALS]


# ---------------------------------------------------------------- the entries

def machine(mid: str) -> dict:
    data, prov = machine_data(mid), _prov(machine_provenance(mid))
    mill = data.get("mill") or {}
    return {"kind": "machine", "id": mid, "title": data.get("title", mid), "data": data, "provenance": prov,
            "summary": {"id": mid, "title": data.get("title", mid), "kind": data.get("kind"),
                        "controller": data.get("controller", ""), "work_area": list(data.get("work_area", [])),
                        "cutters": mill.get("tools"), "dialect": mill.get("dialect"), "flags": _flags(prov)}}


def cutter(tid: str, library: str) -> dict:
    lib = tools_data(library)
    if tid not in lib:
        raise BadRequest(f"library.get: no cutter {tid!r} in the {library} library (it has: {', '.join(lib)})")
    t, prov = lib[tid], _prov(tools_provenance(library), f"{tid}.")
    summary = {"id": tid, "library": library, "type": t.get("type"), "diameter": t.get("diameter"),
               "flutes": t.get("flutes"), "owned": bool(t.get("owned", False)), "flags": _flags(prov)}
    if t.get("type") == "vbit":
        summary.update(angle=t.get("angle"), tip_flat=t.get("tip_flat", 0.0))
    return {"kind": "cutter", "id": tid, "title": tid, "library": library, "owned": summary["owned"], "data": t,
            "provenance": prov, "summary": summary}


def material(mid: str) -> dict:
    lib = tools_data(MATERIALS)
    if mid not in lib:
        raise BadRequest(f"library.get: no material {mid!r} (known: {', '.join(lib)})")
    m, prov = lib[mid], _prov(tools_provenance(MATERIALS), f"{mid}.")
    return {"kind": "material", "id": mid, "title": m.get("title", mid), "data": m, "provenance": prov,
            "summary": {"id": mid, "title": m.get("title", mid), "preset": m.get("preset"),
                        "thicknesses": list(m.get("thicknesses", [])), "sheet": list(m.get("sheet", [])),
                        "flags": _flags(prov)}}


def dialect(did: str) -> dict:
    d = load_dialect(did)
    data = {k: v for k, v in tomllib.loads(dialect_toml(did)).items() if k not in ("schema", "provenance")}
    prov = _prov(dict(d.provenance))
    return {"kind": "dialect", "id": did, "title": d.title, "data": data, "provenance": prov,
            "summary": {"id": did, "title": d.title, "flags": _flags(prov)}}


def _all_cutters() -> list[dict]:
    return [cutter(tid, lib) for lib in cutter_libraries() for tid in tools_data(lib)]


LISTS = {"machines": lambda: [machine(m) for m in machine_ids()], "cutters": _all_cutters,
         "materials": lambda: [material(m) for m in tools_data(MATERIALS)],
         "dialects": lambda: [dialect(d) for d in list_dialects()]}


# ---------------------------------------------------------------- the methods

@method("library.list")
def list_(params: dict, ctx: Context) -> dict:
    kinds = params.get("kinds", list(KINDS))
    if not isinstance(kinds, list) or not kinds or any(not isinstance(k, str) or k not in KINDS for k in kinds):
        raise BadRequest(f"library.list: kinds must be a list of {', '.join(KINDS)}")
    out: dict[str, Any] = {"ok": True}
    for k in KINDS:
        if k in kinds:
            out[k] = [e["summary"] for e in LISTS[k]()]
    return out


def _get(kind: str, eid: str, library: str | None) -> dict:
    if kind == "machine":
        if eid not in machine_ids():
            raise BadRequest(f"library.get: no machine {eid!r} (known: {', '.join(machine_ids())})")
        try:
            load_machine(eid)   # a profile the engine cannot load is not offered as data
        except InputError as e:
            raise BadRequest(f"library.get: machine {eid!r} cannot be loaded: {e}") from None
        return machine(eid)
    if kind == "cutter":
        libs = cutter_libraries()
        if library is not None:
            if library not in libs:
                raise BadRequest(f"library.get: no cutter library {library!r} (known: {', '.join(libs)})")
            return cutter(eid, library)
        for lib in libs:
            if eid in tools_data(lib):
                return cutter(eid, lib)
        raise BadRequest(f"library.get: no cutter {eid!r} in the libraries {', '.join(libs)}")
    if kind == "material":
        return material(eid)
    if eid not in list_dialects():
        raise BadRequest(f"library.get: no dialect {eid!r} (known: {', '.join(list_dialects())})")
    return dialect(eid)


@method("library.get")
def get(params: dict, ctx: Context) -> dict:
    kind, eid, library = params.get("kind"), params.get("id"), params.get("library")
    if not isinstance(kind, str) or kind not in KINDS.values():
        raise BadRequest(f"library.get: kind must be one of {', '.join(KINDS.values())}, not {kind!r}")
    if not isinstance(eid, str) or not eid:
        raise BadRequest("library.get: id must be given as text")
    if library is not None and not isinstance(library, str):
        raise BadRequest("library.get: library must be text, e.g. \"mill\"")
    entry = _get(kind, eid, library)
    entry.pop("summary")
    return {"ok": True, **entry}
