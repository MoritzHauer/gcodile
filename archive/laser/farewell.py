#!/usr/bin/env python3
"""Farewell shadow box: gear + injection moulding machine -> teacher at the chalkboard, name on the frame.

    python3 farewell.py --name "NAME" [--date 25.09.2026] [--out out/layers/farewell]

Each layer's material is drawn as black shapes (white = holes), rendered and traced back into one
evenodd cut path, so overlapping shapes union automatically. Stack rules (physically buildable):
every sheet carries the frame ring and is ONE piece: floating parts (gear, board face) get struts hidden
behind the layers in front (connect.py); the name stands on a bar joining the side rims of a second frame sheet.
"""
import argparse
import os
import re

import numpy as np
from PIL import ImageFont

import connect
import layered

W, H, RIM, RIM_B = 260, 180, 12, 30          # bottom rim is wider: the name sits there
WIN = (RIM, RIM, W - RIM, H - RIM_B)          # x0, y0, x1, y1
GROUND, FLOOR = 128, 140                      # machine/board ground, teacher floor (mm)
BOARD = (157, 66, 219, 112)                   # board frame outer box
FACE = (158.5, 67.5, 217.5, 110.5)            # loose board face, 1.5 mm under the frame
HERE = os.path.dirname(os.path.abspath(__file__))


def trace(markup, res=20, min_size=1.2):
    return connect.trace(markup, W, H, res, min_size)


def black(markup):
    """Force hand-drawn art to a solid silhouette: every fill/stroke black, fill="none" stays open."""
    markup = re.sub(r'fill="(?!none)[^"]*"', 'fill="#000"', markup)
    return re.sub(r'stroke="(?!none)[^"]*"', 'stroke="#000"', markup)


# ---------------------------------------------------------------- shapes

def ring():
    x0, y0, x1, y1 = WIN
    return (f'<path fill-rule="evenodd" fill="#000" d="M3,0 H{W - 3} Q{W},0 {W},3 V{H - 3} Q{W},{H} {W - 3},{H} '
            f'H3 Q0,{H} 0,{H - 3} V3 Q0,0 3,0 Z M{x0},{y0} H{x1} V{y1} H{x0} Z"/>')


def gear(cx, cy, r, teeth=16, depth=5):
    pts = []
    for i in range(teeth * 4):
        a = 2 * np.pi * i / (teeth * 4)
        rr = r if i % 4 in (1, 2) else r - depth      # trapezoid teeth
        pts.append((cx + rr * np.cos(a), cy + rr * np.sin(a)))
    out = f'<polygon fill="#000" points="{" ".join(f"{x:.2f},{y:.2f}" for x, y in pts)}"/>'
    out += f'<circle cx="{cx}" cy="{cy}" r="{r * 0.18:.2f}" fill="#fff"/>'
    for k in range(5):                                # spoke windows between the arms
        a0, a1 = 2 * np.pi * k / 5 + 0.25, 2 * np.pi * (k + 1) / 5 - 0.25
        ri, ro = r * 0.32, r - depth - 5
        p = lambda rad, a: f"{cx + rad * np.cos(a):.2f},{cy + rad * np.sin(a):.2f}"
        out += (f'<path fill="#fff" d="M{p(ri, a0)} L{p(ro, a0)} A{ro:.2f},{ro:.2f} 0 0 1 {p(ro, a1)} '
                f'L{p(ri, a1)} A{ri:.2f},{ri:.2f} 0 0 0 {p(ri, a0)} Z"/>')
    return out


def art_group(file, x, y, s, select=None):
    src = open(os.path.join(HERE, "out", "art", file)).read()   # art_*.svg are not tracked: copy them there
    inner = src[src.index(">", src.index("<svg")) + 1:src.rindex("</svg>")]
    if select:                                        # keep only one top-level group, e.g. the teacher
        i = inner.index(select)
        depth, j = 0, i
        for m in re.finditer(r"<g\b|</g>", inner[i:]):
            depth += 1 if m.group() == "<g" else -1
            if depth == 0:
                j = i + m.end()
                break
        inner = inner[i:j]
    return f'<g transform="translate({x},{y}) scale({s})">{black(inner)}</g>'


