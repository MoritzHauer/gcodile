"""Benchmark inputs, all made in code from committed repo files: the B1-B7 workloads and the 11 comparison shapes.

Nothing here reads `private/` or an owner design. Text uses DejaVu Sans Bold as shipped with matplotlib
(`gcodile.shapes.text`). Each B case is a function `case(out) -> Run`: the timed work, then (untimed) the
accuracy guards worked out from what it wrote.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from shapely import affinity, make_valid
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry

ROOT = Path(__file__).resolve().parent.parent
MACHINE = "shapeoko-3-xxl"


# ---------------------------------------------------------------- cutters and conditions

@dataclass(frozen=True)
class Condition:
    """A V-bit setup the comparison runs every case with. Other engines get a pointed bit of the same angle and
    diameter (they cannot describe a flat tip); the metric sweeps `tool`, the real bit, over every file."""
    name: str
    tool_id: str
    angle: float
    diameter: float
    tip_flat: float
    max_depth: float


SHARP60 = Condition("sharp60", "bench-v60-sharp", 60.0, 12.7, 0.0, 3.0)
OWNER60 = Condition("owner60", "v-60deg-1f", 60.0, 3.175, 0.2, 2.5)
CONDITIONS = {c.name: c for c in (SHARP60, OWNER60)}
CLEAR_TOOL = "flat-4mm-2f"
FEED, PLUNGE, STEPDOWN, RPM = 180.0, 50.0, 0.5, 18000    # equal settings for every engine's V-bit


def tools() -> dict:
    """The mill library plus the comparison's pointed 60 degree bit (not a real cutter: bench only)."""
    from gcodile.config import Preset, Tool, load_tools
    lib = dict(load_tools("mill"))
    t = SHARP60
    lib[t.tool_id] = Tool(id=t.tool_id, type="vbit", diameter=t.diameter, flutes=1,
                          flute_length=t.diameter / 2 / math.tan(math.radians(t.angle / 2)) + 1.0,
                          presets={"wood": Preset(rpm=RPM, feed=FEED, plunge=PLUNGE, stepdown=STEPDOWN)},
                          angle=t.angle, tip_flat=0.0)
    return lib


def tool(tool_id: str):
    return tools()[tool_id]


# ---------------------------------------------------------------- the 11 comparison shapes

@dataclass
class Shape:
    """A comparison case. `drawing` is what the engines get (may be invalid on purpose); `region` is the valid
    area the ideal surface is worked out on (None: no area, as for an open line)."""
    name: str
    drawing: BaseGeometry
    region: BaseGeometry | None
    stock: tuple[float, float, float]
    note: str = ""
    parts: list[BaseGeometry] = field(default_factory=list)   # separate areas, for "parts lost"


MARGIN = 10.0
THICKNESS = 12.0


def _place(name: str, g: BaseGeometry, note: str, valid: BaseGeometry | None = None) -> Shape:
    """Move the drawing MARGIN mm in from the stock's front-left corner and size the stock round it."""
    x0, y0, x1, y1 = g.bounds
    g = affinity.translate(g, MARGIN - x0, MARGIN - y0)
    region = None
    if not isinstance(g, LineString):
        region = make_valid(g) if valid is None else affinity.translate(valid, MARGIN - x0, MARGIN - y0)
        region = _polygons(region)
    stock = (round(x1 - x0 + 2 * MARGIN, 3), round(y1 - y0 + 2 * MARGIN, 3), THICKNESS)
    return Shape(name, g, region, stock, note, list(region.geoms) if isinstance(region, MultiPolygon) else
                 [region] if region is not None else [])


def _polygons(g: BaseGeometry) -> BaseGeometry:
    """Only the areas of a geometry (make_valid may add lines)."""
    if isinstance(g, (Polygon, MultiPolygon)):
        return g
    polys = [p for p in getattr(g, "geoms", []) if isinstance(p, (Polygon, MultiPolygon))]
    out: list[Polygon] = []
    for p in polys:
        out.extend(p.geoms if isinstance(p, MultiPolygon) else [p])
    return MultiPolygon(out) if len(out) != 1 else out[0]


