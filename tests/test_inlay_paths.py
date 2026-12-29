"""V-carve inlay, step 4: both boards planned as one. Proven on what the written files cut (gcodile.sweep),
on small coupons so that the default test run stays short."""
import functools
import math
import os

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Polygon, box

from gcodile import check, gcode, inlay, inlay_package, medial, sweep
from gcodile.config import Preset, Tool, load_machine, load_tools
from gcodile.inlay_model import InlayProblem, VProfile, read_inlay
from gcodile.model import inlay_budget

MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
# an L: five outward corners, one inward corner
ELL = [[12, 12], [24, 12], [24, 17], [18, 17], [18, 22], [12, 22]]
# a block with a 0.5 mm line on its side: the line gets too thin for the tip before it ends
SPUR = [[12, 12], [22, 12], [22, 16], [25, 16], [25, 16.5], [22, 16.5], [22, 22], [12, 22]]
# two letters apart, one with an island
LETTERS = [{"label": "O", "outer": [[12, 12], [20, 12], [20, 22], [12, 22]],
            "holes": [[[14.5, 14.5], [17.5, 14.5], [17.5, 19.5], [14.5, 19.5]]]},
           {"label": "I", "outer": [[23, 12], [26, 12], [26, 22], [23, 22]]}]


def vbit(angle: float, tip: float) -> Tool:
    return Tool("v-test", "vbit", 3.175, 1, 6.0, {"wood": Preset(18000, 180, 50, 0.5)}, angle=angle, tip_flat=tip)


def pair(regions, vbit="v-30deg-1f", clear="flat-4mm-2f", stock=(40, 36), depth=1.0, **more):
    regions = [r if isinstance(r, dict) else {"label": f"shape {n}", "outer": r} for n, r in enumerate(regions, 1)]
    return read_inlay({"format": "gcodile-inlay", "version": 1, "name": "coupon", "machine": MACHINE.id,
                       "stock_xy": list(stock), "base_thickness": 10, "plug_thickness": 10, "vbit": vbit,
                       "clear_tool": clear, "pocket_depth": depth, "regions": regions, **more})


@functools.cache
def planned(shape: str, angle: float, tip: float, omit: tuple = (), clear: str | None = "flat-4mm-2f"):
    regions = {"ell": [ELL], "spur": [SPUR], "letters": LETTERS}[shape]
    config = inlay.PairConfig(MACHINE, {**TOOLS, "v-test": vbit(angle, tip)})
    return inlay.plan_pair(pair(regions, vbit="v-test", clear=clear), config, omit=omit)


STRIP = (10.5, 13.5, 15.0, 14.5)     # from outside the L across its wall onto its floor


def cut(plan, bounds=None, cell=0.05):
    """What the files cut, on the base board's coordinates: (x, y, pocket height, plug height, overlap).
    Overlap above zero = the plug, pushed in to its depth, would be inside the base board there."""
    w = plan.spec.stock_x

    def half(role):
        # as the pair is checked: a faced board's files from its faced surface
        return sweep.join([sweep.cuts(inlay_package._raised(gcode.parse(f.text, strict=True), f.raised), f.tool,
                                      mirror_x=w if role == "plug" else None)
                           for f in plan.files if f.role == role])

    x0, y0, x1, y1 = bounds or plan.carrier.bounds
    nx, ny = round((x1 - x0) / cell), round((y1 - y0) / cell)
    hp, hm = (sweep.surface(half(role), x0, y0, cell, nx, ny) for role in ("pocket", "plug"))
    x, y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * cell, y0 + (np.arange(ny) + 0.5) * cell)
    return x, y, hp, hm, hp + plan.depths.insertion + hm


def assert_sections(plan, x, y, hp, hm, levels, margin=0.01, tol=0.004):
    """At each depth both boards carry the common section: the pocket is open inside it and solid outside,
    the plug the other way round."""
    sec = inlay.Sections(plan.spec.shape, plan.profile)
    e = plan.depths.insertion
    for h in levels:
        f = sec.at(h).common
        inside = shapely.contains_xy(f.buffer(-margin), x, y)
        outside = ~shapely.contains_xy(f.buffer(margin), x, y)
        assert inside.any() and outside.any()
        assert hp[inside].max() <= -h + tol, f"pocket not open at depth {h}"
        assert hp[outside].min() >= -h - tol, f"pocket cut outside its section at depth {h}"
        assert hm[inside].min() >= -(e - h) - tol, f"plug cut inside its section at depth {h}"
        assert hm[outside].max() <= -(e - h) + tol, f"plug not cleared around its section at depth {h}"


