"""Cycle-free plain-data operation and job specifications (units: mm, mm/min, rpm)."""
from __future__ import annotations

from dataclasses import dataclass

from .geometry import PathSet, Polygon2D, Region
from .types import StockData


@dataclass(frozen=True)
class TabsSpec:
    """Holding tabs: small bridges left at the bottom so the part does not break loose."""
    count: int = 4
    width: float = 6.0
    height: float = 1.5


@dataclass(frozen=True)
class ProfileSpec:
    """Cut along a contour, outside/inside/on the line, in several depth passes."""
    shape: Polygon2D
    tool: str
    depth: float
    side: str = "outside"
    direction: str = "conventional"   # "conventional" | "climb" (gcodile/ops.py, DIRECTIONS)
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    tabs: TabsSpec | None = None
    ramp_length: float = 10.0
    label: str = "profile"


@dataclass(frozen=True)
class PocketSpec:
    """Clear an area to a flat depth with concentric offset passes."""
    shape: Region
    tool: str
    depth: float
    stepover: float = 0.4
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    ramp_length: float = 10.0
    label: str = "pocket"
    direction: str = "conventional"
    link_clearance: float = 0.2
    open_edges: bool = True
    clearance: Region | None = None


@dataclass(frozen=True)
class TraceSpec:
    """Follow open polylines with the cutter centre on the line."""
    lines: PathSet
    tool: str
    depth: float
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "trace"


@dataclass(frozen=True)
class VCarveSpec:
    """V-carve a region down to `max_depth`, with optional flat-end-mill floor clearing."""
    region: Region
    open_lines: PathSet
    tool: str
    max_depth: float
    reference_z: float = 0.0
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "V carving"
    clearing: tuple[str, ...] = ()
    ridge: float = 0.05
    clear_floor: bool = True


@dataclass(frozen=True)
class VEngraveSpec:
    """Plain V-carving with a V-bit alone over closed regions and/or open grooves."""
    region: Region
    open_lines: PathSet
    tool: str
    width: float | None = None
    max_depth: float | None = None
    stepdown: float | None = None
    feed: float | None = None
    plunge: float | None = None
    rpm: int | None = None
    label: str = "V engraving"


OperationSpec = ProfileSpec | PocketSpec | TraceSpec | VCarveSpec | VEngraveSpec


@dataclass(frozen=True)
class JobSpec:
    """Plain-data description of a mill job: machine id, stock, and operations."""
    name: str
    machine_id: str
    stock: StockData
    operations: tuple[OperationSpec, ...]
    notes: tuple[str, ...] = ()
    air_frame: bool = False
    arcs: bool = False
    tool_order: tuple[str, ...] = ()
