"""gcodile: a code-first toolchain for DIY CNC milling and laser projects.

Design -> toolpath -> G-code -> independent check -> simulation -> setup sheet.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import gcode, sim
from .config import Stock
from .job import Job, build

if TYPE_CHECKING:
    from .stack import Alignment, Layer, Linear, Piece, PinTrack, Rotary, Stack, build_stack

_STACK = ("Alignment", "Layer", "Linear", "Piece", "PinTrack", "Rotary", "Stack", "build_stack")

__all__ = ["Alignment", "Job", "Layer", "Linear", "Piece", "PinTrack", "Rotary", "Stack", "Stock", "build", "build_stack",
           "gcode", "sim"]


def __getattr__(name: str) -> Any:
    """The layer-stack names are loaded on first use: `import gcodile` stays light for plain jobs."""
    if name in _STACK:
        from . import stack

        return getattr(stack, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
