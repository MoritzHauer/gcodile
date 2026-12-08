//! Exact surfaces left by straight cutter moves, without snapping X or Y to a grid: the native twin of
//! `gcodile/sweep.py`.
//!
//! For a point (x, y) the surface under one move from a to b is the lowest cutter surface over the move:
//! `min over u in [0, 1] of z(u) + kernel(distance to the cutter axis at u)`. For a flat end mill and a V-bit with a
//! flat tip this minimum has a closed form (segment ends, the flat disk's interval, the cone's stationary point). The
//! V-bit is taken as a cone without an upper end, exact as long as no move goes deeper than the bit's usable depth,
//! which the caller must check.
//!
//! [`surface`] evaluates whole grids through the quadtree of `sweep.scan`; [`engagement`] is `sweep.engagement`, the
//! V-bit depth-per-pass check, as scalar loops without temporary arrays. Every height is computed with the Python
//! code's operations in its order, so both give the same floats.

use gcodile_dialect::{Program, Segment};
use gcodile_model::{Tool, ToolType};

use crate::VerifyError;
use crate::heightmap::DepthResult;

/// Cells along a leaf node of the quadtree (`sweep.LEAF`).
pub const LEAF: usize = 4;
/// Move-point pairs evaluated at once in [`engagement`] before a batch is split (`sweep.CHUNK`).
pub const CHUNK: usize = 3_000_000;
/// The largest work list of the surface scan (`sweep.scan(max_pairs=...)`).
pub const MAX_PAIRS: usize = 60_000_000;
/// Moves per batch of [`engagement`] (its Python default).
pub const BATCH: usize = 64;

/// Moves below the stock top, possibly of several files and cutters (`sweep.Cuts`). `r` is the flat radius (the
/// V-bit's tip or the end mill), `inv_t` is 1/tan(half angle) for a V-bit and 0 for a flat end mill.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Cuts {
    pub a: Vec<[f64; 3]>,
    pub b: Vec<[f64; 3]>,
    pub r: Vec<f64>,
    pub inv_t: Vec<f64>,
    pub line: Vec<usize>,
}

impl Cuts {
    /// Number of moves.
    #[must_use]
    pub fn len(&self) -> usize {
        self.r.len()
    }

    /// Whether there are no moves.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.r.is_empty()
    }

    /// The moves as borrowed slices, for the kernels.
    ///
    /// # Errors
    /// [`VerifyError::InvalidInput`] when the fields differ in length.
    pub fn view(&self) -> Result<CutsView<'_>, VerifyError> {
        CutsView::new(&self.a, &self.b, &self.r, &self.inv_t, &self.line)
    }

    /// The moves of several parts one after the other (`sweep.join`).
    #[must_use]
    pub fn join(parts: &[Cuts]) -> Cuts {
        let mut out = Cuts::default();
        for p in parts {
            out.a.extend_from_slice(&p.a);
            out.b.extend_from_slice(&p.b);
            out.r.extend_from_slice(&p.r);
            out.inv_t.extend_from_slice(&p.inv_t);
            out.line.extend_from_slice(&p.line);
        }
        out
    }
}

/// [`Cuts`] as borrowed slices of equal length, so a host can lend its own arrays without a copy.
#[derive(Debug, Clone, Copy)]
pub struct CutsView<'a> {
    a: &'a [[f64; 3]],
    b: &'a [[f64; 3]],
    r: &'a [f64],
    inv_t: &'a [f64],
    line: &'a [usize],
}

impl<'a> CutsView<'a> {
    /// # Errors
    /// [`VerifyError::InvalidInput`] when the slices differ in length.
    pub fn new(
        a: &'a [[f64; 3]],
        b: &'a [[f64; 3]],
        r: &'a [f64],
        inv_t: &'a [f64],
        line: &'a [usize],
    ) -> Result<Self, VerifyError> {
        let k = r.len();
        if a.len() != k || b.len() != k || inv_t.len() != k || line.len() != k {
            return Err(VerifyError::InvalidInput(format!(
                "cuts: a {}, b {}, r {k}, inv_t {}, line {} moves differ",
                a.len(),
                b.len(),
                inv_t.len(),
                line.len()
            )));
        }
        Ok(Self {
            a,
            b,
            r,
            inv_t,
            line,
        })
    }

