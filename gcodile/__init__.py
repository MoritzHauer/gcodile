"""gcodile: a code-first toolchain for DIY CNC milling and laser projects.

Design -> toolpath -> G-code -> independent check -> simulation -> setup sheet.
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import gcode, sim
    from .config import Stock
    from .job import Job, build
    from .stack import Alignment, Layer, Linear, Piece, PinTrack, Rotary, Stack, build_stack

_STACK = ("Alignment", "Layer", "Linear", "Piece", "PinTrack", "Rotary", "Stack", "build_stack")
_LAZY: dict[str, tuple[str, str | None]] = {
    "gcode": (".gcode", None),
    "sim": (".sim", None),
    "Stock": (".config", "Stock"),
    "Job": (".job", "Job"),
    "build": (".job", "build"),
    **{name: (".stack", name) for name in _STACK},
}

__all__ = ["Alignment", "Job", "Layer", "Linear", "Piece", "PinTrack", "Rotary", "Stack", "Stock", "build", "build_stack",
           "gcode", "sim"]


def __getattr__(name: str) -> Any:
    """Every public export loads on first use so importing a light submodule (`gcodile.check`) stays light."""
    target = _LAZY.get(name)
    if target is not None:
        mod_name, attr = target
        mod = importlib.import_module(mod_name, __name__)
        return mod if attr is None else getattr(mod, attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
