"""Pocket's cut order is canonical (gcodile/ops.py, `Pocket`): a rule of the geometry alone, so the vertex order and
winding the shape is drawn in, and the order GEOS returns rings and parts in, do not change the toolpath."""
import numpy as np
import pytest
from shapely.affinity import scale
from shapely.geometry import Polygon

from gcodile import Job, Stock
from gcodile.config import load_machine
from gcodile.job import resolved
from gcodile.ops import Pocket

TOOL = "flat-4mm-2f"


def toolpath(shape: Polygon) -> np.ndarray:
    job = resolved(Job("order", load_machine("shapeoko-3-xxl"), Stock(100, 90, 6), [Pocket(shape, TOOL, 3)]))
    tp = job.operations[0].generate(job)
    return np.array([(m.x, m.y, m.z, -1.0 if m.feed is None else m.feed) for m in tp.moves])


def redrawn(ring: list[tuple[float, float]], rot: int, reverse: bool) -> list[tuple[float, float]]:
    pts = ring[rot:] + ring[:rot]
    return pts[::-1] if reverse else pts


def same(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and np.allclose(a, b, rtol=0, atol=1e-9)


def test_rectangle_in_every_vertex_order_gives_one_toolpath():
    corners = [(10.0, 10.0), (30.0, 10.0), (30.0, 25.0), (10.0, 25.0)]
    paths = [toolpath(Polygon(redrawn(corners, rot, rev))) for rot in range(4) for rev in (False, True)]
    assert all(same(p, paths[0]) for p in paths[1:])


@pytest.mark.parametrize("rot", range(4))
@pytest.mark.parametrize("reverse", [False, True])
def test_symmetric_pocket_with_islands_ignores_vertex_order(rot, reverse):
    """A pocket that is its own mirror image (about x = 40 and y = 35), with two mirrored islands: every distance
    the order rule compares ties exactly. Drawing it from its mirror image, from any vertex, in either winding,
    gives the same toolpath."""
    outer = [(10.0, 10.0), (70.0, 10.0), (70.0, 60.0), (10.0, 60.0)]
    islands = [[(20.0, 28.0), (30.0, 28.0), (30.0, 42.0), (20.0, 42.0)],
               [(50.0, 28.0), (60.0, 28.0), (60.0, 42.0), (50.0, 42.0)]]
    shape = Polygon(outer, islands)
    want = toolpath(shape)
    mirrored = scale(shape, -1.0, 1.0, origin=(40.0, 35.0))  # the same area, its vertices in mirrored order
    assert mirrored.symmetric_difference(shape).area == 0
    drawn = Polygon(redrawn(list(mirrored.exterior.coords)[:-1], rot, reverse),
                    [redrawn(list(h.coords)[:-1], rot, not reverse) for h in mirrored.interiors[::-1]])
    assert same(toolpath(drawn), want)
