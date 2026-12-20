"""Image -> vector shapes: the picture's tones traced into polygons (mm, picture coordinates, Y up).

The image is turned into darkness (0 = white, 1 = black), blurred a little, and cut into `levels`
cumulative tone levels: level k covers every pixel at least as dark as threshold k, so level k+1 lies
inside level k, like the contour lines of a map. Each connected region of a level is one Shape. The
outlines follow the threshold between pixels (contourpy), so they are smooth, and are then simplified.
A board shape (id 0, level 0) can stand for the whole picture: the backing sheet.

Thresholds come from a 1-D k-means of the darkness histogram (`levels` + 1 tones, the lightest is the
background), or are given by hand. Inverting traces the light parts instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import contourpy
import numpy as np
from PIL import Image, ImageOps
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from .mpl import agg, locked
from .raster import gaussian_filter, polygons

BOARD_RADIUS = 3.0  # mm, corners of the board shape


@dataclass
class Shape:
    id: int
    level: int          # 0 = the board, 1.. = tone levels, darkest last
    geom: Polygon

    @property
    def area(self) -> float:
        return self.geom.area


@dataclass
class Trace:
    width: float                    # mm
    height: float                   # mm
    thresholds: list[float]         # darkness 0..1 of levels 1..n
    shapes: list[Shape]
    colors: list[str]               # mean colour of each tone band in the image, level 0 = background
    px: float                       # mm per pixel of the traced raster

    @property
    def levels(self) -> int:
        return len(self.thresholds)

    def shape(self, sid: int) -> Shape:
        return next(s for s in self.shapes if s.id == sid)


def load_image(path: Path, max_px: int = 700) -> np.ndarray:
    """RGB in 0..1, transparency flattened on white, EXIF rotation applied, the long side at most `max_px`."""
    im = ImageOps.exif_transpose(Image.open(path))
    im = im.convert("RGBA")
    im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("RGB")
    k = max(im.size) / max_px
    if k > 1:
        im = im.resize((max(1, round(im.width / k)), max(1, round(im.height / k))), Image.Resampling.LANCZOS)
    return np.asarray(im, dtype=np.float32) / 255


def darkness(rgb: np.ndarray) -> np.ndarray:
    """0 = white, 1 = black (ITU-R 601 luma, as Pillow's "L")."""
    return 1 - (rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114)


def auto_thresholds(dark: np.ndarray, levels: int) -> list[float]:
    """`levels` thresholds that split the darkness into `levels` + 1 tones (1-D k-means on the histogram)."""
    hist, edges = np.histogram(dark, bins=256, range=(0.0, 1.0))
    mids = (edges[:-1] + edges[1:]) / 2
    lo, hi = np.percentile(dark, [1, 99])
    if hi - lo < 0.05:  # a flat picture: spread evenly
        return [round(float(v), 4) for v in np.linspace(0, 1, levels + 2)[1:-1]]
    centers = np.linspace(lo, hi, levels + 1)
    for _ in range(100):
        idx = np.searchsorted((centers[:-1] + centers[1:]) / 2, mids)
        new = np.array([np.average(mids[idx == k], weights=hist[idx == k]) if hist[idx == k].sum() else centers[k]
                        for k in range(levels + 1)])
        if np.allclose(new, centers, atol=1e-6):
            break
        centers = new
    cuts = np.sort((centers[:-1] + centers[1:]) / 2)
    for i in range(1, len(cuts)):  # strictly increasing, or two levels would be the same
        cuts[i] = max(cuts[i], cuts[i - 1] + 0.01)
    return [round(float(v), 4) for v in np.clip(cuts, 0.01, 0.99)]


def trace_image(path: Path, width: float = 200.0, levels: int = 3, thresholds: list[float] | None = None,
                invert: bool = False, blur: float = 0.5, simplify: float = 0.2, min_area: float = 4.0,
                board: bool = True, max_px: int = 700) -> Trace:
    """Trace an image `width` mm wide (the height follows its aspect ratio) into tone-level shapes."""
    rgb = load_image(path, max_px)
    return trace_array(rgb, width, levels, thresholds, invert, blur, simplify, min_area, board)


def trace_array(rgb: np.ndarray, width: float = 200.0, levels: int = 3, thresholds: list[float] | None = None,
                invert: bool = False, blur: float = 0.5, simplify: float = 0.2, min_area: float = 4.0,
                board: bool = True) -> Trace:
    ny, nx = rgb.shape[:2]
    px = width / nx
    height = ny * px
    dark = darkness(rgb)
    if invert:
        dark = 1 - dark
    if thresholds is None:
        thresholds = auto_thresholds(dark, levels)
    thresholds = sorted(float(t) for t in thresholds)
    smooth = gaussian_filter(dark, blur / px) if blur > 0 else dark
    z = np.pad(smooth, 1)  # zero darkness around the picture: every outline closes
    xs = (np.arange(nx + 2) - 0.5) * px
    ys = height - (np.arange(ny + 2) - 0.5) * px
    gen = contourpy.contour_generator(xs, ys, z, fill_type=contourpy.FillType.OuterOffset)
    outline = (box(BOARD_RADIUS, BOARD_RADIUS, width - BOARD_RADIUS, height - BOARD_RADIUS)
               .buffer(BOARD_RADIUS, quad_segs=8) if board else box(0, 0, width, height))

    shapes = [Shape(0, 0, outline)] if board else []
    sid = 1
    for k, t in enumerate(thresholds, 1):
        found = []
        for pts, offs in zip(*gen.filled(t, 2.0)):
            rings = [pts[a:b] for a, b in zip(offs[:-1], offs[1:])]
            if len(rings[0]) < 4:
                continue
            poly = Polygon(rings[0], [r for r in rings[1:] if len(r) >= 4]).buffer(0)
            found += polygons(poly.intersection(outline).simplify(simplify, preserve_topology=True))
        for poly in sorted(_clean(found, min_area), key=lambda p: -p.area):
            shapes.append(Shape(sid, k, poly))
            sid += 1
    return Trace(width, height, thresholds, shapes, _band_colors(rgb, dark, thresholds), px)


def _clean(polys: list[Polygon], min_area: float) -> list[Polygon]:
    """Drop specks and pinholes smaller than `min_area` mm²."""
    out = []
    for p in polys:
        if p.area < min_area:
            continue
        holes = [r for r in p.interiors if Polygon(r).area >= min_area]
        out += polygons(Polygon(p.exterior, holes).buffer(0))
    return [p for p in out if p.area >= min_area]


def _band_colors(rgb: np.ndarray, dark: np.ndarray, thresholds: list[float]) -> list[str]:
    from matplotlib.colors import to_hex

    edges = [-1.0, *thresholds, 2.0]
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        band = (dark >= a) & (dark < b)
        c = rgb[band].mean(axis=0) if band.any() else np.full(3, 1 - (a + b) / 2 if b < 2 else 0.1)
        r, g, b = (float(v) for v in np.clip(c, 0, 1))
        out.append(to_hex((r, g, b)))
    return out


def level_union(trace: Trace, level: int):
    return unary_union([s.geom for s in trace.shapes if s.level == level])


@locked
def render_trace(rgb: np.ndarray, trace: Trace, path: Path) -> None:
    """The image next to the traced shapes, coloured by level and labelled with their ids."""
    agg()
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MplPath

    fig, (a, b) = plt.subplots(1, 2, figsize=(13, 6.5 * min(1.6, trace.height / trace.width) + 0.6),
                               constrained_layout=True)
    a.imshow(rgb, extent=(0, trace.width, 0, trace.height))
    a.set_title("Image")
    for s in trace.shapes:
        for p in polygons(s.geom):
            verts = [np.asarray(r.coords) for r in (p.exterior, *p.interiors)]
            codes = [c for v in verts for c in [MplPath.MOVETO] + [MplPath.LINETO] * (len(v) - 2) + [MplPath.CLOSEPOLY]]
            b.add_patch(PathPatch(MplPath(np.vstack(verts), codes), fc=trace.colors[s.level], ec="#000000", lw=0.4))
    small = len(trace.shapes) > 60
    for s in trace.shapes:
        if s.level and (not small or s.area > trace.width * trace.height / 400):
            c = s.geom.representative_point()
            b.annotate(str(s.id), (c.x, c.y), ha="center", va="center", fontsize=7,
                       bbox=dict(boxstyle="round,pad=0.15", fc="#ffffffcc", ec="none"))
    b.set_title(f"{len(trace.shapes)} shapes in {trace.levels} levels; thresholds "
                + ", ".join(f"{t:.2f}" for t in trace.thresholds))
    for ax in (a, b):
        ax.set_xlim(0, trace.width)
        ax.set_ylim(0, trace.height)
        ax.set_aspect("equal")
        ax.set_xlabel("X [mm]")
    fig.savefig(path, dpi=100)
    plt.close(fig)
