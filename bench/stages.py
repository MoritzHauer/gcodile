"""Stage timer: wraps engine functions by dotted name and records inclusive time and call counts.

The bench's only timer (architecture review, appendix A). `install()` replaces each named function with a wrapper
that adds its wall time to `STATS`; `Figure.savefig` is wrapped too, since pictures are a real share of a build.
A name that no longer exists (the engine is being refactored) is skipped with a note in `SKIPPED`, never an error.

Run a benchmark case alone, in its own process, so its peak memory is its own:

    GCODILE_WORKERS=1 .venv/bin/python -m bench.stages B1 --out /tmp/b1.json
"""
from __future__ import annotations

import argparse
import functools
import importlib
import json
import os
import resource
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# (module, attribute path): inclusive time of these calls, wherever they are called from
STAGES: tuple[tuple[str, str], ...] = (
    ("gcodile.job", "build_job"),
    ("gcodile.job", "toolpaths_of"),
    ("gcodile.post", "to_gcode"),
    ("gcodile.gcode", "parse"),
    ("gcodile.sim", "simulate_files"),
    ("gcodile.sim", "render"),
    ("gcodile.check", "check"),
    ("gcodile.check", "vbit_engagement"),
    ("gcodile.sweep", "engagement"),
    ("gcodile.milled", "analyse"),
    ("gcodile.project", "make_plan"),
    ("gcodile.project", "build_project"),
    ("gcodile.vcarve", "VCarve.plan"),
    ("gcodile.vcarve", "reached"),
    ("gcodile.vcarve", "carve_lines"),
    ("gcodile.vcarve", "simplify"),
    ("gcodile.vcarve", "cut_in_levels"),
    ("gcodile.medial", "medial_paths"),
    ("gcodile.inlay_fit", "verify_pair"),
    ("gcodile.inlay", "plan_pair"),
    ("gcodile.inlay_package", "make_inlay_package"),
    ("gcodile.package", "package"),
    ("gcodile.workflow.steps", "trace"),
    ("gcodile.workflow.build", "build"),
    ("matplotlib.figure", "Figure.savefig"),
)

STATS: dict[str, list[float]] = {}     # name -> [calls, seconds]
SKIPPED: list[str] = []                # names that were not found, with the reason
_installed = False


def _wrap(fn: Callable[..., Any], key: str) -> Callable[..., Any]:
    @functools.wraps(fn)
    def timed(*a: Any, **k: Any) -> Any:
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            s = STATS.setdefault(key, [0, 0.0])
            s[0] += 1
            s[1] += time.perf_counter() - t
    timed.__bench_stage__ = key  # type: ignore[attr-defined]
    return timed


def install(stages: tuple[tuple[str, str], ...] = STAGES) -> None:
    """Wrap every stage that exists. Modules that already did `from x import f` keep the plain function, so
    those calls are not counted: the stage names are chosen where the engine calls through the module."""
    global _installed
    if _installed:
        return
    _installed = True
    for modname, attr in stages:
        key = f"{modname.removeprefix('gcodile.')}.{attr}"
        try:
            obj: Any = importlib.import_module(modname)
            *path, last = attr.split(".")
            for p in path:
                obj = getattr(obj, p)
            fn = getattr(obj, last)
        except (ImportError, AttributeError) as e:
            SKIPPED.append(f"{key}: {type(e).__name__}: {e}")
            continue
        if getattr(fn, "__bench_stage__", None):
            continue
        setattr(obj, last, _wrap(fn, key))
    # modules that imported a stage by name: point their name at the wrapper too
    for modname, attr in stages:
        if "." in attr:
            continue
        key = f"{modname.removeprefix('gcodile.')}.{attr}"
        src = sys.modules.get(modname)
        wrapped = getattr(src, attr, None) if src else None
        if not getattr(wrapped, "__bench_stage__", None):
            continue
        for name, mod in list(sys.modules.items()):
            if not name.startswith("gcodile") or mod is src:
                continue
            fn = mod.__dict__.get(attr)
            if fn is not None and getattr(fn, "__wrapped__", fn) is wrapped.__wrapped__:  # type: ignore[union-attr]
                mod.__dict__[attr] = wrapped


def count_native() -> set[str]:
    """Record the kernels `gcodile._native.kernel` hands out natively (the engine calls it through the module)."""
    from gcodile import _native
    used: set[str] = set()
    kernel = _native.kernel

    def counted(name: str) -> Any:
        fn = kernel(name)
        if fn is not None:
            used.add(name)
        return fn
    _native.kernel = counted  # type: ignore[assignment]
    return used


def stages() -> dict[str, dict[str, float]]:
    return {k: {"calls": int(c), "seconds": round(s, 4)}
            for k, (c, s) in sorted(STATS.items(), key=lambda kv: -kv[1][1])}


def peak_rss_mb() -> dict[str, float]:
    """Peak resident memory of this process and of its finished children, MB (Linux reports KB)."""
    scale = 1 / 1024 if sys.platform != "darwin" else 1 / 1024 / 1024
    return {"self": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale, 1),
            "children": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale, 1)}


def cpu_seconds() -> float:
    s, c = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return s.ru_utime + s.ru_stime + c.ru_utime + c.ru_stime


def measure(case_id: str, out: Path) -> dict[str, Any]:
    """Run one benchmark case with the stage timer and return its record."""
    if os.environ.get("GCODILE_WORKERS") != "1":
        os.environ["GCODILE_WORKERS"] = "1"   # stages must not hide in worker processes
    t0, c0 = time.perf_counter(), cpu_seconds()
    from bench import cases
    install()                                  # imports the engine modules: their import counts in `wall`
    native = count_native()
    run = cases.CASES[case_id](out)
    rec = {"id": case_id, "wall": round(time.perf_counter() - t0, 3), "cpu": round(cpu_seconds() - c0, 3),
           "rss_mb": peak_rss_mb(), "stages": stages(), "skipped": list(SKIPPED),
           "native_kernels": sorted(native), **run.info}
    if run.guards is not None:      # after the timing: the guards' own parsing and sweeping is not counted
        t = time.perf_counter()
        rec["guards"] = run.guards()
        rec["guards_seconds"] = round(time.perf_counter() - t, 3)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.stages", description=__doc__.split("\n\n")[0])
    ap.add_argument("case", help="benchmark id, e.g. B1")
    ap.add_argument("--out", type=Path, help="write the record as JSON here (default: print it)")
    ap.add_argument("--work", type=Path, help="folder for the case's files (default: a temporary folder)")
    a = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix=f"bench-{a.case}-") as tmp:
        rec = measure(a.case, a.work or Path(tmp))
    text = json.dumps(rec, indent=1)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
