"""Machine profiles (gcodile/data/machines/*.toml), tool libraries and the material library
(gcodile/data/tools/*.toml), and the facts of the milling guide (gcodile/data/guide/milling.toml).

These folders are package data, under `gcodile/data/`, read with `importlib.resources`, so a source checkout, an
editable install and an installed wheel find the same files. Finding none is an error (`MissingData`), never an
empty list.

A machine file has a general part (title, kind, controller, work area) and one
section per kind: [mill] or [laser]. The toolchain code stays machine-agnostic;
everything machine-specific lives in these files.

Local settings: values changed in the app's Machine settings tab or the Inkscape Settings window are kept apart
from the profiles, in the gitignored `private/settings/` (like the private motifs and projects): `machines/<id>.toml`
and `tools/<library>.toml` there (the material library too: `tools/materials.toml`) hold only the changed keys and
are laid over the profile, the cutters and the materials when they are loaded, so builds, checks and the command
line all see the same values. `GCODILE_SETTINGS` names another folder (tests).
"""
from __future__ import annotations

import os
import tomllib
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

# MissingData lives in dialect.py (the lowest module that reads package data) and is used from here as before
from .dialect import MissingData, list_dialects
from .model.errors import InputError, UnknownName
from .model.types import LaserSpec, Machine, Material, MillSpec, Preset, Provenance, StockData, Tool

_META_KEYS = frozenset(("schema", "provenance"))

ROOT = Path(__file__).resolve().parent.parent   # the checkout: projects/ and private/ (not the shipped data)
DATA: Traversable = resources.files("gcodile").joinpath("data")
MACHINES_DIR = DATA.joinpath("machines")
TOOLS_DIR = DATA.joinpath("tools")
GUIDE = DATA.joinpath("guide", "milling.toml")


def _missing(what: str, folder: Traversable) -> MissingData:
    return MissingData(f"no {what} found in {folder}: this gcodile install has no data. Install it again from the "
                       f"source folder (pip install .) or from a wheel built there (pip wheel .).")


def data_path(item: Traversable) -> Path:
    """A shipped file or folder as a path on disk, for readers that need one (fonts, the motif libraries).
    Installs unpack the package into folders, so this is the file itself; a zipped package is refused."""
    if not isinstance(item, Path):
        raise MissingData(f"{item}: gcodile must be installed as files, not zipped")
    return item


def settings_dir() -> Path:
    """Where the local settings are: `private/settings/`, or the folder `GCODILE_SETTINGS` names."""
    return Path(os.environ.get("GCODILE_SETTINGS") or ROOT / "private" / "settings")


def merge(base: dict, over: dict) -> dict:
    """`base` with the keys of `over` laid over it, tables merged key by key."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read(path: Path | Traversable) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _tomls(folder: Traversable) -> list[Traversable]:
    return [p for p in folder.iterdir() if p.name.endswith(".toml") and p.is_file()] if folder.is_dir() else []


def tool_libraries() -> list[str]:
    """The shipped tool and material libraries (`mill`, `materials`); none is `MissingData`."""
    names = sorted(p.name.removesuffix(".toml") for p in _tomls(TOOLS_DIR))
    if not names:
        raise _missing("tool libraries", TOOLS_DIR)
    return names


def _strip_meta(data: dict) -> dict:
    """Drop top-level profile metadata (`schema`, `provenance`) before passing dicts to loaders or UI."""
    return {k: v for k, v in data.items() if k not in _META_KEYS}


def _parse_provenance(raw: dict) -> dict[str, Provenance]:
    prov = raw.get("provenance")
    if not isinstance(prov, dict):
        return {}
    out: dict[str, Provenance] = {}
    for key, entry in prov.items():
        if isinstance(entry, dict):
            note = str(entry.get("note", ""))
            flag = entry.get("flag")
            out[key] = Provenance(note=note, flag=str(flag) if flag is not None else None)
        elif isinstance(entry, str):
            out[key] = Provenance(note=entry)
    return out


def machine_data(name: str, local: bool = True) -> dict:
    """A machine profile as TOML data, with the local settings laid over it (`local=False`: as shipped)."""
    path = MACHINES_DIR.joinpath(f"{name}.toml")
    if not path.is_file():
        raise UnknownName(f"unknown machine '{name}' (known: {', '.join(machine_ids())})")
    data = _strip_meta(_read(path))
    if not local:
        return data
    return merge(data, _strip_meta(_read(settings_dir() / "machines" / f"{name}.toml")))


def machine_provenance(name: str) -> dict[str, Provenance]:
    """Structured field provenance from the shipped machine TOML (`[provenance]` table)."""
    path = MACHINES_DIR.joinpath(f"{name}.toml")
    if not path.is_file():
        raise UnknownName(f"unknown machine '{name}' (known: {', '.join(machine_ids())})")
    return _parse_provenance(_read(path))


def tools_data(library: str, local: bool = True) -> dict:
    """A tool library as TOML data, with the local settings laid over its tools (`local=False`: as shipped)."""
    raw = _read(TOOLS_DIR.joinpath(f"{library}.toml"))
    if not raw:
        raise UnknownName(f"no tool library gcodile/data/tools/{library}.toml (libraries: {', '.join(tool_libraries())})")
    data = _strip_meta(raw)
    if not local:
        return data
    over = _strip_meta(_read(settings_dir() / "tools" / f"{library}.toml"))
    return {tid: merge(t, over.get(tid, {})) for tid, t in data.items()}  # changes only: no new tools


def tools_provenance(library: str) -> dict[str, Provenance]:
    """Structured field provenance from a shipped tool or material TOML (`[provenance]` table)."""
    raw = _read(TOOLS_DIR.joinpath(f"{library}.toml"))
    if not raw:
        raise UnknownName(f"no tool library gcodile/data/tools/{library}.toml (libraries: {', '.join(tool_libraries())})")
    return _parse_provenance(raw)


def guide_data() -> tuple[dict, dict[str, Provenance]]:
    """The milling guide's facts and their provenance; a missing file is `MissingData`."""
    raw = _read(GUIDE)
    if not raw:
        raise _missing("milling guide facts", GUIDE)
    return _strip_meta(raw), _parse_provenance(raw)


