"""Machine profiles (gcodile/data/machines/*.toml), tool libraries and the material library
(gcodile/data/tools/*.toml).

Both folders are package data, under `gcodile/data/`, read with `importlib.resources`, so a source checkout, an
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
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from .problems import InputError, UnknownName

ROOT = Path(__file__).resolve().parent.parent   # the checkout: projects/ and private/ (not the shipped data)
DATA: Traversable = resources.files("gcodile").joinpath("data")
MACHINES_DIR = DATA.joinpath("machines")
TOOLS_DIR = DATA.joinpath("tools")


class MissingData(RuntimeError):
    """The shipped machine profiles or tool libraries are not there: a broken install, not a user mistake."""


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


def machine_data(name: str, local: bool = True) -> dict:
    """A machine profile as TOML data, with the local settings laid over it (`local=False`: as shipped)."""
    path = MACHINES_DIR.joinpath(f"{name}.toml")
    if not path.is_file():
        raise UnknownName(f"unknown machine '{name}' (known: {', '.join(machine_ids())})")
    data = _read(path)
    return merge(data, _read(settings_dir() / "machines" / f"{name}.toml")) if local else data


def tools_data(library: str, local: bool = True) -> dict:
    """A tool library as TOML data, with the local settings laid over its tools (`local=False`: as shipped)."""
    data = _read(TOOLS_DIR.joinpath(f"{library}.toml"))
    if not data:
        raise UnknownName(f"no tool library gcodile/data/tools/{library}.toml (libraries: {', '.join(tool_libraries())})")
    if not local:
        return data
    over = _read(settings_dir() / "tools" / f"{library}.toml")
    return {tid: merge(t, over.get(tid, {})) for tid, t in data.items()}  # changes only: no new tools


@dataclass(frozen=True)
class MillSpec:
    tools: str                      # tool library name in tools/
    clamp_area: tuple[float, ...]
    spindle: str
    spindle_rpm: tuple[int, int]
    spindle_control: str            # "manual" | "gcode"
    collets: tuple[float, ...]
    max_feed: float
    rapid_feed: float
    max_spoilboard_cut: float
    safe_z: float
    # run-time estimate only; None = the estimate ignores acceleration
    rapid_feed_z: float | None = None        # mm/min
    acceleration: float | None = None        # mm/s^2, X and Y
    z_acceleration: float | None = None      # mm/s^2
    junction_deviation: float | None = None  # mm (Grbl $11)
    # the controller runs G2/G3 arcs in the XY plane (G17) with I J centres; False = unknown or no, and then
    # gcodile writes no arcs and the checker rejects files that have them
    arcs: bool = False


@dataclass(frozen=True)
class LaserSpec:
    source: str                     # "co2" | "fiber" | "diode"
    power_w: float
    motion: str                     # "gantry" | "galvo"
    autofocus: bool
    handoff: str                    # how jobs reach the machine, e.g. "lightburn"


@dataclass(frozen=True)
class Machine:
    id: str
    title: str
    kind: str                       # "mill" | "laser"
    controller: str
    software: str
    work_area: tuple[float, ...]    # mm; empty if unknown
    docs: str = ""
    mill: MillSpec | None = None
    laser: LaserSpec | None = None

    def as_mill(self) -> MillSpec:
        """The mill settings; a clear error on a machine of another kind."""
        if self.mill is None:
            raise InputError(f"{self.id} is a {self.kind}, not a mill")
        return self.mill

    def as_laser(self) -> LaserSpec:
        """The laser settings; a clear error on a machine of another kind."""
        if self.laser is None:
            raise InputError(f"{self.id} is a {self.kind}, not a laser")
        return self.laser


@dataclass(frozen=True)
class Stock:
    """Raw material block. Z0 is its top surface. X0 Y0 is its front-left corner, unless `origin` puts the
    zero elsewhere on it: a part milled from its own piece has X0 Y0 on the front-left corner of its cut's outer
    edge (where the cutter reaches furthest left and front)."""
    size_x: float
    size_y: float
    thickness: float
    material: str = "wood"  # a material from gcodile/data/tools/materials.toml, or directly a key into the tool presets
    origin: tuple[float, float] = (0.0, 0.0)  # where X0 Y0 lies: mm right of and behind the front-left corner

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """The stock in G-code coordinates: (min x, min y, max x, max y)."""
        ox, oy = self.origin
        return (-ox, -oy, self.size_x - ox, self.size_y - oy)

    @property
    def zero(self) -> str:
        """Where X0 Y0 is, for setup sheets and G-code comments."""
        ox, oy = self.origin
        if abs(ox) < 1e-9 and abs(oy) < 1e-9:
            return "front-left stock corner"
        # no parentheses: this goes into a G-code comment
        return (f"front-left corner of the cut's outer edge, where the cutter reaches furthest left and front; "
                f"{round(ox, 2):g} mm right of and {round(oy, 2):g} mm behind the stock's front-left corner")

    @property
    def preset(self) -> str:
        """Key into the tool presets: a library material names its preset, anything else is one."""
        m = load_materials().get(self.material)
        return m.preset if m else self.material


@dataclass(frozen=True)
class Material:
    """A sheet material the owner has (gcodile/data/tools/materials.toml)."""
    id: str
    title: str
    preset: str                         # key into the tool presets
    thicknesses: tuple[float, ...]      # mm, in stock
    sheet: tuple[float, float]          # mm, one board as bought
    verify: str = ""                    # what is assumed, not measured
    color: str = ""                     # raw colour, for the milled previews

    def in_stock(self, thickness: float) -> bool:
        return any(abs(t - thickness) < 0.05 for t in self.thicknesses)


@dataclass(frozen=True)
class Preset:
    rpm: int
    feed: float
    plunge: float
    stepdown: float


@dataclass(frozen=True)
class Tool:
    id: str
    type: str  # "flat" | "ball" | "vbit"
    diameter: float
    flutes: int
    flute_length: float
    presets: dict[str, Preset] = field(default_factory=dict)
    owned: bool = False                 # the owner has this cutter
    angle: float | None = None          # vbit: included angle in degrees
    tip_flat: float = 0.0               # vbit: diameter of the flat at the tip, mm (0 = a point)
    shank_diameter: float | None = None
    verify: str = ""                    # what to measure on the real cutter before trusting its numbers

    @property
    def radius(self) -> float:
        return self.diameter / 2

    def preset(self, material: str) -> Preset:
        try:
            return self.presets[material]
        except KeyError:
            raise UnknownName(
                f"tool {self.id} has no preset for '{material}' "
                f"(available: {', '.join(self.presets) or '-'})"
            ) from None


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
