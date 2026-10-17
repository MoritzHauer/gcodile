"""Pockets, text, and layered stacks with motion. Synthetic shapes only."""
import numpy as np
import pytest
import shapely
from shapely.geometry import Point, Polygon, box

from gcodile import Job, Layer, Linear, Rotary, Stack, Stock, build, build_stack, gcode, sim
from gcodile.__main__ import main
from gcodile.ops import Pocket
from gcodile.shapes import soften, text

PLATE = soften(box(0, 0, 120, 100), 5)
CUTS = dict(stepdown=2.5, feed=800, plunge=300)  # the cautious first-run values of the heart


def carve(out, stock):
    """Simulated surface and the X, Y of every cell."""
    h, (x0, x1, _, y1) = sim.simulate(gcode.parse(out.nc.read_text()), stock, out.tool)
    res = (x1 - x0) / h.shape[1]
    x, y = np.meshgrid(x0 + np.arange(h.shape[1]) * res, y1 - (h.shape[0] - np.arange(h.shape[0])) * res)
    return h, x, y


def not_info(outputs):
    return [str(f) for o in outputs for f in o.findings if f.level != "INFO"]


def test_pocket_clears_the_floor_and_keeps_the_island(tmp_path):
    shape = box(10, 10, 50, 40).difference(box(25, 20, 35, 30))
    stock = Stock(60, 50, 6)
    [out] = build(Job("p", "shapeoko-3-xxl", stock,
                      operations=[Pocket(shape, "flat-4mm-2f", 3.0, stepdown=2.0)]), tmp_path)
    assert not not_info([out])
    h, x, y = carve(out, stock)
    reach = shape.buffer(-2).buffer(2).buffer(-0.3)  # all the 4 mm tool can reach, minus a margin
    assert np.allclose(h[shapely.contains_xy(reach, x, y)], -3.0, atol=1e-6)
    untouched = box(0.3, 0.3, 59.7, 49.7).difference(shape.buffer(0.3))
    assert np.all(h[shapely.contains_xy(untouched, x, y)] == 0)
    assert np.all(h[shapely.contains_xy(box(25.3, 20.3, 34.7, 29.7), x, y)] == 0)  # the island
    # two passes of 1.5 mm, never deeper per pass than asked
    assert sim.max_depth_of_cut(gcode.parse(out.nc.read_text()), stock, out.tool)[0] == pytest.approx(1.5)


def test_pocket_too_narrow_for_the_tool(tmp_path):
    job = Job("p", "shapeoko-3-xxl", Stock(50, 50, 6), operations=[Pocket(box(10, 10, 13, 40), "flat-4mm-2f", 1)])
    with pytest.raises(ValueError, match="wide enough"):
        build(job, tmp_path)


def test_text_cap_height_and_counters():
    h = text("H", 20)
    assert h.bounds[3] - h.bounds[1] == pytest.approx(20, abs=0.01)
    word = text("Hob", 20)
    assert sum(len(p.interiors) for p in word.geoms) == 2  # o and b keep their counters


def test_soften_rounds_corners():
    assert soften(box(0, 0, 10, 10), 2).area == pytest.approx(100 - (4 - np.pi) * 4, rel=1e-3)


def rotary_stack(**kw):
    disc = Point(60, 40).buffer(45, quad_segs=64)  # reaches 5 mm below the plate
    return Stack("t", "shapeoko-3-xxl", [
        Layer("back", 6, PLATE),
        (Layer("disc", 4, disc, motion=Rotary((60, 40), axle=6, seat="back")), Layer("spacer", 5, PLATE)),
        Layer("front", 3, PLATE.difference(Point(60, 60).buffer(25))),
    ], **kw)


def hole_d(g):
    [ring] = g.interiors
    return 2 * np.sqrt(Polygon(ring).area / np.pi)


def test_rotary_derives_clearance_and_axle_holes():
    planes, found = rotary_stack().resolve()
    shapes = {l.name: l.shape for p in planes for l in p}
    centre = Point(60, 40)
    assert not shapes["spacer"].intersects(centre.buffer(46.4))  # 45 mm disc + 1.5 mm clearance
    assert shapes["spacer"].intersects(centre.buffer(47))
    assert shapes["spacer"].geom_type == "Polygon"  # open at the bottom, still one piece
    assert hole_d(shapes["disc"]) == pytest.approx(6.4, abs=0.02)   # runs on the axle
    assert hole_d(shapes["back"]) == pytest.approx(6.0, abs=0.02)   # axle glued in
    assert shapes["front"].equals(PLATE.difference(Point(60, 60).buffer(25)))
    texts = [f.text for f in found]
    assert any("axle for disc: 6 mm x 11 mm" in t for t in texts)  # back 6 + plane 5
    assert any("5.0 mm beyond the outline" in t for t in texts)
    assert not [f for f in found if f.level != "INFO"]


