"""The medial axis of a region (gcodile/medial.py): the lines a V-bit follows."""
import os
import sys

import numpy as np
import pytest
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box

from gcodile import medial
from gcodile.medial import EngineMissing, MedialPath, clip, medial_paths, medial_paths_from_rings, polygons
from gcodile.model.geometry import Polygon2D, Region, Ring2D

NOTCH = Polygon([(20, 20), (50, 20), (50, 28), (54, 28), (54, 29), (50, 29), (50, 42), (43, 42), (43, 36), (38, 36),
                 (38, 42), (20, 42)], [[(28, 27), (34, 27), (34, 33), (28, 33)]])
TOL = 0.0001
GRID = 0.00001    # the outline is rounded to the diagram's grid


def length(paths: list[MedialPath]) -> float:
    return float(sum(np.hypot(*np.diff(p.xy, axis=0).T).sum() for p in paths))


def proven(region, paths: list[MedialPath], tol: float = TOL) -> None:
    """Every point of every line is inside, as far from the outline as it says, and between two points the
    straight line stays within the tolerance of the real distance."""
    assert paths
    for p in paths:
        assert len(p.xy) == len(p.rho) >= 2
        for u in (0.0, 0.25, 0.5, 0.75):
            xy = p.xy[:-1] + u * (p.xy[1:] - p.xy[:-1])
            rho = p.rho[:-1] + u * (p.rho[1:] - p.rho[:-1])
            true = shapely.distance(shapely.points(xy), region.boundary)
            assert np.abs(true - rho).max() <= (GRID if u == 0 else tol + GRID)
            assert shapely.covers(region.buffer(1e-9), shapely.points(xy)).all()


def test_a_rectangle_has_a_ridge_and_four_corner_lines():
    region = box(0, 0, 10, 6)
    paths = medial_paths(region)
    proven(region, paths)
    assert len(paths) == 5
    assert max(p.rho.max() for p in paths) == pytest.approx(3.0)
    assert length(paths) == pytest.approx(4 * 3 * np.sqrt(2) + 4)
    ridge = next(p for p in paths if p.rho.min() == pytest.approx(3.0))
    assert sorted(ridge.xy[:, 0]) == pytest.approx([3, 7]) and ridge.xy[:, 1] == pytest.approx([3, 3])


def test_an_acute_corner_is_followed_into_its_tip():
    region = Polygon([(0, 0), (20, 0), (0, 5)])
    paths = medial_paths(region)
    proven(region, paths)
    assert min(p.rho.min() for p in paths) == pytest.approx(0, abs=1e-9)
    ends = np.vstack([p.xy[[0, -1]] for p in paths])
    assert np.hypot(*(ends - [20, 0]).T).min() < 1e-9      # one line runs into the 14 degree corner


def test_a_concave_corner_gives_curved_lines_within_tolerance():
    region = Polygon([(0, 0), (12, 0), (12, 5), (5, 5), (5, 12), (0, 12)])
    paths = medial_paths(region)
    proven(region, paths)
    curved = [p for p in paths if len(p.xy) > 2]
    assert curved                                            # the parabolas around the inner corner (5, 5)
    for p in curved:
        assert np.hypot(*(p.xy - [5, 5]).T) == pytest.approx(p.rho, abs=1e-9)
    # coarser tolerance: fewer points, still within it
    coarse = medial_paths(region, xy_error=0.01)
    proven(region, coarse, 0.01)
    assert sum(len(p.xy) for p in coarse) < sum(len(p.xy) for p in paths)


def test_a_ring_gives_a_closed_loop_around_its_island():
    region = box(0, 0, 20, 20).difference(box(7, 7, 13, 13))
    paths = medial_paths(region)
    proven(region, paths)
    loop = [p for p in paths if p.rho.min() > 3.5 - 1e-9]    # halfway between the square and its island
    assert loop
    degree: dict[int, int] = {}
    for p in loop:
        for n in (p.a, p.b):
            degree[n] = degree.get(n, 0) + 1
    assert all(d >= 2 for d in degree.values())
    for p in paths:
        assert not box(7, 7, 13, 13).buffer(-1e-6).intersects(shapely.linestrings(p.xy))


def test_disconnected_shapes_each_get_their_lines():
    left, right = box(0, 0, 4, 10), Point(12, 5).buffer(3, quad_segs=16)
    region = MultiPolygon([left, right])
    paths = medial_paths(region)
    proven(region, paths)
    mids = np.array([p.xy.mean(axis=0) for p in paths])
    assert (mids[:, 0] < 4).any() and (mids[:, 0] > 9).any()
    assert not ((mids[:, 0] > 4) & (mids[:, 0] < 9)).any()
    # the circle's lines all meet in its centre
    assert max(p.rho.max() for p in paths if p.xy[:, 0].mean() > 9) == pytest.approx(3.0, abs=0.01)


