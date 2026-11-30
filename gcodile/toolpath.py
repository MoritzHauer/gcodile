"""Toolpath intermediate representation: a flat list of moves.

Every operation produces moves, the post-processor turns them into G-code.
Checks and simulation deliberately do NOT use this - they re-parse the G-code,
so they verify what the machine will actually receive.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .problems import Finding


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