def notch() -> Shape:
    """The repo's inlay fixture, kept at its own place on its own 80 x 62 board (the inlay fit mirrors at 80)."""
    data = json.loads((ROOT / "tests/fixtures/inlay-notch.json").read_text(encoding="utf-8"))
    r = data["regions"][0]
    g = Polygon(r["outer"], r["holes"])
    sx, sy = data["stock_xy"]
    return Shape("notch", g, g, (sx, sy, THICKNESS), "inlay fixture: narrow spur, island, wide floor", [g])


def text_shape(name: str, s: str, height: float, note: str) -> Shape:
    from gcodile.shapes import text
    return _place(name, text(s, height), note)


def star(points: int = 12, outer: float = 25.0, tip_angle: float = 13.0) -> Shape:
    half = math.pi / points                  # angle from a point to the next valley
    k = math.tan(math.radians(tip_angle / 2))
    inner = k * outer / (math.sin(half) + k * math.cos(half))
    ring = []
    for i in range(2 * points):
        r = outer if i % 2 == 0 else inner
        a = math.pi / 2 + i * half
        ring.append((r * math.cos(a), r * math.sin(a)))
    return _place("star", Polygon(ring), f"{points} points, spikes about {tip_angle:g} degrees")


def thin() -> Shape:
    bars, x = [], 0.0
    for w in (0.15, 0.3, 0.6, 1.2):
        bars.append(box(x, 0, x + w, 30))
        x += w + 5
    return _place("thin", MultiPolygon(bars), "bars 0.15 / 0.3 / 0.6 / 1.2 mm wide")


def near() -> Shape:
    a = box(0, 0, 10, 10)
    b = box(10.02, 0, 20.02, 10)
    frame = box(25, 0, 45, 20).difference(box(25.05, 0.05, 44.95, 19.95))
    assert isinstance(frame, Polygon)
    return _place("near", MultiPolygon([a, b, frame]), "two squares 0.02 mm apart; a frame with a 0.05 mm wall")


def holes() -> Shape:
    plate: BaseGeometry = box(0, 0, 60, 40)
    for i in range(4):
        for j in range(3):
            plate = plate.difference(Polygon(_circle(9 + 14 * i, 8 + 12 * j, 2.0, 64)))
    return _place("holes", plate, "a plate with 12 round holes")


