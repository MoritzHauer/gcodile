"""Exact cutter sweeps (gcodile/sweep.py), the V-bit preview kernel and the V-bit depth-per-pass rule."""
import math
from dataclasses import replace

import numpy as np
import pytest

from gcodile import Stock, gcode, heightmap, sim, sweep
from gcodile.check import check
from gcodile.config import Tool, load_machine, load_tools
from gcodile.model.vprofile import vbit_usable_depth

MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
V30, V60, FLAT = TOOLS["v-30deg-1f"], TOOLS["v-60deg-1f"], TOOLS["flat-4mm-2f"]
HEADER = "G21 G90\nG0 Z5\n"
STOCK = Stock(60, 60, 10)


def vbit(angle: float, tip: float = 0.0) -> Tool:
    return replace(V30, id=f"v{angle:g}", angle=angle, tip_flat=tip, diameter=30.0, flute_length=30.0)


def one(a, b, tool: Tool) -> sweep.Cuts:
    r, inv_t = sweep.tool_shape(tool)
    return sweep.Cuts(np.array([a], float), np.array([b], float), np.array([r]), np.array([inv_t]), np.array([1]))


def numeric(a, b, tool: Tool, pts: np.ndarray, n: int = 20001) -> np.ndarray:
    """The definition, by brute force: the lowest cutter surface over the positions along the move. For a V-bit
    that height is convex along the move, so a ternary search finds its minimum; a flat end mill is sampled."""
    r, inv_t = sweep.tool_shape(tool)
    a, b = np.array(a, float), np.array(b, float)

    def g(u):   # u: (k, n points)
        c = a[None, None, :] + u[..., None] * (b - a)[None, None, :]
        d = np.hypot(pts[None, :, 0] - c[..., 0], pts[None, :, 1] - c[..., 1])
        return c[..., 2] + (np.maximum(0, d - r) * inv_t if inv_t else np.where(d <= r, 0.0, np.inf))

    if not inv_t:
        return g(np.repeat(np.linspace(0, 1, n)[:, None], len(pts), axis=1)).min(axis=0)
    lo, hi = np.zeros((1, len(pts))), np.ones((1, len(pts)))
    for _ in range(120):
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        left = g(m1) <= g(m2)
        lo, hi = np.where(left, lo, m1), np.where(left, m2, hi)
    return np.minimum(g((lo + hi) / 2), np.minimum(g(np.zeros_like(lo)), g(np.ones_like(lo))))[0]


@pytest.mark.parametrize("angle", [30, 60, 90])
@pytest.mark.parametrize("tip", [0.0, 0.2])
def test_a_plunge_leaves_a_cone_with_a_flat(angle, tip):
    tool = vbit(angle, tip)
    t = math.tan(math.radians(angle / 2))
    d = np.array([0.0, tip / 2, tip / 2 + 0.3, tip / 2 + 1.0, 50.0])
    pts = np.column_stack([10 + d, np.full(5, 10.0)])
    z = sweep.heights_at(one((10, 10, 5), (10, 10, -2), tool), pts)
    assert z == pytest.approx(np.minimum(0, -2 + np.maximum(0, d - tip / 2) / t), abs=1e-12)


@pytest.mark.parametrize("angle", [30, 60, 90])
def test_a_level_move_leaves_a_groove(angle):
    tool = vbit(angle, 0.2)
    t = math.tan(math.radians(angle / 2))
    c = one((10, 10, -1), (20, 10, -1), tool)
    pts = np.array([[15, 10.05], [15, 10.1], [15, 10.3], [21, 10], [20 + 0.4 * 0.6, 10 + 0.4 * 0.8], [9, 9]])
    dist = np.array([0.05, 0.1, 0.3, 1.0, 0.1 + 0.3, math.sqrt(2)])
    assert sweep.heights_at(c, pts) == pytest.approx(np.minimum(0, -1 + np.maximum(0, dist - 0.1) / t), abs=1e-12)


