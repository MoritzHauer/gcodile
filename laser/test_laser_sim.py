"""Run: .venv/bin/python test_laser_sim.py — physics sanity of the burn model."""
import argparse

import numpy as np

import laser_sim as ls

a = argparse.Namespace(res=40, line_dose=1.5, min_power=0, fire=0.05)

# dithering keeps the mean darkness
g = np.tile(np.linspace(0, 1, 200, dtype=np.float32), (50, 1))
for k in ls.KERNELS:
    assert abs(ls.dither(g, k).mean() - g.mean()) < 0.02, k

# a solid fill gets dose ≈ 1 in the middle, whatever the beam / interval
solid = np.ones((200, 200), np.float32)
for beam, dpi in [(0.08, 254), (0.15, 254), (0.1, 400)]:
    dose = ls.burn_image(solid, "gray", beam, dpi, 1, a)[0]
    assert abs(dose[80:120, 80:120].mean() - 1) < 0.05, (beam, dpi, dose[80:120, 80:120].mean())

# beam narrower than the line interval leaves stripes; wider beam fills them
stripes = lambda beam: np.ptp(ls.burn_image(solid, "gray", beam, 254, 1, a)[0][80:120, 100])
assert stripes(0.05) > 0.5 and stripes(0.2) < 0.1, (stripes(0.05), stripes(0.2))

# a single line burns about as wide as the beam
line = np.zeros((200, 200), np.float32); line[100, :] = 1
b, _ = ls.to_wood(ls.burn_line(line, 0.15, 1, a)[0], 2.5)
width_mm = (b[:, 100] > 0.5).sum() / a.res
assert 0.08 < width_mm < 0.2, width_mm
# firing threshold: max 50 % power, fire at 5 % -> greys lighter than 10 % don't burn at all
dose, lost = ls.burn_image(np.full((200, 200), 0.08, np.float32), "gray", 0.1, 254, 0.5, a)
assert dose.max() == 0 and lost == 1
dose, lost = ls.burn_image(np.full((200, 200), 0.12, np.float32), "gray", 0.1, 254, 0.5, a)
assert abs(dose[80:120, 80:120].mean() - 0.06) < 0.01 and lost == 0
# half power -> half dose
assert abs(ls.burn_image(solid, "jarvis", 0.1, 254, 0.5, a)[0][80:120, 80:120].mean() - 0.5) < 0.03
print("all checks passed")
