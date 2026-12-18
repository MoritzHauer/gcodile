"""The plate workbench's entry points for both modes: one plate (`plate`) or a layered piece (`plate_layers`).

`plate` works on one plate and `plate_layers` builds on it; neither imports the other. This module sits above both and
picks by `Plate.mode`, so the CLI, the app and Python callers have one place to call. `load` and the editing functions
that do not depend on the mode stay in `plate`.
"""
from __future__ import annotations

from . import plate, plate_layers
from .plate import Plate, Resolved
from .problems import Finding

load = plate.load


def _layers(p: Plate):
    return plate_layers if p.mode == "layers" else None


def set_plate(p: Plate, by: str = "python", **changes) -> dict:
    """`plate.set_plate`, and the mode: plate or layers."""
    return plate.set_plate(p, by, layers=plate_layers, **changes)


def check(p: Plate, res: Resolved | None = None) -> tuple[list[Finding], list[dict]]:
    return plate_layers.check(p) if p.mode == "layers" else plate.check(p, res)


def build(p: Plate) -> dict:
    return plate_layers.build(p) if p.mode == "layers" else plate.build(p)


def steps(p: Plate, res: Resolved | None = None) -> list[dict]:
    return plate_layers.steps(p) if p.mode == "layers" else plate.steps(p, res)


def view(p: Plate) -> dict:
    return plate.view(p, _layers(p))


def summary(p: Plate) -> str:
    return plate.summary(p, _layers(p))


def simulate(p: Plate, by: str = "python") -> dict:
    return plate.simulate(p, by, _layers(p))


def export(p: Plate, by: str = "python") -> dict:
    return plate.export(p, by, _layers(p))
