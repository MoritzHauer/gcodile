"""The engine comparison: the 11 cases x 2 conditions on every available engine, judged by one metric.

Opt-in and slow (an hour or more): never part of pytest or CI.

    .venv/bin/python -m bench.comparison                        # everything, tables in bench/results/compare-<sha>/
    .venv/bin/python -m bench.comparison --engines gcodile gcarve --conditions sharp60 --cases text star

Engines: gcodile (this checkout), gcarve (v0.1.35, built in bench/.cache with cargo) and F-Engrave (1.78, batch mode
on Xvfb). An engine that cannot run here is skipped with the reason. Each (engine, condition, case) runs in its
own process: the engine twice (its G-code without comments hashed both times, to show it is deterministic), then
`bench.metrics.evaluate` on the files. Settings are equal for all (bench/cases.py: feed, plunge, stepdown, depth
limit, V-bit angle and diameter, a 4 mm end mill to clear floors where the engine can use one). gcodile runs with
GCODILE_WORKERS=1, like the benchmark.

Also an inlay row: gcodile's and gcarve's V-inlay of the notch fixture with the owner's 60 degree bit, judged by
`bench.fit` (gcarve gets gcodile's pocket depth and glue gap).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from bench.run import RESULTS, ROOT, git_sha, load, machine

ENGINES = ("gcodile", "gcarve", "fengrave")
COMMENT = re.compile(rb"\([^)]*\)|;[^\n]*")


def engine(name: str):
    if name == "gcodile":
        from bench.engines import gcodile_engine
        return gcodile_engine
    if name == "gcarve":
        from bench.engines import gcarve
        return gcarve
    if name == "fengrave":
        from bench.engines import fengrave
        return fengrave
    raise KeyError(name)


def available(name: str) -> str | None:
    """None if the engine can run here, else why not (fetches and builds it into bench/.cache on the way)."""
    from bench.engines import Unavailable
    try:
        if name == "gcarve":
            from bench.engines import gcarve
            gcarve.build()
        elif name == "fengrave":
            from bench.engines import fengrave
            fengrave.fetch()
            fengrave.display_wrapper()
            fengrave.python()
    except Unavailable as e:
        return str(e)
    return None


def digest(files: list[Path]) -> str:
    h = hashlib.sha256()
    for p in files:
        h.update(COMMENT.sub(b"", p.read_bytes()))
    return h.hexdigest()[:16]


def _tools(files, cond):
    from bench import cases
    return [(p, cases.tool(cond.tool_id) if kind == "vbit" else cases.tool(cases.CLEAR_TOOL)) for p, kind in files]


def one(eng: str, cond_name: str, case: str, out: Path, cell: float, timeout: float) -> dict[str, Any]:
    """One engine on one case: run it twice, then the metric. In the current process."""
    from bench import cases, metrics
    cond = cases.CONDITIONS[cond_name]
    rec: dict[str, Any] = {"engine": eng, "condition": cond_name, "case": case}
    mod = engine(eng)
    runs = []
    for k in (1, 2):
        try:
            o = mod.run(cases.shape("notch" if case == "inlay" else case), cond, out / f"run{k}", timeout=timeout,
                        **_inlay_args(eng, cond, out) if case == "inlay" else {})
        except Exception as e:      # an engine refusing or failing a case is a result, not a crash
            rec.update(status="refused" if isinstance(e, ValueError) else "failed", error=f"{type(e).__name__}: {e}")
            return rec
        runs.append(o)
    o = runs[0]
    rec.update(status="ok", seconds=round(min(r.seconds for r in runs), 3), warnings=o.warnings[:5],
               deterministic=digest([p for p, _ in o.files]) == digest([p for p, _ in runs[1].files]),
               **{k: v for k, v in o.extra.items() if k not in ("halves",)})
    files = _tools(o.files, cond)
    if case == "inlay":
        from bench import fit
        halves = o.extra["halves"]
        pocket = [f for f, h in zip(files, halves) if h == "female"]
        plug = [f for f, h in zip(files, halves) if h == "male"]
        s = cases.shape("notch")
        assert s.region is not None
        rec["efficiency"] = metrics.efficiency([p for p, _ in files])
        keep = None
        if eng == "gcarve":     # the plug stays in its blank: sawn free on the inner edge of its margin rectangle
            from shapely.geometry import box
            margin = _inlay_args(eng, cond, out)["inlay_margin"] - cond.diameter / 2
            keep = box(*s.region.bounds).buffer(margin, join_style="mitre")
        rec["fit"] = fit.fit(pocket, plug, o.extra["mirror_x"], s.region, s.stock, cell=cell, keep=keep)
        return rec
    s = cases.shape(case)
    rec.update(metrics.evaluate(files, s.region, s.stock, cases.tool(cond.tool_id), cond.max_depth, cell=cell))
    return rec


def _inlay_args(eng: str, cond, out: Path) -> dict[str, Any]:
    """gcarve's inlay gets gcodile's pocket depth and glue gap, so both make the same pair."""
    if eng != "gcarve":
        return {"mode": "inlay"}
    depth_file = out.parent.parent / "gcodile-inlay-depths.json"
    pocket = json.loads(depth_file.read_text())["pocket_mm"] if depth_file.exists() else cond.max_depth
    from bench import cases
    data = json.loads((cases.ROOT / "tests/fixtures/inlay-notch.json").read_text(encoding="utf-8"))
    return {"mode": "inlay", "depth": pocket, "glue_gap": data["glue_gap"], "inlay_margin": 3.0}


def run_one(eng: str, cond: str, case: str, folder: Path, cell: float, timeout: float) -> dict[str, Any]:
    out = folder / cond / case / eng
    out.mkdir(parents=True, exist_ok=True)
    res = out / "result.json"
    env = {**os.environ, "GCODILE_WORKERS": "1", "MPLBACKEND": "Agg"}
    t = time.perf_counter()
    try:
        p = subprocess.run([sys.executable, "-m", "bench.comparison", "one", eng, cond, case, str(out),
                            "--cell", str(cell), "--timeout", str(timeout)], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=2 * timeout + 3600)
    except subprocess.TimeoutExpired:
        return {"engine": eng, "condition": cond, "case": case, "status": "failed", "error": "timeout"}
    if p.returncode != 0 or not res.exists():
        return {"engine": eng, "condition": cond, "case": case, "status": "failed",
                "error": (p.stderr or p.stdout).strip()[-600:]}
    rec = json.loads(res.read_text())
    rec["process_seconds"] = round(time.perf_counter() - t, 1)
    if eng == "gcodile" and case == "inlay" and "depths" in rec:
        (folder / cond / "gcodile-inlay-depths.json").write_text(json.dumps(rec["depths"]))
    return rec


# ---------------------------------------------------------------- tables

def _f(v: Any, nd: int = 3) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "NO"
    if isinstance(v, float):
        return f"{v:.{nd}f}".rstrip("0").rstrip(".") if nd else f"{v:.0f}"
    return str(v)


HEAD = ("| case | engine | s | KB | lines | arcs | min | wall RMS | gouge | left | floor uncut mm² | outside mm² "
        "| parts lost | check | bite | same twice |")


def table(recs: list[dict[str, Any]], cond: str) -> str:
    rows = [f"### {cond}", "", HEAD, "|" + "---|" * (HEAD.count("|") - 1)]
    for r in recs:
        if r["condition"] != cond or r["case"] == "inlay":
            continue
        if r["status"] != "ok":
            rows.append(f"| {r['case']} | {r['engine']} | {r['status']}: {r.get('error', '')[:80]} |" + " |" * 14)
            continue
        ck = r.get("check", {})
        rows.append("| " + " | ".join([
            r["case"], r["engine"], _f(r["seconds"], 2), _f(r["bytes"] / 1000, 0), str(r["lines"]), str(r["arcs"]),
            _f(r["minutes"], 1), _f(r.get("wall_rms"), 4), _f(r.get("max_gouge")), _f(r.get("max_left")),
            _f(r.get("floor_uncut_mm2"), 1), _f(r.get("outside_cut_mm2"), 1),
            f"{r['parts_lost']}/{r['parts']}" if r.get("parts") else "-",
            ck.get("verdict", "-") + (f" ({ck['errors']})" if ck.get("errors") else ""), _f(ck.get("worst_bite"), 2),
            _f(r.get("deterministic"))]) + " |")
    return "\n".join(rows)


def inlay_table(recs: list[dict[str, Any]]) -> str:
    rows = ["### V-inlay of the notch fixture (owner60)", "",
            "| engine | s | lines | min | insertion E | contact (x, y, z) | floor gap | wall gap p50 / p90 | top seam mm² |",
            "|---|---|---|---|---|---|---|---|---|"]
    for r in recs:
        if r["case"] != "inlay":
            continue
        if r["status"] != "ok":
            rows.append(f"| {r['engine']} | {r['status']}: {r.get('error', '')[:80]} |" + " |" * 7)
            continue
        f, e = r["fit"], r["efficiency"]
        fg = f["floor_gap"]
        rows.append(f"| {r['engine']} | {_f(r['seconds'], 2)} | {e['lines']} | {_f(e['minutes'], 1)} | "
                    f"{_f(f['insertion'])} | {tuple(f['contact'])} | {fg[0]:.3f}-{fg[1]:.3f} | "
                    f"{_f(f['wall_gap_p50'])} / {_f(f['wall_gap_p90'])} | {_f(f['seam_mm2'], 1)} |")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["one"]:
        ap = argparse.ArgumentParser(prog="python -m bench.comparison one")
        ap.add_argument("_")
        ap.add_argument("engine")
        ap.add_argument("condition")
        ap.add_argument("case")
        ap.add_argument("out", type=Path)
        ap.add_argument("--cell", type=float, default=0.02)
        ap.add_argument("--timeout", type=float, default=1200)
        a = ap.parse_args(argv)
        try:
            rec = one(a.engine, a.condition, a.case, a.out, a.cell, a.timeout)
        except Exception as e:
            rec = {"engine": a.engine, "condition": a.condition, "case": a.case, "status": "failed",
                   "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]}
        (a.out / "result.json").write_text(json.dumps(rec, indent=1, default=str))
        return 0
    from bench import cases
    ap = argparse.ArgumentParser(prog="python -m bench.comparison", description=__doc__.split("\n\n")[0])
    ap.add_argument("--engines", nargs="+", default=list(ENGINES), choices=ENGINES)
    ap.add_argument("--conditions", nargs="+", default=list(cases.CONDITIONS), choices=list(cases.CONDITIONS))
    ap.add_argument("--cases", nargs="+", default=[s.name for s in cases.comparison_shapes()])
    ap.add_argument("--no-inlay", action="store_true", help="leave out the inlay fit row")
    ap.add_argument("--cell", type=float, default=0.02, help="metric grid, mm")
    ap.add_argument("--timeout", type=float, default=1200, help="seconds per engine run")
    ap.add_argument("--sha", help="results folder name (default: the git sha)")
    ap.add_argument("--out", type=Path, help="folder (default bench/results/compare-<sha>)")
    a = ap.parse_args(argv)
    sha = a.sha or git_sha()
    folder = a.out or RESULTS / f"compare-{sha}"
    folder.mkdir(parents=True, exist_ok=True)
    engines, skipped = [], {}
    for name in a.engines:
        why = available(name)
        if why:
            skipped[name] = why
            print(f"skip {name}: {why}")
        else:
            engines.append(name)
    recs: list[dict[str, Any]] = []
    meta = {"sha": sha, "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "cell": a.cell, "machine": machine(),
            "load_before": load(), "engines": engines, "skipped": skipped,
            "settings": {"feed": cases.FEED, "plunge": cases.PLUNGE, "stepdown": cases.STEPDOWN, "rpm": cases.RPM,
                         "clear_tool": cases.CLEAR_TOOL,
                         "conditions": {c: vars(cases.CONDITIONS[c]) for c in a.conditions}}}

    def save() -> None:
        (folder / "comparison.json").write_text(json.dumps({**meta, "results": recs}, indent=1, default=str) + "\n")
        md = [f"## Engine comparison at {sha}", "",
              f"Metric grid {a.cell} mm. Engines: {', '.join(engines)}."
              + "".join(f" Skipped {k}: {v}." for k, v in skipped.items()), ""]
        md += [table(recs, c) + "\n" for c in a.conditions]
        if any(r["case"] == "inlay" for r in recs):
            md.append(inlay_table(recs) + "\n")
        (folder / "comparison.md").write_text("\n".join(md))

    for cond in a.conditions:
        for case in a.cases:
            for name in engines:
                r = run_one(name, cond, case, folder, a.cell, a.timeout)
                recs.append(r)
                print(f"{cond} {case} {name}: {r['status']}" + (f" {r.get('seconds')} s" if r["status"] == "ok" else
                                                            f" {r.get('error', '')[:200]}"), flush=True)
                save()
    if not a.no_inlay:
        for name in [n for n in ("gcodile", "gcarve") if n in engines]:
            r = run_one(name, "owner60", "inlay", folder, a.cell, a.timeout)
            recs.append(r)
            print(f"inlay {name}: {r['status']}", flush=True)
            save()
    meta["load_after"] = load()
    save()
    print(f"wrote {folder / 'comparison.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
