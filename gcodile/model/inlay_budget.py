"""The V-inlay's accuracy constants and error budget (pure Python math).

Shared by the inlay planner (`inlay`), V-carving (`vcarve`) and the fit check (`inlay_fit`), which verifies a pair of
files and so must not import the generators. See docs/inlay.md, "Accuracy".
"""
from __future__ import annotations

import math

from .vprofile import VProfile

QUAD = 64                # segments per quarter circle of the offsets (cap contours, sections)
SIMPLIFY = 0.0001        # mm of height: points that change the cut by less are left out
MEDIAL_ERROR = 0.0003    # mm of height the medial lines may be off between two points
GUARD = 0.0003           # mm: the ladder passes keep this far from the common section
SLIVER = 0.00001         # mm: thinner differences between two sections are rounding, not material
CARRIER_MARGIN = 6.0     # mm around the drawing that stays as the plug's carrier

# mm of height each half may be off by, and what it is spent on (docs/inlay.md, "Accuracy")
ALLOWANCE = {"drawing": 0.0005, "medial": 0.0005, "grid": 0.0005, "sections": 0.00245, "rounding": 0.00005}
ARC = 1 - math.cos(math.pi / (4 * QUAD))    # how far a round offset's chords fall short, per mm of radius
PLUG_CORNER = 0.00041    # of the tip radius: how far the plug's section can be off at an inward corner for that


def error_budget(profile: VProfile, depth: float) -> dict[str, float]:
    """mm of height each half's planned surface may differ from the common section, by cause. The steps of the
    ladders and the ridges between floor rows are real shapes of the cut and are measured by the fit check;
    they are not part of this."""
    t, r0 = profile.tan, profile.r0
    return {
        "drawing": ALLOWANCE["drawing"],                                 # the allowance for flattened curves
        "medial": MEDIAL_ERROR + math.sqrt(2) * SIMPLIFY,                # lines between points, points left out
        "grid": math.sqrt(2) * 0.000005 / t,                             # the outline on the diagram's grid
        # round offsets (measured against exact sections: twice the chords' share), the plug's inward corners
        # at shallow depths, guard, slivers
        "sections": (2 * (depth * t + r0) * ARC + PLUG_CORNER * r0 + GUARD + 2 * SLIVER) / t,
        "rounding": 0.000005 + math.sqrt(2) * 0.000005 / t,              # five decimals in the file
    }


def over_allowance(budget: dict[str, float]) -> bool:
    """Whether a cause is spent beyond its allowance: the planner cannot meet the fit then."""
    return any(budget[k] > ALLOWANCE[k] + 1e-12 for k in budget)
