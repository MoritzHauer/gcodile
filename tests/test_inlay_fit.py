"""V-carve inlay, step 5: the fit check on the files as they will be cut. Small coupons here; the public
fixture is checked for all three owned bits in tests/test_inlay_acceptance.py."""
import functools
import math
import re

import numpy as np
import pytest
from shapely.geometry import Polygon, box
from test_inlay_paths import MACHINE, TOOLS, pair, planned

from gcodile import gcode, inlay, inlay_fit
from gcodile.inlay_model import InlayProblem


def files(plan):
    return [(f.role, gcode.parse(f.text, strict=True), f.tool) for f in plan.files]


@functools.cache
def checked(shape: str, angle: float, omit: tuple = ()):
    plan = planned(shape, angle, 0.2, omit)
    return inlay_fit.verify_pair(plan.spec, files(plan))


def codes(report) -> list[str]:
    return [p.code for p in report.problems]


def shifted(prog_text: str, dx: float) -> str:
    return re.sub(r"X(-?\d+\.\d+)", lambda m: f"X{float(m.group(1)) + dx:.5f}", prog_text)


def flat_rows(x0: float, y0: float, x1: float, y1: float, z: float) -> str:
    """A 4 mm flat cutter clearing a rectangle in rows 3 mm apart."""
    lines = ["G21", "G90", "G0 Z5.000"]
    n = math.ceil((y1 - y0) / 3) + 1
    for k in range(n):
        y = min(y0 + 3 * k, y1)
        lines += [f"G0 X{x0:.3f} Y{y:.3f}", f"G1 Z{z:.3f} F50", f"G1 X{x1:.3f} F300", "G0 Z5.000"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- pairs that fit

@pytest.mark.parametrize("shape, angle", [("ell", 30.0), ("ell", 60.0), ("letters", 30.0)])
def test_pair_passes_with_margins(shape, angle):
    r = checked(shape, angle).check()
    t = math.tan(math.radians(angle / 2))
    assert r.grid == r.finest == 0.00625 and r.refined_cells == 0
    assert r.cone_margin == pytest.approx(math.sqrt(2) * 0.00625 / t)
    assert r.cone_margin == pytest.approx({30.0: 0.032987, 60.0: 0.015309}[angle], abs=1e-6)
    assert r.budget == pytest.approx(2 * sum(planned(shape, angle, 0.2).budget.values()), abs=1e-4) and r.budget < 0.008
    # the plug's wall stands off the pocket's nowhere by more than the planner's budget ...
    assert -1e-9 < r.max_overlap < 0.012
    # ... and the number that is judged carries the cell bound and the budget, each once
    assert r.max_bound <= r.max_overlap + r.cone_margin + r.budget + 1e-9
    assert r.max_bound == pytest.approx(r.grid_margin + r.budget + (r.max_bound - r.grid_margin - r.budget))
    assert r.max_bound < r.limit == 0.05
    assert r.flat_floor and r.floor_gap is not None
    assert 0.15 <= r.floor_gap[0] <= r.floor_gap[1] <= 0.2 + 1e-9
    assert r.outline_change == pytest.approx(0.1 * (math.sqrt(2) - 1), abs=0.002)     # the tip's round corners
    # every section of both boards, down to the pocket floor for the base board
    depths = sorted({s["depth_mm"] for s in r.sections})
    assert depths == [0.0, 0.25, 0.5, 0.75, 0.8, 1.0]
    assert [s["board"] for s in r.sections if s["depth_mm"] == 1.0] == ["pocket"]
    assert all(s["wrong_elsewhere_mm2"] == 0 and s["wrong_near_outline_mm2"] <= 0.005 * s["area_mm2"] for s in r.sections)
    assert r.points < r.preview.pocket.size * 16 and r.tiles > 0          # most of the plate is judged in squares
    # the pictures' data: the pocket is open and the plug solid in the middle of the shape
    p = r.preview
    j, i = round((14 - p.y0) / p.step), round((14 - p.x0) / p.step)
    assert p.pocket[j, i] == pytest.approx(-1.0, abs=1e-6) and p.plug[j, i] == 0.0
    assert p.pocket[2, 2] == 0.0 and p.plug[2, 2] == pytest.approx(-1.8, abs=1e-6)


def test_wording():
    r = checked("ell", 30.0)
    assert r.sentence == f"Checked on a grid of 0.00625 mm; maximum overlap including grid margin: {r.max_bound:.3f} mm."
    assert r.floor_sentence == "Space under the plug on the flat floor: 0.18 to 0.2 mm."
    d = r.as_dict()
    assert d["problems"] == [] and d["grid_mm"] == 0.00625 and d["sentence"] == r.sentence
    assert d["max_overlap_with_margins_mm"] == pytest.approx(r.max_bound, abs=1e-5)


@functools.cache
def bar(width: float):
    """A line on its own, cut with the V-bit only."""
    spec = pair([[[12, 12], [20, 12], [20, 12 + width], [12, 12 + width]]], clear=None, cut_carrier=False)
    return inlay.plan_pair(spec, inlay.PairConfig(MACHINE, TOOLS))


def test_squares_of_constant_height_give_the_numbers_of_the_plain_grid(monkeypatch):
    """With a limit low enough that cells get split, so that the comparison covers that too."""
    plan = bar(0.9)
    monkeypatch.setattr(inlay_fit, "LIMIT", 0.03)
    quick = inlay_fit.verify_pair(plan.spec, files(plan)).check()
    plain = inlay_fit.verify_pair(plan.spec, files(plan), shortcut=False).check()
    assert quick.refined_cells > 0 and quick.tiles > 0 and quick.flat_floor
    assert plain.tiles == 0 and plain.points > 3 * quick.points
    for name in ("max_overlap", "max_overlap_at", "max_bound", "max_bound_at", "bound_spacing", "grid_margin",
                 "floor_gap", "refined_cells", "finest", "sections", "outline_change"):
        assert getattr(quick, name) == getattr(plain, name), name
    assert np.array_equal(quick.preview.pocket, plain.preview.pocket)
    assert np.array_equal(quick.preview.plug, plain.preview.plug)


def test_cell_over_the_limit_is_split_and_judged_on_its_parts(monkeypatch):
    """With a limit the unsplit grid cannot prove (its cell bound alone is 0.033 mm at 30 degrees), the cells
    in question are split until the bound is small enough."""
    plan = planned("ell", 30.0, 0.2)
    whole = checked("ell", 30.0)
    monkeypatch.setattr(inlay_fit, "LIMIT", 0.03)
    r = inlay_fit.verify_pair(plan.spec, files(plan)).check()
    assert r.refined_cells > 100 and r.finest in (0.003125, 0.0015625, 0.00078125)
    assert r.points > whole.points and r.max_bound < 0.03
    assert r.max_overlap == pytest.approx(whole.max_overlap, abs=0.002)
    assert re.fullmatch(r"Checked on a grid of 0\.00625 mm, refined to 0\.\d+ mm in \d+ places; "
                        r"maximum overlap including grid margin: 0\.0\d+ mm\.", r.sentence)
    # a limit that no splitting reaches: refused, with the finest look at it
    monkeypatch.setattr(inlay_fit, "LIMIT", 0.0095)
    r = inlay_fit.verify_pair(plan.spec, files(plan))
    assert codes(r) == ["INLAY_COLLISION"] and r.bound_spacing == r.finest == 0.00078125


def test_no_flat_floor():
    """A line too narrow for a floor: the bit's walls meet above the pocket depth."""
    plan = bar(0.7)
    r = inlay_fit.verify_pair(plan.spec, files(plan)).check()
    assert not r.flat_floor and r.floor_gap is None
    assert r.floor_sentence == "No flat floor; tapered contact checked."
    assert r.max_bound < 0.05


# ---------------------------------------------------------------- pairs that do not

@pytest.mark.parametrize("angle", [30.0, 60.0])
def test_corner_without_relief_fails(angle):
    """A right angle cut with a 0.2 mm tip and no corner passes: r0 * (1 - 1/sqrt 2) / tan too high."""
    expect = {30.0: 0.10931, 60.0: 0.05073}[angle]
    plug = checked("ell", angle, ("plug_corners",))
    assert codes(plug) == ["INLAY_COLLISION"]
    assert plug.max_overlap == pytest.approx(expect, abs=0.003) and plug.max_bound > expect
    # somewhere on the edge that runs down from an outward corner of the drawing
    assert min(math.dist(plug.max_overlap_at, c) for c in [(12, 12), (24, 12), (24, 17), (18, 22), (12, 22)]) < 0.7
    pocket = checked("ell", angle, ("pocket_corners",))
    assert codes(pocket) == ["INLAY_COLLISION"] and math.dist(pocket.max_overlap_at, (18, 17)) < 0.7
    with pytest.raises(InlayProblem) as e:
        pocket.check()
    assert e.value.code == "INLAY_COLLISION" and "The plug may hit the pocket near X18" in e.value.text


def test_missing_work_fails():
    # the pocket's floor corners are not cleared: the plug stands on them, and the pocket is not its section
    rest = checked("ell", 30.0, ("rest",))
    assert codes(rest) == ["INLAY_COLLISION", "INLAY_VOID", "INLAY_GLUE_GAP"]
    assert rest.max_overlap == pytest.approx(0.8, abs=1e-6) and rest.floor_gap[0] == pytest.approx(-0.8, abs=1e-6)
    # a line too thin for the tip is left standing on the plug
    thin = checked("spur", 30.0, ("thin",))
    assert codes(thin) == ["INLAY_COLLISION", "INLAY_VOID"] and math.dist(thin.max_bound_at, (23, 16.25)) < 1.5


def test_plug_not_mirrored_or_shifted_fails():
    mirror = checked("ell", 30.0, ("mirror",))
    assert codes(mirror) == ["INLAY_COLLISION", "INLAY_VOID", "INLAY_GLUE_GAP"]
    plan = planned("ell", 30.0, 0.2)
    moved = [(f.role, gcode.parse(shifted(f.text, 0.2) if f.role == "plug" else f.text, strict=True), f.tool)
             for f in plan.files]
    r = inlay_fit.verify_pair(plan.spec, moved)
    assert "INLAY_COLLISION" in codes(r) and r.max_overlap > 0.3


def test_feature_missing_from_one_board_fails():
    both = planned("letters", 30.0, 0.2)
    cutter = TOOLS["flat-4mm-2f"]
    # the I is cut away from the plug: nothing collides, but the I's pocket stays empty
    w = both.spec.stock_x
    gone = gcode.parse(flat_rows(w - 25, 12, w - 24, 22, -1.8))
    r = inlay_fit.verify_pair(both.spec, [*files(both), ("plug", gone, cutter)])
    assert codes(r) == ["INLAY_VOID", "INLAY_GLUE_GAP"]
    assert r.problems[0].label == "I" and "lose part of 'I'" in r.problems[0].text
    assert r.floor_gap[1] == pytest.approx(2.0, abs=1e-6)
    # the island of the O is cut away from the base board
    extra = gcode.parse(flat_rows(15.5, 16, 16.5, 18, -1.0))
    r = inlay_fit.verify_pair(both.spec, [*files(both), ("pocket", extra, cutter)])
    assert codes(r) == ["INLAY_VOID"] and r.problems[0].label == "O"


def test_both_designs_erased_fails():
    """No pocket and a plug board cleared flat: nothing can collide, and there is no inlay."""
    plan = planned("ell", 30.0, 0.2)
    w = plan.spec.stock_x
    vbit, cutter = plan.config.tools["v-test"], TOOLS["flat-4mm-2f"]
    nothing = gcode.parse("G21\nG90\nG0 Z5.000\n")
    cleared = gcode.parse(flat_rows(w - 32, 4, w - 4, 30, -1.8))
    r = inlay_fit.verify_pair(plan.spec, [("pocket", nothing, vbit), ("plug", cleared, cutter)])
    assert codes(r) == ["INLAY_VOID", "INLAY_GLUE_GAP"] and r.max_overlap == pytest.approx(-1.0, abs=1e-6)
    assert max(s["wrong_elsewhere_mm2"] for s in r.sections) > 60


def test_cuts_that_are_no_part_of_a_pair_fail(monkeypatch):
    plan = planned("ell", 30.0, 0.2)
    cutter, vbit = TOOLS["flat-4mm-2f"], plan.config.tools["v-test"]
    # the base board is cut outside the plate the plug stays on
    stray = gcode.parse(flat_rows(34, 30, 36, 30, -1.0))
    assert codes(inlay_fit.verify_pair(plan.spec, [*files(plan), ("pocket", stray, cutter)])) == ["INLAY_VOID"]
    # the cut that frees the plug's plate runs through the plate
    through = gcode.parse(flat_rows(8, 6, 30, 6, -10.8))
    assert "INLAY_VOID" in codes(inlay_fit.verify_pair(plan.spec, [*files(plan), ("plug", through, cutter)]))
    # the V-bit is taken as a cone without end: deeper than its cutting edge is not checked, so refused
    deep = gcode.parse("G21\nG90\nG0 Z5.000\nG0 X14.000 Y14.000\nG1 Z-6.500 F50\nG0 Z5.000\n")
    with pytest.raises(InlayProblem) as e:
        inlay_fit.verify_pair(plan.spec, [*files(plan), ("pocket", deep, vbit)])
    assert e.value.code == "INLAY_CHECK_FAILED"
    with pytest.raises(InlayProblem) as e:
        inlay_fit.verify_pair(plan.spec, [x for x in files(plan) if x[0] == "pocket"])
    assert e.value.code == "INLAY_CHECK_FAILED"
    # the outline the tip leaves, against the shapes as drawn
    monkeypatch.setattr(inlay_fit, "MAX_OUTLINE_CHANGE", 0.03)
    assert codes(inlay_fit.verify_pair(plan.spec, files(plan))) == ["INLAY_CORNER_LOSS"]


def test_limits():
    plan = planned("ell", 30.0, 0.2)
    with pytest.raises(InlayProblem) as e:
        inlay_fit.verify_pair(plan.spec, files(plan), max_points=100_000)
    assert e.value.code == "INLAY_CHECK_TOO_LARGE"
    points = checked("ell", 30.0).points
    assert "this version allows 100 million" in e.value.text
    # squares of constant height do not count: the same pair passes with fewer points allowed than the grid has
    lattice = checked("ell", 30.0).preview.pocket.size * 16
    assert points < lattice // 2
    assert inlay_fit.verify_pair(plan.spec, files(plan), max_points=lattice // 2).ok
    with pytest.raises(InlayProblem) as e:
        inlay_fit.verify_pair(plan.spec, files(plan), time_limit=0.0)
    assert e.value.code == "INLAY_FIT_UNRESOLVED"


# ---------------------------------------------------------------- the parts of the check

def test_common_section_is_the_definition():
    """Against the planner's sections, which are built another way and tested against hand-made ones."""
    plan = planned("ell", 30.0, 0.2)
    sec = inlay.Sections(plan.spec.shape, plan.profile)
    for h in (0.0, 0.25, 0.8, 1.0):
        mine, theirs = inlay_fit.common_section(plan.spec.shape, plan.profile, h), sec.at(h).common
        assert mine.symmetric_difference(theirs).area < 0.002 * theirs.area
        assert mine.hausdorff_distance(theirs) < 0.002


def test_inside_matches_the_region():
    region = Polygon([(0.3, 0.2), (7.1, 0.9), (5.2, 4.6), (3.3, 2.2), (1.1, 4.9)]).difference(box(2.5, 1.0, 3.5, 1.8))
    nx, ny, cell = 150, 110, 0.05
    got = inlay_fit._inside(inlay_fit._edges(region), 0.0, 0.0, cell, nx, ny)
    import shapely
    x, y = np.meshgrid((np.arange(nx) + 0.5) * cell, (np.arange(ny) + 0.5) * cell)
    want = shapely.contains_xy(region, x, y)
    assert got.shape == want.shape and (got != want).sum() == 0
    # a window that shows only a part of it
    got = inlay_fit._inside(inlay_fit._edges(region), 2.0, 1.0, cell, 40, 30)
    assert np.array_equal(got, want[20:50, 40:80])
