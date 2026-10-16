"""gcodile: a code-first toolchain for DIY CNC milling and laser projects.

Design -> toolpath -> G-code -> independent check -> simulation -> setup sheet.
"""
from . import gcode, sim
from .config import Stock
from .job import Job, build

__all__ = ["Job", "Stock", "build", "gcode", "sim"]
