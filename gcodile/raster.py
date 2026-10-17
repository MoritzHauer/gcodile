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
    scipy.ndimage.gaussian_filter (mode "reflect"), so the burn model matches laser/laser_sim.py."""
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
