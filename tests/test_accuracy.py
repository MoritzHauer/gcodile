"""Synthetic reproductions: open sail tips, frame edges and pocket-floor links."""
from dataclasses import replace

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Polygon, box

from gcodile import Job, Layer, Stack, Stock, gcode, sim
from gcodile.job import resolved
from gcodile.ops import Pocket, Profile, Tabs
from gcodile.post import to_gcode

TOOL = "flat-4mm-2f"


def sample(job, operation=0):
    from gcodile.ops import prepare_pockets
    prepared = prepare_pockets(job)
    op = prepared.operations[operation]
    prog = gcode.parse(to_gcode(prepared, [op.generate(prepared)]))
    h, extent = sim.simulate(prog, prepared.stock, prepared.tool(TOOL), res=0.1)
    x, y = np.meshgrid(extent[0] + np.arange(h.shape[1]) * 0.1,
                       extent[2] + np.arange(h.shape[0]) * 0.1)
    return prepared, prog, h, x, y


def edge_job(**kw):
    sail = Polygon([(10, 15), (10, 40), (28, 15)])
    return resolved(Job("edge", "shapeoko-3-xxl", Stock(60, 50, 6), [
        Pocket(sail, TOOL, 2, **kw),
        Profile(box(10, 10, 50, 45), TOOL, 6.8, tabs=Tabs()),
    ]))


def test_open_tip_uses_later_kerf_without_cutting_retained_material():
    job = edge_job()
    prepared, _, h, x, y = sample(job)
    sail = job.operations[0].shape
    tip = box(10.1, 38.2, 10.4, 38.6).intersection(sail)
    assert np.all(h[shapely.contains_xy(tip, x, y)] == -2)
    retained = box(10, 10, 50, 45).difference(sail.buffer(0.2)).buffer(-0.2)
    assert np.all(h[shapely.contains_xy(retained, x, y)] == 0)
    assert prepared.operations[0].shape.equals(sail)  # SVG remains the intended boundary


@pytest.mark.parametrize("kind", ["earlier", "shallow", "tab", "other_tool"])
def test_relief_needs_a_later_through_cut_at_pocket_depth(kind):
    from gcodile.ops import prepare_pockets
    job = edge_job()
    p, cut = job.operations
    if kind == "earlier":
        job.operations = [cut, p]
    elif kind == "shallow":
        job.operations[1] = replace(cut, depth=1)
    elif kind == "tab":
        job.operations[1] = replace(cut, tabs=Tabs(height=5))
    else:
        job.operations[1] = replace(cut, tool="flat-6mm-2f")
    op = next(o for o in prepare_pockets(job).operations if isinstance(o, Pocket))
    assert op.cutting_shape().equals(op.shape)


def test_stock_edge_relief_and_closed_pocket_radius():
    job = resolved(Job("stock", "shapeoko-3-xxl", Stock(60, 50, 6), [
        Pocket(Polygon([(0, 10), (0, 35), (18, 10)]), TOOL, 2),
    ]))
    _, _, h, x, y = sample(job)
    assert np.all(h[shapely.contains_xy(box(.1, 33.2, .4, 33.6), x, y)] == -2)
    job.operations = [Pocket(box(10, 10, 45, 35), TOOL, 2)]
    _, _, h, x, y = sample(job)
    assert np.all(h[shapely.contains_xy(box(10.3, 12, 44.7, 33), x, y)] == -2)
    outside = box(5, 5, 50, 40).difference(job.operations[0].shape.buffer(.2))
    assert np.all(h[shapely.contains_xy(outside, x, y)] == 0)


