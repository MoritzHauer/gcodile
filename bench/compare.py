"""Print how a results file differs from the committed baseline (bench/baseline.json).

    .venv/bin/python -m bench.compare bench/results/<sha>.json
    .venv/bin/python -m bench.compare new.json --baseline old.json

Times are shown as they were measured and, in brackets, scaled by the two runs' calibration (a fixed numeric
workload timed with each run): a slower machine or a busier one makes every time longer by about that factor.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from bench.run import BENCH

BASELINE = BENCH / "baseline.json"
TIMES = ("wall", "cpu", "generate_seconds", "check_seconds", "engine_seconds", "make_seconds", "simulate_seconds")
COUNTS = ("lines", "vbit_lines", "bytes", "files", "minutes", "errors")


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _pct(new: float, old: float) -> str:
    if old == 0:
        return "" if new == 0 else " (new)"
    return f" ({(new - old) / abs(old) * 100:+.0f} %)"


def flat(d: dict[str, Any], prefix: str = "") -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(flat(v, f"{prefix}{k}."))
        elif _num(v):
            out[prefix + k] = float(v)
    return out


def compare(new: dict[str, Any], old: dict[str, Any]) -> list[str]:
    scale = new.get("calibration", 0) / old["calibration"] if old.get("calibration") else 1.0
    lines = [f"baseline {old.get('sha')} ({old.get('date')}), results {new.get('sha')} ({new.get('date')})",
             f"calibration {old.get('calibration')} -> {new.get('calibration')} s: this machine is x{scale:.2f}",
             f"import gcodile.__main__ {old.get('import_main')} -> {new.get('import_main')} s"]
    if new.get("native") != old.get("native"):
        lines.append(f"native {old.get('native')} -> {new.get('native')}")
    lines.append("")
    for case, rec in new.get("cases", {}).items():
        base = old.get("cases", {}).get(case)
        if base is None:
            lines.append(f"{case}: not in the baseline")
            continue
        if rec.get("failed"):
            lines.append(f"{case}: FAILED")
            continue
        out = [f"{case}:"]
        for k in TIMES:
            if _num(rec.get(k)) and _num(base.get(k)):
                n, o = rec[k], base[k]
                out.append(f"  {k:18} {o:9.2f} -> {n:9.2f} s{_pct(n, o)}  [{n / scale:.2f} s scaled{_pct(n / scale, o)}]")
        for k in COUNTS:
            if _num(rec.get(k)) and _num(base.get(k)) and rec[k] != base[k]:
                out.append(f"  {k:18} {base[k]:>9} -> {rec[k]:>9}{_pct(rec[k], base[k])}")
        if rec.get("native_kernels") != base.get("native_kernels"):
            out.append(f"  {'native_kernels':18} {base.get('native_kernels')} -> {rec.get('native_kernels')}")
        rss, brss = rec.get("rss_mb", {}).get("self"), base.get("rss_mb", {}).get("self")
        if _num(rss) and _num(brss):
            out.append(f"  {'rss_mb':18} {brss:9.0f} -> {rss:9.0f}{_pct(rss, brss)}")
        g, bg = flat(rec.get("guards") or {}) | flat(rec.get("fit") or {}, "fit."), \
            flat(base.get("guards") or {}) | flat(base.get("fit") or {}, "fit.")
        for k in sorted(set(g) & set(bg)):
            if g[k] != bg[k]:
                out.append(f"  guard {k:12} {bg[k]:g} -> {g[k]:g}")
        st, bst = rec.get("stages", {}), base.get("stages", {})
        moved = sorted(((k, v["seconds"], bst.get(k, {}).get("seconds", 0.0)) for k, v in st.items()),
                       key=lambda t: -abs(t[1] - t[2]))[:4]
        for k, n, o in moved:
            if abs(n - o) >= 0.5:
                out.append(f"  stage {k:30} {o:8.2f} -> {n:8.2f} s")
        lines += out
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.compare", description=__doc__.split("\n\n")[0])
    ap.add_argument("results", type=Path)
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    a = ap.parse_args(argv)
    new = json.loads(a.results.read_text(encoding="utf-8"))
    old = json.loads(a.baseline.read_text(encoding="utf-8"))
    print("\n".join(compare(new, old)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