    /// Number of moves.
    #[must_use]
    pub fn len(&self) -> usize {
        self.r.len()
    }

    /// Whether there are no moves.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.r.is_empty()
    }

    /// Exact surface of move `s` at `(px, py)` (`+inf` outside a flat end mill's footprint).
    #[must_use]
    pub fn height(&self, s: usize, px: f64, py: f64) -> f64 {
        eval::<false>(self.a[s], self.b[s], self.r[s], self.inv_t[s], px, py).0
    }
}

/// `(flat radius, 1/tan(half angle))` of a cutter this module can sweep exactly (`sweep.tool_shape`).
///
/// # Errors
/// [`VerifyError::Unsupported`] for a ball end mill and a V-bit without an angle.
pub fn tool_shape(tool: &Tool) -> Result<(f64, f64), VerifyError> {
    match (tool.tool_type, tool.angle) {
        (ToolType::Flat, _) => Ok((tool.radius(), 0.0)),
        (ToolType::Vbit, Some(angle)) if angle != 0.0 => {
            Ok((tool.tip_flat / 2.0, 1.0 / (angle / 2.0).to_radians().tan()))
        }
        _ => Err(VerifyError::Unsupported(format!(
            "exact sweep for tool type {} is not implemented",
            tool.tool_type
        ))),
    }
}

/// The moves of a parsed file that reach below the stock top, rapids too (`sweep.cuts(prog, tool)`).
///
/// # Errors
/// As [`tool_shape`].
pub fn cuts_from_program(prog: &Program, tool: &Tool) -> Result<Cuts, VerifyError> {
    cuts_from_segments(&prog.segments, tool, None, 0.0)
}

/// The moves that reach below `below`, mirrored left to right (X -> `mirror_x` - X) when `mirror_x` is given
/// (`sweep.cuts`).
///
/// # Errors
/// As [`tool_shape`].
pub fn cuts_from_segments(
    segments: &[Segment],
    tool: &Tool,
    mirror_x: Option<f64>,
    below: f64,
) -> Result<Cuts, VerifyError> {
    let (r, inv_t) = tool_shape(tool)?;
    let mut out = Cuts::default();
    for s in segments.iter().filter(|s| s.start[2].min(s.end[2]) < below) {
        let (mut a, mut b) = (s.start, s.end);
        if let Some(w) = mirror_x {
            a[0] = w - a[0];
            b[0] = w - b[0];
        }
        out.a.push(a);
        out.b.push(b);
        out.r.push(r);
        out.inv_t.push(inv_t);
        out.line.push(s.line);
    }
    Ok(out)
}

/// `sweep._eval` for one move and one point: `(z, d)`, z = `+inf` outside a flat end mill's footprint, d = the
/// distance to the move's centre line (only with `WANT_D`, else 0).
#[inline]
fn eval<const WANT_D: bool>(
    a: [f64; 3],
    b: [f64; 3],
    r: f64,
    inv_t: f64,
    px: f64,
    py: f64,
) -> (f64, f64) {
    let (ax, ay, az) = (a[0], a[1], a[2]);
    let bz = b[2];
    let vx = b[0] - ax;
    let vy = b[1] - ay;
    let vz = bz - az;
    let length = vx.hypot(vy);
    let still = length < 1e-10;
    let ls = if still { 1.0 } else { length };
    let xx = px - ax;
    let yy = py - ay;
    let along = if still { 0.0 } else { (xx * vx + yy * vy) / ls };
    let orth = if still {
        xx.hypot(yy)
    } else {
        (xx * vy - yy * vx).abs() / ls
    };
    // the flat disk: lowest Z over the part of the move where the point is under the disk
    let span = (r * r - orth * orth).max(0.0).sqrt();
    let u0 = ((along - span) / ls).max(0.0);
    let u1 = ((along + span) / ls).min(1.0);
    let mut z = if orth <= r && u0 <= u1 {
        if still {
            az.min(bz)
        } else {
            az + (if vz < 0.0 { u1 } else { u0 }) * vz
        }
    } else {
        f64::INFINITY
    };
    // distance to the centre line (for bounds and footprints)
    let d = if WANT_D {
        let un = (along / ls).clamp(0.0, 1.0);
        (along - un * ls).hypot(orth)
    } else {
        0.0
    };
    if inv_t > 0.0 {
        // the cone: both ends and the stationary point of z(u) + (distance - r) / tan
        let da = xx.hypot(yy);
        let db = (px - b[0]).hypot(py - b[1]);
        let mut zc = (az + (da - r).max(0.0) * inv_t).min(bz + (db - r).max(0.0) * inv_t);
        let k = vz / inv_t; // vz * tan
        let den = length * length - k * k;
        if !still && den > 1e-18 {
            let s = k * orth / den.sqrt();
            let us = ((along - s) / ls).clamp(0.0, 1.0);
            let zs = az + us * vz + ((along - us * ls).hypot(orth) - r).max(0.0) * inv_t;
            zc = zc.min(zs);
        }
        z = z.min(zc);
    }
    (z, d)
}