def lifts(tp) -> int:
    """How often a toolpath enters the material."""
    return sum(1 for a, b in zip(tp.moves[:-1], tp.moves[1:]) if a.rapid and not b.rapid)


def by_label(plan, number: int) -> dict:
    return {tp.label: tp for f in plan.files if f.number == number for tp in f.toolpaths}


# ---------------------------------------------------------------- sections

def exact_ell(r0: float, ht: float, which: str) -> Polygon:
    """The L's section by hand: its outline narrowed by ht, corners as the tip leaves them."""
    def arc(c, r, a0, a1):
        a = np.linspace(a0, a1, 400)
        return np.c_[c[0] + r * np.cos(a), c[1] + r * np.sin(a)]

    def outward(cx, cy, a0, sx, sy):     # sharp on the plug, rounded by the tip in the pocket and where they meet
        return np.array([[cx + sx * r0, cy + sy * r0]]) if which == "plug" else arc((cx, cy), r0, a0, a0 + math.pi / 2)

    x0, x1, y0, y1, xm, ym = 12 + ht, 24 - ht, 12 + ht, 22 - ht, 18 - ht, 17 - ht
    if which == "pocket" or ht >= r0:    # the sloping walls round the inward corner about the drawn corner
        inward = arc((18, 17), ht, 1.5 * math.pi, math.pi) if ht > 0 else np.array([[18.0, 17.0]])
    else:                                # the tip fills it with its own radius
        inward = arc((xm + r0, ym + r0), r0, 1.5 * math.pi, math.pi)
    return Polygon(np.vstack([outward(x1 - r0, y0 + r0, -math.pi / 2, 1, -1), outward(x1 - r0, ym - r0, 0, 1, 1),
                              inward, outward(xm - r0, y1 - r0, 0, 1, 1), outward(x0 + r0, y1 - r0, math.pi / 2, -1, 1),
                              outward(x0 + r0, y0 + r0, math.pi, -1, -1)]))


def apart(a, b) -> float:
    """The largest distance between two outlines."""
    pa, pb = (shapely.get_coordinates(shapely.segmentize(g.boundary, 0.05)) for g in (a, b))
    return float(max(np.max(shapely.distance(shapely.points(pa), b.boundary)),
                     np.max(shapely.distance(shapely.points(pb), a.boundary))))


@pytest.mark.parametrize("angle", [30.0, 60.0])
@pytest.mark.parametrize("tip", [0.1, 0.2, 0.5])
def test_sections_of_a_flat_tip_are_exact(angle, tip):
    """Against sections worked out by hand, at depths where the inward corner's arc is far smaller than the
    tip, about as large and far larger, and wherever the outline starts and whichever way it runs."""
    profile = VProfile.from_tool(vbit(angle, tip))
    r0 = tip / 2
    for h in (0.0, 0.002, 0.01, 0.03, 0.1, 0.2, 0.4, 1.0, 2.0):
        ht = h * profile.tan
        allowed = 2 * (ht + r0) * inlay_budget.ARC + inlay_budget.PLUG_CORNER * r0 + 1e-6    # the error budget's share
        exact = {which: exact_ell(r0, ht, which) for which in ("pocket", "plug", "common")}
        for ring in (ELL, ELL[2:] + ELL[:2], (ELL[4:] + ELL[:4])[::-1]):
            s = inlay.flat_tip_sections(Polygon(ring), profile, h)
            for which in exact:
                assert apart(getattr(s, which), exact[which]) <= allowed, (h, ring[0], which)
            assert s.common.buffer(allowed).covers(s.pocket) and s.plug.buffer(allowed).covers(s.common)
            assert s.inset.buffer(allowed).covers(s.pocket) and s.error < 1e-5