@pytest.mark.parametrize("tool", [vbit(30), vbit(30, 0.2), vbit(60, 0.2), vbit(90, 0.5), vbit(60, 0.0)],
                         ids=lambda t: f"{t.id}-tip{t.tip_flat}")
@pytest.mark.parametrize("move", [
    ((10, 10, -0.2), (14, 11, -2.0)),          # sloped
    ((10, 10, -2.0), (14, 11, -0.2)),          # sloped the other way
    ((10, 10, -1.0), (10.02, 10.01, -3.0)),    # steeper than the cone: no stationary point
    ((10, 10, -1.0), (10.3, 10.0, -1.1)),      # short: the flat's edge decides
    ((10, 10, -1.0), (10 + 1e-7, 10, -1.5)),   # tiny motion
    ((10, 10, 1.0), (10, 10, -1.5)),           # vertical
], ids=["down", "up", "steep", "short", "tiny", "vertical"])
def test_sloped_moves_match_the_definition(tool, move):
    rng = np.random.default_rng(3)
    a, b = move
    mid = (np.array(a) + np.array(b))[:2] / 2
    pts = np.concatenate([mid + rng.uniform(-3, 3, (300, 2)), mid + rng.uniform(-0.3, 0.3, (300, 2)),
                          np.array([a[:2], b[:2], mid])])
    exact = sweep.heights_at(one(a, b, tool), pts, top=np.inf)
    assert exact == pytest.approx(numeric(a, b, tool, pts), abs=1e-9)


def test_the_flat_disk_takes_over_from_the_cone_at_its_edge():
    """Going down a slope, the tip's flat reaches a point later (and deeper) than the cone's flank does."""
    tool = vbit(60, 0.2)
    a, b = (0, 0, 0), (10, 0, -5)
    on_line = np.array([[5.0, 0.0]])
    # under the centre line the disk's leading edge got 0.1 mm further: 0.05 mm deeper than the centre was
    assert sweep.heights_at(one(a, b, tool), on_line)[0] == pytest.approx(-2.55, abs=1e-12)
    assert sweep.heights_at(one(a, b, vbit(60)), on_line)[0] == pytest.approx(-2.5, abs=1e-12)


def test_flat_end_mill_footprint_edges():
    c = one((10, 10, -1), (20, 10, -3), FLAT)
    inside = np.array([[15, 11.999], [8.001, 10], [21.999, 10], [10, 10], [20, 10]])
    outside = np.array([[15, 12.001], [7.999, 10], [22.001, 10], [21.5, 11.5]])
    assert np.all(sweep.heights_at(c, outside) == 0)
    z = sweep.heights_at(c, inside)
    assert z[0] == pytest.approx(-1 - 2 * (5 + math.sqrt(4 - 1.999 ** 2)) / 10)   # the disk's deepest reach
    assert z[1] == pytest.approx(-1 - 2 * (math.sqrt(4 - 1.999 ** 2) - 1.999) / 10, abs=1e-9) or z[1] <= -1
    assert z[2] == pytest.approx(-3) and z[4] == pytest.approx(-3)
    rng = np.random.default_rng(5)
    pts = np.array([15, 10]) + rng.uniform(-8, 8, (500, 2))
    num = numeric((10, 10, -1), (20, 10, -3), FLAT, pts, 20001)
    exact = sweep.heights_at(c, pts, top=np.inf)
    near_edge = np.isinf(num) != np.isinf(exact)   # the reference misses the footprint's last 1e-4 mm
    assert near_edge.sum() <= 2
    assert exact[~near_edge & np.isfinite(exact)] == pytest.approx(num[~near_edge & np.isfinite(num)], abs=2e-4)