/// Exact surface at arbitrary points: every move against every point, the lowest of them and `top`
/// (`sweep.heights_at`). For a few points.
#[must_use]
pub fn heights_at(cuts: CutsView<'_>, pts: &[[f64; 2]], top: f64) -> Vec<f64> {
    pts.iter()
        .map(|p| {
            (0..cuts.len()).fold(top, |m, s| {
                let z = cuts.height(s, p[0], p[1]);
                if z < m { z } else { m }
            })
        })
        .collect()
}

/// For a move and a node centre with node radius `rho`: a lower and an upper bound of the move's surface over the
/// node, and the constant height if the node lies wholly under the move's horizontal flat, else `+inf`
/// (`sweep._bounds`).
#[inline]
fn bounds(cuts: &CutsView<'_>, s: usize, cx: f64, cy: f64, rho: f64) -> (f64, f64, f64) {
    let (a, b, r, inv_t) = (cuts.a[s], cuts.b[s], cuts.r[s], cuts.inv_t[s]);
    let (z, d) = eval::<true>(a, b, r, inv_t, cx, cy);
    let zlow = a[2].min(b[2]);
    let zhigh = a[2].max(b[2]);
    let (lb, ub) = if inv_t > 0.0 {
        ((z - rho * inv_t).max(zlow), z + rho * inv_t)
    } else {
        (
            if d <= r + rho { zlow } else { f64::INFINITY },
            if d <= r - rho { zhigh } else { f64::INFINITY },
        )
    };
    let level = (zhigh - zlow) < 1e-12;
    let cv = if level && d <= r - rho {
        zlow
    } else {
        f64::INFINITY
    };
    (lb, ub, cv)
}

/// Heights `[j * nx + i]` at the cell centres of a grid of `nx` x `ny` cells whose lower-left corner is `(x0, y0)`
/// (0 = untouched top), as `sweep.surface`: the quadtree of `sweep.scan` (constant nodes need no grid points, leaves
/// of [`LEAF`] x [`LEAF`] cells keep only the moves that can be lowest in them), then every leaf point exactly.
///
/// # Errors
/// [`VerifyError::TooManyPairs`] when a level's work list grows beyond [`MAX_PAIRS`] (Python's `MemoryError`),
/// [`VerifyError::InvalidInput`] for a grid that is not finite or does not fit in memory.
pub fn surface(
    cuts: CutsView<'_>,
    x0: f64,
    y0: f64,
    cell: f64,
    nx: usize,
    ny: usize,
) -> Result<Vec<f64>, VerifyError> {
    surface_limited(cuts, x0, y0, cell, nx, ny, MAX_PAIRS)
}

/// The grid's corner and cell size must be finite, the cell size positive.
fn check_grid(what: &str, x0: f64, y0: f64, cell: f64) -> Result<(), VerifyError> {
    if x0.is_finite() && y0.is_finite() && cell.is_finite() && cell > 0.0 {
        Ok(())
    } else {
        Err(VerifyError::InvalidInput(format!(
            "{what}: the grid needs a finite corner and a finite cell size above 0, got ({x0}, {y0}) and {cell}"
        )))
    }
}

