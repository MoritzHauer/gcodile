"""Layered projects: every sheet must be ONE piece (no floating parts). Run: .venv/bin/python stack_check.py out/layers/farewell"""
import glob
import os
import sys

import numpy as np

import connect

bad = 0
for proj in sys.argv[1:]:
    files = sorted(glob.glob(f"{proj}/*.svg"))
    for f in files:
        src = open(f).read()
        w, h = connect.size_of(src)
        m = connect.render(connect.cut_markup(src), w, h, 5) > 0.5
        isl = connect.islands(m)
        for i in isl:
            ys, xs = np.nonzero(i)
            print(f"FAIL {f}: floating piece {i.sum() / 25:.0f} mm² at ({xs.mean() / 5:.0f}, {ys.mean() / 5:.0f}) mm")
        bad += len(isl)
        if not isl:
            print(f"OK   {f}: one piece")
sys.exit(1 if bad else 0)