def test_ring_links_lift_above_floor_without_losing_coverage():
    job = resolved(Job("links", "shapeoko-3-xxl", Stock(60, 50, 6), [Pocket(box(10, 10, 50, 40), TOOL, 2)]))
    _, prog, h, x, y = sample(job)
    links = [s for s in prog.segments if not s.rapid and s.start[2] == s.end[2] == -1.8
             and s.start[:2] != s.end[:2]]
    assert links
    assert np.all(h[shapely.contains_xy(box(12, 12, 48, 38), x, y)] == -2)
    assert all(s.end[2] == 5 for s in prog.segments if s.rapid and s.start[:2] != s.end[:2])


def test_alignment_checks_resolved_layer_edges():
    from gcodile.stack import Alignment
    plate = Layer("plate", 5, box(0, 0, 60, 50).difference(box(5, 5, 55, 45)))
    cover = Layer("cover", 5, box(0, 0, 60, 50).difference(box(5, 5, 55, 43.7)))
    check = Alignment("window top", ("plate", "cover"), LineString([(30, 40), (30, 47)]))
    stack = Stack("aligned", "shapeoko-3-xxl", [plate, cover], alignments=[check])
    found = stack.resolve()[1]
    assert any("window top" in f.text and "1.30 mm" in f.text for f in found if f.level == "WARNING")
    stack.planes[1] = replace(cover, shape=plate.shape)
    assert not any("window top" in f.text and f.level == "WARNING" for f in stack.resolve()[1])


def test_simulation_warns_about_missed_accessible_edge_and_wrong_radius(tmp_path):
    from gcodile.design import design_of
    from gcodile.milled import analyse
    job = edge_job()
    # A legacy closed pocket file, checked against the same drawing with available edge relief.
    p = job.operations[0]
    legacy = gcode.parse(to_gcode(job, [p.generate(job)]))
    h, extent = sim.simulate(legacy, job.stock, job.tool(TOOL), res=.1)
    result = analyse(design_of(job), h, extent, .1, tmp_path, view3d=False)
    assert any("reachable pocket material remains" in f.text for f in result.findings)
    # Missing compensation: a centre line 2 mm too far out must be caught from parsed NC.
    shape = box(10, 10, 40, 35)
    job.operations = [Pocket(shape, TOOL, 2)]
    wrong = replace(job.operations[0], shape=shape.buffer(2))
    prog = gcode.parse(to_gcode(job, [wrong.generate(job)]))
    h, extent = sim.simulate(prog, job.stock, job.tool(TOOL), res=.1)
    result = analyse(design_of(job), h, extent, .1, tmp_path, view3d=False)
    assert result.gouged_area > 100
    assert any("cut away that the design keeps" in f.text for f in result.findings)
    assert any("0.15 mm XY" in f.text for f in result.findings)


def test_deeper_pocket_is_not_reported_as_gouged(tmp_path):
    from gcodile.design import design_of
    from gcodile.milled import analyse
    job = resolved(Job("nested", "shapeoko-3-xxl", Stock(60, 50, 6), [
        Pocket(box(10, 10, 50, 40), TOOL, 1), Pocket(box(20, 20, 35, 30), TOOL, 2)]))
    prog = gcode.parse(to_gcode(job, [o.generate(job) for o in job.operations]))
    h, extent = sim.simulate(prog, job.stock, job.tool(TOOL), res=.1)
    assert analyse(design_of(job), h, extent, .1, tmp_path, view3d=False).gouged_area == 0


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_relief_on_nested_rotated_parts_protects_neighbours(angle):
    from gcodile.nest import Part, Placement
    from gcodile.ops import prepare_pockets
    local = edge_job()
    part = Part("sail", "wood", 6, local.operations[1].shape, local.operations, 4)
    at = Placement(part, angle, (80, 80))
    job = resolved(Job("sheet", "shapeoko-3-xxl", Stock(160, 160, 6), at.ops()))
    # A neighbouring retained object in the candidate kerf, deliberately closer than nesting permits.
    neighbour = at.place(box(7, 34, 9, 42))
    job.operations.append(Profile(neighbour, TOOL, 6.8))
    prepared = prepare_pockets(job)
    p = prepared.operations[0].as_drawn()
    assert p.cutting_shape().intersection(neighbour).area < 1e-8
    assert not p.clearance.is_empty
    assert at.unplace(at.place(part.shape)).equals_exact(part.shape, 1e-8)


