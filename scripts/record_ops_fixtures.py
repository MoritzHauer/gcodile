"""Record the Python reference for `gcodile-ops`' parity tests: `native/crates/gcodile-ops/tests/fixtures/profile.json`
and `pocket.json`.

Usage:
    .venv/bin/python scripts/record_ops_fixtures.py           # rewrite the fixture
    .venv/bin/python scripts/record_ops_fixtures.py --verify  # fail if the fixture differs from a fresh recording

Each case is a one-operation `JobSpec` (machine, stock, a `ProfileSpec`) run through the Python engine's
`Profile.generate` under the same isolation as `scripts/record_goldens.py` (`GCODILE_SETTINGS` points at an empty
directory). It records the toolpath, the GEOS ring the tool centre follows (`Profile._ring`), and the Python checker's
findings on that toolpath posted alone (precision 3, arcs off); or the error text for a case that refuses. A shape
that several cases use is stored once under `shapes` and named in the case.
The two golden cases take their `ProfileSpec` from `tests/golden/<case>/input.json` unchanged, and the script refuses
to write when the regenerated toolpath leaves the golden one by more than `tests/test_goldens.py`'s `GEOM_TOL`.

`--verify` compares bytes, so it assumes the GEOS and numpy versions the fixture names under `environment` (and
that `tests/golden/manifest.json` pins): another GEOS can order or place ring vertices differently, another numpy can
round a sum differently.

The `rect-*` cases cut one 40 x 35 mm rectangle in a subset of its 4 vertex rotations x 2 windings x inside/outside
x climb/conventional: every combination where GEOS starts its ring inside the run of left-most points (rotation 0
clockwise, all four; rotation 3 counter-clockwise inside, both directions), where the old first-left-most rule and
the canonical start differed, plus one more per rotation and winding so each appears.

The pocket fixture (`pocket.json`) has the same form with a `PocketSpec`, its move coordinates rounded to 1e-9 mm
(`DIGITS`, after the golden check; `--verify` compares the rounded text); instead of the ring it records the
cutting shape's area and part and hole counts (`Pocket.cutting_shape`, the 0.1 µm mitre seam). Its golden cases are
every Pocket the golden corpus generates: the four of `pocket-and-trace` (with the clearance `prepare_pockets` gives
them), the floor clearing of `b2-vcarve-clear` and `star-clear`, and the two flat-cutter pockets of `notch-inlay-nc`
(`inlay.plan_pair`); each is caught as it is generated, turned into a `PocketSpec`, run again from that, and held to
its golden toolpath within `GEOM_TOL`. The `rect-*` pocket cases cut one rectangle in all 4 vertex rotations x 2
windings; the script refuses to write unless all eight give the same toolpath (Pocket's start and order are canonical).

Regenerate after a change to `gcodile/ops.py`'s `Profile` or `Pocket`, the tool or machine data the cases use, or the
goldens, in a PR that says why. The goldens themselves are never touched here.
"""
from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "native" / "crates" / "gcodile-ops" / "tests" / "fixtures" / "profile.json"
POCKET_FIXTURE = FIXTURE.with_name("pocket.json")
GOLDEN_DIR = ROOT / "tests" / "golden"
GEOM_TOL = 1e-6  # tests/test_goldens.py
DIGITS = 9       # decimals kept of the pocket fixture's move coordinates: 1e-9 mm, far below GEOM_TOL


