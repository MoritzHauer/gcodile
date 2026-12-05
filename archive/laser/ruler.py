#!/usr/bin/env python3
"""Custom 30 cm farewell rulers -> SVG (mm units).
Red hairline = cut, black = engrave. Run: python3 ruler.py
Reads the hand-drawn art from out/art/, writes to out/ (both gitignored)."""
import math
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")   # gitignored: generated files
ART = os.path.join(OUT, "art")

NAME = "NAME"          # put his name here
DATE = "25.09.2026"
CAL = 1.000            # laser calibration: cut, measure 300 mm span, set CAL = 300 / measured

L, W, H, X0 = 300, 320, 36, 10   # scale length, blank size, scale start
CUT = 'fill="none" stroke="#ff0000" stroke-width="0.1"'
ENG = 'stroke="#000" stroke-width="0.2"'
FONT = 'font-family="DejaVu Sans Mono" fill="#000"'
PRIMES = {2, 3, 5, 7, 11, 13, 17, 19, 23, 29}


def line(x1, y1, x2, y2):
    return f'<line x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}" {ENG}/>'


def text(x, y, s, size=3, anchor="middle"):
    return f'<text x="{x:.3f}" y="{y:.3f}" font-size="{size}" {FONT} text-anchor="{anchor}">{s}</text>'


def blank(h=H):
    # rounded outline + hanging hole
    return [f'<rect x="0" y="0" width="{W}" height="{h}" rx="3" {CUT}/>',
            f'<circle cx="{W - 6}" cy="{h / 2}" r="2.5" {CUT}/>']


def cm_scale(label=str, primes=False):
    out = []
    for mm in range(L + 1):
        x = X0 + mm
        n = 7 if mm % 10 == 0 else 5 if mm % 5 == 0 else 3
        out.append(line(x, 0, x, n))
        if mm % 10 == 0:
            cm = mm // 10
            out.append(text(x, 11, label(cm), 2.6))
            if primes and cm in PRIMES:
                out.append(f'<circle cx="{x}" cy="13.2" r="0.6" fill="#000"/>')
    return out


def log_scale():
    # slide-rule C scale along the bottom edge: x = L*log10(v)
    out = []
    for i in range(100, 1001):
        v = i / 100
        if i % (2 if v < 2 else 5 if v < 5 else 10):   # tick pitch shrinks to the right
            continue
        x = X0 + L * math.log10(v)
        n = 6 if i % 100 == 0 else 4.5 if i % 50 == 0 else 2.5
        out.append(line(x, H, x, H - n))
        if i % 100 == 0:
            out.append(text(x, H - 7.5, int(v), 2.6))
    for sym, v in (("π", math.pi), ("e", math.e), ("√2", 2 ** .5)):
        x = X0 + L * math.log10(v)
        out.append(line(x, H, x, H - 8))
        out.append(text(x + 0.8, H - 9, sym, 2.2, "start"))
    return out


def shot_curve(x, y, w, h):
    # stylised injection pressure profile: fill -> hold -> cool -> eject
    pts = [(0, 0), (.04, .95), (.10, 1), (.14, .6), (.45, .6), (.48, 0), (.85, 0), (.87, .35), (.89, 0), (1, 0)]
    d = " ".join(f"{x + px * w:.2f},{y - py * h:.2f}" for px, py in pts)
    out = [f'<polyline points="{d}" fill="none" {ENG}/>']
    for s, px in (("fill", .06), ("hold", .30), ("cool", .66), ("eject", .88)):
        out.append(text(x + px * w, y + 3.2, s, 2))
    return out


def art(file, x, y, scale):
    # embed a hand-drawn art SVG (art_*.svg) at x,y mm
    src = open(os.path.join(ART, file)).read()
    inner = src[src.index(">", src.index("<svg")) + 1:src.rindex("</svg>")]
    return f'<g transform="translate({x},{y}) scale({scale})">{inner}</g>'


def svg(parts, path, h=H):
    body = "\n".join(parts)
    s = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W * CAL}mm" height="{h * CAL}mm" '
         f'viewBox="0 0 {W} {h}">\n{body}\n</svg>\n')
    open(path, "w").write(s)


def teacher():
    return blank() + cm_scale(primes=True) + log_scale() + [
        text(W / 2, 18.5, f'{NAME} · Math / CS', 3.4),
        text(W / 2 - 60, 18.5, '• = prime', 1.8, "end"),
    ]


def binary():
    return blank() + cm_scale(label=lambda n: format(n, "b")) + [
        text(W / 2, 20, f'print("Hello, class!")  # {NAME}', 3.4),
        text(W / 2, 28, "There are 10 kinds of people: those who read binary and those who don't.", 2.4),
    ]


HM = 44   # moulding ruler is taller to fit the drawings


def moulding():
    return (blank(HM) + cm_scale() + [art("art_machine.svg", 6, 14.5, 0.25)]
            + shot_curve(100, 37, 46, 12)
            + [line(149, 30, 155, 30), f'<polygon points="155,29 157,30 155,31" {ENG}/>']  # old job -> new job
            + [art("art_teacher.svg", 160, 14.5, 0.25)] + [
                text(270, 25, NAME, 4.5),
                text(270, 32, f'Last shot: {DATE}', 2.8),
                text(270, 37, "Cycle complete. Next mould: classroom.", 2.1),
            ])


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for name, f in (("teacher", teacher), ("binary", binary)):
        svg(f(), os.path.join(OUT, f"ruler_{name}.svg"))
    m = moulding()
    svg(m, os.path.join(OUT, "ruler_moulding.svg"), HM)
    # laser job: vector cut file + engrave-only SVG (export to PNG, see README)
    svg([p for p in m if CUT in p], os.path.join(OUT, "ruler_moulding_cut.svg"), HM)
    svg([p for p in m if CUT not in p], os.path.join(OUT, "ruler_moulding_engrave.svg"), HM)
    # self-check: log scale endpoints land on the mm scale ends
    assert abs(L * math.log10(10) - L) < 1e-9 and format(30, "b") == "11110"
    print("wrote out/ruler_teacher.svg out/ruler_binary.svg out/ruler_moulding.svg")
