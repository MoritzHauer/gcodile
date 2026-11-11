"""Pockets, text, and layered stacks with motion. Synthetic shapes only."""
from xml.etree import ElementTree

import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import Point, Polygon, box

from gcodile import Job, Layer, Linear, PinTrack, Rotary, Stack, Stock, build, build_stack, gcode, sim
from gcodile.__main__ import main
from gcodile.ops import Pocket
from gcodile.project import build_project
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


def test_bore_just_over_the_cutter_is_cut_through(tmp_path):
    """An 8 mm axle: the disc's 8.4 mm bore leaves a 0.2 mm core, too small a lap for tabs; it goes through."""
    disc = Point(60, 50).buffer(35, quad_segs=64)
    stack = Stack("t", "shapeoko-3-xxl", [Layer("back", 6, PLATE),
                                          Layer("disc", 4, disc, motion=Rotary((60, 50), axle=8, seat="back"))],
                  **CUTS)
    planes, _ = stack.resolve()
    job, _ = stack.layer_job(planes[1][0], 2)
    [out] = build(job, tmp_path)
    h, x, y = carve(out, job.stock)
    ring = shapely.contains_xy(stack.to_stock(planes[1][0], Point(60, 50).buffer(4.1).difference(
        Point(60, 50).buffer(0.5))), x, y)
    assert np.all(h[ring] <= -4)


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
    outputs, _derived = build_stack(stack, tmp_path)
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


def wave(x):
    return 30 + 3 * np.sin(2 * np.pi * x / 60)


def track_stack(slider=None, front=None, **kw):
    """A slider riding two pins in a wavy groove in the back plate; the front plate hides the groove."""
    path = [(x, wave(x)) for x in np.linspace(5, 115, 441)]
    slider = slider if slider is not None else soften(box(12, 20, 58, 46), 3)
    track = PinTrack(path, ((20, wave(20)), (50, wave(50))), 40, seat="back", depth=2.5)
    return Stack("t", "shapeoko-3-xxl", [
        Layer("back", 4, PLATE),
        (Layer("slider", 3, slider, motion=track), Layer("spacer", 4, PLATE)),
        Layer("front", 3, front if front is not None else PLATE.difference(box(10, 52, 110, 90))),
    ], **kw)


def test_pin_track_rides_the_wave():
    stack = track_stack()
    mo = stack.planes[1][0].motion
    line = mo.line
    for s in np.linspace(0, 1, 21):
        p, q = mo.pins_at(s)
        assert line.distance(Point(p)) < 0.01 and line.distance(Point(q)) < 0.01  # both pins on the path
        assert np.hypot(*(q - p)) == pytest.approx(mo.spacing, abs=1e-3)  # the pins stay as far apart
        moved = mo.pose(shapely.MultiPoint(mo.pins_at(0.0)), s)        # the drawn pins move with the layer
        assert np.array([g.coords[0] for g in moved.geoms]) == pytest.approx(np.array([p, q]), abs=1e-6)
    assert mo.pins_at(1.0)[0][0] == pytest.approx(20 + 40, abs=2.0)    # 40 mm along a gentle wave
    planes, found = stack.resolve()
    shapes = {l.name: l for p in planes for l in p}
    [groove] = shapes["back"].pockets
    assert groove.depth == 2.5 and groove.label == "track for slider"
    assert groove.shape.buffer(-4.49).intersects(line) and groove.shape.buffer(-4.51).is_empty  # 8 + 2 x 0.5 wide
    assert len(shapes["slider"].shape.interiors) == 2 and hole_d(Polygon(shapes["slider"].shape.exterior,
                                                                           [shapes["slider"].shape.interiors[0]])) \
        == pytest.approx(8, abs=0.02)
    assert not shapes["spacer"].shape.intersects(mo.envelope(stack.planes[1][0].shape).buffer(0.4))
    texts = " | ".join(f.text for f in found)
    assert "2 x 8 mm dowel, 5.2 mm long" in texts and "is hidden behind the planes in front" in texts
    assert "lever" in texts and "swings between" in texts
    assert not [f for f in found if f.level != "INFO"], [str(f) for f in found if f.level != "INFO"]
    assert stack.bought(planes) == ["2 x dowel 8 mm, 5.2 mm long: pins for slider"]


def test_pin_track_warns_when_it_shows_or_levers_too_much():
    _, found = track_stack(front=PLATE.difference(box(10, 25, 110, 90))).resolve()
    assert any("shows from the front" in f.text for f in found if f.level == "WARNING")
    tall = soften(box(12, 20, 58, 95), 3)  # a push at the top levers the pins against the walls
    _, found = track_stack(slider=tall, front=PLATE.difference(box(10, 52, 110, 90))).resolve()
    assert any("lever" in f.text for f in found if f.level == "WARNING")


