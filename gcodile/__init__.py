"""gcodile: a code-first toolchain for DIY CNC milling and laser projects.

Design -> toolpath -> G-code -> independent check -> simulation -> setup sheet.
"""
from . import gcode, sim
from .config import Stock
from .job import Job, build
from .stack import Layer, Linear, Rotary, Stack, build_stack

__all__ = ["Job", "Layer", "Linear", "Rotary", "Stack", "Stock", "build", "build_stack", "gcode", "sim"]
