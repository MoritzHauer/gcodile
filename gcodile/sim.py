"""Preview rendering for material-removal simulations, plus re-exports of the heightmap kernel."""
from __future__ import annotations

import math

import numpy as np

from .gcode import Program
from .heightmap import auto_res, depth_and_surface, max_depth_of_cut, simulate, simulate_files
from .model.types import StockData
from .mpl import agg, locked

PREVIEW_PX = 900  # cells along the longer side of a shaded preview: about what the figure shows

__all__ = ["PREVIEW_PX", "auto_res", "depth_and_surface", "max_depth_of_cut", "render", "simulate", "simulate_files"]


@locked
def render(prog: Program, stock: StockData, heights: np.ndarray, extent, path, title: str = "",
           result: str = "Simulation: result") -> None:
    agg()
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from matplotlib.colors import LightSource
    from matplotlib.patches import Rectangle

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 6), constrained_layout=True)

    # Left: toolpath top view
    rapids = [[s.start[:2], s.end[:2]] for s in prog.segments if s.rapid]
    if rapids:  # one collection, not a line per move
        ax1.add_collection(LineCollection(rapids, colors="0.6", lw=0.6, linestyles="--"))
    cut = [s for s in prog.segments if not s.rapid]
    if cut:
        z = np.array([min(s.start[2], s.end[2]) for s in cut])
        segs = np.array([[s.start[:2], s.end[:2]] for s in cut])
        lc = LineCollection(list(segs), array=z, cmap="viridis_r", lw=1.2)
        ax1.add_collection(lc)
        fig.colorbar(lc, ax=ax1, label="Z [mm]", shrink=0.8)
    ax1.add_patch(Rectangle(stock.bounds[:2], stock.size_x, stock.size_y, fill=False, ec="k", lw=1))
    ax1.plot(0, 0, "r+", ms=14, mew=2)
    ax1.annotate("zero X0 Y0", (0, 0), (4, -8), textcoords="offset points", color="r")
    ax1.set_title("Toolpath (top view)")

    # Right: simulated result, shaded at about the resolution it is shown in (min of each block: cuts stay visible)
    k = max(1, math.ceil(max(heights.shape) / PREVIEW_PX))
    ny, nx = heights.shape[0] // k * k, heights.shape[1] // k * k
    small = heights[:ny, :nx].reshape(ny // k, k, nx // k, k).min(axis=(1, 3))
    ls = LightSource(azdeg=315, altdeg=45)
    shaded = ls.shade(small, cmap=plt.cm.copper, vert_exag=3 / k, blend_mode="soft",
                      vmin=-stock.thickness - 1, vmax=0)
    res = (extent[1] - extent[0]) / heights.shape[1]
    extent = (extent[0], extent[0] + nx * res, extent[2], extent[2] + ny * res)
    ax2.imshow(shaded, origin="lower", extent=extent)
    ax2.set_title(result)

    for ax in (ax1, ax2):
        ax.set_aspect("equal")
        ax.set_xlim(extent[0], extent[1])
        ax.set_ylim(extent[2], extent[3])
        ax.set_xlabel("X [mm]")
        ax.set_ylabel("Y [mm] (back)")
    fig.suptitle(title)
    fig.savefig(path, dpi=130)
    plt.close(fig)
