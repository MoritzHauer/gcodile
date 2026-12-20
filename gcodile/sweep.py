"""Exact surfaces left by straight cutter moves, without snapping X or Y to a grid.

For a point (x, y) the surface under one move from a to b is the lowest cutter surface over the move:
`min over u in [0, 1] of z(u) + kernel(distance to the cutter axis at u)`. For a flat end mill and a V-bit with
a flat tip this minimum has a closed form (segment ends, the flat disk's interval, the cone's stationary
point), so heights are exact wherever they are asked for. The V-bit is taken as a cone without an upper end:
that is exact as long as no move goes deeper than the bit's usable depth, which the caller must check.

`scan` evaluates whole grids. It splits the grid into square nodes and keeps for each node only the moves that
can be the lowest somewhere in it (a move is dropped when its lower bound over the node is above another
move's upper bound; the cone is 1/tan-Lipschitz, a flat footprint is all or nothing). A node whose surface is
one constant height (untouched top, or wholly inside one horizontal flat footprint with nothing lower) is
reported as a constant and needs no grid points. The other nodes end as small leaves with their few moves.
"""
from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from . import _native
from .config import Tool
from .gcode import Program
from .model import cancel as cancels
from .problems import Unsupported

LEAF = 4             # cells along a leaf node (small: a leaf keeps only the moves that matter in it)
CHUNK = 3_000_000    # move-point pairs evaluated at once (a few hundred MB of temporaries at most)
BOUNDS = 500_000     # move-node pairs bounded at once
INF = np.inf


@dataclass
class Cuts:
    """Moves below the stock top as arrays, possibly of several files and cutters. `r` is the flat radius (the
    V-bit's tip or the end mill), `inv_t` is 1/tan(half angle) for a V-bit and 0 for a flat end mill."""
    a: np.ndarray        # (K, 3) start
    b: np.ndarray        # (K, 3) end
    r: np.ndarray        # (K,)
    inv_t: np.ndarray    # (K,)
    line: np.ndarray     # (K,) G-code line of the move

    def __len__(self) -> int:
        return len(self.r)

    @property
    def flat(self) -> np.ndarray:
        return self.inv_t == 0

    def take(self, idx) -> Cuts:
        return Cuts(self.a[idx], self.b[idx], self.r[idx], self.inv_t[idx], self.line[idx])


def tool_shape(tool: Tool) -> tuple[float, float]:
    """(flat radius, 1/tan) of a cutter this module can sweep exactly."""
    if tool.type == "flat":
        return tool.radius, 0.0
    if tool.type == "vbit" and tool.angle:
        return tool.tip_flat / 2, 1.0 / math.tan(math.radians(tool.angle / 2))
    raise Unsupported(f"exact sweep for tool type {tool.type} is not implemented")


def cuts(prog: Program, tool: Tool, mirror_x: float | None = None, below: float = 0.0) -> Cuts:
    """The moves of a parsed file that reach below `below` (rapids too: the file is taken as it is).
    With `mirror_x` = board width the moves are mirrored left to right (X -> width - X)."""
    r, inv_t = tool_shape(tool)
    segs = [s for s in prog.segments if min(s.start[2], s.end[2]) < below]
    a = np.array([s.start for s in segs], dtype=float).reshape(-1, 3)
    b = np.array([s.end for s in segs], dtype=float).reshape(-1, 3)
    if mirror_x is not None:
        a[:, 0], b[:, 0] = mirror_x - a[:, 0], mirror_x - b[:, 0]
    k = len(segs)
    return Cuts(a, b, np.full(k, r), np.full(k, inv_t), np.array([s.line for s in segs], dtype=np.int64))


def join(parts: list[Cuts]) -> Cuts:
    if not parts:
        return Cuts(np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0), np.zeros(0), np.zeros(0, dtype=np.int64))
    return Cuts(*(np.concatenate([getattr(p, f) for p in parts]) for f in ("a", "b", "r", "inv_t", "line")))


def boxes(c: Cuts) -> np.ndarray:
    """(K, 4) x0, y0, x1, y1 of the area each move cuts below the stock top."""
    low = np.minimum(c.a[:, 2], c.b[:, 2])
    reach = np.where(c.inv_t > 0, c.r - np.minimum(low, 0.0) / np.where(c.inv_t > 0, c.inv_t, 1.0), c.r)
    lo, hi = np.minimum(c.a[:, :2], c.b[:, :2]), np.maximum(c.a[:, :2], c.b[:, :2])
    return np.column_stack([lo - reach[:, None], hi + reach[:, None]])


