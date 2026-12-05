"""Laser package: hand-off SVG and its reader, the checker, the burn model. Synthetic files only.

The checker and burn cases are the ones of the retired archive/laser/test_laser_check.py and test_laser_sim.py,
run against the package's port (shapely instead of scipy and svgelements); the commands are in test_laser_cli.py."""
import argparse

import numpy as np
import pytest
from shapely.geometry import Point, box

from gcodile.config import load_machine
from gcodile.laser import LaserJob, Limits, build_laser, check_svg, plan_laser, read_svg, write_svg
from gcodile.laser import burn as ls
from gcodile.laser.build import laser_part, preview_res
from gcodile.raster import gaussian_filter, rasterize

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
NECK = f'''<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="30mm" viewBox="0 0 60 30">
<path d="M5,5 H25 V14.75 H35 V5 H55 V25 H35 V15.25 H25 V25 H5 Z" {R}/></svg>'''
LASER = load_machine("omtech-max1060")


def texts(svg: str, **kw) -> dict[str, str]:
    found = check_svg(read_svg(svg), kw.pop("machine", None), Limits(**kw))
    return {lv: " | ".join(f.text for f in found if f.level == lv) for lv in ("ERROR", "WARNING", "INFO")}


def test_checker_catches_what_laser_check_catches():
    t = texts(BAD_SVG, machine=LASER.__class__(**{**LASER.__dict__, "work_area": (80, 80)}))
    found = t["ERROR"] + " | " + t["WARNING"]
    for needle in ["duplicate cut path", "open cut path", "tiny cut shape", "closer than 1 mm", "outside the document",
                   "<text>", "thinner than the beam", "larger than the work area"]:
        assert needle in found, (needle, found)
    t = texts(GOOD_SVG)
    assert not t["ERROR"] and not t["WARNING"], t
    assert "Cut 2 paths" in t["INFO"]
    assert "neck narrower than 1 mm" in texts(NECK)["WARNING"]
    many = "".join(f'<rect x="{5 + 3 * i}" y="5" width="2.5" height="10" {R}/>' for i in range(8))  # 0.5 mm gaps
    t = texts(f'<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20">{many}</svg>')
    assert t["WARNING"].startswith("7 x cut lines closer than 1 mm") and "(first: 0.50 mm)" in t["WARNING"]
    assert t["WARNING"].count("(") == 4 and t["WARNING"].endswith("... mm")  # the first three places, not all seven


def test_reader_units_transforms_and_curves():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="10cm" height="5cm" viewBox="0 0 200 100">'
           '<g transform="translate(10 5) scale(2)" stroke="red" fill="none">'
           '<path d="M0,0 h20 v10 h-20 z m30,0 a5,5 0 1,0 10,0 a5,5 0 1,0 -10,0 z"/></g></svg>')
    f = read_svg(svg)
    assert (f.width, f.height) == (100, 50) and not f.problems
    rect, circle = f.cuts
    assert rect.closed and circle.closed
    # viewBox 200 units = 100 mm: x = (10 + 2 * x') / 2, y up from the bottom edge
    assert rect.points[:, 0].min() == pytest.approx(5) and rect.points[:, 0].max() == pytest.approx(25)
    assert rect.points[:, 1].max() == pytest.approx(50 - 2.5)
    r = np.hypot(*(circle.points - circle.points.mean(axis=0)).T)
    assert r == pytest.approx(np.full(len(r), 5.0), abs=0.02)  # radius 5 units x 2 / 2
    assert "document size in no units" in read_svg('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
                                             '</svg>').warnings[0]
    assert read_svg('<svg xmlns="http://www.w3.org/2000/svg"><path d="M0,0 X3"/></svg>').problems


def test_written_file_reads_back_the_same(tmp_path):
    part = box(5, 5, 85, 45).difference(Point(30, 25).buffer(8))
    engrave = box(50, 15, 75, 35)
    f = read_svg(write_svg(tmp_path / "t.svg", 90, 50, part, engrave))
    assert f.parts().symmetric_difference(part).area < 0.5
    assert f.engrave().symmetric_difference(engrave).area < 1e-6
    assert len(f.cuts) == 2 and all(s.closed for s in f.cuts)
    assert not [x for x in check_svg(f, LASER) if x.level != "INFO"]


