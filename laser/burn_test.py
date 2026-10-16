#!/usr/bin/env python3
"""Burn calibration strip: 11 grey steps, line widths, text sizes. Run: python3 burn_test.py
Engrave burn_test_engrave.svg (as image, same settings you'll use later), cut burn_test_cut.svg,
then compare with the simulator: laser_sim.py out/burn_test_engrave.svg --burn 1,2,3,4,6. Files go to out/ (gitignored)."""
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")   # gitignored: generated files

W, H = 130, 44
CUT = 'fill="none" stroke="#ff0000" stroke-width="0.1"'
FONT = 'font-family="DejaVu Sans" fill="#000"'


def text(x, y, s, size=2.2, anchor="middle"):
    return f'<text x="{x}" y="{y}" font-size="{size}" {FONT} text-anchor="{anchor}">{s}</text>'


def parts():
    out = [f'<rect x="0" y="0" width="{W}" height="{H}" rx="2" {CUT}/>',
           f'<circle cx="{W - 4}" cy="4" r="1.5" {CUT}/>',
           text(5, 6, "BURN TEST   max ___ %   speed ___ mm/s   dpi ___   mode ______", 2.4, "start")]
    # grey steps 0..100 % darkness, 10 x 10 mm
    for i in range(11):
        v = round(255 * (1 - i / 10))
        x = 5 + i * 11
        out.append(f'<rect x="{x}" y="9" width="10" height="10" fill="#{v:02x}{v:02x}{v:02x}"/>')
        out.append(text(x + 5, 22.5, f"{i * 10}"))
    # line widths
    out.append(text(5, 28, "lines mm", 2, "start"))
    for i, w in enumerate((0.05, 0.1, 0.15, 0.2, 0.3, 0.5)):
        x = 24 + i * 9
        out.append(f'<rect x="{x - w / 2}" y="25" width="{w}" height="7" fill="#000"/>')
        out.append(text(x, 35, f"{w:g}", 1.8))
    # text sizes (font-size ≈ 1.4 x cap height)
    out.append(text(82, 28, "text mm", 2, "start"))
    for i, h in enumerate((1, 1.5, 2, 3)):
        out.append(text(82 + i * 11, 35, f"Ag{h:g}", h * 1.4, "start"))
    return out


def svg(ps, path):
    body = "\n".join(ps)
    open(path, "w").write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" '
                          f'viewBox="0 0 {W} {H}">\n{body}\n</svg>\n')


if __name__ == "__main__":
    p = parts()
    os.makedirs(OUT, exist_ok=True)
    svg(p, os.path.join(OUT, "burn_test.svg"))
    svg([x for x in p if CUT in x], os.path.join(OUT, "burn_test_cut.svg"))
    svg([x for x in p if CUT not in x], os.path.join(OUT, "burn_test_engrave.svg"))
    print("wrote out/burn_test.svg out/burn_test_cut.svg out/burn_test_engrave.svg")