def _eval(c: Cuts, si: np.ndarray, px: np.ndarray, py: np.ndarray, guard: float | None = None):
    """Exact surface of move si[k] at (px[k], py[k]); arrays broadcast (si may be (n, 1), points (1, m)).

    Returns (z, d, zg): z = +inf outside a flat end mill's footprint, d = distance to the move's centre line,
    zg (only with `guard` = half diagonal of a grid cell) = an upper bound of the surface over the whole cell.
    """
    ax, ay, az = c.a[si, 0], c.a[si, 1], c.a[si, 2]
    bz = c.b[si, 2]
    vx, vy, vz = c.b[si, 0] - ax, c.b[si, 1] - ay, bz - az
    r, inv_t = c.r[si], c.inv_t[si]
    length = np.hypot(vx, vy)
    still = length < 1e-10
    ls = np.where(still, 1.0, length)
    xx, yy = px - ax, py - ay
    along = np.where(still, 0.0, (xx * vx + yy * vy) / ls)
    orth = np.where(still, np.hypot(xx, yy), np.abs(xx * vy - yy * vx) / ls)
    # the flat disk: lowest Z over the part of the move where the point is under the disk
    span = np.sqrt(np.maximum(0.0, r * r - orth * orth))
    u0 = np.maximum(0.0, (along - span) / ls)
    u1 = np.minimum(1.0, (along + span) / ls)
    under = (orth <= r) & (u0 <= u1)
    zlow = np.minimum(az, bz)
    z = np.where(under, np.where(still, zlow, az + np.where(vz < 0, u1, u0) * vz), INF)
    # distance to the centre line (for bounds and footprints)
    un = np.clip(along / ls, 0.0, 1.0)
    d = np.hypot(along - un * ls, orth)
    cone = inv_t > 0
    if np.any(cone):
        # the cone: both ends and the stationary point of z(u) + (distance - r) / tan
        da = np.hypot(xx, yy)
        db = np.hypot(px - c.b[si, 0], py - c.b[si, 1])
        zc = np.minimum(az + np.maximum(0.0, da - r) * inv_t, bz + np.maximum(0.0, db - r) * inv_t)
        k = np.where(cone, vz / np.where(cone, inv_t, 1.0), 0.0)     # vz * tan
        den = length * length - k * k
        ok = ~still & (den > 1e-18)
        s = np.where(ok, k * orth / np.sqrt(np.where(ok, den, 1.0)), 0.0)
        us = np.clip((along - s) / ls, 0.0, 1.0)
        zs = az + us * vz + np.maximum(0.0, np.hypot(along - us * ls, orth) - r) * inv_t
        zc = np.minimum(zc, np.where(ok, zs, INF))
        z = np.where(cone, np.minimum(z, zc), z)
    if guard is None:
        return z, d, None
    zg = np.where(cone, z + guard * inv_t, np.where(d <= r - guard, np.maximum(az, bz), INF))
    return z, d, zg