/// [`surface`] with the work list limit `max_pairs`.
#[allow(clippy::too_many_lines)]
fn surface_limited(
    cuts: CutsView<'_>,
    x0: f64,
    y0: f64,
    cell: f64,
    nx: usize,
    ny: usize,
    max_pairs: usize,
) -> Result<Vec<f64>, VerifyError> {
    check_grid("surface", x0, y0, cell)?;
    let total = nx
        .checked_mul(ny)
        .filter(|&t| t <= isize::MAX as usize / size_of::<f64>())
        .ok_or_else(|| {
            VerifyError::InvalidInput(format!("surface: a grid of {nx} x {ny} cells is too large"))
        })?;
    let mut h = vec![0.0; total];
    if nx == 0 || ny == 0 {
        return Ok(h);
    }
    // LEAF << levels, levels = ceil(log2(max(nx, ny, LEAF) / LEAF)); LEAF is a power of two
    let widest = nx.max(ny).max(LEAF);
    let mut size = widest.checked_next_power_of_two().ok_or_else(|| {
        VerifyError::InvalidInput(format!("surface: a grid of {nx} x {ny} cells is too large"))
    })?;
    let sqrt2 = 2.0_f64.sqrt();
    let k = u32::try_from(cuts.len())
        .map_err(|_| VerifyError::InvalidInput("surface: too many moves".to_owned()))?;
    // the nodes of one level, each with its moves (CSR)
    let mut nodes: Vec<(usize, usize)> = vec![(0, 0)];
    let mut ptr: Vec<usize> = vec![0, k as usize];
    let mut moves: Vec<u32> = (0..k).collect();
    let mut consts: Vec<(usize, usize, usize, f64)> = Vec::new();
    let mut leaves: Vec<(usize, usize)> = Vec::new();
    let mut leaf_ptr: Vec<usize> = vec![0];
    let mut leaf_moves: Vec<u32> = Vec::new();
    let mut lbs: Vec<f64> = Vec::new();
    let mut cvs: Vec<f64> = Vec::new();
    let mut kept: Vec<u32> = Vec::new();
    while !nodes.is_empty() {
        #[allow(clippy::cast_precision_loss)]
        let (rho, half_size) = (size as f64 * cell / sqrt2, size as f64 / 2.0);
        let half = size / 2;
        let mut next_nodes: Vec<(usize, usize)> = Vec::new();
        let mut next_ptr: Vec<usize> = vec![0];
        let mut next_moves: Vec<u32> = Vec::new();
        for (idx, &(ni, nj)) in nodes.iter().enumerate() {
            #[allow(clippy::cast_precision_loss)]
            let (cx, cy) = (
                x0 + (ni as f64 + half_size) * cell,
                y0 + (nj as f64 + half_size) * cell,
            );
            let pairs = &moves[ptr[idx]..ptr[idx + 1]];
            lbs.clear();
            cvs.clear();
            let mut top = 0.0_f64;
            for &s in pairs {
                let (lb, ub, cv) = bounds(&cuts, s as usize, cx, cy, rho);
                if ub < top {
                    top = ub;
                }
                lbs.push(lb);
                cvs.push(cv);
            }
            // a move is dropped when its lower bound is above another move's upper bound (or the top)
            kept.clear();
            let mut value = 0.0_f64;
            for ((&s, &lb), &cv) in pairs.iter().zip(&lbs).zip(&cvs) {
                if lb <= top {
                    kept.push(s);
                    if cv < value {
                        value = cv;
                    }
                }
            }
            let busy = lbs.iter().any(|&lb| lb <= top && lb < value - 1e-12);
            if !busy {
                consts.push((ni, nj, size, value));
            } else if size == LEAF {
                leaves.push((ni, nj));
                leaf_moves.extend_from_slice(&kept);
                leaf_ptr.push(leaf_moves.len());
            } else {
                // split the node into four
                for (di, dj) in [(0, 0), (half, 0), (0, half), (half, half)] {
                    let (ci, cj) = (ni + di, nj + dj);
                    if ci < nx && cj < ny {
                        // fail before the list grows past the limit, not after
                        if next_moves.len().saturating_add(kept.len()) > max_pairs {
                            return Err(VerifyError::TooManyPairs);
                        }
                        next_nodes.push((ci, cj));
                        next_moves.extend_from_slice(&kept);
                        next_ptr.push(next_moves.len());
                    }
                }
            }
        }
        if size == LEAF {
            break;
        }
        nodes = next_nodes;
        ptr = next_ptr;
        moves = next_moves;
        size = half;
    }
    for &(i, j, sz, v) in &consts {
        if v != 0.0 {
            for row in h.chunks_exact_mut(nx).skip(j).take(sz) {
                for cell_z in row.iter_mut().skip(i).take(sz) {
                    *cell_z = v;
                }
            }
        }
    }
    #[allow(clippy::cast_precision_loss)]
    for (l, &(li, lj)) in leaves.iter().enumerate() {
        let ms = &leaf_moves[leaf_ptr[l]..leaf_ptr[l + 1]];
        if ms.is_empty() {
            continue; // the top
        }
        let bx = x0 + li as f64 * cell;
        let by = y0 + lj as f64 * cell;
        for jj in 0..LEAF.min(ny - lj) {
            let py = by + (jj as f64 + 0.5) * cell;
            let row = (lj + jj) * nx;
            for ii in 0..LEAF.min(nx - li) {
                let px = bx + (ii as f64 + 0.5) * cell;
                let mut z = f64::INFINITY;
                for &s in ms {
                    let v = cuts.height(s as usize, px, py);
                    if v < z {
                        z = v;
                    }
                }
                h[row + li + ii] = if z < 0.0 { z } else { 0.0 };
            }
        }
    }
    Ok(h)
}

