"""Machine profiles (machines/*.toml) and tool libraries (tools/*.toml).

A machine file has a general part (title, kind, controller, work area) and one
section per kind: [mill] or [laser]. The toolchain code stays machine-agnostic;
everything machine-specific lives in these files.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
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
    material: str = "wood"  # key into the tool presets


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


def load_tools(library: str) -> dict[str, Tool]:
    data = tomllib.loads((TOOLS_DIR / f"{library}.toml").read_text(encoding="utf-8"))
    tools = {}
    for tool_id, t in data.items():
        presets = {m: Preset(**p) for m, p in t.pop("presets", {}).items()}
        tools[tool_id] = Tool(id=tool_id, presets=presets, **t)
    return tools