def _load_recorder() -> Any:
    spec = importlib.util.spec_from_file_location("record_goldens", ROOT / "scripts" / "record_goldens.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["record_goldens"] = module
    spec.loader.exec_module(module)
    return module


def _poly(outer: list[tuple[float, float]], holes: list[list[tuple[float, float]]] | None = None) -> dict[str, Any]:
    return {
        "outer": {"points": [list(p) for p in outer]},
        "holes": [{"points": [list(p) for p in h]} for h in holes or []],
    }


def _profile(shape: dict[str, Any], **kw: Any) -> dict[str, Any]:
    op: dict[str, Any] = {
        "kind": "profile", "shape": shape, "tool": "flat-4mm-2f", "depth": 6.8, "side": "outside",
        "direction": "climb", "stepdown": None, "feed": None, "plunge": None, "rpm": None,
        "tabs": {"count": 4, "width": 6.0, "height": 1.5}, "ramp_length": 10.0, "label": "profile",
    }
    op.update(kw)
    return op


def _golden_case(case: str, label: str) -> tuple[dict[str, Any], dict[str, Any]]:
    spec = json.loads((GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8"))
    [op] = [o for o in spec["operations"] if o["kind"] == "profile" and o["label"] == label]
    with gzip.open(GOLDEN_DIR / case / "toolpaths.json.gz", "rt", encoding="utf-8") as f:
        recorded = json.load(f)
    [golden_tp] = [tp for file in recorded["files"] for tp in file["toolpaths"] if tp["label"] == label]
    return {"machine_id": spec["machine_id"], "stock": spec["stock"], "op": op}, golden_tp


def _cases() -> list[tuple[str, str, dict[str, Any], dict[str, Any] | None]]:
    """(name, what it covers, job, golden toolpath or None)."""
    heart_job, heart_tp = _golden_case("heart-profile", "heart outside profile")
    sail_job, sail_tp = _golden_case("pocket-and-trace", "sail frame through cut")
    heart = heart_job["op"]["shape"]
    stock = {"size_x": 99.0, "size_y": 91.0, "thickness": 6.0, "material": "multiplex", "origin": [0.0, 0.0]}
    square = _poly([(50.0, 10.0), (50.0, 45.0), (10.0, 45.0), (10.0, 10.0)])
    ell = _poly([(10.0, 10.0), (60.0, 10.0), (60.0, 30.0), (30.0, 30.0), (30.0, 70.0), (10.0, 70.0)])
    framed = _poly([(10.0, 10.0), (80.0, 10.0), (80.0, 60.0), (10.0, 60.0)],
                   [[(30.0, 25.0), (30.0, 45.0), (60.0, 45.0), (60.0, 25.0)]])

    def job(op: dict[str, Any], st: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"machine_id": "shapeoko-3-xxl", "stock": st or stock, "op": op}

    heart_stock = heart_job["stock"]
    corners = [(10.0, 10.0), (50.0, 10.0), (50.0, 45.0), (10.0, 45.0)]  # 40 x 35, counter-clockwise
    rect = _poly(corners)
    rects = []
    for rot, winding, side, direction in [
        (0, "cw", "outside", "climb"), (0, "cw", "outside", "conventional"),
        (0, "cw", "inside", "climb"), (0, "cw", "inside", "conventional"),
        (3, "ccw", "inside", "climb"), (3, "ccw", "inside", "conventional"),
        (0, "ccw", "outside", "conventional"), (1, "ccw", "inside", "climb"), (1, "cw", "outside", "conventional"),
        (2, "ccw", "outside", "climb"), (2, "cw", "inside", "conventional"), (3, "cw", "outside", "climb"),
    ]:
        pts = corners[rot:] + corners[:rot]
        name = f"rect-r{rot}-{winding}-{side}-{direction}"
        rects.append((name, f"rotation {rot}, {winding}, {side}, {direction}, 4 tabs",
                      job(_profile(_poly(pts if winding == "ccw" else pts[::-1]), side=side, direction=direction,
                                   label=name)), None))
    return [
        ("heart-profile", "golden: outside, climb, 4 tabs, 8.8 mm through 8 mm stock (0.8 mm overcut), stepdown 2.5",
         heart_job, heart_tp),
        ("pocket-and-trace", "golden: outside, climb, 4 tabs, preset feeds, 6.8 mm through 6 mm stock",
         sail_job, sail_tp),
        ("heart-inside-conventional", "inside, conventional, no tabs, stepdown 3",
         job(_profile(heart, side="inside", direction="conventional", tabs=None, stepdown=3.0, depth=8.8,
                      label="heart inside"), heart_stock), None),
        ("square-on-conventional", "on the line, conventional, 4 tabs, rpm and feeds set",
         job(_profile(square, side="on", direction="conventional", feed=700.0, plunge=250.0, rpm=18000,
                      label="square on")), None),
        ("ell-outside-conventional", "outside, conventional, 5 tabs, a concave corner, stepdown 2.2",
         job(_profile(ell, direction="conventional", stepdown=2.2, tabs={"count": 5, "width": 5.0, "height": 1.0},
                      label="ell outside")), None),
        ("framed-inside-climb", "inside a shape with a hole (exterior only), climb, ramp longer than half a lap",
         job(_profile(framed, side="inside", ramp_length=200.0, label="framed inside")), None),
        ("square-inside-2mm", "inside, climb, the 2 mm cutter, 2 tabs",
         job(_profile(square, side="inside", tool="flat-2mm-2f", tabs={"count": 2, "width": 6.0, "height": 1.5},
                      label="square inside")), None),
        *rects,
        ("rect-single-pass", "depth 3 under the 4 mm stepdown: one pass",
         job(_profile(rect, depth=3.0, tabs=None, label="rect single pass")), None),
        ("rect-tabs-1", "tab count 1",
         job(_profile(rect, tabs={"count": 1, "width": 6.0, "height": 1.5}, label="rect tabs 1")), None),
        ("rect-mdf-6mm", "mdf stock (its own material, the wood preset), the 6 mm cutter: stepdown 6",
         job(_profile(rect, tool="flat-6mm-2f", label="rect mdf"), {**stock, "material": "mdf"}), None),
        ("rect-outside-ramp0", "outside, ramp_length 0 on an offset ring: straight plunge",
         job(_profile(rect, ramp_length=0.0, label="rect ramp 0")), None),
        ("too-small", "inside a 3 mm square with a 4 mm cutter: refused",
         job(_profile(_poly([(10.0, 10.0), (13.0, 10.0), (13.0, 13.0), (10.0, 13.0)]), side="inside",
                      label="tiny hole")), None),
        ("unknown-tool", "a tool the library lacks: refused",
         job(_profile(square, tool="flat-99mm", label="square")), None),
    ]


def _close(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if len(a["moves"]) != len(b["moves"]) or a["rpm"] != b["rpm"] or a["tool_id"] != b["tool_id"]:
        return False
    for m, n in zip(a["moves"], b["moves"]):
        if (m["feed"] is None) != (n["feed"] is None):
            return False
        keys = ("x", "y", "z", "feed") if m["feed"] is not None else ("x", "y", "z")
        if any(abs(m[k] - n[k]) > GEOM_TOL for k in keys):
            return False
    return True


def record() -> dict[str, Any]:
    rec = _load_recorder()
    rec.isolate_settings()
    from gcodile import check, gcode
    from gcodile.model import JobSpec, from_dict, to_dict
    from gcodile.post import to_gcode
    from gcodile.problems import InputError

    out = []
    cases = _cases()
    heart = cases[0][2]["op"]["shape"]
    for name, covers, job_data, golden_tp in cases:
        spec_dict = {
            "name": name, "machine_id": job_data["machine_id"], "stock": job_data["stock"],
            "operations": [job_data["op"]], "notes": [], "air_frame": False, "arcs": False, "tool_order": [],
        }
        spec_dict = json.loads(json.dumps(spec_dict))
        job = rec.job_from_spec(from_dict(JobSpec, spec_dict))
        [op] = job.operations
        entry: dict[str, Any] = {"name": name, "covers": covers, **json.loads(json.dumps(job_data))}
        if entry["op"]["shape"] == heart:  # stored once, under "shapes"
            entry["op"]["shape"] = "heart"
        try:
            tp = op.generate(job)
        except InputError as e:
            entry["error"] = str(e)
            out.append(entry)
            continue
        tp_dict = json.loads(json.dumps(to_dict(tp)))
        if golden_tp is not None and not _close(tp_dict, golden_tp):
            raise SystemExit(f"{name}: the regenerated toolpath leaves the golden one by more than {GEOM_TOL} mm")
        tool = job.tool(op.tool)
        ring = op._ring(tool.radius)
        nc = to_gcode(job, [tp], precision=3, arcs=False)
        prog = gcode.parse(nc, strict=False)
        found = check.check(prog, job.machine, job.stock, tool, tool.presets.get(job.stock.preset), rpm=tp.rpm)
        entry["ring"] = [[float(x), float(y)] for x, y in ring]
        entry["toolpath"] = tp_dict
        entry["findings"] = [to_dict(f) for f in found]
        out.append(entry)
    return {
        "format": "gcodile-ops-profile-fixture",
        "version": 1,
        "recorded_by": "scripts/record_ops_fixtures.py",
        "environment": rec._environment_info(),
        "shapes": {"heart": heart},
        "cases": out,
    }


def _pocket(shape: dict[str, Any], **kw: Any) -> dict[str, Any]:
    op: dict[str, Any] = {
        "kind": "pocket", "shape": shape, "tool": "flat-4mm-2f", "depth": 3.0, "stepover": 0.4, "stepdown": None,
        "feed": None, "plunge": None, "rpm": None, "ramp_length": 10.0, "label": "pocket", "link_clearance": 0.2,
        "open_edges": True, "clearance": None,
    }
    op.update(kw)
    return op


def _region(*polys: dict[str, Any]) -> dict[str, Any]:
    return {"polygons": list(polys)}


def _box(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _case(name: str, covers: str, job: dict[str, Any]) -> tuple[str, str, dict[str, Any], None]:
    return name, covers, job, None


def _golden_pockets(rec: Any) -> list[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    """Every Pocket the golden cases generate: (name, what it covers, job, golden toolpath)."""
    from gcodile import ops
    from gcodile.inlay import plan_pair
    from gcodile.inlay_model import read_inlay
    from gcodile.job import toolpaths_of
    from gcodile.model import JobSpec, from_dict, to_dict

    caught: list[tuple[Any, Any]] = []
    generate = ops.Pocket.generate

    def catch(self: Any, job: Any) -> Any:
        caught.append((self, job))
        return generate(self, job)

    out = []
    ops.Pocket.generate = catch  # type: ignore[method-assign]
    try:
        for case in ("pocket-and-trace", "b2-vcarve-clear", "star-clear", "notch-inlay-nc"):
            caught.clear()
            if case == "notch-inlay-nc":
                plan_pair(read_inlay(json.loads((ROOT / "tests" / "fixtures" / "inlay-notch.json").read_text())))
            else:
                spec = from_dict(JobSpec, json.loads((GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8")))
                toolpaths_of(ops.prepare_pockets(rec.job_from_spec(spec)))
            with gzip.open(GOLDEN_DIR / case / "toolpaths.json.gz", "rt", encoding="utf-8") as f:
                recorded = json.load(f)
            golden = [tp for file in recorded["files"] for tp in file["toolpaths"]]
            for pocket, job in caught:
                [golden_tp] = [tp for tp in golden if tp["label"] == pocket.label]
                op = _pocket(
                    to_dict(rec._geom_to_region(pocket.shape)), tool=pocket.tool, depth=pocket.depth,
                    stepover=pocket.stepover, stepdown=pocket.stepdown, feed=pocket.feed, plunge=pocket.plunge,
                    rpm=pocket.rpm, ramp_length=pocket.ramp_length, label=pocket.label,
                    link_clearance=pocket.link_clearance, open_edges=pocket.open_edges,
                    clearance=None if pocket.clearance is None else to_dict(rec._geom_to_region(pocket.clearance)))
                job_data = {"machine_id": job.machine.id, "stock": to_dict(rec._stock_to_model(job.stock)), "op": op}
                name = f"{case}: {pocket.label}"
                out.append((name, f"golden {case}: {pocket.label}", job_data, golden_tp))
    finally:
        ops.Pocket.generate = generate  # type: ignore[method-assign]
    return out


def _pocket_cases(rec: Any) -> list[tuple[str, str, dict[str, Any], dict[str, Any] | None]]:
    """(name, what it covers, job, golden toolpath or None)."""
    stock = {"size_x": 99.0, "size_y": 91.0, "thickness": 6.0, "material": "multiplex", "origin": [0.0, 0.0]}

    def job(op: dict[str, Any], st: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"machine_id": "shapeoko-3-xxl", "stock": st or stock, "op": op}

    corners = _box(10.0, 10.0, 30.0, 25.0)  # 20 x 15, counter-clockwise
    rects = []
    for rot in range(4):
        for winding in ("ccw", "cw"):
            pts = corners[rot:] + corners[:rot]
            name = f"rect-r{rot}-{winding}"
            rects.append((name, f"20 x 15 rectangle, rotation {rot}, {winding}: the same toolpath for all eight",
                          job(_pocket(_region(_poly(pts if winding == "ccw" else pts[::-1])), label="rect")), None))
    square = _region(_poly(_box(10.0, 10.0, 40.0, 40.0)))
    seam = 1e-4  # gcodile/ops.py SEAM
    return [
        *_golden_pockets(rec),
        *rects,
        _case("island", "a 40 x 40 square with an off-centre 10 x 10 island (the hole stays standing)",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 50.0, 50.0), [_box(18.0, 30.0, 28.0, 40.0)])),
                     label="island"))),
        _case("two-regions", "two squares: two regions, nearest next, one retract between them",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 30.0, 30.0)), _poly(_box(50.0, 40.0, 70.0, 60.0))),
                     label="two regions"))),
        _case("dumbbell", "two 16 mm squares joined by a 5 mm neck: the inner rings split into two pieces and vanish",
         job(_pocket(_region(_poly([(10.0, 10.0), (26.0, 10.0), (26.0, 23.5), (40.0, 23.5), (40.0, 10.0),
                                    (56.0, 10.0), (56.0, 26.0), (40.0, 26.0), (40.0, 28.5), (26.0, 28.5),
                                    (26.0, 26.0), (10.0, 26.0)])), label="dumbbell"))),
        _case("seam-gap", "a relief 0.05 µm off the pocket: the mitre seam closes the gap into one region",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 30.0, 25.0))), depth=2.0, label="seam gap",
                     clearance=_region(_poly(_box(30.0 + 0.5 * seam, 10.0, 45.0, 25.0)))))),
        _case("seam-hole", "a relief that fills the pocket's hole up to a 0.05 µm strip: the seam closes it, no island",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 40.0, 30.0), [_box(15.0, 18.0, 35.0, 22.0)])), depth=2.0,
                     label="seam hole", clearance=_region(_poly(_box(15.0, 18.0, 35.0, 22.0 - 0.5 * seam)))))),
        _case("gap-stays", "a relief 1 µm off the pocket: wider than the seam, two regions",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 30.0, 25.0))), depth=2.0, label="gap stays",
                     clearance=_region(_poly(_box(30.001, 10.0, 45.0, 25.0)))))),
        _case("single-pass", "depth 1 under the stepdown: one level",
         job(_pocket(square, depth=1.0, label="single pass"))),
        _case("cutter-2mm", "the 2 mm cutter, stepover 0.5, stepdown 0.8",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 25.0, 22.0))), tool="flat-2mm-2f", stepover=0.5,
                     stepdown=0.8, depth=2.0, label="2 mm cutter"))),
        _case("mdf-6mm", "mdf stock, the 6 mm cutter",
         job(_pocket(square, tool="flat-6mm-2f", depth=4.0, label="mdf 6 mm"), {**stock, "material": "mdf"})),
        _case("floor-links", "link clearance 0 (links on the floor), ramp 0 (straight plunge), feeds and rpm set",
         job(_pocket(square, link_clearance=0.0, ramp_length=0.0, feed=700.0, plunge=250.0, rpm=18000,
                     label="floor links"))),
        _case("stepover-small", "stepover 0.15, a long ramp (more than half the first ring)",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 26.0, 20.0))), stepover=0.15, ramp_length=200.0,
                     label="small stepover"))),
        _case("too-narrow", "a 3 mm square for the 4 mm cutter: refused",
         job(_pocket(_region(_poly(_box(10.0, 10.0, 13.0, 13.0))), label="tiny"))),
        _case("stepover-high", "stepover 0.6: refused",
         job(_pocket(square, stepover=0.6, label="square"))),
        _case("stepover-zero", "stepover 0: refused",
         job(_pocket(square, stepover=0.0, label="square"))),
        _case("link-too-high", "link clearance above safe Z: refused",
         job(_pocket(square, link_clearance=99.0, label="square"))),
        _case("unknown-tool", "a tool the library lacks: refused",
         job(_pocket(square, tool="flat-99mm", label="square"))),
    ]


