"""Raster helpers shared by the image tracer and the laser burn simulation (numpy and Pillow only).

Grids are in mm at `res` pixels per mm. Row 0 is the top of the picture (the largest Y), as in an image.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry


def gaussian_filter(a: np.ndarray, sigma: float, truncate: float = 4.0) -> np.ndarray:
    """Gaussian blur with standard deviation `sigma` pixels. Same kernel and edge handling as
    scipy.ndimage.gaussian_filter (mode "reflect"), so the burn model matches the retired laser_sim.py."""
    out = np.asarray(a, dtype=np.float32)
    if sigma <= 0:
        return out.copy()
    r = int(truncate * sigma + 0.5)
    x = np.arange(-r, r + 1)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k /= k.sum()
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r, r)
        p = np.pad(out, pad, mode="symmetric")
        acc = np.zeros_like(out)
        n = out.shape[axis]
        for i, w in enumerate(k):
            acc += w * (p[i:i + n] if axis == 0 else p[:, i:i + n])
        out = acc
    return out


def rasterize(geom: BaseGeometry, width: float, height: float, res: float) -> np.ndarray:
    """1 inside `geom`, 0 outside, on a grid of `width` x `height` mm. Holes stay empty."""
    nx, ny = max(1, round(width * res)), max(1, round(height * res))
    img = Image.new("L", (nx, ny), 0)
    draw = ImageDraw.Draw(img)
    # the largest first: a part lying in another part's hole is drawn after that hole
    for poly in sorted(polygons(geom), key=lambda p: -p.area):
        for ring, fill in ((poly.exterior, 255), *((r, 0) for r in poly.interiors)):
            c = np.asarray(ring.coords)
            pts = list(zip(c[:, 0] * res, (height - c[:, 1]) * res))
            if len(pts) > 2:
                draw.polygon(pts, fill=fill)
    return np.asarray(img, dtype=np.float32) / 255


def polygons(g: BaseGeometry | None) -> list[Polygon]:
    if g is None or g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for part in getattr(g, "geoms", []) for p in polygons(part)]


def label(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """Connected areas of a boolean grid, neighbours across edges only (as scipy.ndimage.label's default):
    (labels, n) with 0 outside the mask and 1..n inside, numbered in reading order of each area's first pixel."""
    m = np.asarray(mask, dtype=bool)
    h, w = m.shape
    edge = np.diff(np.pad(m, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    rows, starts = np.nonzero(edge == 1)       # runs of the mask along each row, in reading order
    ends = np.nonzero(edge == -1)[1]
    n = len(rows)
    if not n:
        return np.zeros((h, w), np.int32), 0
    first = np.searchsorted(rows, np.arange(h + 1))
    us, vs = [], []
    for r in range(h - 1):  # a run joins every run of the next row it overlaps
        a, b, c = first[r], first[r + 1], first[r + 2]
        if a == b or b == c:
            continue
        lo = b + np.searchsorted(ends[b:c], starts[a:b], side="right")
        hi = b + np.searchsorted(starts[b:c], ends[a:b], side="left")
        k = np.maximum(hi - lo, 0)
        if k.any():
            us.append(np.repeat(np.arange(a, b), k))
            vs.append(np.concatenate([np.arange(x, y) for x, y in zip(lo, hi) if y > x]))
    root = np.arange(n)
    if us:
        u, v = np.concatenate(us), np.concatenate(vs)
        while True:  # the smallest run number spreads over every edge, then pointer jumping
            low = np.minimum(root[u], root[v])
            before = root.copy()
            np.minimum.at(root, u, low)
            np.minimum.at(root, v, low)
            root = root[root]
            if np.array_equal(root, before):
                break
    _, comp = np.unique(root, return_inverse=True)  # runs are in reading order, so are the roots
    flat = np.zeros(h * w + 1, np.int64)
    np.add.at(flat, rows * w + starts, comp + 1)
    np.add.at(flat, rows * w + ends, -(comp + 1))
    return np.cumsum(flat[:-1]).reshape(h, w).astype(np.int32), int(np.max(comp)) + 1


def erode(mask: np.ndarray, r: int) -> np.ndarray:
    """What is left of a boolean grid after erosion with a (2r+1)-pixel square; outside the grid counts as
    inside the mask (as scipy.ndimage.binary_erosion with border_value=1)."""
    out = np.asarray(mask, dtype=bool)
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r + 1, r)
        gaps = np.cumsum(np.pad(~out, pad).astype(np.int32), axis=axis)
        n = out.shape[axis]
        window = gaps[2 * r + 1:2 * r + 1 + n] - gaps[:n] if axis == 0 else gaps[:, 2 * r + 1:2 * r + 1 + n] - gaps[:, :n]
        out = window == 0
    return out
