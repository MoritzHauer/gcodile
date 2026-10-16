"""Load machine and tool data from machines/*.toml and tools/*.toml."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MACHINES_DIR = ROOT / "machines"
TOOLS_DIR = ROOT / "tools"
DEFAULT_MACHINE = "shapeoko-flka"


@dataclass(frozen=True)
class Machine:
    id: str
    title: str
    kind: str  # "mill" | "laser"
    controller: str
    tools: str  # name of the tool library in tools/
    travel_x: float
    travel_y: float
    gantry_clearance: float
    spindle_max_rpm: int
    max_feed: float
    rapid_feed: float
    max_spoilboard_cut: float
    safe_z: float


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


def load_machine(name: str = DEFAULT_MACHINE) -> Machine:
    path = MACHINES_DIR / f"{name}.toml"
    if not path.exists():
        known = ", ".join(sorted(p.stem for p in MACHINES_DIR.glob("*.toml")))
        raise KeyError(f"unknown machine '{name}' (known: {known})")
    return Machine(id=name, **tomllib.loads(path.read_text(encoding="utf-8")))


def load_tools(library: str = "mill") -> dict[str, Tool]:
    data = tomllib.loads((TOOLS_DIR / f"{library}.toml").read_text(encoding="utf-8"))
    tools = {}
    for tool_id, t in data.items():
        presets = {m: Preset(**p) for m, p in t.pop("presets", {}).items()}
        tools[tool_id] = Tool(id=tool_id, presets=presets, **t)
    return tools