def record_pockets() -> dict[str, Any]:
    rec = _load_recorder()
    rec.isolate_settings()
    from gcodile import check, gcode
    from gcodile.model import JobSpec, from_dict, to_dict
    from gcodile.post import to_gcode
    from gcodile.problems import InputError

    out = []
    rects = []
    for name, covers, job_data, golden_tp in _pocket_cases(rec):
        spec_dict = {
            "name": name, "machine_id": job_data["machine_id"], "stock": job_data["stock"],
            "operations": [job_data["op"]], "notes": [], "air_frame": False, "arcs": False, "tool_order": [],
        }
        spec_dict = json.loads(json.dumps(spec_dict))
        entry: dict[str, Any] = {"name": name, "covers": covers, **json.loads(json.dumps(job_data))}
        try:
            job = rec.job_from_spec(from_dict(JobSpec, spec_dict))
            [op] = job.operations
            tp = op.generate(job)
        except InputError as e:
            entry["error"] = str(e)
            out.append(entry)
            continue
        tp_dict = json.loads(json.dumps(to_dict(tp)))
        if golden_tp is not None and not _close(tp_dict, golden_tp):
            raise SystemExit(f"{name}: the regenerated toolpath leaves the golden one by more than {GEOM_TOL} mm")
        if name.startswith("rect-r"):
            rects.append((name, tp_dict))
        shape = op.cutting_shape()
        tool = job.tool(op.tool)
        nc = to_gcode(job, [tp], precision=3, arcs=False)
        prog = gcode.parse(nc, strict=False)
        found = check.check(prog, job.machine, job.stock, tool, tool.presets.get(job.stock.preset), rpm=tp.rpm)
        parts = [shape] if shape.geom_type == "Polygon" else list(shape.geoms)
        entry["cutting_shape"] = {"area": float(shape.area), "parts": len(parts),
                                  "holes": sum(len(p.interiors) for p in parts)}
        entry["toolpath"] = {**tp_dict, "moves": [
            {**m, "x": round(m["x"], DIGITS), "y": round(m["y"], DIGITS), "z": round(m["z"], DIGITS)}
            for m in tp_dict["moves"]]}
        entry["findings"] = [to_dict(f) for f in found]
        out.append(entry)
    for name, tp_dict in rects[1:]:
        if not _close(tp_dict, rects[0][1]):
            raise SystemExit(f"{name}: the toolpath depends on the rectangle's vertex order ({rects[0][0]} differs)")
    return {
        "format": "gcodile-ops-pocket-fixture",
        "version": 1,
        "recorded_by": "scripts/record_ops_fixtures.py",
        "environment": rec._environment_info(),
        "cases": out,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare with the committed fixtures, write nothing")
    args = parser.parse_args()
    fresh = [(FIXTURE, json.dumps(record(), separators=(",", ":")) + "\n"),
             (POCKET_FIXTURE, json.dumps(record_pockets(), separators=(",", ":")) + "\n")]
    if args.verify:
        stale = [path for path, text in fresh if not path.exists() or path.read_text(encoding="utf-8") != text]
        for path in stale:
            print(f"{path.relative_to(ROOT)} differs from a fresh recording", file=sys.stderr)
        if stale:
            return 1
        print("fixtures up to date")
        return 0
    for path, text in fresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