def test_laser_job_builds_and_previews_the_burn(tmp_path):
    job = LaserJob("p", "omtech-max1060", (90, 50), "multiplex", 3, box(5, 5, 85, 45), box(20, 15, 40, 35))
    b = build_laser(job, tmp_path)
    assert b.svg.exists() and b.burn.exists() and (tmp_path / "SETUP.md").exists()
    assert b.cut_length == pytest.approx(240, abs=0.1) and b.engrave_area == pytest.approx(400, abs=0.1)
    # judged at the model's own resolution (40 px/mm): 0.1 mm beam on 0.1 mm lines leaves faint stripes, so a
    # bit lighter than an even dose would burn (1 - exp(-2.5 * 0.5) = 71 %)
    a = argparse.Namespace(res=40, min_power=0, fire=0.05)
    dose = ls.burn_image(np.ones((400, 400), np.float32), "threshold", 0.1, 254, 0.5, a)[0]
    assert b.black == pytest.approx(ls.to_wood(dose, 2.5)[0][100:300, 100:300].mean(), abs=0.02)
    assert b.similarity > 0.95
    assert not [f for f in b.findings if f.level != "INFO"]
    with pytest.raises(ValueError, match="not a laser"):
        LaserJob("p", "shapeoko-3-xxl", (90, 50), "multiplex", 3, box(5, 5, 85, 45))


def test_laser_plan_nests_parts_and_warns_about_stock():
    parts = [laser_part(f"p{i}", "multiplex", 3, box(0, 0, 300, 200), 0.1) for i in range(5)]
    parts.append(laser_part("thick", "multiplex", 5, box(0, 0, 50, 50), 0.1))
    plan = plan_laser("t", LASER, parts, {}, margin=5)
    assert [len(ld.sheet.placements) for ld in plan.loads] == [5, 1]  # 1000 x 600 bed: all five on one sheet
    assert any("5 mm: not in stock" in f.text for f in plan.findings)
    assert not [f for f in plan.findings if f.level == "ERROR"]


def test_gaussian_matches_the_scipy_kernel():
    a = np.zeros((41, 41), np.float32)
    a[20, 20] = 1
    g = gaussian_filter(a, 2.0)
    x = np.arange(-8, 9)
    k = np.exp(-0.5 * (x / 2.0) ** 2)
    k /= k.sum()
    assert g[20, 12:29] == pytest.approx(k * k[8], rel=1e-5)
    assert g.sum() == pytest.approx(1.0, rel=1e-6)


def test_rasterize_keeps_holes_and_islands():
    g = box(0, 0, 10, 10).difference(box(2, 2, 8, 8)).union(box(4, 4, 6, 6))
    m = rasterize(g, 10, 10, 10)
    assert m.sum() / 100 == pytest.approx(g.area, rel=0.03)
    assert m[50, 50] == 1 and m[30, 30] == 0  # island in the hole, the hole around it


def test_burn_physics():
    a = argparse.Namespace(res=40, line_dose=1.5, min_power=0, fire=0.05)
    g = np.tile(np.linspace(0, 1, 200, dtype=np.float32), (50, 1))
    for k in ls.KERNELS:  # dithering keeps the mean darkness
        assert abs(ls.dither(g, k).mean() - g.mean()) < 0.02, k
    solid = np.ones((200, 200), np.float32)
    for beam, dpi in [(0.08, 254), (0.15, 254), (0.1, 400)]:  # a solid fill gets dose ~1
        dose = ls.burn_image(solid, "gray", beam, dpi, 1, a)[0]
        assert abs(dose[80:120, 80:120].mean() - 1) < 0.05, (beam, dpi)
    stripes = lambda beam: np.ptp(ls.burn_image(solid, "gray", beam, 254, 1, a)[0][80:120, 100])
    assert stripes(0.05) > 0.5 and stripes(0.2) < 0.1  # a narrow beam leaves stripes, a wide one fills them
    line = np.zeros((200, 200), np.float32)
    line[100, :] = 1
    b, _ = ls.to_wood(ls.burn_line(line, 0.15, 1, a)[0], 2.5)
    assert 0.08 < (b[:, 100] > 0.5).sum() / a.res < 0.2  # a single line burns about as wide as the beam
    dose, lost = ls.burn_image(np.full((200, 200), 0.08, np.float32), "gray", 0.1, 254, 0.5, a)
    assert dose.max() == 0 and lost == 1  # below the firing threshold nothing burns
    dose, lost = ls.burn_image(np.full((200, 200), 0.12, np.float32), "gray", 0.1, 254, 0.5, a)
    assert abs(dose[80:120, 80:120].mean() - 0.06) < 0.01 and lost == 0
    assert abs(ls.burn_image(solid, "jarvis", 0.1, 254, 0.5, a)[0][80:120, 80:120].mean() - 0.5) < 0.03


def test_coarse_preview_keeps_the_dose():
    """The whole-sheet preview runs below one pixel row per scan line: the dose must stay 1 for a solid fill."""
    for res in (5.0, 10.0, 20.0):
        a = argparse.Namespace(res=res, min_power=0, fire=0.05)
        dose = ls.burn_image(np.ones((120, 120), np.float32), "threshold", 0.1, 254, 1, a)[0]
        assert dose[40:80, 40:80].mean() == pytest.approx(1, abs=0.03), res
    assert preview_res(1000, 600, 0.1) == 1.25 and preview_res(90, 50, 0.1) == 20