def test_the_narrow_spur_of_the_public_shape_has_its_centre_line():
    paths = medial_paths(NOTCH)
    proven(NOTCH, paths)
    spur = [p for p in paths if np.allclose(p.xy[:, 1], 28.5) and p.xy[:, 0].min() > 49.9]
    assert spur and all(p.rho == pytest.approx(0.5) for p in spur)
    assert min(p.xy[:, 0].min() for p in spur) == pytest.approx(50.0)
    assert max(p.xy[:, 0].max() for p in spur) == pytest.approx(53.5)


def test_far_lines_can_be_left_out():
    near = medial_paths(NOTCH, max_rho=0.9)
    assert 0 < len(near) < len(medial_paths(NOTCH))
    assert all(p.rho.min() <= 0.9 for p in near)


@pytest.mark.parametrize("ring", [
    [(0, 0), (10, 10), (10, 0), (0, 10)],                    # crosses itself
    [(0, 0), (10, 0), (10, 10), (5, 0), (0, 10)],            # touches its own edge
])
def test_an_outline_that_crosses_or_touches_itself_is_refused(ring):
    with pytest.raises(ValueError, match="crosses or touches itself"):
        medial_paths(Polygon(ring))


def test_a_part_below_the_grid_is_refused():
    with pytest.raises(ValueError, match="too small"):
        medial_paths(Polygon([(0, 0), (0.000002, 0), (0, 0.000002)]))


def test_a_region_beyond_the_integer_range_is_refused():
    assert medial_paths(box(0, 0, 20000, 10))
    with pytest.raises(ValueError, match="too large"):
        medial_paths(box(0, 0, 22000, 10))


def test_far_from_the_origin_gives_the_same_lines():
    here, there = medial_paths(NOTCH), medial_paths(shapely.affinity.translate(NOTCH, 900, -700))
    assert len(here) == len(there)
    for p, q in zip(here, there):
        assert q.xy - [900, -700] == pytest.approx(p.xy, abs=1e-9) and q.rho == pytest.approx(p.rho, abs=1e-9)


def test_without_pyvoronoi_the_engine_is_reported_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyvoronoi", None)
    # the Python walk: the native kernel (ADR 0016) needs no pyvoronoi
    disabled = os.environ.get("GCODILE_NATIVE_DISABLE", "")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", f"{disabled},medial_paths" if disabled else "medial_paths")
    with pytest.raises(EngineMissing):
        medial_paths(box(0, 0, 10, 6))
    assert medial.medial_paths(Polygon()) == []              # nothing to do needs no engine


def test_clip_cuts_exactly_at_the_distances():
    path = MedialPath(np.array([[0.0, 0], [4, 0], [8, 0], [12, 0]]), np.array([0.0, 2, 2, 0]), 1, 2)
    parts = clip(path, 0.5, 1.5)
    assert [x for xy, *_ in parts for x in xy[[0, -1], 0]] == pytest.approx([1, 3, 9, 11])
    assert [r for _, rho, *_ in parts for r in rho[[0, -1]]] == pytest.approx([0.5, 1.5, 1.5, 0.5])
    [(xy, _, first, last)] = clip(path, 0.0, 5.0)
    assert len(xy) == 4 and first and last
    [(xy, _, first, last)] = clip(path, 1.0, 5.0)
    assert (xy[0, 0], xy[-1, 0]) == pytest.approx((2, 10)) and not first and not last
    assert clip(path, 3.0, 5.0) == []


def test_public_polygons_extracts_non_empty_polygons():
    from shapely.geometry import GeometryCollection, LineString

    p1, p2 = box(0, 0, 5, 5), box(10, 0, 15, 5)
    assert polygons(Polygon()) == []
    assert polygons(p1) == [p1]
    assert polygons(MultiPolygon([p1, p2])) == [p1, p2]
    assert polygons(GeometryCollection([LineString([(0, 0), (1, 1)]), p1, Polygon()])) == [p1]


def test_medial_paths_from_rings_matches_shapely_input():
    outer = Ring2D(tuple((float(x), float(y)) for x, y in list(NOTCH.exterior.coords)[:-1]))
    holes = tuple(Ring2D(tuple((float(x), float(y)) for x, y in list(h.coords)[:-1])) for h in NOTCH.interiors)
    reg = Region((Polygon2D(outer, holes),))
    from_rings = medial_paths_from_rings(reg)
    from_shapely = medial_paths(NOTCH)
    assert len(from_rings) == len(from_shapely)
    for a, b in zip(from_rings, from_shapely):
        assert a.a == b.a and a.b == b.b
        assert np.array_equal(a.xy, b.xy) and np.array_equal(a.rho, b.rho)
    assert medial_paths_from_rings(Region(())) == []