def test_close_points_of_a_drawing_are_merged():
    """Offsets leave out points that are close together and tilt the edge beside them. The drawing is read
    without such points, so both boards and the check work from the same outline."""
    worn = [[12, 12], [24, 12], [24, 21.995], [23.995, 22], [18, 22], [18.004, 17], [18, 16.996], [12, 17]]
    spec = pair([worn])
    pts = shapely.get_coordinates(spec.shape)
    assert len(pts) - 1 == 6 and np.hypot(*np.diff(pts, axis=0).T).min() >= 0.02
    assert apart(spec.shape, Polygon(worn)) < 0.02
    assert spec.regions[0].polygon.equals(Polygon(worn))                       # the drawing as drawn stays on record
    # an outline too small to be merged is left as it is, and refused where the tip cannot make it
    dot = [[20, 20], [20.01, 20], [20.01, 20.01], [20, 20.01]]
    assert len(shapely.get_coordinates(pair([dot]).shape)) == 5
    assert problem([dot]).code == "FEATURE_TOO_THIN"
    # a bit so wide that its offsets would leave out points further apart than that
    wide = Tool("v-test", "vbit", 12.0, 1, 6.0, {"wood": Preset(18000, 180, 50, 0.5)}, angle=120.0, tip_flat=0.2)
    config = inlay.PairConfig(MACHINE, {**TOOLS, "v-test": wide})
    assert problem([ELL], vbit="v-test", config=config, stock=(60, 60)).code == "INLAY_FIT_UNRESOLVED"


def test_sections_of_a_pointed_bit_are_the_drawing_narrowed():
    profile = VProfile.from_tool(vbit(30.0, 0.0))
    s = inlay.flat_tip_sections(Polygon(ELL), profile, 0.5)
    assert s.pocket.equals(s.inset) and s.plug.equals(s.inset) and s.common.equals(s.inset) and s.error == 0
    assert inlay.symmetric_tip_relief(Polygon(ELL), profile, 1.0, 0.8) == ([], [], [])


def test_relief_passes():
    shape, profile = Polygon(ELL), VProfile.from_tool(vbit(30.0, 0.2))
    pocket, plug, thin = inlay.symmetric_tip_relief(shape, profile, 1.0, 0.8)
    assert (len(pocket), len(plug), len(thin)) == (1, 5, 0)     # one chain a corner: the tool stays down
    sec = inlay.Sections(shape, profile)
    r0 = profile.r0
    # the inward corner on the pocket, only as deep as the tip's radius reaches up the wall
    depths = [d for d, _ in pocket[0]]
    assert depths == pytest.approx(np.arange(1, len(depths) + 1) * 0.01) and depths[-1] == pytest.approx(0.37, abs=0.011)
    for d, pts in pocket[0][::6]:
        assert all(math.dist(p, (18, 17)) < 0.5 for p in pts)
        assert shapely.distance(shapely.points(pts), sec.at(d).common.boundary) == pytest.approx(r0 + inlay.GUARD, abs=2e-5)
        assert sec.at(d).common.covers(LineString(pts))
    # the outward corners on the plug, from its top to the depth it goes into the pocket
    for chain in plug:
        depths = [d for d, _ in chain]
        assert depths == pytest.approx(np.arange(1, 81) * 0.01)
        for d, pts in chain[::10]:
            assert LineString(pts).distance(sec.at(0.8 - d).common) == pytest.approx(r0 + inlay.GUARD, abs=2e-5)
    # every move between two passes of a chain is clear of the section at the level it is made on
    for chain in plug:
        for (d0, a), (_, b) in zip(chain[:-1], chain[1:]):
            assert LineString([a[-1], b[0]]).distance(sec.at(0.8 - d0).common) >= r0 - 1e-9


def test_no_passes_where_they_would_cut_nothing():
    """A flattened curve has a corner at every point. The carving leaves less there than the passes' guard."""
    n = 96
    circle = Polygon([(20 + 3 * math.cos(2 * math.pi * k / n), 18 + 3 * math.sin(2 * math.pi * k / n)) for k in range(n)])
    assert inlay.symmetric_tip_relief(circle, VProfile.from_tool(vbit(30.0, 0.2)), 0.3, 0.2) == ([], [], [])


# ---------------------------------------------------------------- the planned pair, as cut

