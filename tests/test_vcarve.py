"""The V-carve operation (gcodile/vcarve.py), proven through the exact sweep of its parsed G-code."""
import random

import numpy as np
import pytest
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box

from gcodile import Job, Stock, gcode, sweep
from gcodile.check import check
from gcodile.config import load_machine, load_tools
from gcodile.inlay_model import VProfile
from gcodile.post import to_gcode
from gcodile.vcarve import QUAD, Cutting, VCarve, cap_region, carve_lines, closed_walk, simplify

MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
STOCK = Stock(80, 62, 10)
NOTCH = Polygon([(20, 20), (50, 20), (50, 28), (54, 28), (54, 29), (50, 29), (50, 42), (43, 42), (43, 36), (38, 36),
                 (38, 42), (20, 42)], [[(28, 27), (34, 27), (34, 33), (28, 33)]])
BITS = [("v-30deg-1f", 3.0), ("v-45deg-1f", 2.74), ("v-60deg-1f", 1.72)]
EPS = 0.004     # mm: points this close to a section's edge are not judged


def carve(region, tool_id: str, depth: float, **kw):
    job = Job("carve", MACHINE, STOCK, tools=TOOLS)
    tp = VCarve(region, tool_id, depth, **kw).generate(job)
    prog = gcode.parse(to_gcode(job, [tp], precision=5), strict=True)
    return tp, prog, sweep.cuts(prog, TOOLS[tool_id])


