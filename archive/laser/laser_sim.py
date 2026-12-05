#!/usr/bin/env python3
"""Simulate what a laser burns into wood, for several settings side by side.

    .venv/bin/python laser_sim.py design.svg --area 6,14,96,42 --mode jarvis,gray,line --beam 0.08,0.15
    .venv/bin/python laser_sim.py photo.png --width-mm 80 --dpi 254,318

Modes
  threshold / floyd / jarvis / stucki  image engrave, on/off dots (dithered)
  gray                                 image engrave, power follows darkness
  line                                 vector engrave: every path traced once at beam width,
                                       fills ignored, hidden lines burned too (SVG only)
Model: design -> resampled to the line interval (dpi) -> quantised by the mode -> mapped to power
(white = off, greys min..max power, nothing below --fire) -> each scan line
deposits energy as a Gaussian beam (--beam = 1/e² diameter) -> wood darkens 1-exp(-burn*dose).
Writes one PNG: design on top, one row per setting, each labelled with: similarity (pattern
correlation with the design at --view mm acuity; blind to overall darkness), black-> (how dark the
design's black areas burn, 0-100 %), below fire (share of grey pixels that never fire). Ceiling: no heat spread, no
grain/glue lines, no speed/acceleration effects — calibrate --burn against one real test burn.
"""
import argparse
import os
import subprocess
import tempfile
from itertools import product

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import gaussian_filter

KERNELS = {  # error diffusion: (dx, dy, weight), divisor
    "floyd": ([(1, 0, 7), (-1, 1, 3), (0, 1, 5), (1, 1, 1)], 16),
    "jarvis": ([(1, 0, 7), (2, 0, 5), (-2, 1, 3), (-1, 1, 5), (0, 1, 7), (1, 1, 5), (2, 1, 3),
                (-2, 2, 1), (-1, 2, 3), (0, 2, 5), (1, 2, 3), (2, 2, 1)], 48),
    "stucki": ([(1, 0, 8), (2, 0, 4), (-2, 1, 2), (-1, 1, 4), (0, 1, 8), (1, 1, 4), (2, 1, 2),
                (-2, 2, 1), (-1, 2, 2), (0, 2, 4), (1, 2, 2), (2, 2, 1)], 42),
}
WOOD, CHAR = np.array([236, 212, 176.]), np.array([52, 30, 16.])   # birch ply -> burnt
LINE_CSS = ("<style>* { fill: none !important; stroke: #000 !important; stroke-width: 1px !important; "
            "vector-effect: non-scaling-stroke !important; }</style>")


def render_svg(path, res, line=False):
    """SVG -> darkness array (0 = white, 1 = black) at res px/mm. line=True: centerlines only."""
    src = path
    with tempfile.TemporaryDirectory() as tmp:
        if line:
            s = open(path, encoding="utf-8").read()
            i = s.index(">", s.index("<svg")) + 1
            src = os.path.join(tmp, "line.svg")
            open(src, "w", encoding="utf-8").write(s[:i] + LINE_CSS + s[i:])
        out = os.path.join(tmp, "r.png")
        subprocess.run(["inkscape", src, "--export-type=png", f"--export-dpi={res * 25.4}",
                        "--export-background=white", "--export-background-opacity=1",
                        f"--export-filename={out}"], check=True, capture_output=True)
        return 1 - np.asarray(Image.open(out).convert("L"), dtype=np.float32) / 255


def load(a):
    if a.file.lower().endswith(".svg"):
        d = render_svg(a.file, a.res)
    else:
        if not a.width_mm:
            raise SystemExit("images need --width-mm")
        im = Image.open(a.file).convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("L")
        w = round(a.width_mm * a.res)
        im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
        d = 1 - np.asarray(im, dtype=np.float32) / 255
    return d


def crop(d, a):
    if not a.area:
        return d
    x0, y0, x1, y1 = (round(v * a.res) for v in a.area)
    return d[y0:y1, x0:x1]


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
    ys = np.clip(np.floor((np.arange(lh) + 0.5) * pitch * a.res + 1e-6).astype(int), 0, h - 1)  # 1e-6: 3.9999 must not floor to 3
    dose[ys] += rows * (pitch * a.res)          # normalised: solid fill -> dose 1
    return gaussian_filter(dose, beam / 4 * a.res), lost