def test_pin_track_groove_is_milled(tmp_path):
    stack = track_stack(**CUTS)
    planes, _ = stack.resolve()
    back = planes[0][0]
    job, (dx, dy) = stack.layer_job(back, 1)
    [out] = build(job, tmp_path)
    assert not not_info([out])
    h, x, y = carve(out, job.stock)
    groove = back.pockets[0].shape
    on = shapely.contains_xy(affinity.translate(groove.buffer(-0.4), dx, dy), x, y)
    off = shapely.contains_xy(affinity.translate(PLATE.buffer(-1).difference(groove.buffer(0.4)), dx, dy), x, y)
    assert np.allclose(h[on], -2.5, atol=1e-6) and np.all(h[off] == 0)


def test_back_pockets_are_milled_back_face_up(tmp_path):
    plate = box(0, 0, 80, 50)
    pocket = box(8, 10, 38, 30)  # on the left, seen from the front
    layer = Layer("carrier", 4, plate, back_pockets=[Pocket(pocket, "flat-4mm-2f", 2.5, label="iron")])
    stack = Stack("t", "shapeoko-3-xxl", [Layer("back", 3, plate), layer], **CUTS)
    job, _ = stack.layer_job(layer, 2)
    assert any("BACK FACE UP" in n for n in job.notes)
    [out] = build(job, tmp_path)
    assert not not_info([out])
    h, x, y = carve(out, job.stock)
    seen = lambda g: shapely.contains_xy(stack.to_stock(layer, g), x, y)
    assert np.allclose(h[seen(pocket.buffer(-2.4))], -2.5, atol=1e-6)               # mirrored onto the right
    assert np.all(h[seen(box(42, 10, 72, 30))] == 0)                                 # where it is not
    assert stack.to_stock(layer, pocket).centroid.x > job.stock.size_x / 2
    with pytest.raises(ValueError, match="both faces"):
        stack.layer_job(Layer("x", 4, plate, pockets=[Pocket(pocket, "flat-4mm-2f", 1)],
                              back_pockets=[Pocket(pocket, "flat-4mm-2f", 1)]), 3)


def test_previews_take_a_position_per_moving_layer(tmp_path):
    stack = track_stack(**CUTS)
    stack.positions = ({"slider": 0.0}, {"slider": 1.0, "nothing": 0.3})
    planes, _ = stack.resolve()
    slider = planes[1][0]
    assert slider.posed(slider.shape, {"slider": 1.0}).equals(slider.posed(slider.shape, 1.0))
    assert slider.posed(slider.shape, {"other": 1.0}).equals(slider.shape)
    pb = build_project(stack, tmp_path, board=(300, 200))
    page = pb.viewer.read_text()
    assert 'data-motion="matrix"' in page and 'data-slider="slider"' in page  # the viewer runs any motion
    assert "2 x dowel 8 mm" in (tmp_path / "PLAN.md").read_text()


def test_laser_layer_is_cut_and_engraved_on_the_laser(tmp_path):
    disc = Point(60, 40).buffer(45, quad_segs=64)
    night = box(0, 40, 120, 100).intersection(disc).difference(Point(80, 62).buffer(9))  # a light moon is left
    stack = Stack("t", "shapeoko-3-xxl", [
        Layer("back", 6, PLATE),
        (Layer("disc", 3, disc, motion=Rotary((60, 40), axle=6, seat="back"), machine="omtech-max1060",
               engrave=night), Layer("spacer", 4, PLATE)),
        Layer("front", 3, PLATE.difference(Point(60, 60).buffer(25))),
    ], **CUTS)
    pb = build_project(stack, tmp_path, board=(300, 200))
    assert not list(tmp_path.rglob("02-disc*.nc"))                       # not milled
    assert "02-disc" not in {p.name for p in pb.plan.parts}
    assert "02-disc: wood 3 mm, 90 x 90 mm, on the OMTech" in (tmp_path / "PLAN.md").read_text()
    root = ElementTree.parse(tmp_path / "02-disc" / "02-disc.svg").getroot()
    assert root.get("width").endswith("mm")
    ns = "{http://www.w3.org/2000/svg}"
    cuts = [e for e in root.iter(f"{ns}path") if e.get("stroke") == "#ff0000"]
    fills = [e for e in root.iter(f"{ns}path") if e.get("fill") == "#000000"]
    assert len(cuts) == 2 and all(c.get("d").endswith("Z") and c.get("fill") == "none" for c in cuts)  # hole, outline
    assert cuts[0].get("stroke-width") == "0.1" and len(fills) == 1 and fills[0].get("fill-rule") == "evenodd"
    assert (tmp_path / "02-disc" / "02-disc_burn.png").exists() and (tmp_path / "02-disc" / "SETUP.md").exists()
    assert "02-disc" in pb.viewer.read_text() and "laser" in (tmp_path / "STACK.md").read_text()
    with pytest.raises(ValueError, match="laser layer"):
        stack.layer_job(Layer("x", 3, PLATE, engrave=night), 9)