def random_cuts(seed: int, n: int = 400) -> sweep.Cuts:
    """V grooves at several depths and slopes, flat pockets with level floors, a few plunges."""
    rng = np.random.default_rng(seed)
    a = np.column_stack([rng.uniform(2, 18, n), rng.uniform(2, 18, n), -rng.uniform(0.1, 3, n)])
    b = a + np.column_stack([rng.uniform(-2, 2, n), rng.uniform(-2, 2, n), rng.uniform(-0.5, 0.5, n)])
    b[:, 2] = np.minimum(b[:, 2], -0.05)
    flat = rng.random(n) < 0.3
    level = rng.random(n) < 0.6
    b[level, 2] = a[level, 2]
    a[flat & level, 2] = b[flat & level, 2] = -1.5      # one flat floor
    still = rng.random(n) < 0.05
    b[still, :2] = a[still, :2]
    r = np.where(flat, 2.0, 0.1)
    inv_t = np.where(flat, 0.0, 1 / math.tan(math.radians(15)))
    return sweep.Cuts(a, b, r, inv_t, np.arange(n))


@pytest.mark.parametrize("shortcut", [True, False])
def test_grid_scan_equals_every_move_at_every_point(shortcut):
    c = random_cuts(1)
    cell, nx, ny = 0.05, 400, 370
    s = sweep.scan([c], 0.0, 0.5, cell, nx, ny, shortcut=shortcut)
    xs, ys = (np.arange(nx) + 0.5) * cell, 0.5 + (np.arange(ny) + 0.5) * cell
    pts = np.column_stack([np.tile(xs, ny), np.repeat(ys, nx)])
    brute = sweep.heights_at(c, pts).reshape(ny, nx)
    assert np.array_equal(s.heights(), brute) or np.abs(s.heights() - brute).max() < 1e-12
    if shortcut:
        assert len(s.const_ij) and (s.const_z[0] == -1.5).any() and (s.const_z[0] == 0).any()
        assert s.fine_points < nx * ny
    covered = sum(int(min(nx - i, n) * min(ny - j, n)) for i, j, n in s.const_ij) + s.fine_points
    assert covered == nx * ny   # every grid point is in exactly one node


def test_scan_guard_is_an_upper_bound_over_each_cell():
    c = random_cuts(2, 150)
    cell, n = 0.1, 200
    s = sweep.scan([c], 0.0, 0.0, cell, n, n)
    rng = np.random.default_rng(0)
    for ids, zs, zgs in s.leaves(guard=True):
        assert np.all(zgs[0] >= zs[0] - 1e-12)
        for k in rng.choice(len(ids), min(len(ids), 40), replace=False):
            i, j = s.leaf_ij[ids[k]]
            jj, ii = rng.integers(0, sweep.LEAF, 2)
            if i + ii >= n or j + jj >= n:
                continue
            corner = np.array([i + ii, j + jj]) * cell
            inside = corner + rng.uniform(0, cell, (30, 2))
            assert sweep.heights_at(c, inside).max() <= zgs[0][k, jj, ii] + 1e-12


def test_scan_restricted_to_some_cells():
    c = random_cuts(4, 100)
    full = sweep.scan([c], 0.0, 0.0, 0.05, 400, 400).heights()
    only = np.array([[37, 201], [390, 12]])
    s = sweep.scan([c], 0.0, 0.0, 0.05, 400, 400, shortcut=False, only=only)
    assert 1 <= len(s.leaf_ij) <= 2
    for ids, zs, _ in s.leaves():
        for n, z in zip(ids, zs[0]):
            i, j = s.leaf_ij[n]
            assert np.abs(z - full[j:j + sweep.LEAF, i:i + sweep.LEAF]).max() < 1e-12


def test_preview_kernel_knows_the_vbit():
    prog = gcode.parse(HEADER + "G0 X30 Y30\nG1 Z-2 F50\nG0 Z5\nM2\n")
    h, (x0, x1, y0, _) = sim.simulate(prog, STOCK, V60, res=0.1)
    res = (x1 - x0) / h.shape[1]
    row = h[round((30 - y0) / res)]
    at = lambda x: row[round((x - x0) / res)]
    t = math.tan(math.radians(30))
    assert at(30) == pytest.approx(-2) and at(30.5) == pytest.approx(-2 + 0.4 / t, abs=0.02) and at(33) == 0


# ---------------------------------------------------------------- the checker with a V-bit