def _circle(cx: float, cy: float, r: float, n: int) -> list[tuple[float, float]]:
    return [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def tiny() -> Shape:
    rng = np.random.default_rng(20261119)
    n, r = 3000, 15.0
    noise = rng.uniform(-0.002, 0.002, n)
    ring = [((r + e) * math.cos(2 * math.pi * k / n), (r + e) * math.sin(2 * math.pi * k / n))
            for k, e in enumerate(noise)]
    return _place("tiny", Polygon(ring), "a circle of 3000 points with 2 um seeded noise")


def bowtie() -> Shape:
    ring = Polygon([(0, 0), (30, 20), (30, 0), (0, 20)])       # self-intersecting: two 150 mm2 lobes
    return _place("bowtie", ring, "one self-intersecting ring (300 mm2 in two lobes)", valid=make_valid(ring))


def open_line() -> Shape:
    pts = [(10 * i, 8 * (i % 2)) for i in range(7)]
    return _place("open", LineString(pts), "an open zig-zag line (invalid for a V-carving)")


def wide() -> Shape:
    return _place("wide", box(0, 0, 40, 20), "wider than the depth limit allows: a flat floor to clear")


def comparison_shapes() -> list[Shape]:
    return [notch(), text_shape("text", "GCODE", 20, "20 mm capitals, DejaVu Sans Bold"),
            text_shape("small", "GCODE", 3, "3 mm capitals"), star(), thin(), near(), holes(), tiny(), bowtie(),
            open_line(), wide()]


def shape(name: str) -> Shape:
    for s in comparison_shapes():
        if s.name == name:
            return s
    raise KeyError(name)


# ---------------------------------------------------------------- B1-B7

@dataclass
class Run:
    """What a case did: its record, and the untimed accuracy guards worked out afterwards."""
    info: dict[str, Any]
    guards: Callable[[], dict[str, Any]] | None = None


def _quiet():
    return contextlib.redirect_stdout(io.StringIO())


def _lines(paths: list[Path]) -> int:
    return sum(p.read_bytes().count(b"\n") for p in paths)


def _build(project: Path, out: Path) -> Run:
    """`gcodile build <project>`, written to `out` instead of the project's own out/ (heart's is committed)."""
    from gcodile.__main__ import _load_job
    from gcodile.project import build_project
    with _quiet():
        pb = build_project(_load_job(project), out)
    ncs = sorted(out.rglob("*.nc"))
    builds = ([pb.own] if pb.own else [b for _, b, _ in pb.stack.layers] if pb.stack else []) + \
             [ld.built for ld in pb.plan.loads if ld.built]
    errors = sum(1 for b in builds for o in b.outputs for f in o.findings if f.level == "ERROR")
    own = ([pb.own] if pb.own else [b for _, b, _ in pb.stack.layers] if pb.stack else [])
    return Run({"files": len(ncs), "lines": _lines(ncs), "bytes": sum(p.stat().st_size for p in ncs),
                "minutes": round(sum(b.minutes for b in own), 2), "errors": errors})


def b1(out: Path) -> Run:
    return _build(ROOT / "projects/heart", out)


def b4(out: Path) -> Run:
    return _build(ROOT / "projects/fish", out)


B2_STOCK = (200.0, 60.0, 12.0)
B2_TOOL, B2_DEPTH = "v-60deg-1f", 2.5


def b2_region() -> BaseGeometry:
    from gcodile.shapes import text
    g = text("GCODE", 30)
    x0, y0, x1, y1 = g.bounds
    return affinity.translate(g, (B2_STOCK[0] - (x1 - x0)) / 2 - x0, (B2_STOCK[1] - (y1 - y0)) / 2 - y0)


def b2_job(clearing: bool):
    from gcodile.config import Stock
    from gcodile.job import Job, resolved
    from gcodile.vcarve import VCarve
    op = (VCarve(b2_region(), B2_TOOL, B2_DEPTH, clearing=(CLEAR_TOOL,)) if clearing else
          VCarve(b2_region(), B2_TOOL, B2_DEPTH, clear_floor=False))
    from gcodile.config import load_machine
    return resolved(Job(f"bench-b2-{'clear' if clearing else 'plain'}", load_machine(MACHINE),
                        Stock(*B2_STOCK, material="multiplex"), [op]))


def _b2(out: Path, clearing: bool) -> Run:
    from gcodile.project import build_project
    with _quiet():
        pb = build_project(b2_job(clearing), out, viewer=True)
    assert pb.own is not None
    ncs = [o.nc for o in pb.own.outputs]
    own = pb.own
    vbit = next(o for o in own.outputs if o.tool.id == B2_TOOL)
    info = {"files": len(ncs), "lines": _lines(ncs), "vbit_lines": _lines([vbit.nc]),
            "bytes": sum(p.stat().st_size for p in ncs), "minutes": round(pb.own.minutes, 2),
            "errors": sum(1 for o in pb.own.outputs for f in o.findings if f.level == "ERROR")}

    def guards() -> dict[str, Any]:
        from bench import metrics
        files = [(o.nc, o.tool) for o in own.outputs]
        m = metrics.quality(files, b2_region(), B2_STOCK, tool(B2_TOOL), B2_DEPTH, cell=0.05)
        worst = metrics.worst_bite(own.outputs)
        return {**m, "worst_bite": worst}
    return Run(info, guards)


def b2_clear(out: Path) -> Run:
    return _b2(out, True)


def b2_plain(out: Path) -> Run:
    return _b2(out, False)


def b3(out: Path) -> Run:
    """The inlay fixture with the 60 degree bit, pocket depth left to the command (1.72 mm)."""
    from gcodile.inlay_model import read_inlay
    from gcodile.inlay_package import make_inlay_package
    data = json.loads((ROOT / "tests/fixtures/inlay-notch.json").read_text(encoding="utf-8"))
    data["vbit"] = "v-60deg-1f"
    with _quiet():
        res = make_inlay_package(read_inlay(data), out, allow_long_job=True)
    ncs = sorted(out.rglob("*.nc"))
    info: dict[str, Any] = {"ok": res.ok, "files": len(ncs), "lines": _lines(ncs), "minutes": round(res.minutes(), 2),
                            "problems": [p.as_dict().get("text", str(p)) for p in res.problems]}
    if res.fit is not None:
        f = res.fit
        info["fit"] = {"insertion": round(f.insertion, 4), "max_overlap": round(f.max_overlap, 4),
                       "max_bound": round(f.max_bound, 4), "outline_change": round(f.outline_change, 4),
                       "floor_gap": [round(v, 4) for v in f.floor_gap] if f.floor_gap else None}
    return Run(info)


def b5(out: Path) -> Run:
    """projects/waves as a laser workflow: every layer on the laser, then trace, simulate, export."""
    import gcodile.workflow as wf
    folder = out / "waves"
    folder.mkdir(parents=True)
    for name in ("project.json", "image.png"):
        shutil.copy(ROOT / "projects/waves" / name, folder / name)
    times = {}
    with _quiet():
        p = wf.load(folder)
        for layer in [lay.name for lay in p.layers]:
            wf.set_layer(p, layer, machine="omtech-max1060")
        for step in ("trace", "simulate", "export"):
            t = time.perf_counter()
            r = getattr(wf, step)(p)
            times[step] = round(time.perf_counter() - t, 3)
    report = r.get("report", {})
    return Run({"steps": times, "errors": report.get("errors"), "warnings": report.get("warnings"),
                "files": len(r.get("files", []))})


INKEX_DIRS = ("/usr/share/inkscape/extensions", "/usr/lib/inkscape/extensions",
              "/Applications/Inkscape.app/Contents/Resources/share/inkscape/extensions")


def inkex_python() -> tuple[str | None, str]:
    """A Python that imports inkex, as the Inkscape tests find it; (None, why) when there is none."""
    path = os.pathsep.join([str(ROOT / "inkscape"), *INKEX_DIRS])
    env = {**os.environ, "PYTHONPATH": path}
    for py in filter(None, (os.environ.get("INKEX_PYTHON"), "/usr/bin/python3", shutil.which("python3"))):
        try:
            if subprocess.run([py, "-c", "import inkex"], env=env, capture_output=True, timeout=60).returncode == 0:
                return py, path
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None, "no Python with inkex (set INKEX_PYTHON, or install Inkscape)"


ENGINE_WRAPPER = '''import subprocess, sys, time
t = time.perf_counter()
code = subprocess.call([{python!r}, "-m", "gcodile", *sys.argv[1:]])
with open({log!r}, "a") as f:
    f.write(f"{{time.perf_counter() - t:.4f}}\\n")
sys.exit(code)
'''


def b6(out: Path) -> Run:
    """The Inkscape Make extension on the heart fixture, headless. The engine is timed by a wrapper that the
    extension runs as $GCODILE."""
    py, path = inkex_python()
    if py is None:
        return Run({"skipped": path})
    log = out / "engine.times"
    wrapper = out / "gcodile-timed"
    wrapper.write_text(f"#!{sys.executable}\n" + ENGINE_WRAPPER.format(python=sys.executable, log=str(log)))
    wrapper.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update(PYTHONPATH=path, GCODILE_PLAIN="1", GCODILE=str(wrapper))
    cmd = [py, str(ROOT / "inkscape/gcodile_make.py"), "--thickness=8", "--cutter=flat-4mm-2f",
           f"--machine={MACHINE}", "--tabs=true", "--air_frame=false", f"--out_dir={out / 'make'}",
           f"--output={out / 'drawing.svg'}", str(ROOT / "tests/fixtures/inkscape/heart.svg")]
    t = time.perf_counter()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600, cwd=out)
    total = time.perf_counter() - t
    engine = sum(float(v) for v in log.read_text().split()) if log.exists() else None
    ncs = sorted((out / "make").rglob("*.nc"))
    return Run({"returncode": p.returncode, "make_seconds": round(total, 3),
                "engine_seconds": round(engine, 3) if engine is not None else None,
                "files": len(ncs), "lines": _lines(ncs), "stderr": p.stderr[-2000:] if p.returncode else ""})


