"""Canonical V-bit profile geometry (pure Python math, no numpy).

Shared by V-carving, packaging, milled review, and the V-inlay planner.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .errors import InputError
from .types import Tool

MAX_TIP = 0.5          # mm: largest flat tip this version supports
DEPTH_RESERVE = 0.05   # mm kept below the bit's usable depth
MIN_BASE_FLOOR = 1.0   # mm left under the pocket


def mm(v: float, places: int = 2) -> str:
    """A length for a sentence: at most `places` decimals, no trailing zeros."""
    s = f"{v:.{places}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def vbit_usable_depth(tool: Tool) -> float:
    """How deep a V-bit cuts before its largest diameter or the end of its cutting edge is reached."""
    return min(tool.flute_length, (tool.diameter - tool.tip_flat) / (2 * math.tan(math.radians((tool.angle or 0) / 2))))


@dataclass(frozen=True)
class VProfile:
    """A straight-sided V-bit with a flat tip: radius `r0` at the tip, then `tan` mm wider per mm of height."""
    tool_id: str
    angle: float        # included angle, degrees
    tip: float          # flat tip diameter
    diameter: float     # largest cutting diameter
    length: float       # usable cutting length

    @classmethod
    def from_tool(cls, tool: Tool) -> VProfile:
        if tool.type != "vbit" or tool.angle is None or not 0 < tool.angle < 180:
            what = "a rounded tip" if tool.type == "ball" else "no V angle"
            raise InputError(
                f"This version supports straight-sided V-bits with a flat tip up to 0.5 mm. '{tool.id}' "
                f"has {what}. Enter the measured flat diameter; rounded tips need another cutter.",
                code="VBIT_TIP_UNSUPPORTED",
            )
        if not 0 <= tool.tip_flat <= MAX_TIP or tool.tip_flat >= tool.diameter:
            tip = f"a {mm(tool.tip_flat, 3)} mm flat tip"
            raise InputError(
                f"This version supports straight-sided V-bits with a flat tip up to 0.5 mm. '{tool.id}' "
                f"has {tip}. Enter the measured flat diameter; rounded tips need another cutter.",
                code="VBIT_TIP_UNSUPPORTED",
            )
        return cls(tool.id, float(tool.angle), float(tool.tip_flat), float(tool.diameter), float(tool.flute_length))

    @property
    def tan(self) -> float:
        return math.tan(math.radians(self.angle / 2))

    @property
    def r0(self) -> float:
        return self.tip / 2

    @property
    def usable_depth(self) -> float:
        """How deep the cone cuts before its largest diameter or the end of the cutting edge is reached."""
        return min(self.length, (self.diameter - self.tip) / (2 * self.tan))

    def radius_at_depth(self, h: float) -> float:
        """Cutter radius `h` mm above the tip."""
        return self.r0 + h * self.tan

    def depth_for_width(self, width: float) -> float:
        """How deep the bit sinks into a slot of this width."""
        return max(0.0, (width - self.tip) / (2 * self.tan))