def findings(code: str, tool: Tool = V30, strict: bool = False, before=None, stock: Stock = STOCK):
    prog = gcode.parse(code, strict=strict)
    return check(prog, MACHINE, stock, tool, tool.presets["wood"], strict_inlay=strict, before=before)


def texts(fs, level: str) -> list[str]:
    return [f.text for f in fs if f.level == level]


GROOVE = "G0 X10 Y30\nG1 Z{z} F50\nG1 X40 F180\nG0 Z5\n"


def test_vbit_depth_per_pass_is_measured_on_the_real_stock():
    ok = findings(HEADER + GROOVE.format(z=-0.5) + GROOVE.format(z=-1.0) + "M2\n")
    assert not texts(ok, "ERROR") and not texts(ok, "WARNING"), ok
    assert any("Deepest V-bit cut per pass 0.50 mm" in t for t in texts(ok, "INFO"))
    # the first pass is missing: 1 mm at once
    deep = findings(HEADER + GROOVE.format(z=-1.0) + "M2\n")
    assert any("the V-bit removes 1.00 mm at once (max 0.5 mm)" in t for t in texts(deep, "WARNING"))
    strict = findings(HEADER + GROOVE.format(z=-1.0) + "M2\n", strict=True)
    [f] = [f for f in strict if f.code == "check.cut.too_deep"]
    assert f.level == "ERROR" and f.value == pytest.approx(1.0, abs=0.01) and "line 4" in f.text


def test_vbit_gets_credit_only_for_material_really_removed():
    slot = gcode.parse(HEADER + "G0 X10 Y30\nG1 Z-3 F300\nG1 X40 F1000\nG0 Z5\nM2\n")   # 4 mm wide, 3 mm deep
    deep = HEADER + GROOVE.format(z=-3.2) + "M2\n"
    assert any(f.code == "check.cut.too_deep" for f in findings(deep))
    assert not any(f.code == "check.cut.too_deep" for f in findings(deep, before=[(slot, FLAT)]))
    # the slot was cut somewhere else: no credit here
    beside = gcode.parse(HEADER + "G0 X10 Y40\nG1 Z-3 F300\nG1 X40 F1000\nG0 Z5\nM2\n")
    assert any(f.code == "check.cut.too_deep" for f in findings(deep, before=[(beside, FLAT)]))


def test_vbit_cannot_cut_deeper_than_its_cutting_diameter_allows():
    assert vbit_usable_depth(V30) == pytest.approx(5.551426, abs=1e-6)
    assert vbit_usable_depth(V60) == pytest.approx(2.576426, abs=1e-6)
    steps = "".join(GROOVE.format(z=-0.5 * k) for k in range(1, 6))
    assert not texts(findings(HEADER + steps + "M2\n", V60), "ERROR")                      # 2.5 mm
    too_deep = findings(HEADER + steps + GROOVE.format(z=-2.6) + "M2\n", V60)
    assert any("is deeper than v-60deg-1f cuts (2.58 mm" in t for t in texts(too_deep, "ERROR"))


def test_rapid_in_the_stock_is_an_error_for_a_vbit_too():
    fs = findings(HEADER + "G0 X10 Y30\nG1 Z-0.5 F50\nG0 X40\nG0 Z5\nM2\n")
    assert any("rapid move" in t for t in texts(fs, "ERROR"))


def test_strict_turns_feed_and_plunge_above_the_cutter_values_into_errors():
    fast = HEADER + "G0 X10 Y30\nG1 Z-0.5 F60\nG1 X40 F200\nG0 Z5\nM2\n"
    assert any("feed 200" in t for t in texts(findings(fast), "WARNING"))
    assert any("plunging at 60" in t for t in texts(findings(fast), "WARNING"))
    strict = texts(findings(fast, strict=True), "ERROR")
    assert any("feed 200" in t for t in strict) and any("plunging at 60" in t for t in strict)


