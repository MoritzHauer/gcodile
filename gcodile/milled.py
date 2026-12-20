"""What comes off the machine: the simulated stock after every file of a job, compared with the design.

The height map comes from simulating the G-code (`sim.simulate_files`), so the render shows the
real milled part, not the drawing: inside corners rounded to the cutter radius, pocket floors,
holding tabs, and what a cutter cannot reach. The design comes in as data (`Design`, which `design.py` makes
from a job's operations): outside profiles keep their shape, inside profiles (holes) and pockets remove theirs.
This module knows no generator, so it judges a design from any source.

Two differences are measured on the height map:
- missed: the design removes it, but no cutter got there. A pocket corner, a slit or a letter
  stroke narrower than the cutter, a notch in an outline. Checked in each pocket, and in the
  band of one cutter diameter along each cut line, where the cutter must have passed.
- gouged: the design keeps it, but the G-code cut it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import contourpy
import numpy as np
import shapely
from PIL import Image
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .mpl import LOCK, agg, locked
from .problems import Finding

SPOILBOARD = "#46525a"   # through cuts: you look at the spoilboard
WOOD = "#d9bf94"         # material without a colour in gcodile/data/tools/materials.toml
MISSED, GOUGED, DESIGN = "#e5242b", "#d61fd6", "#00a6d6"


@dataclass
class Feature:
    label: str
    kind: str        # "pocket" | "hole" | "outline"
    area: float      # mm², the design feature (pocket area, or the area inside the cut line)
    missed: float    # mm² of it no cutter reached
    largest: float = 0.0  # mm², the largest single spot not reached

    def lost(self, r: float) -> bool:
        """More than rounded corners: a spot larger than a sharp corner leaves, or a tenth of the feature."""
        return self.largest > 2 * r * r or self.missed > 0.1 * self.area


@dataclass
class Milled:
    extent: tuple[float, float, float, float]   # x0, x1, y0, y1 of the height map, mm
    res: float
    thickness: float
    image: Path                                 # top-down render (north up), pixels cover `image_extent`
    image_extent: tuple[float, float, float, float]
    figure: Path                                # for people: render with the differences, and a 3D view
    design: list[tuple[str, BaseGeometry]]      # (kind, shape) of every cut line, job coordinates
    missed: BaseGeometry
    gouged: BaseGeometry
    features: list[Feature] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    color: str = WOOD                           # raw material colour
    view3d: Path | None = None                  # the 3D view alone

    @property
    def missed_area(self) -> float:
        return self.missed.area

    @property
    def gouged_area(self) -> float:
        return self.gouged.area


class Cut(NamedTuple):
    """One cut of the design, in job coordinates. Kinds: "outline" (outside profile), "hole" (inside profile),
    "pocket" (also a groove: a profile on the line, or a traced line), "carve" (a V-carving: its region is cut,
    to no single depth, so it is not measured)."""
    kind: str
    shape: BaseGeometry
    depth: float     # mm below the stock top
    radius: float    # the cutter's
    label: str


class Reach(NamedTuple):
    """The part of a drawn pocket that its cutter can reach, edge relief included, at the pocket's depth."""
    label: str
    shape: BaseGeometry
    depth: float


@dataclass
class Design:
    """What the job should leave, as data: the stock, its colour, the cuts and what each pocket can reach."""
    name: str
    bounds: tuple[float, float, float, float]   # the stock in job coordinates: min x, min y, max x, max y
    thickness: float
    cuts: list[Cut]
    reach: list[Reach] = field(default_factory=list)
    color: str = WOOD                           # the raw material's colour


