"""Material-removal simulation on a height map, plus a preview image.

Works on parsed G-code, so it shows what the machine will really do.
Supports flat and ball end mills and V-bits. The grid snaps X and Y: for exact heights see sweep.py.
"""
from __future__ import annotations

import math

import numpy as np

from .config import Stock, Tool
from .gcode import Program
from .mpl import agg
from .problems import Unsupported

PREVIEW_PX = 900  # cells along the longer side of a shaded preview: about what the figure shows
CHUNK = 256       # steps measured together when the deepest cut per pass is tracked (`_carve`)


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
        raise Unsupported(f"simulation for tool type {tool.type} not implemented yet")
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
    cut per pass and its line.

    Every move is stamped with the tool's kernel every half cell along its length. The stamps are taken all at
    once (a cell keeps the lowest of them, whatever their order). With `track`, a step's cut depends on the
    steps before it: each chunk of steps gets an upper bound from the surface before the chunk, and only the
    steps whose bound can beat the deepest cut so far are measured exactly, against that surface and the
    stamps before them in the chunk."""
    x0, y0 = extent[0], extent[2]
    ny, nx = h.shape
    k = _kernel(tool, res)
    n = k.shape[0] // 2
    ix, iy, z, lines = _steps(prog, res, x0, y0, n, nx, ny)
    flat = h.reshape(-1)
    offs, kv = _offsets(k, n, nx)
    cell = iy * nx + ix
    if not track:
        _stamp(flat, cell, z, offs, kv)
        return (0.0, 0)
    # engagement is measured without the outermost cell ring: grid rounding makes it noisy
    k_in = _kernel(tool, res, shrink=res)
    in_offs, in_kv = _offsets(k_in, n, nx)
    worst, worst_line = 0.0, 0
    kp = np.pad(k, 2 * n, constant_values=np.inf)
    w = np.arange(2 * n + 1)
    for c0 in range(0, len(z), CHUNK):
        cc, zz, xx, yy = cell[c0:c0 + CHUNK], z[c0:c0 + CHUNK], ix[c0:c0 + CHUNK], iy[c0:c0 + CHUNK]
        bound = np.full(len(zz), -np.inf)
        for o, v in zip(in_offs, in_kv):
            np.maximum(bound, flat[cc + o] - (zz + v), out=bound)
        cand = np.flatnonzero(bound > worst)
        best, best_i = worst, -1
        for i in cand[np.lexsort((cand, -bound[cand]))]:         # highest bound first, then file order
            if bound[i] < best or (bound[i] == best and best_i >= 0 and i > best_i):
                break                                           # no step left can beat it
            win = h[yy[i] - n:yy[i] + n + 1, xx[i] - n:xx[i] + n + 1]
            near = np.flatnonzero((np.abs(xx[:i] - xx[i]) <= 2 * n) & (np.abs(yy[:i] - yy[i]) <= 2 * n))
            if len(near):                                       # the steps before it in this chunk
                oy, ox = yy[near] - yy[i], xx[near] - xx[i]
                st = zz[near][:, None, None] + kp[w[None, :, None] - oy[:, None, None] + 2 * n,
                                                  w[None, None, :] - ox[:, None, None] + 2 * n]
                win = np.minimum(win, st.min(axis=0))
            doc = float(np.max(win - (zz[i] + k_in)))
            if doc > best or (best_i >= 0 and doc == best and i < best_i):   # the first deepest, as in file order
                best, best_i = doc, int(i)
        if best_i >= 0:
            worst, worst_line = best, int(lines[c0 + best_i])
        _stamp(flat, cc, zz, offs, kv)
    return (worst, worst_line)


def _steps(prog: Program, res: float, x0: float, y0: float, n: int, nx: int, ny: int):
    """The stamp positions of every move below the stock top, in file order: (cell x, cell y, z, line).
    Positions whose kernel would leave the grid are left out (outside the simulated area, the checker
    reports it)."""
    segs = [s for s in prog.segments if min(s.start[2], s.end[2]) < 0]
    if not segs:
        e = np.zeros(0, dtype=np.int64)
        return e, e, np.zeros(0), e
    a = np.array([s.start for s in segs], dtype=float)
    d = np.array([s.end for s in segs], dtype=float) - a
    q = np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1]) / (res / 2)
    for i in np.flatnonzero(np.abs(q - np.rint(q)) < 1e-6):    # near a whole step count: the length exactly
        q[i] = np.linalg.norm(d[i, :2]) / (res / 2)
    steps = np.maximum(1, np.ceil(q).astype(np.int64))
    cnt = steps + 1
    seg = np.repeat(np.arange(len(segs)), cnt)
    k = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    div = steps[seg]
    t = k * (1.0 / div)                                         # np.linspace(0, 1, steps + 1), bit for bit
    t[k == div] = 1.0
    p = a[seg] + d[seg] * t[:, None]
    ix = np.rint((p[:, 0] - x0) / res).astype(np.int64)
    iy = np.rint((p[:, 1] - y0) / res).astype(np.int64)
    ok = (iy - n >= 0) & (ix - n >= 0) & (iy + n + 1 <= ny) & (ix + n + 1 <= nx)
    lines = np.array([s.line for s in segs], dtype=np.int64)[seg]
    return ix[ok], iy[ok], p[ok, 2], lines[ok]


def _offsets(k: np.ndarray, n: int, nx: int) -> tuple[np.ndarray, np.ndarray]:
    """The kernel's cells as offsets into the flattened grid, and their heights."""
    dy, dx = np.nonzero(np.isfinite(k))
    return (dy - n) * nx + (dx - n), k[dy, dx]


def _stamp(flat: np.ndarray, cell: np.ndarray, z: np.ndarray, offs: np.ndarray, kv: np.ndarray) -> None:
    """Lower `flat` by the kernel at every step; of the steps on one cell only the lowest can cut."""
    order = np.lexsort((z, cell))
    cell, z = cell[order], z[order]
    first = np.concatenate([[True], cell[1:] != cell[:-1]])
    cell, z = cell[first], z[first]
    for o, v in zip(offs, kv):
        idx = cell + o
        flat[idx] = np.minimum(flat[idx], z + v)


def render(prog: Program, stock: Stock, heights: np.ndarray, extent, path, title: str = "",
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