def machine():
    s, x, y = 0.38, 14.2, GROUND - 104 * 0.38
    m = art_group("art_machine.svg", x, y, s)
    for junk in (r'<path d="M303,7 C330[^>]*/>',                 # loader hose (thin loop)
                 r'<rect x="204" y="37"[^>]*/>', r'<path d="M211\.5,45\.3[^>]*/>',   # cable duct + heater wires
                 r'<g fill="#000" stroke-width="0\.4">\s*<rect x="210" y="45\.3".*?</g>',  # terminals
                 r'<ellipse cx="180" cy="104\.5"[^>]*/>', r'<path d="M2,104 H358"[^>]*/>'):   # floor + shadow
        m = re.sub(junk, "", m, flags=re.S)
    m += (f'<rect x="{x + 10 * s:.2f}" y="{y + 99 * s:.2f}" width="{340 * s:.2f}" height="{GROUND - y - 99 * s + 1:.2f}" '
          f'fill="#000"/>')                                         # solid plinth: no slivers between feet
    hole = lambda X, Y, w, h: (f'<rect x="{x + X * s:.2f}" y="{y + Y * s:.2f}" width="{w * s:.2f}" '
                               f'height="{h * s:.2f}" rx="0.6" fill="#fff"/>')
    holes = hole(40, 40, 108, 25) + hole(161.5, 38.5, 25, 24) + hole(283, 77, 60, 3.5) + hole(283, 85, 60, 3.5)
    return m + holes


def board():
    x0, y0, x1, y1 = BOARD
    return (f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" rx="1.5" fill="#000"/>'
            f'<rect x="{x0 + 3.5}" y="{y0 + 3.5}" width="{x1 - x0 - 7}" height="{y1 - y0 - 7}" fill="#fff"/>'
            f'<rect x="{x0 + 5}" y="{y1}" width="3.5" height="{GROUND - y1 + 1}" fill="#000"/>'
            f'<rect x="{x1 - 8.5}" y="{y1}" width="3.5" height="{GROUND - y1 + 1}" fill="#000"/>')


def face():
    x0, y0, x1, y1 = FACE
    chalk = 'fill="none" stroke="#fff" stroke-width="1.6" stroke-linecap="round"'
    A, B, C = (165, 104), (185, 104), (165, 80)                   # right triangle, corners left open
    gap = lambda p, q, g=3.2: (p[0] + (q[0] - p[0]) * g / np.hypot(q[0] - p[0], q[1] - p[1]),
                               p[1] + (q[1] - p[1]) * g / np.hypot(q[0] - p[0], q[1] - p[1]))
    tri = "".join(f'<line x1="{gap(p, q)[0]:.2f}" y1="{gap(p, q)[1]:.2f}" x2="{gap(q, p)[0]:.2f}" '
                  f'y2="{gap(q, p)[1]:.2f}" {chalk}/>' for p, q in ((A, B), (B, C), (C, A)))
    xs = np.linspace(190, 212, 60)
    sine = " ".join(f"{x:.2f},{97 - 7 * np.sin((x - 190) / 22 * 3 * np.pi):.2f}" for x in xs)
    return (f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="#000"/>{tri}'
            f'<polyline points="{sine}" {chalk}/>'
            f'<text x="201" y="85" font-family="DejaVu Sans" font-weight="bold" font-size="13" fill="#fff" '
            f'text-anchor="middle">π</text>')


def teacher():
    # art_teacher.svg figure: feet at y=106, chalk hand at x≈158 (scene units) -> onto the board
    s = 0.62
    g = art_group("art_teacher.svg", 208 - 158 * s, FLOOR - 106.2 * s, s, select='<g transform="translate(-27,0)">')
    return re.sub(r'<path d="M185\.6,43\.3[^>]*/>', "", g)      # chalk would be a 2 mm loose speck


