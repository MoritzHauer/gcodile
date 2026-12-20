"""Record the Python reference for `gcodile-plan`'s parity test: `native/crates/gcodile-plan/tests/fixtures/plan.json`.

Usage:
    .venv/bin/python scripts/record_plan_fixtures.py           # rewrite the fixture
    .venv/bin/python scripts/record_plan_fixtures.py --verify  # fail if the fixture differs from a fresh recording

Runs under the same isolation as `scripts/record_goldens.py` (`GCODILE_SETTINGS` points at an empty directory) and
with `GCODILE_NATIVE=0`, so the checker, the run-time estimate and the V-carve engines are the Python reference
whether or not the native wheel is installed.

Three kinds of case:
- `builds`: a whole `job.build_job` into a temporary folder, view3d off. The job's toolpaths (tool and rpm, as
  `job.toolpaths_of` gave them) and `tool_order` are the input of the file plan; the files it wrote (name, cutter,
  rpm, and which toolpaths `post.to_gcode` got, in order) are the expected plan. The data the setup sheet reads
  (machine, stock, notes, engines, each file's findings, minutes, preview and checker, the milled result's figure,
  findings and features) is its input, and the `SETUP.md` the build wrote, byte for byte, is the expected text;
  `Built.minutes` (Python's compensated `sum`), the tool changes and the checker line are recorded with it. The
  golden cases are every plain milling job of the golden corpus, from `tests/golden/<case>/input.json` unchanged
  (`checker-adversarial`'s has no operations, so its build writes no file); `notch-inlay-nc` is an inlay pair
  (phase 6); the synthetic ones add a `tool_order` that lists an unused cutter and
  reorders the others, a single file under a `tool_order`, an air frame, arcs, notes, a shifted zero point and a
  file the checker refuses.
- `sheets`: `report.setup_sheet` called on constructed data for what no build here reaches: a machine without
  acceleration, with spindle control by G-code and without notes, a laser machine (the refusal), V-carve engines,
  several checkers, run times and missed areas on rounding ties, stock sizes in `:g`'s exponent form, and non-ASCII
  text in a name, a material and a note.
- `minutes`: Python's `sum` of floats where the compensated sum differs from a plain one, `plan.minutes`'s text,
  `Plan.tool_changes` and `check.checker_names`.

`--verify` compares bytes, so it assumes the GEOS, numpy and Python versions the fixture names under `environment`.
Regenerate after a change to `job.build_job`'s file grouping, `report.setup_sheet`, the checker's findings or run
time, or the machine and tool data the cases use, in a PR that says why. The goldens are never touched here.
A PR that re-records goldens whose jobs are cases here (V-carve, checker) re-records this fixture too: CI runs
`gcodile-plan`'s parity test on the recorded data but not `--verify`, so a stale fixture passes there unnoticed.
The native wheel does not matter here (`GCODILE_NATIVE=0`).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "native" / "crates" / "gcodile-plan" / "tests" / "fixtures" / "plan.json"
GOLDEN_DIR = ROOT / "tests" / "golden"
GOLDEN_JOBS = ("heart-profile", "pocket-and-trace", "sign-vengrave", "b2-vcarve-plain", "b2-vcarve-clear",
               "star-clear", "medial-and-geos-edge", "checker-adversarial")


def _load_recorder() -> Any:
    spec = importlib.util.spec_from_file_location("record_goldens", ROOT / "scripts" / "record_goldens.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["record_goldens"] = module
    spec.loader.exec_module(module)
    return module


def _json(obj: Any) -> Any:
    return json.loads(json.dumps(obj))


def _engines(job: Any) -> dict[str, str] | None:
    from gcodile import medial
    from gcodile.vcarve import VCarve, VEngrave
    return medial.backends() if any(isinstance(op, (VCarve, VEngrave)) for op in job.operations) else None


def _milled(milled: Any) -> dict[str, Any] | None:
    from gcodile.model import Finding, to_dict
    if milled is None:
        return None
    assert all(isinstance(f, Finding) for f in milled.findings)
    return {"figure": milled.figure.name, "findings": [to_dict(f) for f in milled.findings],
            "features": [{"label": f.label, "missed": float(f.missed)} for f in milled.features]}


def _setup_data(rec: Any, job: Any, outputs: list[Any], milled: Any) -> dict[str, Any]:
    from gcodile.model import to_dict
    return _json({
        "name": job.name,
        "machine": to_dict(job.machine),
        "stock": to_dict(rec._stock_to_model(job.stock)),
        "air_frame": job.air_frame,
        "arcs": job.arcs,
        "notes": list(job.notes),
        "engines": _engines(job),
        "files": [{"nc": o.nc.name, "tool": to_dict(o.tool), "rpm": o.rpm, "minutes": float(o.minutes),
                   "preview": o.preview.name, "findings": [to_dict(f) for f in o.findings], "checker": o.checker}
                  for o in outputs],
        "milled": _milled(milled),
    })


def _build(rec: Any, name: str, covers: str, job: Any) -> dict[str, Any]:
    from gcodile import check
    from gcodile import job as job_mod
    from gcodile.plan import Plan
    from gcodile.report import setup_sheet

    seen: dict[str, Any] = {}
    posted: list[list[int]] = []
    toolpaths_of, to_gcode = job_mod.toolpaths_of, job_mod.to_gcode

    def capture_toolpaths(*args: Any, **kw: Any) -> Any:
        tps, notes = toolpaths_of(*args, **kw)
        seen["toolpaths"] = tps
        return tps, notes

    def capture_post(job: Any, tps: list[Any], *args: Any, **kw: Any) -> str:
        ids = [id(t) for t in seen["toolpaths"]]
        posted.append([ids.index(id(t)) for t in tps])
        return str(to_gcode(job, tps, *args, **kw))

    job_mod.toolpaths_of, job_mod.to_gcode = capture_toolpaths, capture_post  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            built = job_mod.build_job(job, Path(td), view3d=False)
            text = (Path(td) / "SETUP.md").read_bytes().decode("utf-8")
    finally:
        job_mod.toolpaths_of, job_mod.to_gcode = toolpaths_of, to_gcode  # type: ignore[assignment]
    if setup_sheet(built.job, built.outputs, built.milled) != text:
        raise SystemExit(f"{name}: report.setup_sheet does not give the SETUP.md the build wrote")
    assert len(posted) == len(built.outputs)
    return {
        "name": name,
        "covers": covers,
        "job_name": built.job.name,
        "tool_order": list(built.job.tool_order),
        "toolpaths": [{"tool_id": t.tool_id, "rpm": t.rpm} for t in seen["toolpaths"]],
        "files": [{"tool_id": o.tool.id, "stem": o.nc.stem, "toolpaths": idx, "rpm": o.rpm}
                  for o, idx in zip(built.outputs, posted)],
        "setup": _setup_data(rec, built.job, built.outputs, built.milled),
        "setup_text": text,
        "minutes": float(built.minutes),
        "tool_changes": Plan.tool_changes.fget(SimpleNamespace(files=built.outputs)),  # type: ignore[attr-defined]
        "checker": check.checker_names(o.checker for o in built.outputs),
    }


def _golden_job(rec: Any, case: str) -> Any:
    from gcodile.model import JobSpec, from_dict
    return rec.job_from_spec(from_dict(JobSpec, json.loads((GOLDEN_DIR / case / "input.json").read_text())))


def _synthetic_builds() -> list[tuple[str, str, Any]]:
    from gcodile.config import Stock, load_machine
    from gcodile.job import Job
    from gcodile.ops import Trace

    def line(y: float, tool: str, depth: float = 0.5) -> Trace:
        return Trace([[(10.0, y), (60.0, y)]], tool, depth, label=f"line {tool} at {y:g}")

    stock = Stock(100.0, 80.0, 6.0, "wood")
    shapeoko = load_machine("shapeoko-3-xxl")
    return [
        ("tool-order-mixed",
         "tool_order lists an unused cutter and reorders the rest; a cutter comes back later; notes, air frame, arcs",
         Job("mixed", shapeoko, stock,
             [line(10, "flat-2mm-2f"), line(20, "flat-4mm-2f"), line(30, "v-60deg-1f"), line(40, "flat-2mm-2f"),
              line(50, "flat-4mm-2f")],
             notes=["first note", "second note with `code`"], air_frame=True, arcs=True,
             tool_order=("v-60deg-1f", "flat-8mm-2f", "flat-4mm-2f"))),
        ("tool-order-single-file", "one file although tool_order lists another cutter: no suffix",
         Job("single", shapeoko, stock, [line(10, "flat-4mm-2f"), line(30, "flat-4mm-2f")],
             tool_order=("flat-2mm-2f", "flat-4mm-2f"))),
        ("shifted-zero", "X0 Y0 at the cut's outer edge, not the stock corner",
         Job("shifted", shapeoko, Stock(120.5, 75.25, 4.5, "multiplex", origin=(2.5, 3.25)),
             [line(10, "flat-2mm-2f")])),
        ("checker-error", "a cut through the spoilboard: the checker's ERROR turns the status to DO NOT RUN",
         Job("too-deep", shapeoko, stock, [line(10, "flat-4mm-2f", depth=9.0), line(20, "flat-2mm-2f")])),
    ]


def record_builds(rec: Any) -> list[dict[str, Any]]:
    out = [_build(rec, case, f"golden case {case}", _golden_job(rec, case)) for case in GOLDEN_JOBS]
    out += [_build(rec, name, covers, job) for name, covers, job in _synthetic_builds()]
    return out


def record_sheets(rec: Any) -> list[dict[str, Any]]:
    from shapely.geometry import box

    from gcodile.config import Stock, load_machine
    from gcodile.job import Job, Output, resolved
    from gcodile.milled import Feature
    from gcodile.model import Finding, InputError
    from gcodile.report import setup_sheet
    from gcodile.vcarve import VEngrave

    shapeoko = load_machine("shapeoko-3-xxl")
    bare = replace(shapeoko, docs="", mill=replace(shapeoko.as_mill(), acceleration=None, spindle_control="gcode"))
    zero_acc = replace(shapeoko, mill=replace(shapeoko.as_mill(), acceleration=0.0))
    laser = load_machine("omtech-max1060")
    stock = Stock(200.0, 95.0, 6.0, "multiplex")

    def outputs(job: Job, minutes: list[float], checkers: list[str] | None = None) -> list[Output]:
        tools = ["flat-4mm-2f", "v-60deg-1f", "flat-2mm-2f"]
        res = []
        for n, m in enumerate(minutes):
            tool = resolved(job).tool(tools[n % len(tools)])
            nc = Path(f"out/{job.name}_{n + 1}_{tool.id}.nc")
            findings = [Finding("INFO", f"file {n + 1}", "check.info.extents"),
                        Finding("WARNING", "toolpath reaches the stock edge", "check.bounds.stock_edge")]
            res.append(Output(nc, tool, 18000 + n, findings, m, nc.with_suffix(".png"),
                              checkers[n] if checkers else ""))
        return res

    milled = SimpleNamespace(
        figure=Path("out/x_milled.png"),
        findings=[Finding("INFO", "Milled result: 4 mm² of the design no cutter reaches")],
        features=[Feature("tiny", "pocket", 10.0, 0.999), Feature("one", "pocket", 10.0, 1.0),
                  Feature("tie low", "pocket", 10.0, 2.5), Feature("tie high", "hole", 10.0, 3.5),
                  Feature("big", "outline", 900.0, 123.456)])
    vengrave = VEngrave(box(0, 0, 10, 10), "v-60deg-1f")
    cases: list[tuple[str, str, Job, list[float], list[str] | None, Any]] = [
        ("bare-machine", "no acceleration, spindle by G-code, no machine notes, no milled result",
         Job("bare", bare, stock), [0.25, 0.35, 9.95], None, None),
        ("zero-acceleration", "acceleration 0 counts as none", Job("zero", zero_acc, stock), [0.05], ["one"], None),
        ("engines-and-checkers", "V-carve engines line, two checkers, missed areas on rounding ties",
         Job("v", shapeoko, stock, [vengrave]), [1.25, 2.675, 0.0], ["b 1.0", "", "a 0.1"], milled),
        ("g-format-stock", "stock sizes in :g's exponent and rounding forms, a negative zero offset",
         Job("g", shapeoko, Stock(1234567.0, 0.000012345, 12.3456789, "foam", origin=(-0.0, 0.0))), [], None, None),
        ("g-format-origin", "an origin offset that :g rounds",
         Job("o", shapeoko, Stock(100.0, 50.0, 3.0, "wood", origin=(1.0000004, 2.123456789))), [12.0], None, milled),
        ("laser-machine", "a laser machine: as_mill refuses", Job("laser", laser, stock), [], None, None),
        ("non-ascii", "non-ASCII text in the job name, the material and a note",
         Job("Türschild-ø40", shapeoko, Stock(80.0, 40.0, 4.0, "Eiche geölt"), notes=["Maße prüfen – 40 mm"]),
         [0.5], None, None),
    ]
    out = []
    for name, covers, job, minutes, checkers, mil in cases:
        outs = outputs(job, minutes, checkers) if job.machine.mill else []
        entry: dict[str, Any] = {"name": name, "covers": covers, "setup": _setup_data(rec, job, outs, mil)}
        try:
            entry["setup_text"] = setup_sheet(job, outs, mil)
        except InputError as e:
            entry["error"] = str(e)
        out.append(entry)
    return out


def record_minutes() -> dict[str, Any]:
    from gcodile.check import checker_names
    from gcodile.plan import Plan, minutes

    sums = [[], [0.0], [-0.0], [0.1] * 10, [1e16, 1.0, -1e16], [3.800455372, 0.262653922],
            [0.1, 0.2, 0.3, 1e-17, 2.5, 7.25, 1 / 3]]
    texts = [0.0, 0.05, 0.25, 9.94, 9.95, 9.96, 10.0, 10.5, 11.5, 59.99, 1234.5]
    swaps = [[], ["a"], ["a", "a"], ["a", "b", "a"], ["a", "a", "b", "b", "c", "a"]]
    names = [[], [""], ["b", "a", "b"], ["gcodile-verify 0.1.0", "gcodile.check 0.1.0", ""]]
    return _json({
        "sums": [{"values": v, "sum": sum(v)} for v in sums],
        "texts": [{"minutes": m, "text": minutes(m)} for m in texts],
        "tool_changes": [{"tools": s, "changes": Plan.tool_changes.fget(  # type: ignore[attr-defined]
            SimpleNamespace(files=[SimpleNamespace(tool=SimpleNamespace(id=t)) for t in s]))} for s in swaps],
        "checker_names": [{"names": n, "text": checker_names(n)} for n in names],
    })


def record() -> dict[str, Any]:
    os.environ["GCODILE_NATIVE"] = "0"
    rec = _load_recorder()
    rec.isolate_settings()
    return {
        "format": "gcodile-plan-fixture",
        "version": 1,
        "recorded_by": "scripts/record_plan_fixtures.py",
        "environment": rec._environment_info(),
        "builds": record_builds(rec),
        "sheets": record_sheets(rec),
        "minutes": record_minutes(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare with the committed fixture, write nothing")
    args = parser.parse_args()
    text = json.dumps(record(), separators=(",", ":"), ensure_ascii=False) + "\n"
    if args.verify:
        if not FIXTURE.exists() or FIXTURE.read_text(encoding="utf-8") != text:
            print(f"{FIXTURE.relative_to(ROOT)} differs from a fresh recording", file=sys.stderr)
            return 1
        print("fixture up to date")
        return 0
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(text, encoding="utf-8")
    print(f"wrote {FIXTURE.relative_to(ROOT)} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
