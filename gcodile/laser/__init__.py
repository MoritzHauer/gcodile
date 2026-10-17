"""Laser: hand-off SVG (LightBurn colours), its reader and checker, the burn simulation, laser jobs and nesting.

The standalone scripts in laser/ (checker, burn simulator, web UI, shadow-box generators) stay as they are;
the parts the workflow needs live here, with tests.
"""
from .build import LaserBuilt, LaserJob, LaserPlan, build_laser, plan_laser
from .burn import BurnSettings
from .check import Limits, check_svg
from .svg import SvgFile, read_svg, write_svg

__all__ = ["BurnSettings", "LaserBuilt", "LaserJob", "LaserPlan", "Limits", "SvgFile", "build_laser", "check_svg",
           "plan_laser", "read_svg", "write_svg"]
