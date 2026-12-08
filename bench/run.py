"""Run the benchmark cases B1-B7 (and the guard case G1) and write bench/results/<git-sha>.json.

Each case runs in its own process with GCODILE_WORKERS=1 and the stage timer (`bench/stages.py`), `--repeat`
times back to back; the record with the shortest wall time is kept, with every run's wall time next to it.

    .venv/bin/python -m bench.run                    # all cases, best of 3
    .venv/bin/python -m bench.run --cases B1 B7 --repeat 1
    .venv/bin/python -m bench.run --compare          # also the engine comparison (bench/comparison.py)
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
RESULTS = BENCH / "results"
ORDER = ("B1", "B2-plain", "B2-clear", "B3", "B4", "B5", "B6", "B7", "G1")


def git_sha() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                               capture_output=True, text=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def load() -> str:
    """`uptime`'s load averages: other work on the machine makes every time longer."""
    try:
        return subprocess.run(["uptime"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return " ".join(f"{v:.2f}" for v in os.getloadavg()) if hasattr(os, "getloadavg") else "unknown"


def machine() -> dict[str, Any]:
    import numpy
    import shapely
    cpu = platform.processor()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    mem = None
    with contextlib.suppress(ValueError, OSError, AttributeError):
        mem = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    return {"cpu": cpu, "threads": os.cpu_count(), "memory_gb": mem, "os": platform.platform(),
            "python": platform.python_version(), "numpy": numpy.__version__, "shapely": shapely.__version__,
            "geos": shapely.geos_version_string, "ci": bool(os.environ.get("CI"))}


def native() -> dict[str, Any]:
    """The native wheel as the cases see it (`gcodile/_native.py`): the effective `GCODILE_NATIVE` mode, whether
    `_gcodile_native` loads with the expected ABI, and its ABI and verify versions. Each case records which
    kernels it got natively (`native_kernels`)."""
    from gcodile import _native
    err, mod = None, None
    try:
        mode = _native._mode()
        mod = _native.load()
    except (ValueError, RuntimeError) as e:
        mode, mod, err = os.environ.get("GCODILE_NATIVE", "auto"), None, str(e)
    loaded = mod is not None
    if mod is None:
        with contextlib.suppress(ImportError):  # installed but off or ABI-mismatched: still say which one
            mod = importlib.import_module("_gcodile_native")
    rec = {"mode": mode, "loaded": loaded, "abi": getattr(mod, "ABI_VERSION", None),
           "verify": getattr(mod, "VERIFY_VERSION", None)}
    return {**rec, "error": err} if err else rec


def run_case(case: str, timeout: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"bench-{case}-") as tmp:
        out = Path(tmp) / "record.json"
        env = {**os.environ, "GCODILE_WORKERS": "1", "MPLBACKEND": "Agg"}
        t = time.perf_counter()
        p = subprocess.run([sys.executable, "-m", "bench.stages", case, "--out", str(out), "--work", tmp],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        if p.returncode != 0 or not out.exists():
            return {"id": case, "failed": True, "returncode": p.returncode, "seconds": round(time.perf_counter() - t, 1),
                    "stderr": p.stderr[-3000:]}
        return json.loads(out.read_text())


def best_of(case: str, repeat: int, timeout: float) -> dict[str, Any]:
    runs = [run_case(case, timeout) for _ in range(repeat)]
    ok = [r for r in runs if not r.get("failed")]
    if not ok:
        return runs[-1]
    best = min(ok, key=lambda r: r["wall"])
    return {**best, "walls": [r.get("wall") for r in runs], "repeat": repeat}


def run(cases: list[str], repeat: int, timeout: float, log=print) -> dict[str, Any]:
    from bench.cases import calibrate, import_time
    rec: dict[str, Any] = {"sha": git_sha(), "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "workers": 1,
                           "repeat": repeat, "machine": machine(), "native": native(), "load_before": load(), "cases": {}}
    t = time.perf_counter()
    rec["calibration"] = calibrate()
    rec["import_main"] = import_time()
    log(f"calibration {rec['calibration']:.3f} s")
    log(f"import gcodile.__main__: {rec['import_main']:.3f} s")
    log(f"native: {rec['native']}")
    for c in cases:
        r = best_of(c, repeat, timeout)
        rec["cases"][c] = r
        log(f"{c}: " + ("FAILED " + r.get("stderr", "")[-400:] if r.get("failed") else
                        f"wall {r['wall']:.2f} s (runs {r['walls']}), rss {r['rss_mb']['self']:.0f} MB"))
    rec["load_after"] = load()
    rec["seconds"] = round(time.perf_counter() - t, 1)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.run", description="Run B1-B7 and write a results file.")
    ap.add_argument("--cases", nargs="+", default=list(ORDER), choices=ORDER)
    ap.add_argument("--repeat", type=int, default=3, help="runs per case, back to back; the fastest is kept")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds per run")
    ap.add_argument("--out", type=Path, help="results file (default bench/results/<git-sha>.json)")
    ap.add_argument("--compare", action="store_true",
                    help="also run the engine comparison: 11 cases x sharp60/owner60 on every available engine")
    a = ap.parse_args(argv)
    rec = run(a.cases, a.repeat, a.timeout)
    out = a.out or RESULTS / f"{rec['sha']}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    if a.compare:
        from bench import comparison
        comparison.main(["--sha", rec["sha"]])
    return 0 if not any(c.get("failed") for c in rec["cases"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