@pytest.mark.parametrize("angle, tip", [(30.0, 0.2), (60.0, 0.2), (60.0, 0.3), (30.0, 0.5), (30.0, 0.0)])
def test_pair_fits(angle, tip):
    plan = planned("ell", angle, tip)
    assert [f.number for f in plan.files] == [1, 2, 3, 4]
    d = plan.depths
    assert (d.pocket, d.insertion, d.plug_cut) == (1.0, 0.8, 1.8)
    # the whole coupon for the owned tip and the pointed bit, a strip for the others (the simulation is exact
    # and takes its time; tests/test_inlay_fit.py checks whole pairs)
    x, y, hp, hm, over = cut(plan) if tip in (0.2, 0.0) and angle == 30.0 else cut(plan, STRIP)
    assert hp.min() == pytest.approx(-1.0, abs=1e-5) and hm.min() == pytest.approx(-1.8, abs=1e-5)
    assert over.max() < 0.012
    assert_sections(plan, x, y, hp, hm, (0.0, 0.3, 0.6, 0.8))
    floor = shapely.contains_xy(plan.spec.shape.buffer(-(plan.profile.r0 + plan.profile.tan + 0.1)), x, y)
    assert floor.any() and -over[floor].max() <= 0.2 + 1e-5 and -over[floor].min() >= 0.15
    # close up at an outward and at the inward corner
    for at in ((12, 12), (18, 17)):
        x, y, hp, hm, over = cut(plan, (at[0] - 0.6, at[1] - 0.6, at[0] + 0.9, at[1] + 0.9), 0.01)
        assert over.max() < 0.012
        assert_sections(plan, x, y, hp, hm, (0.0, 0.1, 0.3, 0.8), margin=0.006)


@pytest.mark.parametrize("angle", [30.0, 60.0])
def test_without_corner_passes_the_plug_does_not_go_in(angle):
    """The laboratory's finding, reproduced: a 0.2 mm tip leaves r0 * (1 - 1/sqrt 2) / tan at a right angle."""
    t = math.tan(math.radians(angle / 2))
    expect = 0.1 * (1 - 1 / math.sqrt(2)) / t
    assert expect == pytest.approx({30.0: 0.10931, 60.0: 0.05073}[angle], abs=1e-5)
    window = lambda at: (at[0] - 0.6, at[1] - 0.6, at[0] + 0.9, at[1] + 0.9)
    plug = cut(planned("ell", angle, 0.2, ("plug_corners",)), window((12, 12)), 0.01)[4]
    assert plug.max() == pytest.approx(expect, abs=0.003)
    pocket = cut(planned("ell", angle, 0.2, ("pocket_corners",)), window((18, 17)), 0.01)[4]
    assert pocket.max() == pytest.approx(expect, abs=0.2 * expect) and pocket.max() > 0.04


def test_without_floor_clearing_or_mirror_the_plug_does_not_go_in():
    # a corner of the pocket's floor, where the round flat cutter does not reach
    assert cut(planned("ell", 30.0, 0.2, ("rest",)), (12.3, 12.3, 13.3, 13.3))[4].max() > 0.5
    # unmirrored, the plug's solid part sits where the base board is not cut
    assert cut(planned("ell", 30.0, 0.2, ("mirror",)), (25, 13.5, 27, 14.5))[4].max() > 0.5


def test_line_too_thin_for_the_tip_is_cleared_from_the_plug():
    plan = planned("spur", 30.0, 0.2)
    assert plan.counts["thin"] == 1 and plan.fine_details
    labels = by_label(plan, 4)
    assert list(labels) == ["V carving", "V floor clearing", "Corner matching", "Thin part clearing"]
    assert lifts(labels["Thin part clearing"]) == 1
    window = (21.5, 15.5, 25.5, 17.0)
    x, y, hp, hm, over = cut(plan, window, 0.01)
    assert over.max() < 0.012
    assert_sections(plan, x, y, hp, hm, (0.0, 0.3, 0.5, 0.7, 0.8), margin=0.006)
    # the line is in the pocket with the depth its width allows: (0.5 - 0.2) / (2 tan 15)
    on_line = (np.abs(y - 16.25) < 0.006) & (np.abs(x - 23.5) < 0.5)
    assert hp[on_line] == pytest.approx(-plan.profile.depth_for_width(0.5), abs=1e-4)
    assert plan.profile.depth_for_width(0.5) == pytest.approx(0.55981, abs=1e-5)
    # left out, the plug keeps the line higher than the pocket is deep
    assert cut(planned("spur", 30.0, 0.2, ("thin",)), (23, 16, 24, 16.5), 0.01)[4].max() > 0.15