def b7(out: Path) -> Run:
    """`gcodile check` alone on B2's plain V-carve file, as with a file from other software. The file is made
    first (untimed: its time is in the record as `prepare`) unless BENCH_B7_NC names one."""
    from gcodile.__main__ import main
    given = os.environ.get("BENCH_B7_NC")
    t = time.perf_counter()
    if given:
        nc = Path(given)
    else:
        from gcodile.job import toolpaths_of
        from gcodile.post import to_gcode
        job = b2_job(False)
        tps, _ = toolpaths_of(job)
        nc = out / "b2-plain.nc"
        nc.write_text(to_gcode(job, tps), encoding="ascii")
    prepare = time.perf_counter() - t
    from bench import stages
    stages.STATS.clear()
    w, h, th = B2_STOCK
    buf = io.StringIO()
    t = time.perf_counter()
    with contextlib.redirect_stdout(buf):
        code = main(["check", str(nc), "--machine", MACHINE, "--stock", f"{w:g}x{h:g}x{th:g}", "--tool", B2_TOOL,
                     "--material", "multiplex"])
    seconds = time.perf_counter() - t
    text = buf.getvalue()
    return Run({"prepare": round(prepare, 3), "check_seconds": round(seconds, 3), "returncode": code,
                "lines": _lines([nc]), "errors": text.count("ERROR"),
                "worst_bite": _bite(text)})