def heights_at(c: Cuts, pts: np.ndarray, top: float = 0.0) -> np.ndarray:
    """Exact surface at arbitrary points (n, 2): every move against every point. For a few points."""
    pts = np.asarray(pts, dtype=float).reshape(-1, 2)
    out = np.full(len(pts), top)
    if not len(c):
        return out
    step = max(1, CHUNK // max(1, len(pts)))
    for k0 in range(0, len(c), step):
        si = np.arange(k0, min(len(c), k0 + step))[:, None]
        z, _, _ = _eval(c, si, pts[None, :, 0], pts[None, :, 1])
        out = np.minimum(out, z.min(axis=0))
    return out


@dataclass
class Scan:
    """What `scan` found. Constant nodes: `const_ij` (n, 3) = first cell i (x), j (y) and size in cells, and
    `const_z[f]` (n,) the height of field f there. Leaves: `leaf_ij` (m, 2) first cell of each LEAF x LEAF
    node, and per field the pairs (leaf number, move number), sorted by leaf, with `ptr[f]` their offsets."""
    x0: float
    y0: float
    cell: float
    nx: int
    ny: int
    fields: list[Cuts]
    const_ij: np.ndarray
    const_z: list[np.ndarray]
    leaf_ij: np.ndarray
    pairs: list[np.ndarray]
    ptr: list[np.ndarray]

    @property
    def fine_points(self) -> int:
        """Grid points that have to be evaluated one by one."""
        if not len(self.leaf_ij):
            return 0
        w = np.clip(self.nx - self.leaf_ij[:, 0], 0, LEAF)
        h = np.clip(self.ny - self.leaf_ij[:, 1], 0, LEAF)
        return int(np.sum(w * h))

    def leaves(self, guard: bool = False, chunk: int = CHUNK) -> Iterator[tuple[np.ndarray, list, list]]:
        """Evaluate the leaves in chunks: (leaf numbers, [z per field], [guarded z per field]); each z is
        (leaves, LEAF, LEAF) indexed [leaf, j, i] at the cell centres, the stock top (0) where nothing cuts.
        Guarded z is an upper bound of the surface over each whole cell."""
        n = len(self.leaf_ij)
        if not n:
            return
        hd = self.cell / math.sqrt(2) if guard else None
        off = (np.arange(LEAF) + 0.5) * self.cell
        ox, oy = np.tile(off, LEAF), np.repeat(off, LEAF)       # index j * LEAF + i
        load = np.sum([np.diff(p) for p in self.ptr], axis=0) * LEAF * LEAF  # pair-points per leaf
        start = 0
        while start < n:
            cancels.check()
            stop, total = start + 1, int(load[start])
            while stop < n and total + load[stop] <= chunk:
                total += int(load[stop])
                stop += 1
            ids = np.arange(start, stop)
            zs, zgs = [], []
            for f, c in enumerate(self.fields):
                z = np.zeros((stop - start, LEAF * LEAF))
                zg = np.zeros((stop - start, LEAF * LEAF)) if guard else None
                p0, p1 = self.ptr[f][start], self.ptr[f][stop]
                if p1 > p0:
                    counts = np.diff(self.ptr[f][start:stop + 1])
                    li = np.repeat(ids - start, counts)
                    si = self.pairs[f][p0:p1]
                    px = self.x0 + self.leaf_ij[li + start, 0][:, None] * self.cell + ox[None, :]
                    py = self.y0 + self.leaf_ij[li + start, 1][:, None] * self.cell + oy[None, :]
                    v, _, vg = _eval(c, si[:, None], px, py, hd)
                    first = np.concatenate([[0], np.cumsum(counts)[:-1]])
                    has = counts > 0
                    z[has] = np.minimum(0.0, np.minimum.reduceat(v, first[has], axis=0))
                    if zg is not None:
                        zg[has] = np.minimum(0.0, np.minimum.reduceat(vg, first[has], axis=0))
                zs.append(z.reshape(-1, LEAF, LEAF))
                zgs.append(zg.reshape(-1, LEAF, LEAF) if zg is not None else None)
            yield ids, zs, zgs
            start = stop

    def heights(self, f: int = 0) -> np.ndarray:
        """The whole grid of field f as an array [j, i] (for grids that fit in memory)."""
        h = np.zeros((self.ny, self.nx))
        for (i, j, size), z in zip(self.const_ij, self.const_z[f]):
            if z != 0.0:
                h[j:j + size, i:i + size] = z
        for ids, zs, _ in self.leaves():
            for n, z in zip(ids, zs[f]):
                i, j = self.leaf_ij[n]
                part = h[j:j + LEAF, i:i + LEAF]
                part[...] = z[:part.shape[0], :part.shape[1]]
        return h


def scan(fields: list[Cuts], x0: float, y0: float, cell: float, nx: int, ny: int, shortcut: bool = True,
         only: np.ndarray | None = None, max_pairs: int = 60_000_000) -> Scan:
    """Sort a grid of nx x ny cells (cell centres are the sample points) into constant nodes and leaves.

    `shortcut=False` turns every node that any move can touch into leaves (the plain grid, for comparison).
    `only` (n, 2) restricts the scan to the leaves that contain one of these cells (i, j).
    Raises MemoryError when the work list grows beyond `max_pairs`.
    """
    levels = max(0, math.ceil(math.log2(max(nx, ny, LEAF) / LEAF)))
    size = LEAF << levels
    nodes = np.zeros((1, 2), dtype=np.int64)
    pairs = [(np.zeros(len(c), dtype=np.int64), np.arange(len(c), dtype=np.int64)) for c in fields]
    want = None
    if only is not None:
        want = {LEAF << s: np.unique((only[:, 0] // (LEAF << s)) * (1 << 40) + only[:, 1] // (LEAF << s))
                for s in range(levels + 1)}
    const_ij: list[np.ndarray] = []
    const_z: list[list[np.ndarray]] = [[] for _ in fields]
    leaf_ij = np.zeros((0, 2), dtype=np.int64)
    leaf_pairs: list[tuple[np.ndarray, np.ndarray]] = [(np.zeros(0, np.int64), np.zeros(0, np.int64)) for _ in fields]
    while len(nodes):
        cancels.check()   # a level of the quadtree
        cx = x0 + (nodes[:, 0] + size / 2) * cell
        cy = y0 + (nodes[:, 1] + size / 2) * cell
        rho = size * cell / math.sqrt(2)
        busy = np.zeros(len(nodes), dtype=bool)
        value = []
        kept = []
        for c, (ni, si) in zip(fields, pairs):
            lb, ub, cv = _bounds(c, si, cx[ni], cy[ni], rho)
            top = np.zeros(len(nodes))
            np.minimum.at(top, ni, ub)
            keep = lb <= top[ni]
            ni, si, lb, cv = ni[keep], si[keep], lb[keep], cv[keep]
            v = np.zeros(len(nodes))
            np.minimum.at(v, ni, cv)
            open_ = lb < v[ni] - 1e-12 if shortcut else np.ones(len(ni), dtype=bool)
            np.logical_or.at(busy, ni, open_)
            value.append(v)
            kept.append((ni, si))
        done = ~busy
        if np.any(done):
            const_ij.append(np.column_stack([nodes[done], np.full(int(done.sum()), size)]))
            for f, v in enumerate(value):
                const_z[f].append(v[done])
        if size == LEAF:
            renum = np.cumsum(busy) - 1
            leaf_ij = nodes[busy]
            leaf_pairs = [(renum[ni[busy[ni]]], si[busy[ni]]) for ni, si in kept]
            break
        # split the busy nodes into four
        half = size // 2
        parents = np.flatnonzero(busy)
        child = np.repeat(nodes[parents], 4, axis=0)
        child[:, 0] += np.tile([0, half, 0, half], len(parents))
        child[:, 1] += np.tile([0, 0, half, half], len(parents))
        inside = (child[:, 0] < nx) & (child[:, 1] < ny)
        if want is not None:
            inside &= np.isin((child[:, 0] // half) * (1 << 40) + child[:, 1] // half, want[half])
        renum_parent = np.full(len(nodes), -1, dtype=np.int64)
        renum_parent[parents] = np.arange(len(parents))
        renum_child = np.cumsum(inside) - 1
        pairs = []
        for ni, si in kept:
            m = busy[ni]
            cn = (renum_parent[ni[m]][:, None] * 4 + np.arange(4)[None, :]).ravel()
            cs = np.repeat(si[m], 4)
            ok = inside[cn]
            pairs.append((renum_child[cn[ok]], cs[ok]))
        if sum(len(p[0]) for p in pairs) > max_pairs:
            raise MemoryError("too many cutter moves per area for the exact surface scan")
        nodes, size = child[inside], half
    out_pairs, ptr = [], []
    for ni, si in leaf_pairs:
        order = np.argsort(ni, kind="stable")
        out_pairs.append(si[order])
        ptr.append(np.concatenate([[0], np.cumsum(np.bincount(ni, minlength=len(leaf_ij)))]).astype(np.int64))
    return Scan(x0, y0, cell, nx, ny, fields,
                np.concatenate(const_ij) if const_ij else np.zeros((0, 3), dtype=np.int64),
                [np.concatenate(z) if z else np.zeros(0) for z in const_z], leaf_ij, out_pairs, ptr)


def _bounds(c: Cuts, si: np.ndarray, cx: np.ndarray, cy: np.ndarray, rho: float):
    """For each pair (move, node centre) with node radius rho: a lower and an upper bound of the move's
    surface over the node, and the constant height if the node lies wholly under the move's horizontal flat
    (+inf otherwise)."""
    if not len(si):
        e = np.zeros(0)
        return e, e, e
    if len(si) > BOUNDS:      # in pieces: the temporaries of one evaluation are many times its size
        parts = [_bounds(c, si[k:k + BOUNDS], cx[k:k + BOUNDS], cy[k:k + BOUNDS], rho) for k in range(0, len(si), BOUNDS)]
        return tuple(np.concatenate(x) for x in zip(*parts))
    z, d, _ = _eval(c, si, cx, cy)
    az, bz = c.a[si, 2], c.b[si, 2]
    zlow, zhigh = np.minimum(az, bz), np.maximum(az, bz)
    r, inv_t = c.r[si], c.inv_t[si]
    cone = inv_t > 0
    lb = np.where(cone, np.maximum(z - rho * inv_t, zlow), np.where(d <= r + rho, zlow, INF))
    ub = np.where(cone, z + rho * inv_t, np.where(d <= r - rho, zhigh, INF))
    level = (zhigh - zlow) < 1e-12
    cv = np.where(level & (d <= r - rho), zlow, INF)
    return lb, ub, cv


def _arrays(c: Cuts) -> tuple[np.ndarray, ...]:
    """The move arrays as the native kernels read them: C-contiguous float64, lines int64 (no copy when they
    already are)."""
    f = np.float64
    return (np.ascontiguousarray(c.a, dtype=f).reshape(-1, 3), np.ascontiguousarray(c.b, dtype=f).reshape(-1, 3),
            np.ascontiguousarray(c.r, dtype=f), np.ascontiguousarray(c.inv_t, dtype=f),
            np.ascontiguousarray(c.line, dtype=np.int64))


def surface(c: Cuts, x0: float, y0: float, cell: float, nx: int, ny: int) -> np.ndarray:
    """Heights [j, i] at the cell centres of a grid (0 = untouched top).

    Uses the native kernel `sweep_surface` (`gcodile-verify`, same quadtree) when `_gcodile_native` provides it."""
    fn = _native.kernel("sweep_surface")
    cancels.check()
    if fn is not None:   # one native call: the token is checked before and after it
        out = fn(*_arrays(c), float(x0), float(y0), float(cell), int(nx), int(ny))
        cancels.check()
        return out
    return scan([c], x0, y0, cell, nx, ny).heights()


# ---------------------------------------------------------------- engagement

def engagement(c: Cuts, before: np.ndarray, x0: float, y0: float, cell: float, limit: float,
               batch: int = 64) -> tuple[float, int, np.ndarray]:
    """How much material (mm, measured vertically) the moves of `c` remove at once, in file order, starting
    from the surface `before` [j, i] on a grid of cell centres. Returns (deepest bite, G-code line of that
    move, surface afterwards).

    Moves are taken in batches. A batch is judged against the surface before it, which over-states its bite
    when one of its moves follows another; a batch above `limit` is therefore split until single moves remain.

    Uses the native kernel `sweep_engagement` (`gcodile-verify`, same batches and splits) when `_gcodile_native`
    provides it.
    """
    fn = _native.kernel("sweep_engagement") if before.ndim == 2 and batch >= 1 else None
    cancels.check()
    if fn is not None:   # one native call: the token is checked before and after it
        bite, line, after = fn(*_arrays(c), np.ascontiguousarray(before, dtype=np.float64), float(x0), float(y0),
                               float(cell), float(limit), int(batch))
        cancels.check()
        return float(bite), int(line), after
    h = before.copy()
    ny, nx = h.shape
    worst_bite, worst_line = 0.0, 0
    reach = np.where(c.inv_t > 0, c.r - np.minimum(c.a[:, 2], c.b[:, 2]) / np.where(c.inv_t > 0, c.inv_t, 1.0), c.r)
    i0 = np.clip(np.floor((np.minimum(c.a[:, 0], c.b[:, 0]) - reach - x0) / cell).astype(np.int64), 0, nx)
    i1 = np.clip(np.ceil((np.maximum(c.a[:, 0], c.b[:, 0]) + reach - x0) / cell).astype(np.int64), 0, nx)
    j0 = np.clip(np.floor((np.minimum(c.a[:, 1], c.b[:, 1]) - reach - y0) / cell).astype(np.int64), 0, ny)
    j1 = np.clip(np.ceil((np.maximum(c.a[:, 1], c.b[:, 1]) + reach - y0) / cell).astype(np.int64), 0, ny)
    cells = (i1 - i0) * (j1 - j0)

    def run(k0: int, k1: int) -> None:
        nonlocal worst_bite, worst_line
        # the window cells of every move of the batch, flattened
        n = cells[k0:k1]
        if not n.sum():
            return
        if n.sum() > CHUNK and k1 - k0 > 1:
            mid = (k0 + k1) // 2
            run(k0, mid)
            run(mid, k1)
            return
        si = np.repeat(np.arange(k0, k1), n)
        local = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        w = (i1 - i0)[si]
        ii = i0[si] + local % w
        jj = j0[si] + local // w
        z, _, _ = _eval(c, si, x0 + (ii + 0.5) * cell, y0 + (jj + 0.5) * cell)
        flat_index = jj * nx + ii
        bite = h.ravel()[flat_index] - z
        top = float(bite.max()) if len(bite) else 0.0
        if top > limit and k1 - k0 > 1:
            mid = (k0 + k1) // 2
            run(k0, mid)
            run(mid, k1)
            return
        if top > worst_bite:
            worst_bite, worst_line = top, int(c.line[si[int(np.argmax(bite))]])
        np.minimum.at(h.ravel(), flat_index, z)

    for k0 in range(0, len(c), batch):
        cancels.check()
        run(k0, min(len(c), k0 + batch))
    return worst_bite, worst_line, h
