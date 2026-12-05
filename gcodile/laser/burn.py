"""What a laser burns into wood: the burn model of the retired laser_sim.py script (archive/laser/), in the package.

Model: design (darkness 0..1) -> resampled to the line interval (dpi) -> quantised by the mode -> mapped to
power (white = off, greys min..max power, nothing below the firing threshold) -> each scan line deposits
energy as a Gaussian beam (beam = 1/e² diameter) -> wood darkens 1 - exp(-burn * dose).
Modes: threshold / floyd / jarvis / stucki (on/off dots), gray (power follows darkness), and line (vector
engrave: every path traced once at beam width). Ceiling: no heat spread, no grain or glue lines, no speed or
acceleration effects; calibrate `burn` against one real test burn (`gcodile laser burn --burn 1,2,3,4,6`).

The functions keep laser_sim.py's names and arguments; `a` carries res (px/mm), min_power, fire, line_dose
and view, like the command line of `gcodile laser burn` (cli.py).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

from ..raster import gaussian_filter

KERNELS = {  # error diffusion: (dx, dy, weight), divisor
    "floyd": ([(1, 0, 7), (-1, 1, 3), (0, 1, 5), (1, 1, 1)], 16),
    "jarvis": ([(1, 0, 7), (2, 0, 5), (-2, 1, 3), (-1, 1, 5), (0, 1, 7), (1, 1, 5), (2, 1, 3),
                (-2, 2, 1), (-1, 2, 3), (0, 2, 5), (1, 2, 3), (2, 2, 1)], 48),
    "stucki": ([(1, 0, 8), (2, 0, 4), (-2, 1, 2), (-1, 1, 4), (0, 1, 8), (1, 1, 4), (2, 1, 2),
                (-2, 2, 1), (-1, 2, 2), (0, 2, 4), (1, 2, 2), (2, 2, 1)], 42),
}
MODES = ("threshold", "floyd", "jarvis", "stucki", "gray", "line")
WOOD, CHAR = np.array([236, 212, 176.]), np.array([52, 30, 16.])   # birch ply -> burnt


@dataclass
class BurnSettings:
    """Simulation settings. Power is relative (0..1 of the layer's maximum): the real power and speed are set
    in the laser software, per colour layer."""
    mode: str = "threshold"     # vector fills scan like threshold; dither modes are for photos
    beam: float = 0.1           # mm, 1/e² diameter
    dpi: float = 254            # line interval as dpi (254 = 0.1 mm)
    max_power: float = 0.5      # 0..1
    min_power: float = 0.0
    fire: float = 0.05          # the tube emits nothing below this power
    burn: float = 2.5           # wood darkening per unit dose at 100 % power (calibrate!)
    line_dose: float = 1.5      # line mode: dose of a single pass at 100 % power
    res: float = 40             # simulation px/mm
    view: float = 0.1           # viewer acuity in mm for the similarity score (0.1 ~ 35 cm)


def dither(d, kernel):
    taps, div = KERNELS[kernel]
    h, w = d.shape
    e = d.astype(np.float64).tolist()
    out = np.zeros((h, w), np.float32)
    for y in range(h):
        row = e[y]
        for x in range(w):
            v = row[x]
            q = 1.0 if v >= 0.5 else 0.0
            out[y, x] = q
            err = (v - q) / div
            if err:
                for dx, dy, wt in taps:
                    xx, yy = x + dx, y + dy
                    if 0 <= xx < w and yy < h:
                        e[yy][xx] += err * wt
    return out


def power(q, max_p, a):
    """darkness 0..1 -> laser power 0..1 like LightBurn: white = off, black = max,
    greys between min and max; below the machine's firing threshold nothing burns."""
    p = np.where(q > 0, a.min_power + q * (max_p - a.min_power), 0).astype(np.float32)
    lost = ((q > 0) & (p < a.fire)).sum() / max(1, (q > 0).sum())
    p[p < a.fire] = 0
    return p, float(lost)


def burn_image(d, mode, beam, dpi, max_p, a):
    """darkness at res -> laser dots at dpi -> energy at res (1 = solid fill at 100 % power)"""
    pitch = 25.4 / dpi
    h, w = d.shape
    lw, lh = max(1, round(w / a.res / pitch)), max(1, round(h / a.res / pitch))
    small = np.asarray(Image.fromarray(d).resize((lw, lh), Image.BOX), dtype=np.float32)
    if mode == "gray":
        q = small
    elif mode == "threshold":
        q = (small >= 0.5).astype(np.float32)
    else:
        q = dither(small, mode)
    q, lost = power(q, max_p, a)
    # each laser row is a scan line: continuous along x, a thin line in y
    rows = np.asarray(Image.fromarray(q).resize((w, lh), Image.NEAREST), dtype=np.float32)
    dose = np.zeros_like(d)
    # 1e-6: 3.9999 must not floor to 3
    ys = np.clip(np.floor((np.arange(lh) + 0.5) * pitch * a.res + 1e-6).astype(int), 0, h - 1)
    # normalised: solid fill -> dose 1. add.at sums scan lines that share a pixel row, so a coarse preview
    # (res below 1 / pitch) keeps the dose; at laser_sim's resolutions every line has its own row
    np.add.at(dose, ys, rows * (pitch * a.res))
    return gaussian_filter(dose, beam / 4 * a.res), lost


def burn_line(d_line, beam, max_p, a):
    # centerline (~1 px) blurred by the beam; an isolated line gets peak dose a.line_dose
    sigma = beam / 4 * a.res
    p = max_p if max_p >= a.fire else 0
    return gaussian_filter(d_line, sigma) * np.sqrt(2 * np.pi) * sigma * a.line_dose * p, float(p == 0)


def to_wood(dose, burn):
    b = 1 - np.exp(-burn * np.clip(dose, 0, None))
    return b, (WOOD * (1 - b[..., None]) + CHAR * b[..., None]).astype(np.uint8)


def similarity(design, burned, a):
    s = a.view / 2.355 * a.res        # view is the eye's resolvable detail (FWHM)
    x, y = gaussian_filter(design, s).ravel(), gaussian_filter(burned, s).ravel()
    return float(np.corrcoef(x, y)[0, 1]) if x.std() and y.std() else 0.0