/// The grid window `[i0, i1) x [j0, j1)` a move can reach.
#[derive(Clone, Copy)]
struct Window {
    i0: usize,
    i1: usize,
    j0: usize,
    j1: usize,
}

impl Window {
    fn cells(self) -> usize {
        (self.i1 - self.i0) * (self.j1 - self.j0)
    }
}

/// `np.clip(np.floor/ceil(v).astype(np.int64), 0, limit)`.
#[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
fn clip_index(v: f64, limit: usize) -> usize {
    if v.is_nan() || v <= 0.0 {
        0
    } else if v >= limit as f64 {
        limit
    } else {
        v as usize
    }
}

struct Engage<'a, 'h> {
    cuts: CutsView<'a>,
    h: &'h mut [f64],
    nx: usize,
    x0: f64,
    y0: f64,
    cell: f64,
    limit: f64,
    windows: Vec<Window>,
    scratch: Vec<f64>,
    worst: f64,
    worst_line: usize,
}

impl Engage<'_, '_> {
    /// `run(k0, k1)` of `sweep.engagement`: judge the moves `k0..k1` together against the surface before them, or
    /// split them in halves when they are too many points or bite more than `limit`.
    #[allow(clippy::cast_precision_loss, clippy::needless_range_loop)]
    fn run(&mut self, k0: usize, k1: usize) {
        let total = self.windows[k0..k1]
            .iter()
            .fold(0_usize, |acc, w| acc.saturating_add(w.cells()));
        if total == 0 {
            return;
        }
        if total > CHUNK && k1 - k0 > 1 {
            let mid = usize::midpoint(k0, k1);
            self.run(k0, mid);
            self.run(mid, k1);
            return;
        }
        self.scratch.clear();
        let mut top = f64::NEG_INFINITY;
        let mut top_line = 0;
        let mut first = true;
        let mut nan = false;
        for s in k0..k1 {
            let w = self.windows[s];
            let (a, b, r, inv_t) = (
                self.cuts.a[s],
                self.cuts.b[s],
                self.cuts.r[s],
                self.cuts.inv_t[s],
            );
            for jj in w.j0..w.j1 {
                let py = self.y0 + (jj as f64 + 0.5) * self.cell;
                let row = &self.h[jj * self.nx..(jj + 1) * self.nx];
                for (ii, &hv) in row.iter().enumerate().take(w.i1).skip(w.i0) {
                    let px = self.x0 + (ii as f64 + 0.5) * self.cell;
                    let z = eval::<false>(a, b, r, inv_t, px, py).0;
                    self.scratch.push(z);
                    let bite = hv - z;
                    if bite.is_nan() {
                        nan = true;
                    } else if first || bite > top {
                        // the first of the largest bites, as numpy's argmax
                        top = bite;
                        top_line = self.cuts.line[s];
                        first = false;
                    }
                }
            }
        }
        if nan {
            top = f64::NAN; // numpy's max: the batch neither splits nor counts
        }
        if top > self.limit && k1 - k0 > 1 {
            let mid = usize::midpoint(k0, k1);
            self.run(k0, mid);
            self.run(mid, k1);
            return;
        }
        if top > self.worst {
            self.worst = top;
            self.worst_line = top_line;
        }
        // np.minimum.at(h, cells, z): the batch's heights, in the order they were computed
        let mut zi = 0;
        for s in k0..k1 {
            let w = self.windows[s];
            for jj in w.j0..w.j1 {
                let row = &mut self.h[jj * self.nx + w.i0..jj * self.nx + w.i1];
                let zs = &self.scratch[zi..zi + row.len()];
                zi += row.len();
                for (hv, &v) in row.iter_mut().zip(zs) {
                    if v < *hv || v.is_nan() {
                        *hv = v;
                    }
                }
            }
        }
    }
}

