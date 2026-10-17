"""Machine profiles (machines/*.toml), tool libraries and the material library (tools/*.toml).

A machine file has a general part (title, kind, controller, work area) and one
section per kind: [mill] or [laser]. The toolchain code stays machine-agnostic;
everything machine-specific lives in these files.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MACHINES_DIR = ROOT / "machines"
TOOLS_DIR = ROOT / "tools"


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


@dataclass(frozen=True)
class Stock:
    """Raw material block. Zero point convention: X0 Y0 front-left corner, Z0 top surface."""
    size_x: float
    size_y: float
    thickness: float
    material: str = "wood"  # a material from tools/materials.toml, or directly a key into the tool presets

    @property
    def preset(self) -> str:
        """Key into the tool presets: a library material names its preset, anything else is one."""
        m = load_materials().get(self.material)
        return m.preset if m else self.material


@dataclass(frozen=True)
class Material:
    """A sheet material the owner has (tools/materials.toml)."""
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

    @property
    def radius(self) -> float:
        return self.diameter / 2

    def preset(self, material: str) -> Preset:
        try:
            return self.presets[material]
        except KeyError:
            raise KeyError(
                f"tool {self.id} has no preset for '{material}' "
                f"(available: {', '.join(self.presets) or '-'})"
            ) from None


def machine_ids() -> list[str]:
    return sorted(p.stem for p in MACHINES_DIR.glob("*.toml"))


def load_machine(name: str) -> Machine:
    path = MACHINES_DIR / f"{name}.toml"
    if not path.exists():
        raise KeyError(f"unknown machine '{name}' (known: {', '.join(machine_ids())})")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    mill, laser = data.pop("mill", None), data.pop("laser", None)
    if mill:
        mill = MillSpec(**{k: tuple(v) if isinstance(v, list) else v for k, v in mill.items()})
    if laser:
        laser = LaserSpec(**laser)
    if (data["kind"] == "mill") != (mill is not None):
        raise ValueError(f"{path.name}: kind '{data['kind']}' needs a matching [{data['kind']}] section")
    data["work_area"] = tuple(data.get("work_area", ()))
    return Machine(id=name, mill=mill, laser=laser, **data)


@cache
def load_materials(library: str = "materials") -> dict[str, Material]:
    path = TOOLS_DIR / f"{library}.toml"
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {mid: Material(id=mid, title=m["title"], preset=m["preset"],
                          thicknesses=tuple(float(t) for t in m.get("thicknesses", ())),
                          sheet=tuple(float(v) for v in m["sheet"]), verify=m.get("verify", ""),
                          color=m.get("color", ""))
            for mid, m in data.items()}


def load_tools(library: str) -> dict[str, Tool]:
    data = tomllib.loads((TOOLS_DIR / f"{library}.toml").read_text(encoding="utf-8"))
    tools = {}
    for tool_id, t in data.items():
        presets = {m: Preset(**p) for m, p in t.pop("presets", {}).items()}
        tools[tool_id] = Tool(id=tool_id, presets=presets, **t)
    return tools