def test_inside_cut_can_relieve_a_pocket_but_not_a_nested_part():
    from gcodile.ops import prepare_pockets
    job = resolved(Job("window", "shapeoko-3-xxl", Stock(80, 70, 6), [
        Pocket(Polygon([(25, 20), (25, 50), (10, 20)]), TOOL, 2),
        Profile(box(25, 10, 65, 60), TOOL, 6.8, side="inside"),
        Profile(box(5, 5, 75, 65), TOOL, 6.8),
        Profile(box(26, 40, 30, 55), TOOL, 6.8),
    ]))
    p = prepare_pockets(job).operations[0]
    assert p.clearance.area > 0
    assert p.cutting_shape().intersection(box(26, 40, 30, 55)).area == 0



def test_pocket_drawn_as_collection_with_stray_lines():
    # An unrounded sail (outline intersection) came out as a polygon plus stray edge lines.
    from shapely.geometry import GeometryCollection
    sail = Polygon([(10, 15), (10, 40), (28, 15)])
    job = edge_job()
    job.operations[0] = replace(job.operations[0], shape=GeometryCollection(
        [sail, LineString([(10, 10), (10, 15)]), LineString([(28, 15), (40, 15)])]))
    assert job.operations[0].shape.equals(sail)
    prepared, _, h, x, y = sample(job)
    assert prepared.operations[0].clearance.geom_type in ("Polygon", "MultiPolygon")
    assert np.all(h[shapely.contains_xy(box(10.1, 38.2, 10.4, 38.6).intersection(sail), x, y)] == -2)


@pytest.mark.parametrize("clearance, crossing", [(0, True), (0.2, False)])
def test_wave_band_links_stay_off_the_finished_floor(clearance, crossing):
    # A wavy band like the gift's waves: the innermost rings split into slivers along the middle,
    # and the links between them ran 50-70 mm back and forth at floor depth (the horizontal line).
    from shapely.ops import unary_union
    xs = np.linspace(10, 190, 181)
    band = Polygon([*zip(xs, 40 + 6 * np.sin(xs / 12)), *zip(xs[::-1], 20 - 6 * np.sin(xs[::-1] / 12 + 1.3))])
    job = resolved(Job("waves", "shapeoko-3-xxl", Stock(200, 60, 6),
              [Pocket(band, TOOL, 2.5, stepdown=2.5, link_clearance=clearance)]))
    rings = unary_union([band.buffer(-(2 + k * 1.6), quad_segs=16).boundary for k in range(20)])
    m = job.operations[0].generate(job).moves
    off_ring = [(a, b) for a, b in zip(m, m[1:]) if a.z == b.z == -2.5 and (a.x, a.y) != (b.x, b.y)
                and rings.distance(LineString([(a.x, a.y), (b.x, b.y)]).interpolate(0.5, normalized=True)) > 0.05]
    assert bool(off_ring) == crossing
    if crossing:
        assert max(np.hypot(b.x - a.x, b.y - a.y) for a, b in off_ring) > 40


def test_hairline_seam_between_pocket_and_relief_is_not_an_island():
    # On the nested sheet the sail and its relief met along a seam with a zero-area hole; the
    # inward buffer milled round it like an island and left a 4 mm strip of the relief uncut.
    sail = Polygon([(10, 10), (40, 10), (10, 40)])
    relief = Polygon([(40, 10), (40, 40), (10, 40), (25 + 1e-9, 25 + 1e-9)])
    p = Pocket(sail, TOOL, 1, clearance=relief)
    assert p.cutting_shape().buffer(-2).area == pytest.approx(box(10, 10, 40, 40).buffer(-2).area, abs=0.01)