/// How much material (mm, measured vertically) the moves remove at once, in file order, starting from the surface
/// `before` (`[j * nx + i]` at the cell centres of a grid whose lower-left corner is `(x0, y0)`), as
/// `sweep.engagement`. `before` becomes the surface afterwards; returns the deepest bite and the G-code line of that
/// move.
///
/// Moves are taken in batches of `batch`. A batch is judged against the surface before it, which over-states its bite
/// when one of its moves follows another; a batch above `limit` is therefore split until single moves remain.
///
/// # Errors
/// [`VerifyError::InvalidInput`] when `before` is not `nx * ny` long, `batch` is 0, `x0` or `y0` is not finite or
/// `cell` is not finite and above 0.
#[allow(clippy::too_many_arguments, clippy::cast_precision_loss)]
pub fn engagement(
    cuts: CutsView<'_>,
    before: &mut [f64],
    nx: usize,
    ny: usize,
    x0: f64,
    y0: f64,
    cell: f64,
    limit: f64,
    batch: usize,
) -> Result<DepthResult, VerifyError> {
    check_grid("engagement", x0, y0, cell)?;
    if nx.checked_mul(ny) != Some(before.len()) {
        return Err(VerifyError::InvalidInput(format!(
            "engagement: {} heights do not make a {ny} x {nx} grid",
            before.len()
        )));
    }
    if batch == 0 {
        return Err(VerifyError::InvalidInput(
            "engagement: batch must be at least 1".to_owned(),
        ));
    }
    let windows = (0..cuts.len())
        .map(|s| {
            let (a, b, r, inv_t) = (cuts.a[s], cuts.b[s], cuts.r[s], cuts.inv_t[s]);
            let reach = if inv_t > 0.0 {
                r - a[2].min(b[2]) / inv_t
            } else {
                r
            };
            let i0 = clip_index(((a[0].min(b[0]) - reach - x0) / cell).floor(), nx);
            let i1 = clip_index(((a[0].max(b[0]) + reach - x0) / cell).ceil(), nx);
            let j0 = clip_index(((a[1].min(b[1]) - reach - y0) / cell).floor(), ny);
            let j1 = clip_index(((a[1].max(b[1]) + reach - y0) / cell).ceil(), ny);
            // an empty window when the reach is negative
            Window {
                i0,
                i1: i1.max(i0),
                j0,
                j1: j1.max(j0),
            }
        })
        .collect();
    let mut run = Engage {
        cuts,
        h: before,
        nx,
        x0,
        y0,
        cell,
        limit,
        windows,
        scratch: Vec::new(),
        worst: 0.0,
        worst_line: 0,
    };
    let mut k0 = 0;
    while k0 < cuts.len() {
        let k1 = cuts.len().min(k0 + batch);
        run.run(k0, k1);
        k0 = k1;
    }
    Ok(DepthResult {
        depth: run.worst,
        line: run.worst_line,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn surface_stops_when_the_work_list_grows_past_its_limit() {
        // two crossing grooves: the nodes along them keep both moves and split down to the leaves
        let a = [[1.0, 5.0, -1.0], [5.0, 1.0, -1.5]];
        let b = [[9.0, 5.0, -1.0], [5.0, 9.0, -1.5]];
        let (r, inv_t, line) = ([0.1; 2], [1.7; 2], [1, 2]);
        let cuts = CutsView::new(&a, &b, &r, &inv_t, &line).unwrap();
        let full = surface_limited(cuts, 0.0, 0.0, 0.1, 100, 100, MAX_PAIRS).unwrap();
        assert!(full.iter().any(|&z| z < -1.0));
        assert_eq!(
            surface_limited(cuts, 0.0, 0.0, 0.1, 100, 100, 3),
            Err(VerifyError::TooManyPairs)
        );
    }
}
