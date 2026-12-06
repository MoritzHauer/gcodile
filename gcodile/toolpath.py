"""Toolpath intermediate representation: a flat list of moves.

Every operation produces moves, the post-processor turns them into G-code.
Checks and simulation deliberately do NOT use this - they re-parse the G-code,
so they verify what the machine will actually receive.

The types live in `gcodile.model.types` and are re-exported here for backwards compatibility.
"""
from __future__ import annotations

from .model.types import Move, Toolpath

__all__ = ["Move", "Toolpath"]
