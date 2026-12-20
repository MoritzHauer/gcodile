"""The V-carve's order is canonical (gcodile/vcarve.py: `canonical`, `_deepest_left_top`, `simplify`): a rule of the
geometry alone, so the order GEOS returns rings and parts in, the CPython set order of node numbers and an ULP of
difference in a platform's libm do not change the toolpath (ADR 0016)."""
import numpy as np
import pytest
from shapely.affinity import scale
from shapely.geometry import MultiPolygon, Polygon

from gcodile import Job, Stock
from gcodile.config import load_machine
from gcodile.job import resolved
from gcodile.toolpath import Move
from gcodile.vcarve import VCarve, _deepest_left_top, canonical, simplify

BIT = "v-60deg-1f"
TAN = 0.5773502691896257


def toolpath(shape) -> np.ndarray:
    job = resolved(Job("order", load_machine("shapeoko-3-xxl"), Stock(100, 90, 6),
                        [VCarve(shape, BIT, 1.0, clear_floor=False)]))
    tp = job.operations[0].plan(job).toolpaths[-1]
    return np.array([(m.x, m.y, m.z, -1.0 if m.feed is None else m.feed) for m in tp.moves])


def redrawn(ring: list[tuple[float, float]], rot: int, reverse: bool) -> list[tuple[float, float]]:
    pts = ring[rot:] + ring[:rot]
    return pts[::-1] if reverse else pts


def same(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and np.allclose(a, b, rtol=0, atol=1e-9)


def test_canonical_rings_ignore_start_winding_and_part_order():
    outer = [(10.0, 10.0), (30.0, 10.0), (30.0, 25.0), (10.0, 25.0)]
    hole = [(15.0, 15.0), (20.0, 15.0), (20.0, 20.0), (15.0, 20.0)]
    other = [(50.0, 10.0), (60.0, 10.0), (60.0, 20.0)]
    want = canonical(MultiPolygon([Polygon(outer, [hole]), Polygon(other)]))
    for rot in range(3):
        for rev in (False, True):
            drawn = MultiPolygon([Polygon(redrawn(other, rot, rev)),
                                  Polygon(redrawn(outer, rot, rev), [redrawn(hole, rot, not rev)])])
            got = canonical(drawn)
            assert [list(p.exterior.coords) for p in got.geoms] == [list(p.exterior.coords) for p in want.geoms]
            assert [list(h.coords) for p in got.geoms for h in p.interiors] == \
                [list(h.coords) for p in want.geoms for h in p.interiors]
    first = want.geoms[0]
    assert first.exterior.coords[0] == (10.0, 25.0) and not first.exterior.is_ccw   # outline clockwise
    assert first.interiors[0].coords[0] == (15.0, 20.0) and first.interiors[0].is_ccw


def test_walk_starts_at_the_deepest_then_left_top_end():
    xy = {0: (5.0, 1.0), 1: (1.0, 3.0), 2: (1.0, 4.0), 3: (0.0, 0.0)}
    zmin = {0: -1.0, 1: -2.0, 2: -2.0 + 1e-10, 3: -1.5}
    assert _deepest_left_top(sorted(xy), zmin, xy) == 2       # 1 and 2 are equally deep within TIE: the top one


@pytest.mark.parametrize("rot", range(4))
@pytest.mark.parametrize("reverse", [False, True])
def test_symmetric_carving_ignores_ring_order(rot, reverse):
    """A region that is its own mirror image (about x = 40 and y = 35), with two mirrored holes: its medial axis
    has equally deep ends everywhere. Drawing it from its mirror image, from any vertex, in either winding, gives
    the same toolpath (no outline simplification happens on straight edges, so the drawn rings reach the medial
    axis and the cap contour)."""
    outer = [(10.0, 10.0), (70.0, 10.0), (70.0, 60.0), (10.0, 60.0)]
    holes = [[(20.0, 28.0), (30.0, 28.0), (30.0, 42.0), (20.0, 42.0)],
             [(50.0, 28.0), (60.0, 28.0), (60.0, 42.0), (50.0, 42.0)]]
    shape = Polygon(outer, holes)
    want = toolpath(shape)
    mirrored = scale(shape, -1.0, 1.0, origin=(40.0, 35.0))
    assert mirrored.symmetric_difference(shape).area == 0
    drawn = Polygon(redrawn(list(mirrored.exterior.coords)[:-1], rot, reverse),
                    [redrawn(list(h.coords)[:-1], rot, not reverse) for h in mirrored.interiors[::-1]])
    assert same(toolpath(drawn), want)


def test_simplify_keeps_the_first_of_near_equal_errors():
    """Two points off the chord by errors about 1e-15 mm apart, of which one is to stay: an ULP of either (a
    platform's `hypot`) must not keep the other one. The first is kept whichever is larger."""
    e = 8e-5        # off the chord by more than SIMPLIFY (scaled by 1 / tan), off the next chord by less

    def kept(dy: float) -> list[tuple[float, float]]:
        moves = [Move(0.0, 0.0, -0.5)] + [Move(x, y, -0.5, 100.0) for x, y in [(1.0, e), (2.0, e + dy), (3.0, 0.0)]]
        return [(m.x, m.y) for m in simplify(moves, TAN)]

    for dy in (-1e-15, 0.0, 1e-15):
        assert kept(dy) == [(0.0, 0.0), (1.0, e), (3.0, 0.0)], dy
