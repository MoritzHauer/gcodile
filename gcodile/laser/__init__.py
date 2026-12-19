"""Laser: hand-off SVG (LightBurn colours), its reader and checker, the burn simulation, laser jobs and nesting.

It replaces the standalone scripts that were in laser/ (archived in archive/laser/, ADR 0007): the checker, the
burn simulator and the stack tools are here, with tests, and run from the shell as `gcodile laser check | burn |
stack` (cli.py).
"""
from ..formats.svg import SvgFile, read_svg, write_svg
from .build import LaserBuilt, LaserJob, LaserPlan, build_laser, plan_laser
from .burn import BurnSettings
from .check import Limits, check_svg

__all__ = ["BurnSettings", "LaserBuilt", "LaserJob", "LaserPlan", "Limits", "SvgFile", "build_laser", "check_svg",
           "plan_laser", "read_svg", "write_svg"]
