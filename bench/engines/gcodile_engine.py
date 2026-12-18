"""gcodile itself as a comparison engine: one VCarve with the equal settings, one `.nc` per cutter.

The time is generation only (toolpaths and G-code), like the other engines' runs; `gcodile build` adds the checker,
the pictures and the setup sheet on top. A drawing gcodile refuses (the open line) is reported as refused.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from bench.engines import Output


def run(shape, cond, out: Path, *, mode: str = "vcarve", **_: object) -> Output:
    return inlay(cond, out) if mode == "inlay" else vcarve(shape, cond, out)


def vcarve(shape, cond, out: Path) -> Output:
    from bench import cases
    from gcodile.config import Stock, load_machine
    from gcodile.job import Job, resolved, toolpaths_of
    from gcodile.post import to_gcode
    from gcodile.vcarve import VCarve
    out.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    if shape.region is None or shape.drawing.geom_type in ("LineString", "MultiLineString"):
        raise ValueError("gcodile: a V-carving needs an area; an open line is refused")
    op = VCarve(shape.drawing, cond.tool_id, cond.max_depth, stepdown=cases.STEPDOWN, feed=cases.FEED,
                plunge=cases.PLUNGE, rpm=cases.RPM, clearing=(cases.CLEAR_TOOL,))
    job = resolved(Job(f"bench-{shape.name}", load_machine(cases.MACHINE), Stock(*shape.stock), [op],
                       tools=cases.tools()))
    tps, notes = toolpaths_of(job)
    groups: dict[str, list] = {}
    for tp in tps:
        groups.setdefault(tp.tool_id, []).append(tp)
    texts = [(tid, to_gcode(job, g)) for tid, g in groups.items()]
    seconds = time.perf_counter() - t
    files = []
    for n, (tid, text) in enumerate(texts, 1):
        p = out / f"{n:02d}_{tid}.nc"
        p.write_text(text, encoding="ascii")
        files.append((p, "vbit" if tid == cond.tool_id else "flat"))
    return Output(files, seconds, notes)


def inlay(cond, out: Path) -> Output:
    """The inlay fixture as a V-inlay pair (`gcodile inlay`), with the condition's bit."""
    from bench import cases
    from gcodile.inlay_model import read_inlay
    from gcodile.inlay_package import make_inlay_package
    data = json.loads((cases.ROOT / "tests/fixtures/inlay-notch.json").read_text(encoding="utf-8"))
    data["vbit"] = cond.tool_id
    t = time.perf_counter()
    with cases._quiet():
        res = make_inlay_package(read_inlay(data), out, allow_long_job=True)
    seconds = time.perf_counter() - t
    files = []
    for f in res.files:
        p = next(out.rglob(f.name))
        files.append((p, "vbit" if f.cutter == cond.tool_id else "flat"))
    halves = [("female" if f.board == "pocket" else "male") for f in res.files]
    return Output(files, seconds, [p.as_dict().get("text", str(p)) for p in res.problems],
                  {"mirror_x": float(data["stock_xy"][0]), "halves": halves, "depths": res.depths,
                   "note": "time includes gcodile's own fit check and setup sheet"})
