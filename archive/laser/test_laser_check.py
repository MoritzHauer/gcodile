"""Run: .venv/bin/python test_laser_check.py — builds files with known problems and checks they're found."""
import os
import tempfile

import numpy as np
from PIL import Image

import laser_check as lc

R = 'fill="none" stroke="#ff0000" stroke-width="0.1"'
BAD_SVG = f'''<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">
<rect x="5" y="5" width="40" height="40" {R}/>
<rect x="5" y="5" width="40" height="40" {R}/>
<polyline points="60,5 90,5 90,40" {R}/>
<rect x="50" y="10" width="0.5" height="0.5" {R}/>
<rect x="46" y="20" width="10" height="10" {R}/>
<rect x="95" y="45" width="10" height="10" {R}/>
<text x="10" y="48" font-size="1">tiny</text>
<path d="M60,45 L80,45" fill="#000" stroke="#000" stroke-width="0.05"/>
</svg>'''

GOOD_SVG = f'''<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">
<rect x="5" y="5" width="40" height="40" rx="2" {R}/><circle cx="70" cy="25" r="10" {R}/>
<path d="M10,10 H40" stroke="#000" stroke-width="0.2"/></svg>'''


def run(content, suffix, *args):
    with tempfile.NamedTemporaryFile("w" if isinstance(content, str) else "wb", suffix=suffix, delete=False) as f:
        f.write(content) if isinstance(content, str) else content.save(f)
    r = lc.Report()
    a = lc.argparse.Namespace(cut_color="#ff0000", bed=None, width_mm=None, spot=0.1, min_gap=1.0, min_feature=1.0,
                              min_text=1.5, dup_tol=0.05, sample=0.2, cut_speed=10)
    for k, v in zip(args[::2], args[1::2]):
        setattr(a, k, v)
    (lc.check_svg if suffix == ".svg" else lc.check_image)(f.name, a, r)
    os.unlink(f.name)
    return " | ".join(m for _, m, _ in r.findings), r


msgs, _ = run(BAD_SVG, ".svg", "bed", (80, 80))
for needle in ["duplicate cut path", "open cut path", "tiny cut shape", "apart", "outside the document",
               "<text>", "texts smaller", "thinner than the beam", "larger than the bed"]:
    assert needle in msgs, (needle, msgs)

msgs, r = run(GOOD_SVG, ".svg")
assert msgs == "", msgs
assert r.metrics["cut paths"] == 2

# one outline with a 0.5 mm neck (dumbbell)
NECK = f'''<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="30mm" viewBox="0 0 60 30">
<path d="M5,5 H25 V14.75 H35 V5 H55 V25 H35 V15.25 H25 V25 H5 Z" {R}/></svg>'''
msgs, _ = run(NECK, ".svg")
assert "apart" in msgs, msgs

# grey, low-contrast, non-white background, hairlines finer than the beam
img = np.full((300, 300), 150, np.uint8)
img[::10, :] = 90
msgs, _ = run(Image.fromarray(img), ".png", "width_mm", 10.0)   # 762 dpi: beam = 3 px, lines = 1 px
for needle in ["low contrast", "background is not white", "thinner than the beam"]:
    assert needle in msgs, (needle, msgs)

clean = np.full((600, 600), 255, np.uint8)
clean[100:500, 100:500] = 0
msgs, _ = run(Image.fromarray(clean), ".png", "width_mm", 50.0)
assert msgs == "", msgs
print("all checks passed")
