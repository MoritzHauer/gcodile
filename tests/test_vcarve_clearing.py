"""Floor and corner clearing of a V-carving (VCarve.plan), proven through the exact sweep of the parsed G-code
of every cutter, run one after the other on the same stock."""
import functools
import math
from dataclasses import replace

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import unary_union

from gcodile import Job, Stock, gcode, sweep
from gcodile.check import ENGAGE_TOL, check
from gcodile.config import load_machine, load_tools
from gcodile.inlay_model import VProfile
from gcodile.job import build_job, resolved
from gcodile.post import to_gcode
from gcodile.vcarve import LADDER, QUAD, REACH_QUAD, UNCUT, VCarve, floor_swept, reached

MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
TOOLS["v-60deg-pointed"] = replace(TOOLS["v-60deg-1f"], id="v-60deg-pointed", tip_flat=0.0)   # in memory only
STOCK = Stock(44, 32, 10)
# wider than the bits reach at depth: an acute corner, obtuse ones and a notch from the top edge
SHAPE = Polygon([(10, 10), (34, 10), (30, 22), (10, 22)]).difference(Polygon([(16, 22.1), (20, 16), (24, 22.1)]))
DEPTH = 2.0
BITS = ["v-60deg-pointed", "v-60deg-1f"]
MILLS = [(), ("flat-4mm-2f",), ("flat-6mm-2f", "flat-2mm-2f")]


@functools.cache
def carved(bit: str, mills: tuple[str, ...], clear: bool = True, region=SHAPE, depth: float = DEPTH, ridge=0.05):
    """The plan, each file's parsed G-code with its tool, and the sweep of all files together."""
    job = resolved(Job("clear", MACHINE, STOCK, tools=TOOLS))
    plan = VCarve(region, bit, depth, clearing=mills, clear_floor=clear, ridge=ridge).plan(job)
    progs = [(gcode.parse(to_gcode(job, [tp], precision=5), strict=True), TOOLS[tp.tool_id]) for tp in plan.toolpaths]
    return plan, progs, sweep.join([sweep.cuts(p, t) for p, t in progs])


def floor_of(region, bit: str, depth: float = DEPTH):
    return region.buffer(-depth * VProfile.from_tool(TOOLS[bit]).tan, quad_segs=QUAD)


def across(region, step: float = 0.002) -> np.ndarray:
    """Points on lines across the floor rows (which run along X), finer than any ridge."""
    x0, y0, x1, y1 = region.bounds
    ys = np.arange(y0, y1, step)
    return np.vstack([np.column_stack([np.full(len(ys), x), ys]) for x in np.linspace(x0, x1, 9)[1:-1]])


