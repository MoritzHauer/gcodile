"""Material-removal simulation on a height map, plus a preview image.

Works on parsed G-code, so it shows what the machine will really do.
Supports flat and ball end mills and V-bits. The grid snaps X and Y: for exact heights see sweep.py.
"""
from __future__ import annotations

import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LightSource
from matplotlib.patches import Rectangle

from .config import Stock, Tool
from .gcode import Program

PREVIEW_PX = 900  # cells along the longer side of a shaded preview: about what the figure shows


def _kernel(tool: Tool, res: float, shrink: float = 0.0) -> np.ndarray:
    """Height of the tool tip surface relative to its lowest point; inf outside the tool
    (outside the tool radius minus `shrink`)."""
    n = int(np.ceil(tool.radius / res))
    d = np.hypot(*np.meshgrid(np.arange(-n, n + 1) * res, np.arange(-n, n + 1) * res))
    if tool.type == "flat":
        k = np.zeros_like(d)
    elif tool.type == "ball":
        k = tool.radius - np.sqrt(np.clip(tool.radius ** 2 - d ** 2, 0, None))
    elif tool.type == "vbit" and tool.angle:
        k = np.maximum(0.0, d - tool.tip_flat / 2) / math.tan(math.radians(tool.angle / 2))
    else:
        raise NotImplementedError(f"simulation for tool type {tool.type} not implemented yet")
    k[d > tool.radius - shrink] = np.inf
    return k


def auto_res(stock: Stock) -> float:
    """Grid step for a stock: 0.2 mm, coarser for big sheets so the map stays a few million cells."""
    return max(0.2, math.ceil(max(stock.size_x, stock.size_y) / 2000 / 0.1 - 1e-9) * 0.1)


def simulate(prog: Program, stock: Stock, tool: Tool, res: float = 0.2):
    """Return (heights, extent). heights[iy, ix]: surface Z, 0 = stock top."""
    h, extent = _blank(stock, res, tool.diameter + 2)
    _carve(h, extent, prog, tool, res)
    return h, extent


def simulate_files(files: list[tuple[Program, Tool]], stock: Stock, res: float | None = None):
    """Run several files one after the other on the same stock (a job with tool changes).
    Returns ([heights after each file], extent, res)."""
    res = res or auto_res(stock)
    h, extent = _blank(stock, res, max(t.diameter for _, t in files) + 2)
    steps = []
    for prog, tool in files:
        _carve(h, extent, prog, tool, res)
        steps.append(h.copy())
    return steps, extent, res


def max_depth_of_cut(prog: Program, stock: Stock, tool: Tool, res: float = 0.5) -> tuple[float, int]:
    """Deepest material the tool cuts in one go (mm, from the tool tip up) and its G-code line.

    That is the real stepdown: what a pass meets, not what the file intends. Below the stock
    the spoilboard counts as material.
    """
    return depth_and_surface(prog, stock, tool, res)[0]


def depth_and_surface(prog: Program, stock: Stock, tool: Tool, res: float = 0.5):
    """max_depth_of_cut, and the surface the program leaves: ((depth, line), heights, extent)."""
    h, extent = _blank(stock, res, tool.diameter + 2)
    worst = _carve(h, extent, prog, tool, res, track=True)
    return worst, h, extent


def _blank(stock: Stock, res: float, margin: float):
    """Uncut stock (Z 0) on a spoilboard (Z -thickness), `margin` mm around it, in G-code coordinates."""
    sx0, sy0, sx1, sy1 = stock.bounds
    x0, y0 = sx0 - margin, sy0 - margin
    nx = int(np.ceil((stock.size_x + 2 * margin) / res))
    ny = int(np.ceil((stock.size_y + 2 * margin) / res))
    xs = x0 + np.arange(nx) * res
    ys = y0 + np.arange(ny) * res
    inside = ((xs[None, :] >= sx0) & (xs[None, :] <= sx1)
              & (ys[:, None] >= sy0) & (ys[:, None] <= sy1))
    return np.where(inside, 0.0, -stock.thickness), (x0, x0 + nx * res, y0, y0 + ny * res)


def _carve(h: np.ndarray, extent, prog: Program, tool: Tool, res: float, track: bool = False):
    """Cut the program into the height map `h` (in place). With `track`, return the deepest
    cut per pass and its line."""
    x0, y0 = extent[0], extent[2]
    ny, nx = h.shape
    k = _kernel(tool, res)
    n = k.shape[0] // 2
    # engagement is measured without the outermost cell ring: grid rounding makes it noisy
    k_in = _kernel(tool, res, shrink=res)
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
                continue  # outside the simulated area, the checker reports this
            win = h[ya:yb, xa:xb]
            if track:
                doc = float(np.max(win - (p[2] + k_in)))
                if doc > worst[0]:
                    worst = (doc, s.line)
            np.minimum(win, p[2] + k, out=win)
    return worst


def render(prog: Program, stock: Stock, heights: np.ndarray, extent, path, title: str = "",
           result: str = "Simulation: result") -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 6), constrained_layout=True)

    # Left: toolpath top view
    from matplotlib.collections import LineCollection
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