def analyse(design: Design, heights: np.ndarray, extent, res: float, out_dir: Path, view3d: bool = True) -> Milled:
    """Compare the milled height map with the design, write `<job>_milled.jpg` (render) and
    `<job>_milled.png` (render with the differences, plus a 3D view)."""
    ny, nx = heights.shape
    xs = extent[0] + np.arange(nx) * res
    ys = extent[2] + np.arange(ny) * res
    tol = 0.05
    edge = 1.5 * res  # grid rounding: stay this far from every design edge
    cuts = design.cuts
    outlines = [g for k, g, *_ in cuts if k == "outline"]
    solid = unary_union(outlines) if outlines else box(*design.bounds)
    keep = solid.difference(unary_union([g for k, g, *_ in cuts if k != "outline"] or [Polygon()]))

    missed = []
    features = []
    measured = [d for d in cuts if d[0] != "carve"]
    for kind, g, depth, r, label in measured:
        zone: BaseGeometry
        if kind == "pocket":
            zone, floor = g.buffer(-edge), -depth + tol
        else:
            band = 2 * r - 2 * res  # the cutter passed here, all along the cut line
            zone = (g.buffer(band).difference(g.buffer(edge)) if kind == "outline"
                    else g.buffer(-edge).difference(g.buffer(-band)))
            floor = -tol  # untouched: the cutter never came here
        spots = _polys(_mask(zone, xs, ys) & (heights > floor), xs, ys)
        missed.append(spots)
        area = g.area if kind != "outline" else sum(Polygon(q.exterior).area for q in _plist(g))  # inside the cut line
        features.append(Feature(label, kind, area, spots.area, max((q.area for q in _plist(spots)), default=0.0)))
    gouged = _mask(keep.buffer(-edge), xs, ys) & (heights < -tol)
    for kind, g, depth, *_ in cuts:
        if kind == "pocket":
            # Deeper pockets and through-cuts are intentional, including nested pockets.
            deeper = unary_union([other.buffer(edge) for k, other, d, *_ in cuts
                                  if k != "outline" and d > depth + tol and other.intersects(g)])
            protected = g.buffer(-edge).intersection(solid.buffer(-edge)).difference(deeper)
            gouged |= _mask(protected, xs, ys) & (heights < -depth - tol)

    missed_g, gouged_g = unary_union(missed or [Polygon()]), _polys(gouged, xs, ys)
    findings = []
    for label, reachable, depth in design.reach:
        zone = reachable.buffer(-edge)
        left = _mask(zone, xs, ys) & (heights > -depth + tol)
        missed_reachable = np.count_nonzero(left) * res * res
        if missed_reachable > max(0.1, 3 * res * res):
            c = max(_plist(_polys(left, xs, ys)), key=lambda p: p.area).centroid
            findings.append(Finding("WARNING", f"{label}: {missed_reachable:.1f} mm² reachable pocket material "
                                               f"remains (including permitted edge relief, the largest at x {c.x:.0f}, "
                                               f"y {c.y:.0f}); inspect the toolpath"))
    for f, (_, _, _, r, _) in zip(features, measured):
        if f.lost(r):
            findings.append(Finding("WARNING", f"{f.label}: {f.missed:.0f} mm² the {2 * r:g} mm cutter cannot reach, "
                                               f"the largest spot {f.largest:.0f} mm² (red in the milled preview)"))
    if gouged_g.area > 1.0:
        findings.append(Finding("WARNING", f"{gouged_g.area:.0f} mm² cut away that the design keeps "
                                           f"(magenta in the milled preview)"))
    findings.append(Finding("INFO", f"Milled result: {missed_g.area:.0f} mm² of the design no cutter reaches "
                                    f"(rounded inside corners and details narrower than the cutter)"))
    findings.append(Finding("INFO", f"Outline comparison tolerance: {edge:g} mm XY (1.5 simulation cells), "
                                    f"{tol:g} mm Z; drawn pocket edges include the cutter radius"))

    name = design.name
    color = design.color
    rgb = shade(heights, design.thickness, res, color)
    image = out_dir / f"{name}_milled.jpg"
    k = max(1, math.ceil(max(rgb.shape[:2]) / 1600))
    ky, kx = rgb.shape[0] // k * k, rgb.shape[1] // k * k
    small = rgb[:ky, :kx].reshape(ky // k, k, kx // k, k, 3).mean(axis=(1, 3))
    agg()
    import matplotlib.pyplot as plt

    with LOCK:   # pyplot is not thread-safe (gcodile.mpl)
        plt.imsave(image, small[::-1], format="jpeg", pil_kwargs={"quality": 88})
    x0, y0 = extent[0] - res / 2, extent[2] - res / 2  # cell i is centred on x0 + i * res
    milled = Milled(extent, res, design.thickness, image, (x0, x0 + kx * res, y0, y0 + ky * res),
                    out_dir / f"{name}_milled.png", [(kd, g) for kd, g, *_ in cuts], missed_g, gouged_g,
                    features, findings, color)
    _figure(milled, heights, small, f"{name}: milled result", view3d)
    return milled


def shade(heights: np.ndarray, thickness: float, res: float, color: str) -> np.ndarray:
    """RGB render of a height map (rows as in the map: row 0 = front). Deeper is darker,
    through cuts show the spoilboard, and a light from the back-left shades the walls."""
    from matplotlib.colors import LightSource

    rgb = _base(heights, thickness, color)
    light = LightSource(azdeg=315, altdeg=40).hillshade(heights[::-1], vert_exag=2, dx=res, dy=res)[::-1]
    return np.clip(rgb * (0.6 + 0.4 * light[..., None]), 0, 1)


def _base(z: np.ndarray, thickness: float, color: str) -> np.ndarray:
    from matplotlib.colors import to_rgb

    depth = np.clip(-z / thickness, 0, 1)[..., None]
    rgb = np.array(to_rgb(color)) * (1 - 0.4 * depth)
    rgb[z <= -thickness + 0.02] = to_rgb(SPOILBOARD)
    return rgb


@locked
def _figure(m: Milled, heights: np.ndarray, rgb: np.ndarray, title: str, view3d: bool) -> None:
    """`rgb`: the render, covering m.image_extent (row 0 = front)."""
    agg()
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    x0, x1, y0, y1 = m.extent
    fig = plt.figure(figsize=(13 if view3d else 7, 6.5), constrained_layout=True, dpi=110)
    ax = fig.add_subplot(1, 2 if view3d else 1, 1)
    ax.imshow(rgb, origin="lower", extent=m.image_extent, interpolation="nearest")
    for kind, g in m.design:
        for ring in _rings(g):
            ax.plot(*ring.xy, color=DESIGN, lw=0.6, ls="--" if kind == "pocket" else "-")
    for g, c in ((m.missed, MISSED), (m.gouged, GOUGED)):
        for p in _plist(g):
            ax.fill(*p.exterior.xy, color=c, alpha=0.85, lw=0)
    ax.set_aspect("equal")
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_xlabel("X [mm]")
    ax.set_ylabel("Y [mm] (back)")
    ax.set_title(f"Top view. Blue: design cut lines (dashed: pockets). Red: missed {m.missed_area:.0f} mm²"
                 + (f", magenta: gouged {m.gouged_area:.0f} mm²" if m.gouged_area > 0.5 else ""), fontsize=9)
    if view3d:
        ax3 = fig.add_subplot(1, 2, 2, projection="3d")
        k = max(1, math.ceil(max(heights.shape) / 220))
        ny, nx = heights.shape[0] // k * k, heights.shape[1] // k * k
        h = heights[:ny, :nx].reshape(ny // k, k, nx // k, k).min(axis=(1, 3))  # keep narrow cuts visible
        X, Y = np.meshgrid(x0 + (np.arange(nx // k) + 0.5) * k * m.res, y0 + (np.arange(ny // k) + 0.5) * k * m.res)
        P = np.stack([X, Y, h], axis=-1)
        quads = np.stack([P[:-1, :-1], P[:-1, 1:], P[1:, 1:], P[1:, :-1]], axis=2).reshape(-1, 4, 3)
        # colour of the highest corner (a wall is the material it is cut into), lit from the front-left
        top = np.max(quads[:, :, 2], axis=1)
        base = _base(top, m.thickness, m.color)
        nrm = np.cross(quads[:, 2] - quads[:, 0], quads[:, 3] - quads[:, 1])
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
        light = np.array([-0.45, -0.6, 0.66])
        lit = 0.45 + 0.55 * np.clip(np.abs(nrm @ light), 0, 1)
        ax3.add_collection3d(Poly3DCollection(quads, facecolors=np.clip(base * lit[:, None], 0, 1),
                                              linewidths=0, antialiased=False))
        ax3.set_xlim(x0, x1)
        ax3.set_ylim(y0, y1)
        ax3.set_zlim(float(h.min()), 0.0)
        ax3.set_box_aspect((x1 - x0, y1 - y0, max(m.thickness * 1.8, 0.04 * max(x1 - x0, y1 - y0))))
        ax3.view_init(elev=50, azim=-62)
        ax3.set_axis_off()
        ax3.set_title("3D view (depth exaggerated)", fontsize=9)
    fig.suptitle(title)
    # drawn once: the figure, and the 3D view cut out of the same pixels
    canvas = fig.canvas
    assert isinstance(canvas, FigureCanvasAgg)  # the Agg backend, set above
    canvas.draw()
    pixels = np.asarray(canvas.buffer_rgba())[..., :3]
    Image.fromarray(pixels).save(m.figure)
    if view3d:
        m.view3d = m.figure.with_name(m.figure.stem + "_3d.png")
        bb = ax3.get_tightbbox(canvas.get_renderer())
        height = int(pixels.shape[0])
        x0_, y0_, x1_, y1_ = (float(v) for v in (bb.x0, bb.y0, bb.x1, bb.y1))
        row0, row1 = max(0, int(height - y1_)), min(height, math.ceil(height - y0_))
        col0, col1 = max(0, int(x0_)), min(int(pixels.shape[1]), math.ceil(x1_))
        Image.fromarray(pixels[row0:row1, col0:col1]).save(m.view3d)
    plt.close(fig)


def _mask(geom: BaseGeometry, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Cells of the grid (xs, ys) whose centre lies in geom; only the bounding box is tested."""
    out = np.zeros((len(ys), len(xs)), dtype=bool)
    if geom.is_empty:
        return out
    minx, miny, maxx, maxy = geom.bounds
    ia, ib = np.searchsorted(xs, [minx, maxx])
    ja, jb = np.searchsorted(ys, [miny, maxy])
    if ia >= ib or ja >= jb:
        return out
    X, Y = np.meshgrid(xs[ia:ib], ys[ja:jb])
    out[ja:jb, ia:ib] = shapely.contains_xy(geom, X, Y)
    return out


def _polys(mask: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> BaseGeometry:
    """The cells of a mask as polygons in mm (boundaries half-way between cell centres)."""
    if not mask.any():
        return Polygon()
    z = np.pad(mask, 1).astype(float)
    res = xs[1] - xs[0]
    gx = np.concatenate([[xs[0] - res], xs, [xs[-1] + res]])
    gy = np.concatenate([[ys[0] - res], ys, [ys[-1] + res]])
    gen = contourpy.contour_generator(gx, gy, z, fill_type=contourpy.FillType.OuterOffset)
    polys = []
    for pts, offs in zip(*gen.filled(0.5, 1.5)):
        rings = [pts[a:b] for a, b in zip(offs[:-1], offs[1:])]
        polys.append(Polygon(rings[0], rings[1:]).buffer(0))
    return unary_union(polys)


def _plist(g: BaseGeometry) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [q for part in getattr(g, "geoms", []) for q in _plist(part)]


def _rings(g: BaseGeometry):
    for p in _plist(g):
        if isinstance(p, Polygon):
            yield p.exterior
            yield from p.interiors