def scatter(region, n: int, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x0, y0, x1, y1 = region.bounds
    return np.column_stack([rng.uniform(x0, x1, n), rng.uniform(y0, y1, n)])


@pytest.mark.parametrize("mills", MILLS, ids=["no-mill", "4mm", "6+2mm"])
@pytest.mark.parametrize("bit", BITS)
def test_the_floor_is_cleared_within_the_ridge_limit(bit, mills):
    plan, _, cuts = carved(bit, mills)
    floor = floor_of(SHAPE, bit)
    judged = floor.buffer(-0.002).difference(plan.unreachable.buffer(0.01))
    pts = np.vstack([across(floor), scatter(floor, 20000)])
    pts = pts[shapely.covers(judged, shapely.points(pts))]
    assert len(pts) > 20000
    z = sweep.heights_at(cuts, pts)
    assert z.max() <= -DEPTH + 0.05 + 2e-4            # ridge limit and corner passes, both 0.05 mm here
    assert z.min() >= -DEPTH - 1e-6
    assert plan.uncut.area < 0.01
    assert any("cleared to within 0.05 mm" in n for n in plan.notes)
    if VProfile.from_tool(TOOLS[bit]).r0 == 0:
        assert plan.unreachable.is_empty               # a point reaches every corner


def test_a_flat_tip_leaves_only_the_corners_it_cannot_reach():
    """The 0.2 mm flat cannot get within 0.05 mm of the floor in the tip of an acute corner: that part is named
    apart and not counted as uncut floor. Everything else in the corner is cleaned by passes rising toward it."""
    plan, _, cuts = carved("v-60deg-1f", ())
    assert 0 < plan.unreachable.area < 0.01
    assert plan.unreachable.distance(Point(34, 10)) < 2.0                    # the acute corner
    assert "Not counted" in plan.notes[-1] and "flat tip cannot reach" in plan.notes[-1]
    # in the corner zone, just outside what is not counted: within the limit
    zone = floor_of(SHAPE, "v-60deg-1f").intersection(Point(34, 10).buffer(3)).difference(plan.unreachable.buffer(0.01))
    pts = scatter(zone, 4000, seed=5)
    pts = pts[shapely.covers(zone, shapely.points(pts))]
    assert (sweep.heights_at(cuts, pts) <= -DEPTH + UNCUT + 2e-4).all()


@pytest.mark.parametrize("mills", MILLS, ids=["no-mill", "4mm", "6+2mm"])
@pytest.mark.parametrize("bit", BITS)
def test_walls_are_unchanged_and_nothing_is_cut_outside_the_drawing(bit, mills):
    _, _, before = carved(bit, (), clear=False)
    _, _, after = carved(bit, mills)
    floor = floor_of(SHAPE, bit)
    pts = scatter(SHAPE.buffer(2.0), 30000, seed=2)
    points = shapely.points(pts)
    walls = ~shapely.covers(floor.buffer(0.004), points)
    z0, z1 = sweep.heights_at(before, pts[walls]), sweep.heights_at(after, pts[walls])
    assert np.abs(z1 - z0).max() <= 1e-4
    outside = ~shapely.covers(SHAPE, points)
    assert outside.sum() > 1000
    assert (sweep.heights_at(after, pts[outside]) == 0).all()


@pytest.mark.parametrize("mills", MILLS, ids=["no-mill", "4mm", "6+2mm"])
@pytest.mark.parametrize("bit", BITS)
def test_every_pass_respects_the_stepdown(bit, mills):
    """The checker, given the files run before on the same stock: no warning, the V-bit never removes more than
    its stepdown (within the checker's grid tolerance), the end mills cut in levels no deeper than theirs."""
    _, progs, _ = carved(bit, mills)
    for n, (prog, tool) in enumerate(progs):
        preset = tool.presets["wood"]
        findings = check(prog, MACHINE, STOCK, tool, preset, before=progs[:n])
        assert not [f.text for f in findings if f.level != "INFO"]
        deepest = next(f.text for f in findings if "per pass" in f.text)
        value = float(deepest.split("per pass ")[1].split(" mm")[0])
        assert value <= preset.stepdown + (ENGAGE_TOL if tool.type == "vbit" else 1e-9)


def test_fine_rows_beside_mill_cleared_floor_respect_the_stepdown():
    """Between holes, where the end mill does not fit, the V-bit's coarse rows miss strips along the edges of
    what it clears: the fine rows go there in levels, not straight to the floor."""
    plate = box(5, 5, 39, 27).difference(Point(14, 16).buffer(4, 64)).difference(Point(29, 16).buffer(5, 64))
    _, progs, _ = carved("v-60deg-1f", ("flat-4mm-2f",), region=plate)
    v, tool = progs[-1]
    findings = check(v, MACHINE, STOCK, tool, tool.presets["wood"], before=progs[:-1])
    assert not [f.text for f in findings if f.level != "INFO"]


def test_smaller_end_mills_clear_where_the_larger_ones_left_floor():
    plan, progs, _ = carved("v-60deg-1f", ("flat-6mm-2f", "flat-2mm-2f"))
    assert [tp.tool_id for tp in plan.toolpaths] == ["flat-6mm-2f", "flat-2mm-2f", "v-60deg-1f"]
    six = sweep.cuts(*progs[0])
    two = sweep.cuts(*progs[1])
    # the 6 mm mill clears the open middle; the 2 mm mill only goes where the 6 mm one left floor: its cuts lie
    # within its diameter of that floor, so it reaches the corners and the narrow part left of the notch
    floor = floor_of(SHAPE, "v-60deg-1f")
    pts = scatter(floor, 20000, seed=4)
    pts = pts[shapely.covers(floor, shapely.points(pts))]
    by_six = sweep.heights_at(six, pts) < -DEPTH + 1e-6
    by_two = sweep.heights_at(two, pts) < -DEPTH + 1e-6
    assert by_six.mean() > 0.8
    left = floor.difference(floor_swept(plan.toolpaths[0].moves, DEPTH, 3.0))
    assert shapely.covers(left.buffer(2.0 + 0.01), shapely.points(pts[by_two])).all()
    assert sweep.heights_at(six, np.array([(26.0, 14.0)]))[0] == pytest.approx(-DEPTH, abs=1e-6)
    assert sweep.heights_at(two, np.array([(26.0, 14.0)]))[0] == 0
    assert sweep.heights_at(two, np.array([(11.9, 11.9), (13.0, 19.0)])) == pytest.approx(-DEPTH, abs=1e-6)
    assert sweep.heights_at(six, np.array([(11.9, 11.9), (13.0, 19.0)])).max() > -DEPTH + 0.5
    # each mill keeps off the V-bit's walls: never below them
    t = VProfile.from_tool(TOOLS["v-60deg-1f"]).tan
    for c in (six, two):
        pts = scatter(SHAPE, 20000, seed=3)
        d = shapely.distance(SHAPE.boundary, shapely.points(pts))
        z = sweep.heights_at(c, pts)
        assert (z >= -np.minimum(d / t, DEPTH) - 1e-6).all()


def test_a_mill_too_large_for_every_floor_is_left_out_with_a_note():
    narrow = box(10, 10, 30, 14.5)            # floor 4.5 - 2 x 1.15 mm wide: no room for 4 mm, room for 2 mm
    plan, _, _ = carved("v-60deg-1f", ("flat-4mm-2f", "flat-2mm-2f"), region=narrow)
    assert [tp.tool_id for tp in plan.toolpaths] == ["flat-2mm-2f", "v-60deg-1f"]
    assert any("flat-4mm-2f has no floor left it fits into" in n for n in plan.notes)


def test_rows_further_apart_leave_uncut_floor_that_is_reported():
    """A 0.3 mm ridge limit leaves ridges above 0.05 mm: the note gives their area and where they are, and the
    sweep agrees with the area."""
    plan, _, cuts = carved("v-60deg-pointed", (), ridge=0.3)
    assert plan.uncut.area > 10
    note = plan.notes[-1]
    assert "mm² of floor stays more than 0.05 mm above the 2 mm floor" in note and " X" in note and " Y" in note
    floor = floor_of(SHAPE, "v-60deg-pointed").buffer(-0.01)
    x0, y0, x1, y1 = floor.bounds
    cell = 0.02
    xs, ys = np.meshgrid(np.arange(x0, x1, cell) + cell / 2, np.arange(y0, y1, cell) + cell / 2)
    pts = np.column_stack([xs.ravel(), ys.ravel()])
    pts = pts[shapely.covers(floor, shapely.points(pts))]
    high = (sweep.heights_at(cuts, pts) > -DEPTH + UNCUT).sum() * cell * cell
    assert plan.uncut.area == pytest.approx(high, rel=0.15)


def test_files_are_built_in_cutting_order_with_a_tool_change_each(tmp_path):
    job = resolved(Job("sign", MACHINE, STOCK,
                       [VCarve(SHAPE, "v-60deg-1f", DEPTH, clearing=("flat-6mm-2f", "flat-2mm-2f"))]))
    built = build_job(job, tmp_path, view3d=False)
    assert [o.nc.name for o in built.outputs] == ["sign_1_flat-6mm-2f.nc", "sign_2_flat-2mm-2f.nc",
                                                 "sign_3_v-60deg-1f.nc"]
    assert not [f.text for o in built.outputs for f in o.findings if f.level == "ERROR"]
    sheet = (tmp_path / "SETUP.md").read_text()
    assert sheet.count("set Z zero again") == 2
    assert "V carving: the floor at 2 mm is cleared to within 0.05 mm" in sheet
    assert "cut away that the design keeps" not in sheet


def test_clearing_lists_are_checked():
    job = resolved(Job("bad", MACHINE, STOCK, tools=TOOLS))
    with pytest.raises(ValueError, match="largest first"):
        VCarve(SHAPE, "v-60deg-1f", DEPTH, clearing=("flat-2mm-2f", "flat-4mm-2f")).plan(job)
    with pytest.raises(ValueError, match="not a flat end mill"):
        VCarve(SHAPE, "v-60deg-1f", DEPTH, clearing=("v-30deg-1f",)).plan(job)
    with pytest.raises(ValueError, match="use plan"):
        VCarve(SHAPE, "v-60deg-1f", DEPTH, clearing=("flat-4mm-2f",)).generate(job)
    with pytest.raises(ValueError, match="clear_floor"):
        VCarve(SHAPE, "v-60deg-1f", DEPTH, clearing=("flat-4mm-2f",), clear_floor=False).plan(job)


def test_a_placed_v_carving_on_a_sheet_keeps_its_cutters_and_notes():
    """Nested onto a sheet, the V-carving is planned where it is cut: three toolpaths, the notes name the sheet."""
    from gcodile.job import toolpaths_of
    from gcodile.nest import Part, Placed, Placement
    region = box(0, 0, 20, 10)
    op = VCarve(region, "v-60deg-1f", DEPTH, clearing=("flat-4mm-2f",), ridge=0.3)
    part = Part("sign", "wood", 10, box(-2, -2, 22, 12), [op], 3.175)
    at = Placement(part, 90, (40.0, 5.0))
    job = resolved(Job("sheet", MACHINE, Stock(60, 40, 10), [Placed(op, at)], tools=TOOLS))
    toolpaths, notes = toolpaths_of(job)
    assert [tp.tool_id for tp in toolpaths] == ["flat-4mm-2f", "v-60deg-1f"]
    placed = at.place(region)
    for tp in toolpaths:
        cuts = MultiPoint([(m.x, m.y) for m in tp.moves if m.feed is not None and m.z < -0.01])
        assert placed.buffer(1e-3).covers(cuts)
    assert len(notes) == 1 and "mm² of floor stays" in notes[0]
    x = float(notes[0].split(" X")[1].split(" ")[0])
    assert placed.bounds[0] <= x <= placed.bounds[2]


def reached_piece_by_piece(moves, z, r0, tan=0.0):
    """`reached` as it was first written: every piece of every move buffered on its own, at 64 segments."""
    parts = []
    for a, b in zip(moves[:-1], moves[1:]):
        if b.feed is None or min(a.z, b.z) > z + 1e-9:
            continue
        p, q = np.array([a.x, a.y, a.z]), np.array([b.x, b.y, b.z])
        if max(p[2], q[2]) > z + 1e-9:
            u = (z - p[2]) / (q[2] - p[2])
            p, q = (p + u * (q - p), q) if p[2] > z else (p, p + u * (q - p))
        n = max(1, math.ceil(abs(q[2] - p[2]) / LADDER))
        for k in range(n):
            a3, b3 = p + (q - p) * k / n, p + (q - p) * (k + 1) / n
            r = math.floor((r0 + (z - max(a3[2], b3[2])) * tan) * 1e5) / 1e5
            g = LineString([a3[:2], b3[:2]]) if math.dist(a3[:2], b3[:2]) > 1e-9 else Point(a3[:2])
            parts.append(g.buffer(r, quad_segs=64))
    return unary_union(parts)


@pytest.mark.parametrize("bit", BITS)
def test_reached_merges_the_moves_without_moving_the_edge(bit):
    """`reached` buffers whole merged lines, once per radius: the area it gives stays within 5 um of every piece
    buffered on its own at 64 segments, for the end mill and the V-bit (whose radius changes along a rising pass)."""
    largest = max(t.radius for t in TOOLS.values() if t.type == "flat")
    assert largest * (1 - math.cos(math.pi / (4 * REACH_QUAD))) <= 0.005   # its chords, for every end mill
    plan, _, _ = carved(bit, ("flat-4mm-2f",))
    z = -DEPTH + UNCUT
    profile = VProfile.from_tool(TOOLS[bit])
    for tp, (r0, tan) in zip(plan.toolpaths, [(TOOLS["flat-4mm-2f"].radius, 0.0), (profile.r0, profile.tan)]):
        got, want = reached(tp.moves, z, r0, tan), reached_piece_by_piece(tp.moves, z, r0, tan)
        assert got.area > 1
        assert got.boundary.hausdorff_distance(want.boundary) <= 0.005
        assert got.symmetric_difference(want).area <= 0.005 * want.length
        twice = reached(tp.moves + tp.moves[::-1], z, r0, tan)   # every piece cut again, backwards
        assert twice.symmetric_difference(got).area < 1e-6
