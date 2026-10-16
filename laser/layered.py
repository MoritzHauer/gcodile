#!/usr/bin/env python3
"""Layered shadow-box art (mountains, sun, pine trees, frame) -> one cut SVG per layer.

    python3 layered.py [--seed 7] [--width 180] [--height 240] [--out out/layers/mountains]

Every layer shares the same outer outline so the stack aligns; each is one evenodd <path>
(outline + holes), red hairline = cut. Stack order = file order (00 = back). Every sheet carries
the frame ring and is one piece: the sun gets a strut hidden behind the peaks (connect.py).
Root attributes data-layer-name / data-layer-color are read by the UI preview (laser_ui.py).
"""
import argparse
import math
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
CUT = 'fill="none" stroke="#ff0000" stroke-width="0.1"'


def ridge(rng, x0, x1, base, amp, rough=0.55, step=2.0):
    """Mountain ridge y(x) by midpoint displacement, sampled every `step` mm."""
    n = 2 ** math.ceil(math.log2((x1 - x0) / step))
    ys = [base + rng.uniform(-amp, amp) * 0.5, base + rng.uniform(-amp, amp) * 0.5]
    scale = amp
    while len(ys) < n + 1:
        nxt = []
        for a, b in zip(ys, ys[1:]):
            nxt += [a, (a + b) / 2 + rng.uniform(-scale, scale)]
        ys = nxt + [ys[-1]]
        scale *= rough
    return [(x0 + (x1 - x0) * i / n, y) for i, y in enumerate(ys)]


def pine(x, g, h, w, rng):
    """Right side (bottom -> top) + left side (top -> bottom) of a tiered pine standing on y=g."""
    tiers, trunk, tw = rng.randint(4, 6), 3.0, 1.5
    step = (h - trunk) / (tiers + 0.6)
    hw = [w / 2 * (1 - 0.75 * i / tiers) for i in range(tiers)]
    right = [(x + tw, g), (x + tw, g - trunk), (x + hw[0], g - trunk)]
    for i in range(1, tiers):
        y = g - trunk - i * step
        right += [(x + hw[i - 1] * 0.35, y), (x + hw[i], y + step * 0.3)]
    top = (x, g - h)
    left = [(2 * x - px, py) for px, py in reversed(right)]
    return right + [top] + left


def layer_path(outer, window, top_line):
    """Outer rounded rect minus the part of the window above top_line (list of (x, y), left->right)."""
    (W, H, r), (x0, y0, x1, y1) = outer, window
    d = f"M{r},0 H{W - r} Q{W},0 {W},{r} V{H - r} Q{W},{H} {W - r},{H} H{r} Q0,{H} 0,{H - r} V{r} Q0,0 {r},0 Z "
    if top_line is None:
        return d
    pts = [(x0, y0), (x1, y0)] + list(reversed(top_line))
    return d + "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z"


def write(path, name, color, W, H, d):
    open(path, "w").write(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" '
        f'data-layer-name="{name}" data-layer-color="{color}">\n'
        f'<path d="{d}" fill-rule="evenodd" {CUT}/>\n</svg>\n')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--width", type=float, default=180)
    ap.add_argument("--height", type=float, default=240)
    ap.add_argument("--rim", type=float, default=12, help="frame width in mm")
    ap.add_argument("--out", default=os.path.join(HERE, "out", "layers", "mountains"))
    a = ap.parse_args(argv)
    rng = random.Random(a.seed)
    W, H, rim = a.width, a.height, a.rim
    win = (rim, rim, W - rim, H - rim)
    wh = H - 2 * rim
    outer = (W, H, 3)
    os.makedirs(a.out, exist_ok=True)
    for f in os.listdir(a.out):
        if f.endswith(".svg"):
            os.remove(os.path.join(a.out, f))

    def clamp(line):   # keep ridges >= 5 mm away from the window edges (no fragile slivers)
        return [(x, min(max(y, rim + 5), H - rim - 5)) for x, y in line]

    # back plate
    write(f"{a.out}/00_back.svg", "back plate", "#ecd9b8", W, H, layer_path(outer, win, None))

    # sun: loose disc with three cloud slots, glued onto the back plate
    cx, cy, r = W * 0.66, rim + wh * 0.27, W * 0.15
    d = f"M{cx - r:.2f},{cy:.2f} A{r:.2f},{r:.2f} 0 1 0 {cx + r:.2f},{cy:.2f} A{r:.2f},{r:.2f} 0 1 0 {cx - r:.2f},{cy:.2f} Z "
    for i, (dy, frac) in enumerate(((0.35, 0.8), (0.6, 0.55), (0.82, 0.3))):
        y = cy + r * dy
        half = math.sqrt(r * r - (r * dy + 1.5) ** 2) * frac - 3
        off = (-1) ** i * r * 0.1
        d += (f"M{cx - half + off:.2f},{y - 0.8:.2f} H{cx + half + off:.2f} A0.8,0.8 0 0 1 {cx + half + off:.2f},{y + 0.8:.2f} "
              f"H{cx - half + off:.2f} A0.8,0.8 0 0 1 {cx - half + off:.2f},{y - 0.8:.2f} Z ")
    ring = layer_path(outer, win, [(rim, H - rim), (W - rim, H - rim)])   # spacer: sun is glued on the back plate
    write(f"{a.out}/01_sun.svg", "sun", "#e8893a", W, H, ring + " " + d)

    # ridges back -> front: (name, color, base as fraction of window height, amplitude mm)
    for i, (name, color, base, amp) in enumerate([("far peaks", "#5a3b2c", 0.36, 48),
                                                  ("mid ridge", "#8d5f3e", 0.52, 30),
                                                  ("near hills", "#c9a57c", 0.66, 18)]):
        line = clamp(ridge(rng, rim, W - rim, rim + wh * base, amp))
        write(f"{a.out}/{i + 2:02d}_{name.replace(' ', '_')}.svg", name, color, W, H, layer_path(outer, win, line))

    # forest: low ground line with pines standing on it
    ground = clamp(ridge(rng, rim, W - rim, rim + wh * 0.84, 6, step=1))
    gy = lambda x: min(y for px, y in ground if abs(px - x) < 12)   # highest ground under a tree
    trees, x = [], rim + 8
    while x < W - rim - 8:
        w = rng.uniform(12, 20)
        if x + w / 2 > W - rim - 6:
            break
        trees.append((x + w / 2, rng.uniform(35, 85), w))
        x += w + rng.uniform(1, 10)   # no overlapping tree spans (path must not self-intersect)
    line = []
    for tx, h, w in trees:
        g = gy(tx)
        h = min(h, g - rim - 6)
        line += [p for p in ground if (line[-1][0] if line else -1) < p[0] < tx - w / 2]
        line += [(tx - w / 2, g)] + list(reversed(pine(tx, g, h, w, rng))) + [(tx + w / 2, g)]
    line += [p for p in ground if p[0] > line[-1][0]]
    write(f"{a.out}/05_forest.svg", "forest", "#3b2417", W, H, layer_path(outer, win, line))

    # frame
    write(f"{a.out}/06_frame.svg", "frame", "#4a2c1d", W, H,
          layer_path(outer, win, [(rim, H - rim), (W - rim, H - rim)]))
    print(f"wrote 7 layers to {a.out}/ ({W:g} x {H:g} mm)")
    import connect                                    # needs numpy/scipy/contourpy + inkscape
    connect.connect(a.out)                            # sun -> strut hidden behind the peaks


if __name__ == "__main__":
    main()
