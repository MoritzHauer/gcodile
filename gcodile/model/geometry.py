"""Plain-data 2D geometry primitives shared across boundaries (units: mm).

No third-party geometry objects (`shapely`, `numpy`) appear in this module.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ring2D:
    """A closed 2D ring in mm. Closed implicitly (last point != first)."""
    points: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Polygon2D:
    """A 2D polygon with one exterior ring and zero or more interior hole rings."""
    outer: Ring2D
    holes: tuple[Ring2D, ...] = ()


@dataclass(frozen=True)
class Region:
    """A 2D area made of zero or more polygons."""
    polygons: tuple[Polygon2D, ...]


@dataclass(frozen=True)
class PathSet:
    """Zero or more open 2D polylines in mm."""
    lines: tuple[tuple[tuple[float, float], ...], ...]