def test_stack_warns_about_bad_planes():
    big = Point(60, 50).buffer(70)
    _, found = Stack("t", "shapeoko-3-xxl", [
        Layer("back", 6, PLATE),
        (Layer("disc", 4, big, motion=Rotary((60, 50), axle=6, seat="back")), Layer("spacer", 4, PLATE),
         Layer("block", 4, box(140, 0, 150, 10)), Layer("block2", 4, box(145, 5, 160, 20))),
    ]).resolve()
    warnings = " | ".join(f.text for f in found if f.level == "WARNING")
    assert "is not thicker than disc" in warnings
    assert "block and block2 share a plane and overlap" in warnings
    assert "spacer is 4 separate pieces" in warnings  # only the corners are left
    with pytest.raises(ValueError, match="seat"):
        Stack("t", "shapeoko-3-xxl", [(Layer("disc", 4, big, motion=Rotary((0, 0), 6, seat="ring")),
                                       Layer("ring", 5, PLATE))]).resolve()


def test_linear_cuts_the_swept_groove():
    slider = box(10, 40, 30, 50)
    planes, _ = Stack("t", "shapeoko-3-xxl", [
        Layer("back", 3, PLATE),
        (Layer("slider", 4, slider, motion=Linear((60, 0), clearance=0.5)), Layer("guide", 5, PLATE)),
    ]).resolve()
    guide = planes[1][1].shape
    groove = PLATE.difference(guide)
    assert groove.area == pytest.approx(81 * 11 - (4 - np.pi) * 0.25, rel=2e-3)
    assert groove.bounds == pytest.approx((9.5, 39.5, 90.5, 50.5), abs=0.01)


def test_linear_envelope_is_exact():
    tri = Polygon([(0, 0), (10, 0), (0, 10)])
    env = Linear((7, 3)).envelope(tri)
    samples = shapely.union_all([Linear((7, 3)).pose(tri, s) for s in np.linspace(0, 1, 201)])
    assert env.area == pytest.approx(samples.area, rel=3e-3)  # sampling misses a sliver
    assert env.area == pytest.approx(50 + 7 * 10 + 3 * 10, rel=1e-6)  # triangle + swept legs


def test_stack_builds_every_layer(tmp_path):
    stack = rotary_stack(**CUTS)
    outputs, derived = build_stack(stack, tmp_path)
    assert not not_info(outputs)
    for name in ("01-back", "02-disc", "03-spacer", "04-front"):
        assert (tmp_path / name / "SETUP.md").exists() and (tmp_path / name / f"{name}.svg").exists()
    assert {"STACK.md", "t_stack.png", "t.svg"} <= {p.name for p in tmp_path.iterdir()}
    assert "all layers passed" in (tmp_path / "STACK.md").read_text()

    planes, _ = stack.resolve()
    by_file = {o.nc.parent.name + "/" + o.tool.id: o for o in outputs}
    # disc: the axle hole is cut clean through, the outline keeps its holding tabs
    disc = planes[1][0]
    job, (dx, dy) = stack.layer_job(disc, 2)
    h, x, y = carve(by_file["02-disc/flat-4mm-2f"], job.stock)
    assert np.all(h[np.hypot(x - 60 - dx, y - 40 - dy) < 3.0] < -4)
    assert np.isclose(h, -4 + 1.5, atol=0.05).sum() > 200
    # front: the window comes out on tabs, so the waste cannot fly
    job, _ = stack.layer_job(planes[2][0], 4)
    h, _, _ = carve(by_file["04-front/flat-4mm-2f"], job.stock)
    assert np.isclose(h, -3 + 1.5, atol=0.05).sum() > 400


def test_cli_builds_a_stack_project(tmp_path):
    (tmp_path / "job.py").write_text(
        "from shapely.geometry import box\n"
        "from gcodile import Layer, Stack\n"
        "def job():\n"
        "    return Stack('two', 'shapeoko-3-xxl', [Layer('a', 3, box(0, 0, 40, 30)), Layer('b', 3, box(0, 0, 40, 30))])\n")
    assert main(["build", str(tmp_path)]) == 0
    assert (tmp_path / "out" / "STACK.md").exists() and (tmp_path / "out" / "02-b" / "02-b.nc").exists()