def name_plate(name):
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    size = 16.0                                                   # ≈ 11.7 mm cap height
    width = ImageFont.truetype(font, 100).getlength(name) / 100 * size + 1.2 * (len(name) - 1)
    if width > W - 50:
        size *= (W - 50) / width
        width = W - 50
    base = H - RIM_B / 2 + size * 0.36
    return (f'<text x="{W / 2}" y="{base:.2f}" font-family="DejaVu Sans" font-weight="bold" font-size="{size:.2f}" '
            f'letter-spacing="1.2" '
            f'text-anchor="middle" fill="#000">{name}</text>'
            f'<rect x="{RIM - 1}" y="{base - 0.8:.2f}" width="{W - 2 * RIM + 2}" height="4" fill="#000"/>')


def hills():
    x0, y0, x1, y1 = WIN
    line = layered.ridge(__import__("random").Random(5), x0, x1, 0, 4)
    t = lambda x: min(1, max(0, (x - 95) / 70))                   # low behind the machine, high under the board
    pts = [(x, 112 - 54 * (3 * t(x) ** 2 - 2 * t(x) ** 3) + dy) for x, dy in line]
    pts = [(x, min(y, FACE[1] - 4) if FACE[0] - 3 < x < FACE[2] + 3 else y) for x, y in pts]
    d = f"M{x0},{y1} " + " ".join(f"L{x:.2f},{y:.2f}" for x, y in pts) + f" L{x1},{y1} Z"
    return f'<path fill="#000" d="{d}"/>'


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="NAME")
    ap.add_argument("--date", default="25.09.2026")
    ap.add_argument("--out", default=os.path.join(HERE, "out", "layers", "farewell"))
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    for f in os.listdir(a.out):
        if f.endswith(".svg"):
            os.remove(os.path.join(a.out, f))

    x0, y0, x1, y1 = WIN
    floor = f'<rect x="{x0}" y="{FLOOR}" width="{x1 - x0}" height="{y1 - FLOOR}" fill="#000"/>'
    ground = f'<rect x="{x0}" y="{GROUND}" width="{x1 - x0}" height="{y1 - GROUND}" fill="#000"/>'
    engrave = (f'<text x="{W / 2}" y="8.4" font-family="DejaVu Sans" font-weight="bold" font-size="5" '
               f'letter-spacing="0.6" text-anchor="middle" fill="#000">LAST SHOT {a.date}  ·  NEXT MOULD: CLASSROOM</text>')
    layers = [  # (file, name, color, material markup, extra engrave markup)
        ("00_back", "back plate", "#ecd9b8", f'<rect width="{W}" height="{H}" rx="3" fill="#000"/>', ""),
        ("01_gear", "gear", "#b8733a", ring() + gear(58, 75, 32), ""),
        ("02_hills", "hills", "#c9a57c", ring() + hills(), ""),
        ("03_board_face", "board face", "#2e3830", ring() + face(), ""),
        ("04_machine_board", "machine + board", "#5a3b2c", ring() + ground + machine() + board(), ""),
        ("05_teacher", "teacher", "#3b2417", ring() + floor + teacher(), ""),
        ("06_frame_inset", "frame (light inset behind the name)", "#e3bd7e", ring(), ""),
        ("07_frame_name", "frame + name", "#4a2c1d", ring() + f'<rect x="{RIM}" y="{WIN[3]}" width="{W - 2 * RIM}" '
                                        f'height="{H - WIN[3] - 5}" fill="#fff"/>' + name_plate(a.name), engrave),
    ]
    for file, name, color, material, eng in layers:
        path = os.path.join(a.out, file + ".svg")
        d = trace(material)
        open(path, "w").write(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" '
            f'data-layer-name="{name}" data-layer-color="{color}">\n'
            f'<path d="{d}" fill-rule="evenodd" {layered.CUT}/>\n'
            + (f'<path d="{trace(eng, min_size=0)}" fill-rule="evenodd" fill="#000" stroke="none"/>\n' if eng else "")
            + '</svg>\n')
        print("wrote", path)
    connect.connect(a.out)                            # floating pieces -> hidden struts to the frame


if __name__ == "__main__":
    main()
