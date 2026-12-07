"""Plain-data domain types for machines, tools, stock, toolpaths, and profile provenance.

Every type here is I/O-free and depends only on the Python standard library and
`gcodile.model.errors`. Units are mm, mm/min, mm/s^2, rpm, and degrees.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from .errors import Finding, InputError, UnknownName


@dataclass(frozen=True)
class Provenance:
    """Structured provenance for one field of a shipped machine, tool, or material profile."""
    note: str
    flag: str | None = None  # "VERIFY" | "ESTIMATE" | None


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
    # the controller dialect (gcodile/data/dialects/<id>.toml, ADR 0013): the words gcodile writes and reads
    dialect: str = "grbl"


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
class Material:
    """A sheet material in the material library (gcodile/data/tools/materials.toml)."""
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
class StockData:
    """I/O-free raw material block. Z0 is its top surface. X0 Y0 is its front-left corner, unless
    `origin` puts the zero elsewhere on it: a part milled from its own piece has X0 Y0 on the front-left
    corner of its cut's outer edge (where the cutter reaches furthest left and front)."""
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

    def resolve_preset(self, materials: Mapping[str, Material]) -> str:
        """Key into the tool presets, resolved against a supplied material map without performing I/O."""
        m = materials.get(self.material)
        return m.preset if m else self.material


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


@dataclass(frozen=True)
class Move:
    x: float
    y: float
    z: float
    feed: float | None = None  # None = rapid (G0)

    @classmethod
    def at(cls, xy, z: float, feed: float | None = None) -> Move:
        """A move to the point `xy` (any pair of numbers) at height z."""
        return cls(float(xy[0]), float(xy[1]), z, feed)

    @property
    def rapid(self) -> bool:
        return self.feed is None


@dataclass
class Toolpath:
    tool_id: str
    rpm: int
    moves: list[Move]
    label: str = ""
    findings: list[Finding] = field(default_factory=list)   # what the operation tells about these moves


@dataclass(frozen=True)
class PostContext:
    """Plain-data context passed to a post-processor for one tool file."""
    job_name: str
    machine: Machine
    stock: StockData
    tool: Tool
    air_frame: bool = False
    arcs: bool = False
    precision: int = 3


@dataclass(frozen=True)
class LibraryData:
    """A machine profile together with its tool and material libraries, as plain data."""
    machine: Machine
    tools: dict[str, Tool]
    materials: dict[str, Material]
