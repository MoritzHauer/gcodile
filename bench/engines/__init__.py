"""Engine runners for the opt-in comparison (`python -m bench.run --compare`).

Every runner takes a case (`bench.cases.Shape`) and a condition and writes `.nc` files into a folder; the shared
metric (`bench.metrics`) judges them all alike. The other tools are fetched at run time into `bench/.cache/`
(gitignored); nothing of theirs is ever committed. A runner that cannot run here raises `Unavailable` with the reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CACHE = Path(__file__).resolve().parent.parent / ".cache"


class Unavailable(RuntimeError):
    """The engine (or something it needs: cargo, Xvfb, the network) is missing: skip it, with this message."""


@dataclass
class Output:
    files: list[tuple[Path, str]]              # (.nc, "vbit" | "flat"), in cutting order
    seconds: float                             # generation time, as the engine's own run
    warnings: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
