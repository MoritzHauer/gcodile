"""Trace's cut order is canonical (gcodile/ops.py, `Trace`): a rule of the geometry alone, so the order and
direction the lines come in, the vertex a closed line starts at, and how GEOS splits a plate's strokes, do not
change the toolpath."""
import itertools

import numpy as np
import pytest
from shapely.geometry import LineString
from shapely.ops import unary_union

from gcodile import Job, Stock
from gcodile.config import load_machine
from gcodile.job import resolved
from gcodile.ops import Trace

TOOL = "flat-2mm-2f"


def toolpath(lines: list, depth: float = 1.0) -> np.ndarray:
    job = resolved(Job("order", load_machine("shapeoko-3-xxl"), Stock(100, 90, 6), [Trace(lines, TOOL, depth)]))
    tp = job.operations[0].generate(job)
    return np.array([(m.x, m.y, m.z, -1.0 if m.feed is None else m.feed) for m in tp.moves])


def same(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and np.allclose(a, b, rtol=0, atol=1e-9)


@pytest.mark.parametrize("rot", range(4))
@pytest.mark.parametrize("reverse", [False, True])
def test_closed_line_from_any_vertex_in_either_winding(rot, reverse):
    corners = [(10.0, 10.0), (30.0, 10.0), (30.0, 25.0), (10.0, 25.0)]
    pts = corners[rot:] + corners[:rot]
    pts = pts[::-1] if reverse else pts
    got = toolpath([[*pts, pts[0]]])
    assert same(got, toolpath([[*corners, corners[0]]]))
    # counter-clockwise from the left-most, top-most corner
    floor = got[got[:, 2] == -1.0]
    assert tuple(floor[0, :2]) == (10.0, 25.0) and tuple(floor[2, :2]) == (10.0, 10.0)


def test_line_order_and_direction_do_not_matter():
    """A star of strokes meeting at one point, plus a ring: every distance from the junction ties."""
    star = [[(40.0, 40.0), (40.0 + 15 * np.cos(a), 40.0 + 15 * np.sin(a))] for a in np.arange(6) * np.pi / 3]
    ring = [(60.0, 10.0), (70.0, 10.0), (70.0, 20.0), (60.0, 20.0), (60.0, 10.0)]
    lines = [*star, ring]
    want = toolpath(lines)
    for perm in itertools.islice(itertools.permutations(range(len(lines))), 0, 5040, 97):
        for flip in range(0, 1 << len(lines), 37):
            drawn = [lines[i][::-1] if flip >> k & 1 else lines[i] for k, i in enumerate(perm)]
            assert same(toolpath(drawn), want)


def test_strokes_split_by_geos_give_the_drawn_toolpath():
    """A plate's strokes come from unary_union, which splits them at crossings in its own order."""
    lines = [LineString([(10.0, 10.0), (50.0, 10.0)]), LineString([(30.0, 0.0), (30.0, 30.0)])]
    split = list(unary_union(lines).geoms)
    assert len(split) == 4
    assert same(toolpath(split), toolpath(split[::-1]))
    assert same(toolpath(split), toolpath([LineString(list(g.coords)[::-1]) for g in split]))


def test_point_lists_and_linestrings_give_one_toolpath():
    lines = [[(10.0, 10.0), (40.0, 10.0), (40.0, 30.0)], [(50.0, 50.0), (60.0, 50.0), (55.0, 60.0), (50.0, 50.0)]]
    assert same(toolpath(lines), toolpath([LineString(ln) for ln in lines]))