def carve_loop(h, extent, prog, tool, res, track=False):
    """The height map as it was cut one stamp after the other, in file order: the reference `heightmap._carve`
    must match."""
    x0, y0 = extent[0], extent[2]
    ny, nx = h.shape
    k = heightmap._kernel(tool, res)
    n = k.shape[0] // 2
    k_in = heightmap._kernel(tool, res, shrink=res)
    worst = (0.0, 0)
    for s in prog.segments:
        if min(s.start[2], s.end[2]) >= 0:
            continue
        a, b = np.array(s.start), np.array(s.end)
        steps = max(1, int(np.ceil(np.linalg.norm((b - a)[:2]) / (res / 2))))
        for p in a + (b - a) * np.linspace(0, 1, steps + 1)[:, None]:
            ix, iy = round((p[0] - x0) / res), round((p[1] - y0) / res)
            ya, yb, xa, xb = iy - n, iy + n + 1, ix - n, ix + n + 1
            if ya < 0 or xa < 0 or yb > ny or xb > nx:
                continue
            win = h[ya:yb, xa:xb]
            if track:
                doc = float(np.max(win - (p[2] + k_in)))
                if doc > worst[0]:
                    worst = (doc, s.line)
            np.minimum(win, p[2] + k, out=win)
    return worst


def equivalence_cases():
    """(name, stock, [(program, tool)]): the heart, a V-carve with its floor cleared, and both boards of an inlay."""
    from shapely.geometry import Polygon
    from test_inlay_paths import ELL, pair
    from test_pipeline import heart_job

    from gcodile import Job, inlay, inlay_package
    from gcodile.job import resolved
    from gcodile.post import to_gcode
    from gcodile.vcarve import VCarve

    job = heart_job()
    heart = [(gcode.parse(to_gcode(job, [tp])), job.tool(tp.tool_id)) for tp in [op.generate(job) for op in job.operations]]
    vjob = resolved(Job("carve", MACHINE, STOCK, tools=TOOLS))
    notch = Polygon([(12, 12), (40, 12), (40, 20), (44, 20), (44, 21), (40, 21), (40, 40), (12, 40)],
                    [[(20, 20), (28, 20), (28, 28), (20, 28)]])
    tps = VCarve(notch, "v-60deg-1f", 1.5, clearing=("flat-4mm-2f",)).plan(vjob).toolpaths
    vcarve = [(gcode.parse(to_gcode(vjob, [tp], precision=5)), TOOLS[tp.tool_id]) for tp in tps]
    plan = inlay.plan_pair(pair([ELL]))
    boards = Stock(plan.spec.stock_x, plan.spec.stock_y, 10)
    files = [(inlay_package._raised(gcode.parse(f.text, strict=True), f.raised), f.tool) for f in plan.files]
    return [("heart", job.stock, heart), ("vcarve", STOCK, vcarve),
            ("pocket", boards, [f for f, pf in zip(files, plan.files) if pf.role == "pocket"]),
            ("plug", boards, [f for f, pf in zip(files, plan.files) if pf.role == "plug"])]


@pytest.mark.parametrize("res", [0.2, 0.5])
def test_carving_matches_the_stamp_by_stamp_loop(res):
    for name, stock, files in equivalence_cases():
        margin = max(t.diameter for _, t in files) + 2
        fast, _ = heightmap._blank(stock, res, margin)
        ref, extent = heightmap._blank(stock, res, margin)
        for prog, tool in files:   # one after the other on the same board, as simulate_files does
            before = fast.copy()
            assert heightmap._carve(fast, extent, prog, tool, res) == (0.0, 0)
            carve_loop(ref, extent, prog, tool, res)
            assert np.abs(fast - ref).max() <= 1e-6, name
            # the deepest cut per pass, from the surface the file starts on
            tracked, expected = before.copy(), before.copy()
            worst = heightmap._carve(tracked, extent, prog, tool, res, track=True)
            want = carve_loop(expected, extent, prog, tool, res, track=True)
            assert worst[1] == want[1] and worst[0] == pytest.approx(want[0], abs=1e-6), name
            assert np.abs(tracked - expected).max() <= 1e-6, name