def test_islands_and_separate_shapes():
    plan = planned("letters", 30.0, 0.2)
    x, y, hp, hm, over = cut(plan)
    assert over.max() < 0.012
    assert_sections(plan, x, y, hp, hm, (0.0, 0.4, 0.8))
    island = shapely.contains_xy(box(15.5, 15.5, 16.5, 18.5), x, y)
    # too narrow for the flat cutter: the V-bit clears them on the plug, leaving ridges of at most FINE
    between = shapely.contains_xy(box(21, 13, 22, 21), x, y)
    for where in (island, between):
        assert hp[where].min() == 0.0
        assert hm[where].min() >= -1.8 - 1e-5 and hm[where].max() <= -1.8 + inlay.FINE + 1e-5


# ---------------------------------------------------------------- files, cutters, order

def findings(plan):
    done: dict[str, list] = {}
    out = []
    for f in plan.files:
        prog = gcode.parse(f.text, strict=True)
        stock = plan.base if f.role == "pocket" else plan.board
        assert f.stock is not None and f.stock.thickness == (stock.thickness + f.raised)
        out += [(f.name, x) for x in check.check(prog, MACHINE, f.stock, f.tool, f.tool.preset("wood"),
                                                 strict_inlay=True, before=done.get(f.role), faced=f.raised)]
        done.setdefault(f.role, []).append((inlay_package._raised(prog, f.raised), f.tool))
    return out


@pytest.mark.parametrize("vbit_id", ["v-30deg-1f", "v-45deg-1f", "v-60deg-1f"])
def test_files_pass_the_strict_check(vbit_id):
    plan = inlay.plan_pair(pair([ELL], vbit=vbit_id))
    assert [f.name for f in plan.files] == [
        "coupon_01_pocket_flat-4mm-2f.nc", f"coupon_02_pocket_{vbit_id}.nc",
        "coupon_03_plug_flat-4mm-2f.nc", f"coupon_04_plug_{vbit_id}.nc"]
    found = findings(plan)
    assert not [(n, x.text) for n, x in found if x.level != "INFO"]
    assert sum("Deepest V-bit cut per pass" in x.text for _, x in found) == 2
    for f in plan.files:
        preset = f.tool.preset("wood")
        prog = gcode.parse(f.text, strict=True)
        feeds = {s.feed for s in prog.segments if not s.rapid}
        assert max(feeds) <= preset.feed and all(tp.rpm == preset.rpm for tp in f.toolpaths)   # never above the library
        assert f.text.isascii() and prog.segments[0].start[:2] == prog.segments[0].end[:2]
    assert plan.files[1].descent > 0 and plan.files[0].descent == 0
    assert max(plan.budget.values()) < 0.0025 and sum(plan.budget.values()) <= 0.004


def test_plug_carrier_is_cut_out_last_with_tabs():
    plan = planned("ell", 30.0, 0.2)
    flat = by_label(plan, 3)
    assert list(flat) == ["Clearing around the plug", "Cut out the plug's carrier, tabs hold it"]
    moves = flat["Cut out the plug's carrier, tabs hold it"].moves
    assert min(m.z for m in moves) == pytest.approx(-10.8)             # 0.8 mm into the spoilboard
    assert sum(1 for m in moves if m.z == pytest.approx(-8.0)) >= 8     # four tabs, 2 mm high
    xs, ys = [m.x for m in moves if m.z < 0], [m.y for m in moves if m.z < 0]
    cx0, cy0, cx1, cy1 = plan.mirror(plan.carrier).bounds
    assert (min(xs), min(ys), max(xs), max(ys)) == pytest.approx((cx0 - 2, cy0 - 2, cx1 + 2, cy1 + 2), abs=1e-6)
    assert plan.carrier.bounds == (6, 6, 30, 28) and plan.clearing.bounds == (2, 2, 34, 32)
    # on the plug board everything is mirrored left to right: the L's upright, drawn at X 12..18, is at X 22..28.
    # The carving at full depth runs along its wall at X 22, on the open side, and nowhere along X 18
    deep = [(m.x, m.y) for m in by_label(plan, 4)["V carving"].moves if m.z < -1.79]
    assert min(x for x, _ in deep) > 5.9 and max(x for x, _ in deep) < 38.1
    wall = 22 - (plan.profile.r0 + 1.0 * plan.profile.tan)      # the wall goes on outward below the drawing's level
    assert wall == pytest.approx(21.6321, abs=1e-4)
    along = sorted(y for x, y in deep if abs(x - wall) < 1e-4)
    assert along[0] == pytest.approx(17 + 22 - wall, abs=1e-4) and along[-1] == pytest.approx(22, abs=1e-4)
    assert not any(17 < x < 19 and 17 < y < 23 for x, y in deep)