def test_laser_layer_passes_the_laser_checks(tmp_path):
    from gcodile.config import load_machine
    from gcodile.laser.build import build_layer
    disc = Point(60, 40).buffer(45, quad_segs=64).difference(Point(60, 40).buffer(3.2))
    lb = build_layer(Layer("disc", 3, disc, engrave=box(0, 40, 120, 100).intersection(disc)),
                     load_machine("omtech-max1060"), tmp_path / "02-disc", "multiplex")
    assert not [str(f) for f in lb.findings if f.level != "INFO"]
    assert lb.job.size == (110.0, 110.0) and lb.engrave_area == pytest.approx(disc.area / 2, rel=0.02)
    assert lb.black is not None and lb.black > 0.5  # the engraving burns dark in the simulation


def test_layer_zero_is_the_outer_corner_of_its_cut(tmp_path):
    shape = box(30, 20, 110, 70)  # anywhere in the picture
    layer = Layer("plate", 4, shape)
    stack = Stack("t", "shapeoko-3-xxl", [layer], margin=15, **CUTS)
    r = 2.0  # flat-4mm-2f cuts the outline: its edge reaches 2 r outside the part
    job, (dx, dy) = stack.layer_job(layer, 1)
    assert (dx, dy) == pytest.approx((-30 + 2 * r, -20 + 2 * r), abs=0.002)
    assert stack.to_stock(layer, shape).bounds == pytest.approx((2 * r, 2 * r, 80 + 2 * r, 50 + 2 * r), abs=0.002)
    # the margin still sizes the board, centred around the part, the part stays where it was on it
    assert (job.stock.size_x, job.stock.size_y) == (110, 80)
    assert job.stock.origin == pytest.approx((15 - 2 * r, 15 - 2 * r), abs=0.002)
    assert job.stock.bounds[:2] == pytest.approx((-15 + 2 * r, -15 + 2 * r), abs=0.002)
    [out] = build(job, tmp_path)
    assert not not_info([out])
    pts = gcode.parse(out.nc.read_text()).points()
    assert pts[:, :2].min() >= 0  # nothing below X0 Y0: GRBL soft limits cannot stop it there
    cut = pts[pts[:, 2] < 0]
    assert cut[:, 0].min() == pytest.approx(r, abs=0.01) and cut[:, 1].min() == pytest.approx(r, abs=0.01)
    assert cut[:, 0].max() == pytest.approx(80 + 3 * r, abs=0.01)
    head = " ".join(ln[1:-1] for ln in out.nc.read_text().splitlines() if ln.startswith("("))  # comments wrap
    assert "front-left corner of the cut's outer edge" in head
    assert "11 mm right of and 11 mm behind" in head
    assert "front-left corner of the cut's outer edge" in (tmp_path / "SETUP.md").read_text()
    # mirrored (back face up): the zero is the corner of the turned-over part's cut
    back = Layer("back", 4, shape, back_pockets=[Pocket(box(40, 30, 60, 50), "flat-4mm-2f", 1)])
    assert stack.to_stock(back, shape).bounds == pytest.approx((2 * r, 2 * r, 80 + 2 * r, 50 + 2 * r), abs=0.002)


def test_layer_files_of_every_tool_share_one_zero_at_or_above_0(tmp_path):
    # two cutters on one layer: one X0 Y0 for both files (a tool change zeroes Z only), none goes below it;
    # an air frame traces the tool centres, so it stays at or above 0 too
    shape = box(0, 0, 90, 60).difference(Point(45, 30).buffer(10))
    layer = Layer("two", 6, shape, pockets=[Pocket(box(5, 5, 30, 25), "flat-6mm-2f", 2)])
    stack = Stack("t", "shapeoko-3-xxl", [layer], air_frame=True, **CUTS)
    job, _ = stack.layer_job(layer, 1)
    outs = build(job, tmp_path)
    assert len(outs) == 2 and not not_info(outs)
    zeros = set()
    for out in outs:
        text_ = out.nc.read_text()
        zeros.add(next(line for line in text_.splitlines() if line.startswith("(Zero:")))
        pts = gcode.parse(text_).points()
        assert pts[:, :2].min() >= 0, out.nc.name
        assert pts[pts[:, 2] < 0][:, :2].min() >= out.tool.radius - 0.002, out.nc.name
    assert len(zeros) == 1 and "cut's outer edge" in zeros.pop()


def test_stack_air_frame_reaches_every_mill_file(tmp_path):
    (tmp_path / "job.py").write_text(
        "from shapely.geometry import box\n"
        "from gcodile import Layer, Stack\n"
        "def job():\n"
        "    return Stack('two', 'shapeoko-3-xxl', [Layer('a', 3, box(0, 0, 40, 30)), Layer('b', 3, box(0, 0, 40, 30))])\n")
    assert main(["build", str(tmp_path), "--air-frame", "--no-viewer"]) == 0
    files = list((tmp_path / "out").rglob("*.nc"))
    assert any("sheets" in f.parts for f in files) and len(files) >= 3  # the layers and the nested sheet loads
    assert all("AIR FRAME" in f.read_text() and "G4 P3" in f.read_text() for f in files)
    assert "## Air frame" in (tmp_path / "out" / "01-a" / "SETUP.md").read_text()