def _bite(text: str) -> float | None:
    from bench.metrics import bite_of_text
    return bite_of_text(text)


CALIBRATION = """
import time, numpy as np
best = 1e9
for _ in range(5):
    t = time.perf_counter()
    rng = np.random.default_rng(1)
    a = rng.random((600, 600))
    for _ in range(6):
        a = np.sort(a @ a.T, axis=1) / 600
    s = 0
    for i in range(2_000_000):
        s += i % 7
    best = min(best, time.perf_counter() - t)
print(best)
"""


def calibrate() -> float:
    """Seconds of a small fixed single-thread workload (numpy plus plain Python), best of 5. Time budgets scale by
    this against the baseline's value, so they mean the same on a slower CI runner."""
    env = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    p = subprocess.run([sys.executable, "-c", CALIBRATION], capture_output=True, text=True, check=True, env=env)
    return round(float(p.stdout.strip()), 4)


def import_time() -> float:
    """Seconds to import gcodile.__main__ in a fresh interpreter (the Inkscape extensions' engine start), the best
    of 5 runs: a short measurement, so the best run is the least disturbed by whatever else runs."""
    best = math.inf
    for _ in range(5):
        t = time.perf_counter()
        subprocess.run([sys.executable, "-c", "import gcodile.__main__"], check=True, cwd=ROOT)
        best = min(best, time.perf_counter() - t)
    return round(best, 3)


def g1(out: Path) -> Run:
    """Guard case, cheap enough for every push: the comparison's star with the owner's bit, end mill clearing,
    gcodile generation only, then (untimed) the shared metric at 0.05 mm and the checker."""
    from bench.engines import gcodile_engine
    s, c = shape("star"), OWNER60
    o = gcodile_engine.run(s, c, out)
    files = [(p, tool(c.tool_id) if kind == "vbit" else tool(CLEAR_TOOL)) for p, kind in o.files]
    info = {"files": len(files), "lines": _lines([p for p, _ in files]), "generate_seconds": round(o.seconds, 3)}

    def guards() -> dict[str, Any]:
        from bench import metrics
        m = metrics.quality(files, s.region, s.stock, tool(c.tool_id), c.max_depth, cell=0.05)
        ck = metrics.checker(files, s.stock)
        return {**m, "errors": ck["errors"], "worst_bite": ck["worst_bite"]}
    return Run(info, guards)


CASES: dict[str, Callable[[Path], Run]] = {
    "B1": b1, "B2-clear": b2_clear, "B2-plain": b2_plain, "B3": b3, "B4": b4, "B5": b5, "B6": b6, "B7": b7,
    "G1": g1,
}