def moves(tp) -> list[tuple]:
    return [(m.x, m.y, m.z, m.rapid) for m in tp.moves]


def test_facing_is_the_first_block_of_the_plug_s_flat_file():
    plain, faced = inlay.plan_pair(pair([ELL])), inlay.plan_pair(pair([ELL], plug_face_depth=0.3))
    assert [f.name for f in faced.files] == [f.name for f in plain.files]
    assert faced.board.thickness == pytest.approx(9.7) and plain.board.thickness == 10
    three = faced.files[2]
    assert (three.number, three.raised, three.stock.thickness) == (3, 0.3, 10)
    assert [f.raised for f in faced.files] == [0, 0, 0.3, 0]
    facing, *rest = three.toolpaths
    assert [tp.label for tp in three.toolpaths] == ["Face the inlay board", "Clearing around the plug",
                                                     "Cut out the plug's carrier, tabs hold it"]
    feed = [m for m in facing.moves if not m.rapid]
    assert min(m.z for m in feed) == pytest.approx(-0.3)
    on = [m for m in feed if m.z == pytest.approx(-0.3)]
    # the centre runs along the board's edges, so the cutter faces past them, and never leaves the board
    assert (min(m.x for m in on), min(m.y for m in on), max(m.x for m in on), max(m.y for m in on)) == pytest.approx(
        (0, 0, 40, 36), abs=1e-6)
    assert "(Face the inlay board)" in three.text and three.text.index("(Face the inlay board)") < three.text.index(
        "(Clearing around the plug)")
    # the rest of the file is planned on the faced board and runs from the same zero, as deep again as the
    # facing went: the clearing is the plain plan's, lowered; the V-bit's file is unchanged
    lowered = [(x, y, z if r else z - 0.3, r) for x, y, z, r in moves(plain.files[2].toolpaths[0])]
    assert all(a[:3] == pytest.approx(b[:3], abs=1e-9) and a[3] == b[3]
               for a, b in zip(moves(rest[0]), lowered, strict=True))
    assert min(m.z for m in rest[1].moves) == pytest.approx(-10.8)     # still 0.8 mm into the spoilboard
    for a, b in zip(faced.files[3].toolpaths, plain.files[3].toolpaths, strict=True):
        assert moves(a) == moves(b)
    assert faced.files[3].descent == plain.files[3].descent
    assert "(Material: wood, 40 x 36 x 9.7 mm)" in faced.files[3].text
    assert not [(n, x.text) for n, x in findings(faced) if x.level != "INFO"]
    assert cut(faced, STRIP)[4].max() < 0.012


def test_clearing_the_whole_board_outside_the_drawing():
    plan = inlay.plan_pair(pair([ELL], plug_face_depth=0.3, clear_outside=True))
    assert not plan.spec.cut_carrier and plan.clearing.bounds == (0, 0, 40, 36)
    assert [tp.label for tp in by_label(plan, 3).values()] == [
        "Face the inlay board", "Clearing the board outside the plug"]
    assert "Cut out" not in "".join(f.text for f in plan.files)
    c = plan.depths.plug_cut
    for f in plan.files[2:]:                            # every move of the plug's files stays on the board
        xy = [(m.x, m.y) for tp in f.toolpaths for m in tp.moves]
        assert min(min(p) for p in xy) >= -1e-9 and max(x for x, _ in xy) <= 40 + 1e-9
        assert max(y for _, y in xy) <= 36 + 1e-9
    assert min(m.z for tp in plan.files[2].toolpaths for m in tp.moves) == pytest.approx(-c - 0.3)
    # the plug board as it lies on the machine, from its faced surface: everything outside the plug's widest
    # outline is cut to the plug's bottom, up to the board's edges
    files = [(inlay_package._raised(gcode.parse(f.text, strict=True), f.raised), f.tool) for f in plan.files[2:]]
    cell = 0.1
    hm = sweep.surface(sweep.join([sweep.cuts(p, t) for p, t in files]), 0.0, 0.0, cell, 400, 360)
    x, y = np.meshgrid((np.arange(400) + 0.5) * cell, (np.arange(360) + 0.5) * cell)
    widest = plan.mirror(plan.spec.shape.buffer(plan.depths.backing_gap * plan.profile.tan + 0.05))
    outside = ~shapely.contains_xy(widest, x, y)
    assert hm[outside].min() >= -c - 1e-6 and hm[outside].max() <= -c + inlay.FINE + 1e-6
    plug_top = shapely.contains_xy(plan.mirror(plan.spec.shape.buffer(-0.3)), x, y)
    assert hm[plug_top].max() == pytest.approx(0, abs=1e-9)    # the faced surface: the facing is the plug's top
    assert not [(n, x.text) for n, x in findings(plan) if x.level != "INFO"]
    assert cut(plan, STRIP)[4].max() < 0.012


