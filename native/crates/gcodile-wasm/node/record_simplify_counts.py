"""Record the reference kept counts of `gcodile.vcarve.simplify` for run_goldens.mjs (simplify_counts.json).

    GCODILE_NATIVE=0 PYTHONPATH=<repo> python native/crates/gcodile-wasm/node/record_simplify_counts.py

The reference is the Python implementation (`GCODILE_NATIVE=0`), as in tests/test_native.py. For every recorded
toolpath of the cases the Node run simplifies, at its tan and tolerances, the number of moves Python keeps. Node then
holds the kernel's count to within max(2, count // 100) of it, as `_assert_tie_shift_only` does.
"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path

from gcodile import vcarve
from gcodile.model.types import Move

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "tests" / "golden"
OUT = Path(__file__).resolve().parent / "simplify_counts.json"
CASES = ["star-clear", "b2-vcarve-plain", "b2-vcarve-clear"]
TAN = 0.5773502691896257  # run_goldens.mjs TAN_30
TOLS = [vcarve.SIMPLIFY, 0.001, 0.01]


def main() -> None:
    if os.environ.get("GCODILE_NATIVE") != "0":
        raise SystemExit("run with GCODILE_NATIVE=0: the reference is the Python simplify")
    counts: dict[str, list[int]] = {}
    for name in CASES:
        doc = json.loads(gzip.decompress((GOLDEN / name / "toolpaths.json.gz").read_bytes()))
        for entry in doc["files"]:
            for t, tp in enumerate(entry["toolpaths"]):
                moves = [Move(m["x"], m["y"], m["z"], m["feed"]) for m in tp["moves"]]
                counts[f"{name}/{entry['nc_file']}/{t}"] = [len(vcarve.simplify(moves, TAN, tol)) for tol in TOLS]
    doc = {"generated_by": "native/crates/gcodile-wasm/node/record_simplify_counts.py (GCODILE_NATIVE=0)",
           "tan": TAN, "tols": TOLS, "counts": counts}
    OUT.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"{OUT}: {len(counts)} toolpaths")


if __name__ == "__main__":
    main()
