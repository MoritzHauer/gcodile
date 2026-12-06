"""Draft plain-data summary and preview payloads.

These structs carry host-neutral preview and verification summary data without any
renderer dependency (`matplotlib`, `PIL`). Their external wire shape is formally
frozen alongside protocol v3.
"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import Finding
from .geometry import Region
from .types import Move, StockData


@dataclass(frozen=True)
class VerifiedFileSummary:
    """Summary of one verified G-code output file."""
    name: str
    tool_id: str
    rpm: int
    minutes: float
    findings: tuple[Finding, ...] = ()


@dataclass(frozen=True)
class DrawingPreview:
    """Drawing geometry as read by the engine: stock bounds and labelled regions."""
    stock: StockData
    shapes: tuple[tuple[str, Region], ...] = ()


@dataclass(frozen=True)
class ToolpathPreview:
    """Toolpath moves for one cutter, for host overlay previews."""
    tool_id: str
    moves: tuple[Move, ...] = ()
