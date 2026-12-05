#!/usr/bin/env python3
"""Connect floating pieces of layered projects to the frame with hidden struts.

    .venv/bin/python connect.py out/layers/farewell [--width 3.5]

For every island (material not connected to the sheet's outer outline) it tries straight struts
up/down/left/right to the edge and picks the shortest one that is completely hidden behind the
layers in front of it. The layer's cut path is then re-traced with the strut merged in.
Islands on layers with nothing in front (or with no hidden route) are reported, not changed.
Also home of the raster tracing used by farewell.py.
"""
import argparse
import glob
import os
import re
import subprocess
import tempfile

import contourpy
import numpy as np
from PIL import Image
from scipy.ndimage import label

CUT_RE = r'<path d="([^"]*)" fill-rule="evenodd" fill="none" stroke="#ff0000"[^>]*/>'


# ---------------------------------------------------------------- raster <-> vector

def render(markup, w, h, res):
    """markup in mm -> material mask (True = black)"""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}">'
           f'{markup}</svg>')
    with tempfile.TemporaryDirectory() as tmp:
        src, png = os.path.join(tmp, "l.svg"), os.path.join(tmp, "l.png")
        open(src, "w").write(svg)
        subprocess.run(["inkscape", src, "--export-type=png", f"--export-dpi={res * 25.4}", "--export-background=white",
                        "--export-background-opacity=1", f"--export-filename={png}"], check=True, capture_output=True)
        return 1 - np.asarray(Image.open(png).convert("L"), dtype=float) / 255


def rdp(p, eps):
    """Douglas-Peucker on a polyline (n x 2)."""
    keep = np.zeros(len(p), bool)
    keep[[0, -1]] = True
    stack = [(0, len(p) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b, seg = p[i], p[j], p[i + 1:j]
        L = np.hypot(*(b - a))
        d = (np.abs(np.cross(b - a, seg - a)) / L) if L else np.hypot(*(seg - a).T)
        k = int(np.argmax(d))
        if d[k] > eps:
            keep[i + 1 + k] = True
            stack += [(i, i + 1 + k), (i + 1 + k, j)]
    return p[keep]


def trace(markup, w, h, res=20, min_size=1.2):
    """Black-filled markup (mm) -> evenodd path d of its outline. Drops loops < min_size mm."""
    z = np.pad(render(markup, w, h, res), 1)          # every contour closes
    d = []
    for line in contourpy.contour_generator(z=z).lines(0.5):
        mm = (line - 0.5) / res                       # pixel centres -> mm (pad offset folded in)
        if np.ptp(mm, axis=0).max() < min_size:
            continue
        mm = rdp(mm, 0.3 / res)
        d.append("M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in mm) + " Z")
    return " ".join(d)


def size_of(src):
    m = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', src)
    return float(m.group(1)), float(m.group(2))


def cut_markup(src):
    return "".join(f'<path d="{d}" fill-rule="evenodd" fill="#000"/>' for d in re.findall(CUT_RE, src))


# ---------------------------------------------------------------- struts

def islands(mask, min_px=5):
    """Material not connected to the sheet edge. < min_px: raster artefacts at sharp tips (at 5 px/mm: 0.2 mm²)."""
    lab, n = label(mask)
    edge = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
    sizes = np.bincount(lab.ravel())
    return [lab == k for k in range(1, n + 1) if k not in edge and sizes[k] >= min_px]


def best_strut(isl, own, cover, wpx):
    """Shortest straight strut from the island to the sheet edge whose new material is hidden by `cover`.
    Returns (x0, y0, x1, y1) in pixels or None."""
    best = None
    for axis in (0, 1):                                # 0: vertical strut, 1: horizontal strut
        I, O, C = (isl, own, cover) if axis == 0 else (isl.T, own.T, cover.T)
        rows = np.arange(len(I))[:, None]
        top = np.where(I, rows, len(I)).min(0)         # per column: first / last island row
        bot = np.where(I, rows, -1).max(0)
        cols = np.nonzero(I.any(0))[0]
        for c in range(cols.min(), cols.max() - wpx + 2):
            if (bot[c:c + wpx] < 0).any():             # strut must attach over its full width
                continue
            for r0, r1 in ((bot[c:c + wpx].min(), len(I)), (0, top[c:c + wpx].max() + 1)):   # down / up
                new = ~O[r0:r1, c:c + wpx]
                n = new.sum()
                if n and C[r0:r1, c:c + wpx][new].all() and (best is None or n < best[0]):
                    best = (n, (c, r0, c + wpx, r1) if axis == 0 else (r0, c, r1, c + wpx))
    return None if best is None else best[1]


def connect(folder, width=3.0, res=5):
    files = sorted(glob.glob(os.path.join(folder, "*.svg")))
    srcs = [open(f).read() for f in files]
    w, h = size_of(srcs[0])
    masks = [render(cut_markup(s), w, h, res) > 0.5 for s in srcs]
    wpx = max(1, round(width * res))
    for k, (f, src) in enumerate(zip(files, srcs)):
        cover = np.zeros_like(masks[k])
        for m in masks[k + 1:]:
            cover |= m
        struts = []
        for isl in islands(masks[k]):
            s = best_strut(isl, masks[k], cover, wpx)
            ys, xs = np.nonzero(isl)
            where = f"({xs.mean() / res:.0f}, {ys.mean() / res:.0f}) mm"
            if s is None:
                print(f"KEEP  {os.path.basename(f)}: piece at {where} has no hidden route to the frame")
                continue
            x0, y0, x1, y1 = (v / res for v in s)
            struts.append(f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}" fill="#000"/>')
            print(f"STRUT {os.path.basename(f)}: piece at {where} -> {x1 - x0:.1f} x {y1 - y0:.1f} mm strut, hidden")
        if struts:
            d = trace(cut_markup(src) + "".join(struts), w, h)
            srcs[k] = re.sub(CUT_RE, "", src, count=0)
            srcs[k] = srcs[k].replace(">\n", f'>\n<path d="{d}" fill-rule="evenodd" fill="none" stroke="#ff0000" '
                                              f'stroke-width="0.1"/>\n', 1)
            open(f, "w").write(srcs[k])
            masks[k] = render(cut_markup(srcs[k]), w, h, res) > 0.5


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--width", type=float, default=3.0, help="strut width in mm (default 3)")
    a = ap.parse_args()
    connect(a.folder, a.width)