def test_clearing_the_whole_board_needs_only_1_mm_beside_the_plug():
    small = [[10, 10], [35, 10], [35, 30], [10, 30]]          # 25 x 20 mm on a 45 x 40 mm board
    assert problem([small], stock=(45, 40)).code == "INLAY_OUTSIDE_STOCK"
    assert problem([small], stock=(45, 40), cut_carrier=False).code == "INLAY_OUTSIDE_STOCK"
    plan = inlay.plan_pair(pair([small], stock=(45, 40), clear_outside=True))
    assert [f.number for f in plan.files] == [1, 2, 3, 4]
    assert not [(n, x.text) for n, x in findings(plan) if x.level != "INFO"]
    # the plug's widest outline, the drawing widened by its wall below it, 1 mm inside every edge
    wall = plan.depths.backing_gap * plan.profile.tan
    assert problem([[[x - 9.1 + wall, y] for x, y in small]], stock=(45, 40), clear_outside=True).code == (
        "INLAY_OUTSIDE_STOCK")                                  # 0.9 mm
    near = inlay.plan_pair(pair([[[x - 8.9 + wall, y] for x, y in small]], stock=(45, 40), clear_outside=True))
    assert not [(n, x.text) for n, x in findings(near) if x.level != "INFO"]


def test_order_of_the_v_work():
    plan = planned("ell", 30.0, 0.2)
    assert list(by_label(plan, 2)) == ["V carving", "V floor clearing", "Corner matching"]
    assert list(by_label(plan, 4)) == ["V carving", "V floor clearing", "Corner matching"]
    assert plan.counts == {"pocket_corners": 1, "plug_corners": 5, "thin": 0}
    assert lifts(by_label(plan, 2)["Corner matching"]) == 1 and lifts(by_label(plan, 4)["Corner matching"]) == 5
    assert plan.flat_floor and not plan.fine_details
    assert plan.outline_change["outward"] == pytest.approx(0.1 * (math.sqrt(2) - 1), abs=1e-4)
    assert plan.outline_change["inward"] == pytest.approx(0.1 * (1 - 1 / math.sqrt(2)), abs=1e-4)


def test_v_only_and_a_smaller_flat_cutter():
    v_only = planned("ell", 30.0, 0.2, clear=None)
    assert [f.number for f in v_only.files] == [2, 4] and v_only.flat is None
    assert cut(v_only, STRIP)[4].max() < 0.012
    assert not [x.text for _, x in findings(v_only) if x.level != "INFO"]
    # the 2 mm cutter clears, but is too short to cut the 10 mm board through
    small = inlay.plan_pair(pair([ELL], clear="flat-2mm-2f", cut_carrier=False))
    assert [f.name.split("_", 1)[1] for f in small.files] == [
        "01_pocket_flat-2mm-2f.nc", "02_pocket_v-30deg-1f.nc", "03_plug_flat-2mm-2f.nc", "04_plug_v-30deg-1f.nc"]
    assert list(by_label(small, 3)) == ["Clearing around the plug"]
    assert cut(small, STRIP)[4].max() < 0.012
    with pytest.raises(InlayProblem) as e:
        inlay.plan_pair(pair([ELL], clear="flat-2mm-2f"))
    assert e.value.code == "INLAY_CHECK_FAILED"
    assert "'flat-2mm-2f' cuts 8 mm deep, this pair needs 10.8 mm from it." in e.value.text


def test_floor_too_narrow_for_the_flat_cutter_is_left_to_the_v_bit():
    narrow = [[12, 12], [15.5, 12], [15.5, 22], [12, 22]]
    plan = inlay.plan_pair(pair([narrow], stock=(32, 36)))
    assert [f.number for f in plan.files] == [2, 3, 4]      # no pocket clearing file, the carrier still needs 03
    assert cut(plan)[4].max() < 0.012