def burn_line(d_line, beam, max_p, a):
    # centerline (≈1 px) blurred by the beam; an isolated line gets peak dose --line-dose
    sigma = beam / 4 * a.res
    p = max_p if max_p >= a.fire else 0
    return gaussian_filter(d_line, sigma) * np.sqrt(2 * np.pi) * sigma * a.line_dose * p, float(p == 0)


def to_wood(dose, burn):
    b = 1 - np.exp(-burn * np.clip(dose, 0, None))
    return b, (WOOD * (1 - b[..., None]) + CHAR * b[..., None]).astype(np.uint8)


def similarity(design, burned, a):
    s = a.view / 2.355 * a.res        # --view is the eye's resolvable detail (FWHM)
    x, y = gaussian_filter(design, s).ravel(), gaussian_filter(burned, s).ravel()
    return float(np.corrcoef(x, y)[0, 1]) if x.std() and y.std() else 0.0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--width-mm", type=float, help="images: engraved width in mm")
    ap.add_argument("--area", type=lambda s: [float(v) for v in s.split(",")], help="crop x0,y0,x1,y1 in mm")
    ap.add_argument("--mode", default="jarvis,gray,line", help="comma list: threshold,floyd,jarvis,stucki,gray,line")
    ap.add_argument("--beam", default="0.1", help="comma list of beam diameters in mm (default 0.1)")
    ap.add_argument("--dpi", default="254", help="comma list of line intervals as dpi (254 = 0.1 mm)")
    ap.add_argument("--max-power", default="1", help="comma list: layer power for black, 0..1 (default 1)")
    ap.add_argument("--min-power", type=float, default=0, help="layer min power for greys, 0..1 (default 0)")
    ap.add_argument("--fire", type=float, default=0.05, help="machine emits nothing below this power (default 0.05)")
    ap.add_argument("--burn", default="2.5", help="comma list: wood darkening per unit dose at 100%% power (calibrate!)")
    ap.add_argument("--line-dose", type=float, default=1.5, help="line mode: dose of a single pass at 100%% power")
    ap.add_argument("--res", type=float, default=40, help="simulation px/mm (default 40)")
    ap.add_argument("--view", type=float, default=0.1, help="viewer acuity in mm for the score (0.1 ≈ 35 cm)")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "sim.png"))
    a = ap.parse_args(argv)

    design = crop(load(a), a)
    line = None
    rows = [("design", design, (255 - design * 255).astype(np.uint8))]
    floats = lambda s: [float(v) for v in s.split(",")]
    for mode, beam, max_p, burn in product(a.mode.split(","), floats(a.beam), floats(a.max_power), floats(a.burn)):
        for dpi in (floats(a.dpi) if mode != "line" else [None]):
            if mode == "line":
                if not a.file.lower().endswith(".svg"):
                    continue
                line = line if line is not None else crop(render_svg(a.file, a.res, line=True), a)
                (dose, lost), name = burn_line(line, beam, max_p, a), f"line  beam {beam} mm"
            else:
                (dose, lost), name = (burn_image(design, mode, beam, dpi, max_p, a),
                                      f"{mode}  beam {beam} mm  {dpi:.0f} dpi")
            name += f"  power {a.min_power:.0%}-{max_p:.0%}  burn {burn:g}"
            b, rgb = to_wood(dose, burn)
            score = similarity(design, b, a)
            black = float(b[design > 0.9].mean()) if (design > 0.9).any() else 0.0
            stats = f"similarity {score:.2f}  black->{black:.0%}  below fire {lost:.0%}"
            rows.append((f"{name}  {stats}", b, rgb))
            print(f"{stats}  {name}")

    h, w = design.shape
    font = ImageFont.load_default(size=max(14, int(a.res * 0.6), w // 70))
    pad = int(font.size * 1.6)
    sheet = Image.new("RGB", (w, len(rows) * (h + pad)), "white")
    draw = ImageDraw.Draw(sheet)
    for i, (label, _, img) in enumerate(rows):
        y = i * (h + pad)
        draw.text((4, y + 2), label, fill="black", font=font)
        sheet.paste(Image.fromarray(img), (0, y + pad))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    sheet.save(a.out)
    print(f"wrote {a.out}  ({a.res:g} px/mm: 1 mm = {a.res:g} px)")


if __name__ == "__main__":
    main()