def scatter(region, n: int, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x0, y0, x1, y1 = region.bounds
    return np.column_stack([rng.uniform(x0, x1, n), rng.uniform(y0, y1, n)])


def sections_match(region, profile: VProfile, depth: float, ref: float, z: np.ndarray, pts: np.ndarray,
                   heights: list[float]) -> None:
    """At every height the material removed is the region, narrowed by the wall slope and with its corners
    rounded by the flat tip, computed from the drawing alone. Not judged: the floor inside the cap contour
    (its clearing is proven in test_vcarve_clearing.py), and points within EPS of a section's edge."""
    points = shapely.points(pts)
    floor = cap_region(region, profile, depth, ref)
    walls = ~shapely.covers(floor, points)
    for h in heights:                      # h mm below the reference height
        grown = region.buffer(-h * profile.tan, quad_segs=QUAD)
        section = grown.buffer(-profile.r0, quad_segs=QUAD).buffer(profile.r0, quad_segs=QUAD) if h >= 0 else grown
        inside = shapely.covers(section.buffer(-EPS), points) & walls
        outside = ~shapely.covers(section.buffer(EPS), points)
        level = ref - h
        assert inside.sum() > 20 and outside.sum() > 20
        assert (z[inside] <= level + 1e-6).all(), f"material left at Z{level:g}"
        assert (z[outside] > level - 1e-6).all(), f"cut outside the section at Z{level:g}"


@pytest.mark.parametrize("tool_id,depth", BITS)
def test_the_public_shape_is_carved_to_its_sections(tool_id, depth):
    _, prog, cuts = carve(NOTCH, tool_id, depth)
    profile = VProfile.from_tool(TOOLS[tool_id])
    pts = scatter(NOTCH.buffer(1.0), 6000)
    z = sweep.heights_at(cuts, pts)
    sections_match(NOTCH, profile, depth, 0.0, z, pts, [0.0, 0.25, 0.5, 1.0, depth - 0.3, depth - 0.01])
    assert z.min() == pytest.approx(-depth, abs=1e-5)
    # the 1 mm spur is as deep as its width allows, the island and the far outside are untouched
    spur, island, outside = sweep.heights_at(cuts, np.array([(52, 28.5), (31, 30), (10, 10)]))
    assert spur == pytest.approx(-profile.depth_for_width(1.0), abs=1e-4)
    assert island == 0 and outside == 0
    # the checker agrees: no error, and no pass removes more than the stepdown
    tool = TOOLS[tool_id]
    findings = check(prog, MACHINE, STOCK, tool, tool.presets["wood"], strict_inlay=True)
    assert not [f.text for f in findings if f.level != "INFO"]
    assert any("Deepest V-bit cut per pass 0.50 mm" in f.text for f in findings)


@pytest.mark.parametrize("tool_id,depth", BITS)
def test_a_lowered_reference_widens_the_top(tool_id, depth):
    """The plug side: the region is as wide as drawn 1 mm below the top, wider above, narrower below."""
    region = box(20, 20, 60, 44).difference(box(30, 28, 42, 36).union(box(46, 30, 47, 40)))
    profile = VProfile.from_tool(TOOLS[tool_id])
    ref = -(depth - 1.0)
    _, prog, cuts = carve(region, tool_id, depth, reference_z=ref)
    pts = scatter(region.buffer(1.5), 6000, seed=2)
    z = sweep.heights_at(cuts, pts)
    sections_match(region, profile, depth, ref, z, pts, [ref, ref / 2, 0.0, 0.5, 0.99])
    tool = TOOLS[tool_id]
    findings = check(prog, MACHINE, STOCK, tool, tool.presets["wood"], strict_inlay=True)
    assert not [f.text for f in findings if f.level != "INFO"]


def test_acute_and_concave_corners_and_separate_letters():
    wedge = Polygon([(10, 10), (40, 10), (10, 18)])
    ell = Polygon([(10, 25), (30, 25), (30, 32), (17, 32), (17, 45), (10, 45)])
    dot = Point(45, 35).buffer(4, quad_segs=24)
    region = MultiPolygon([wedge, ell, Polygon(dot.exterior.coords)])
    profile = VProfile.from_tool(TOOLS["v-60deg-1f"])
    _, prog, cuts = carve(region, "v-60deg-1f", 1.5)
    pts = scatter(region.buffer(1.0), 8000, seed=3)
    z = sweep.heights_at(cuts, pts)
    sections_match(region, profile, 1.5, 0.0, z, pts, [0.0, 0.3, 0.8, 1.49])
    tool = TOOLS["v-60deg-1f"]
    assert not [f.text for f in check(prog, MACHINE, STOCK, tool, tool.presets["wood"], strict_inlay=True)
                if f.level != "INFO"]


def test_a_line_that_reaches_full_depth_stops_sinking_exactly_there():
    """Regression for the ramp of a capped medial line: the corner line of a wide rectangle sinks along the
    bit's slope until the full depth and has a point exactly where it gets there. Without that point the
    line would run on as one straight ramp and cut the corner too shallow."""
    region, depth = box(20, 20, 60, 40), 2.0
    profile = VProfile.from_tool(TOOLS["v-60deg-1f"])
    cap = profile.r0 + depth * profile.tan
    lines = carve_lines(region, profile, depth)
    corner = next(ln for ln in lines if np.hypot(*(ln[:, :2] - [20.0, 20.0]).T).min() < profile.r0 * 1.5 + 1e-9
                  and ln[:, 2].min() < -1.0)
    deep = corner[np.argmin(corner[:, 2])]
    assert deep == pytest.approx([20 + cap, 20 + cap, -depth], abs=1e-9)
    for x, _, z in corner:                 # every point is on the bit's slope, none on a shortcut ramp
        assert z == pytest.approx(-min(depth, max(0.0, (x - 20 - profile.r0) / profile.tan)), abs=1e-9)
    _, _, cuts = carve(region, "v-60deg-1f", depth)
    # the cut itself: on the corner line the surface is where the flat tip's rounded corner passes
    places = (0.3, 0.6, 1.0, cap - 0.05, cap, cap + 0.05)
    on_line = np.array([(20 + r, 20 + r) for r in places])
    want = [-min(depth, (r - profile.r0 * (1 - np.sqrt(0.5))) / profile.tan) for r in places]
    assert sweep.heights_at(cuts, on_line) == pytest.approx(want, abs=2e-4)


def test_levels_start_at_the_true_top_and_parts_are_cut_without_lifting():
    tp, _, _ = carve(NOTCH, "v-30deg-1f", 3.0, clear_floor=False)     # the walls alone (floor: test_vcarve_clearing)
    assert tp.moves[0].rapid and tp.moves[0].z == 5.0
    zs = [m.z for m in tp.moves if not m.rapid]
    first_deep = next(k for k, z in enumerate(zs) if z < -0.5 - 1e-9)
    assert min(zs[:first_deep]) == pytest.approx(-0.5)       # a whole level at 0.5 mm before anything deeper
    # two connected parts (outline with its corner lines, island): one entry each, however many levels
    plunges = [k for k, m in enumerate(tp.moves) if m.rapid and m.z == 1.0]
    assert len(plunges) == 2
    for k in plunges:                      # rapid down to 1 mm above the top, then the plunge feed
        assert tp.moves[k + 1].feed == 50 and tp.moves[k - 1].z == 5.0
    assert not [m for m in tp.moves if m.rapid and m.z < 1.0]
    assert max(m.feed for m in tp.moves if not m.rapid) == 180


def test_going_down_never_exceeds_the_plunge_feed():
    tp, _, _ = carve(Polygon([(10, 10), (40, 10), (10, 18)]), "v-30deg-1f", 3.0)
    last = tp.moves[0]
    for m in tp.moves[1:]:
        if not m.rapid and m.z < last.z - 1e-9:
            length = np.sqrt((m.x - last.x) ** 2 + (m.y - last.y) ** 2 + (m.z - last.z) ** 2)
            assert (last.z - m.z) / length * m.feed <= 50 + 1e-6
        last = m


def test_deeper_than_the_bit_cuts_is_refused():
    with pytest.raises(ValueError, match=r"cuts 2\.58 mm deep at most"):
        carve(NOTCH, "v-60deg-1f", 2.7)
    with pytest.raises(ValueError, match="reference_z"):
        carve(NOTCH, "v-60deg-1f", 1.0, reference_z=-1.5)


def test_an_empty_region_gives_an_empty_path():
    tp, _, _ = carve(Polygon(), "v-60deg-1f", 1.0)
    assert tp.moves == []


def test_closed_walks_cover_every_edge_and_return():
    rng = random.Random(4)
    for _ in range(200):
        n = rng.randint(2, 9)
        edges = [(rng.randrange(k), k) for k in range(1, n)]                 # a tree: connected
        edges += [(rng.randrange(n), rng.randrange(n)) for _ in range(rng.randint(0, 5))]
        edges = [e for e in edges if e[0] != e[1]]
        start = rng.randrange(n)
        walk = closed_walk(edges, start)
        at = start
        for i, forwards in walk:
            a, b = edges[i] if forwards else edges[i][::-1]
            assert a == at
            at = b
        assert at == start
        assert {i for i, _ in walk} == set(range(len(edges)))
        assert len(walk) <= 2 * len(edges)
    ring = [(0, 1), (1, 2), (2, 0)]
    assert len(closed_walk(ring, 0)) == 3                                    # a loop is walked once


def test_simplify_keeps_the_cut_within_its_tolerance():
    c = Cutting(5.0, 180.0, 50.0)
    c.enter(0.0, 0.0, -1.0)
    xs = np.linspace(0, 10, 400)
    for x in xs[1:]:
        c.to(float(x), 0.0, -1.0 - 0.00003 * np.sin(x * 40))                 # ripples far below the tolerance
    c.to(10.0, 5.0, -1.0)
    c.lift()
    out = simplify(c.moves, 0.5)
    assert len(out) < 12 and out[0] == c.moves[0] and out[-1] == c.moves[-1]
    assert [m for m in out if m.rapid] == [m for m in c.moves if m.rapid]
    corner = [m for m in out if (m.x, m.y) == (10.0, 0.0)]
    assert corner and abs(corner[0].z + 1.0) < 0.0001


def test_descents_through_cut_space_are_counted():
    c = Cutting(5.0, 180.0, 50.0)
    c.enter(1.0, 1.0, -0.5)                # fresh stock: nothing counted
    assert c.descent == 0
    c.enter(2.0, 1.0, -1.0, cut_to=-0.5)   # 0.5 mm of it through the level cut before
    assert c.descent == pytest.approx(0.5)
    c.enter(3.0, 1.0, -0.3, cut_to=-2.0)   # only as far as the tool goes
    assert c.descent == pytest.approx(0.8)