def test_floor_rows_are_linked_inside_the_region_only():
    u = box(0, 0, 9, 6).difference(box(3, 2, 6, 6))
    rows = inlay._hatch(u, 0.5)
    paths = inlay._serpentine(rows, u, (0.0, 0.0))
    assert len(rows) > 20 and len(paths) <= 3                       # the bar and the two legs
    assert all(u.buffer(1e-6).covers(LineString(p)) for p in paths)
    assert sum(LineString(p).length for p in paths) < sum(LineString(r).length for r in rows) + 0.5 * len(rows) + 6
    # in a planned file: far fewer entries than rows
    plan = planned("ell", 30.0, 0.2, clear=None)
    floor = by_label(plan, 2)["V floor clearing"]
    assert lifts(floor) <= 6
    assert max(math.dist((a.x, a.y), (b.x, b.y)) for a, b in zip(floor.moves[:-1], floor.moves[1:])
               if not a.rapid and not b.rapid and a.z == b.z and a.y != b.y) <= inlay.LINK


# ---------------------------------------------------------------- refusals

def problem(*a, config=None, **kw) -> InlayProblem:
    with pytest.raises(InlayProblem) as e:
        inlay.plan_pair(pair(*a, **kw), config)
    return e.value


def test_refuses_what_the_tip_cannot_follow():
    line = [[12, 12], [22, 12], [22, 16], [25, 16], [25, 16.25], [22, 16.25], [22, 22], [12, 22]]
    e = problem([{"label": "Leaf", "outer": line}])
    assert e.code == "FEATURE_TOO_THIN" and e.text.startswith("'Leaf' has a 0.25 mm line. This 0.2 mm tip needs at "
                                                              "least 0.3 mm here.")
    assert e.at is not None and 22 <= e.at[0] <= 25.01 and 15.9 <= e.at[1] <= 16.3
    neck = [[12, 12], [18, 12], [18, 16.9], [18.2, 16.9], [18.2, 12], [24, 12], [24, 22], [18.2, 22], [18.2, 17.1],
            [18, 17.1], [18, 22], [12, 22]]
    assert problem([neck]).code == "FEATURE_TOO_THIN"
    point = [[12, 12], [24, 14], [12, 16]]
    e = problem([{"label": "Thorn", "outer": point}])
    assert e.code == "INLAY_CORNER_LOSS" and "'Thorn' near X" in e.text and e.at == pytest.approx((24, 14), abs=0.2)
    # the same point is fine for a tip half as wide
    config = inlay.PairConfig(MACHINE, {**TOOLS, "v-test": vbit(30.0, 0.05)})
    assert inlay.plan_pair(pair([point], vbit="v-test", clear=None), config).fine_details


def test_refuses_without_room_tools_or_engine(monkeypatch):
    assert problem([ELL], stock=(35, 36)).code == "INLAY_OUTSIDE_STOCK"         # no room for the V-bit beside the clearing
    assert problem([[[p[0] - 1, p[1]] for p in ELL]]).code == "INLAY_OUTSIDE_STOCK"
    assert problem([ELL], stock=(900, 36)).code == "INLAY_OUTSIDE_STOCK"        # larger than the machine's clamp area
    e = problem([ELL], vbit="v-none")
    assert e.code == "INLAY_FILE" and "v-none" in e.text
    assert "flat cutter" in problem([ELL], clear="v-60deg-1f").text
    assert problem([ELL], machine="no-such-machine").code == "INLAY_FILE"
    # a bit so slender that the passes' guard alone uses up the height allowance
    config = inlay.PairConfig(MACHINE, {**TOOLS, "v-test": vbit(8.0, 0.2)})
    assert problem([ELL], vbit="v-test", config=config).code == "INLAY_FIT_UNRESOLVED"

    def missing():
        raise medial.EngineMissing("pyvoronoi is not installed")
    monkeypatch.setattr(medial, "_engine", missing)
    # the Python walk: the native kernel (ADR 0016) needs no pyvoronoi
    disabled = os.environ.get("GCODILE_NATIVE_DISABLE", "")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", f"{disabled},medial_paths" if disabled else "medial_paths")
    assert problem([ELL]).code == "INLAY_ENGINE_MISSING"