Stock = StockData
"""The raw material block. Its preset key is `resolve_preset(materials)`, with the materials a caller loaded."""


def machine_ids() -> list[str]:
    """The shipped machine profiles; none is `MissingData`, so a broken install never lists nothing."""
    ids = sorted(p.name.removesuffix(".toml") for p in _tomls(MACHINES_DIR))
    if not ids:
        raise _missing("machine profiles", MACHINES_DIR)
    return ids


def load_machine(name: str) -> Machine:
    data = machine_data(name)
    mill, laser = data.pop("mill", None), data.pop("laser", None)
    if mill:
        spec: dict[str, Any] = {k: tuple(v) if isinstance(v, list) else v for k, v in mill.items()}
        mill = MillSpec(**spec)
        if not isinstance(mill.dialect, str) or mill.dialect not in list_dialects():
            raise UnknownName(f"{name}.toml: unknown mill.dialect {mill.dialect!r} "
                              f"(shipped: {', '.join(list_dialects())})")
    if laser:
        laser = LaserSpec(**laser)
    if (data["kind"] == "mill") != (mill is not None):
        raise InputError(f"{name}.toml: kind '{data['kind']}' needs a matching [{data['kind']}] section")
    data["work_area"] = tuple(data.get("work_area", ()))
    return Machine(id=name, mill=mill, laser=laser, **data)


def load_materials(library: str = "materials") -> dict[str, Material]:
    """The material library, with the local settings laid over its materials (changes only: no new materials)."""
    path = TOOLS_DIR.joinpath(f"{library}.toml")
    if not path.is_file():
        tool_libraries()  # no data at all is MissingData; only this one library missing gives no materials
        return {}
    local = settings_dir() / "tools" / f"{library}.toml"
    try:
        st = local.stat()
        stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    return _materials(str(TOOLS_DIR), library, str(local), stamp)


@cache
def _materials(folder: str, library: str, local: str, stamp: tuple[int, int] | None) -> dict[str, Material]:
    """The materials as loaded for one state of the shipped folder and the local file (the arguments are the key)."""
    data = tools_data(library)
    return {mid: Material(id=mid, title=m["title"], preset=m["preset"],
                          thicknesses=tuple(float(t) for t in m.get("thicknesses", ())),
                          sheet=(float(m["sheet"][0]), float(m["sheet"][1])), verify=m.get("verify", ""),
                          color=m.get("color", ""))
            for mid, m in data.items()}


def load_tools(library: str) -> dict[str, Tool]:
    data = tools_data(library)
    tools = {}
    for tool_id, t in data.items():
        presets = {m: Preset(**p) for m, p in t.pop("presets", {}).items()}
        tools[tool_id] = Tool(id=tool_id, presets=presets, **t)
    return tools
