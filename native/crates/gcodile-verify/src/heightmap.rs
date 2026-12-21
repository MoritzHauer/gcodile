//! Heightmap material-removal simulation, the native twin of `gcodile/heightmap.py`.
//!
//! Works on parsed G-code, so it shows what the machine will really do. Flat and ball end mills and V-bits; the grid
//! snaps X and Y (for exact heights see [`crate::sweep`]). Every step follows the Python code's arithmetic, in its
//! order, so the heights, the deepest cut per pass and its line are the same floats.

use gcodile_dialect::{Program, Segment};
use gcodile_model::numeric::Hypot;
use gcodile_model::{Stock, Tool, ToolType};

use crate::VerifyError;

/// Steps measured together when the deepest cut per pass is tracked (`heightmap.CHUNK`).
pub const CHUNK: usize = 256;

/// The most cells of a height map or a tool kernel: 2^28 (2 GiB of heights), less where `isize` is narrower
/// (wasm32). The checker's maps stay a few million cells ([`auto_res`]).
pub const MAX_CELLS: usize = {
    let fits = isize::MAX as usize / size_of::<f64>();
    if fits < 1 << 28 { fits } else { 1 << 28 }
};

/// The most stamp positions of one call, over all moves (the numpy code holds them all in memory at once).
pub const MAX_STEPS: usize = 1 << 28;

/// `(x0, x1, y0, y1)` of a height map in G-code coordinates.
pub type Extent = (f64, f64, f64, f64);

/// A height map: `heights[iy * nx + ix]` is the surface Z (0 = stock top) of the cell whose lower-left corner is
/// `(x0 + ix * res, y0 + iy * res)`.
#[derive(Debug, Clone, PartialEq)]
pub struct Heightmap {
    pub heights: Vec<f64>,
    pub ny: usize,
    pub nx: usize,
    pub extent: Extent,
}

/// The deepest material a tool cuts in one go (mm, from the tool tip up) and its G-code line (0 for none).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DepthResult {
    pub depth: f64,
    pub line: usize,
}

/// The tool tip surface relative to its lowest point on a `(2n + 1)^2` grid, row-major `[dy][dx]`;
/// `+inf` outside the tool (outside its radius minus `shrink`).
struct Kernel {
    n: usize,
    size: usize,
    k: Vec<f64>,
}

fn check_res(res: f64) -> Result<(), VerifyError> {
    if res.is_finite() && res > 0.0 {
        Ok(())
    } else {
        Err(VerifyError::InvalidInput(format!(
            "heightmap: res must be finite and greater than 0, got {res}"
        )))
    }
}

/// [`MAX_CELLS`] as a float (exact: a power of two, or one less than one that fits in 53 bits).
#[allow(clippy::cast_precision_loss)]
fn max_cells_f64() -> f64 {
    MAX_CELLS as f64
}

fn too_large(what: &str, a: usize, b: usize) -> VerifyError {
    VerifyError::InvalidInput(format!(
        "heightmap: a {what} of {a} x {b} cells is too large (at most {MAX_CELLS})"
    ))
}

/// `a * b` cells, at most [`MAX_CELLS`].
fn grid_cells(a: usize, b: usize, what: &str) -> Result<usize, VerifyError> {
    a.checked_mul(b)
        .filter(|&c| c <= MAX_CELLS)
        .ok_or_else(|| too_large(what, a, b))
}

/// `heightmap._kernel`.
fn kernel(tool: &Tool, res: f64, shrink: f64) -> Result<Kernel, VerifyError> {
    let radius = tool.radius();
    // `tool.type == "vbit" and tool.angle`: an angle of None or 0 has no kernel
    let tan = match (tool.tool_type, tool.angle) {
        (ToolType::Flat | ToolType::Ball, _) => None,
        (ToolType::Vbit, Some(angle)) if angle != 0.0 => Some((angle / 2.0).to_radians().tan()),
        (ToolType::Vbit, _) => {
            return Err(VerifyError::Unsupported(format!(
                "simulation for tool type {} not implemented yet",
                tool.tool_type
            )));
        }
    };
    let span = (radius / res).ceil();
    if !(span.is_finite() && span >= 0.0 && span <= max_cells_f64()) {
        return Err(VerifyError::InvalidInput(format!(
            "heightmap: tool radius {radius} does not give a kernel at res {res}"
        )));
    }
    // a whole number in 0..=MAX_CELLS: the cast is exact
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let n = span as usize;
    let size = n
        .checked_mul(2)
        .and_then(|v| v.checked_add(1))
        .ok_or_else(|| too_large("kernel", n, n))?;
    let cells = grid_cells(size, size, "kernel")?;
    let r2 = radius * radius;
    let half_tip = tool.tip_flat / 2.0;
    let edge = radius - shrink;
    let mut k = Vec::with_capacity(cells);
    for a in 0..size {
        let y = offset(a, n) * res;
        for b in 0..size {
            let x = offset(b, n) * res;
            let d = x.hypot_exact(y);
            let v = if d > edge {
                f64::INFINITY
            } else {
                match (tool.tool_type, tan) {
                    (ToolType::Ball, _) => radius - (r2 - d * d).max(0.0).sqrt(),
                    (ToolType::Vbit, Some(t)) => (d - half_tip).max(0.0) / t,
                    _ => 0.0,
                }
            };
            k.push(v);
        }
    }
    Ok(Kernel { n, size, k })
}

/// `i - n` as a float (`np.arange(-n, n + 1)`).
#[allow(clippy::cast_precision_loss, clippy::cast_possible_wrap)]
fn offset(i: usize, n: usize) -> f64 {
    (i as i64 - n as i64) as f64
}

/// The kernel's finite cells as offsets into the flattened grid, and their heights (`heightmap._offsets`).
fn offsets(k: &Kernel, nx: usize) -> (Vec<isize>, Vec<f64>) {
    let mut offs = Vec::new();
    let mut kv = Vec::new();
    #[allow(clippy::cast_possible_wrap)]
    let (n, nx) = (k.n as isize, nx as isize);
    for a in 0..k.size {
        for b in 0..k.size {
            let v = k.k[a * k.size + b];
            if v.is_finite() {
                #[allow(clippy::cast_possible_wrap)]
                offs.push((a as isize - n) * nx + (b as isize - n));
                kv.push(v);
            }
        }
    }
    (offs, kv)
}

/// The grid size `int(np.ceil(length / res))`.
fn cells(length: f64, res: f64) -> Result<usize, VerifyError> {
    let c = (length / res).ceil();
    if c.is_finite() && c >= 0.0 && c <= max_cells_f64() {
        #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        Ok(c as usize)
    } else {
        Err(VerifyError::InvalidInput(format!(
            "heightmap: no grid of {length} mm at res {res}"
        )))
    }
}

/// Grid step for a stock (`heightmap.auto_res`): 0.2 mm, coarser for big sheets so the map stays a few million
/// cells.
#[must_use]
pub fn auto_res(stock: &Stock) -> f64 {
    let v = (stock.size_x.max(stock.size_y) / 2000.0 / 0.1 - 1e-9).ceil() * 0.1;
    v.max(0.2)
}

/// Uncut stock (Z 0) on a spoilboard (Z `-thickness`), `margin` mm around it, in G-code coordinates
/// (`heightmap._blank`).
///
/// # Errors
/// [`VerifyError::InvalidInput`] when `res` is not finite and positive, or the grid is not finite or has more than
/// [`MAX_CELLS`] cells.
pub fn blank(stock: &Stock, res: f64, margin: f64) -> Result<Heightmap, VerifyError> {
    check_res(res)?;
    let (sx0, sy0, sx1, sy1) = stock.bounds();
    let x0 = sx0 - margin;
    let y0 = sy0 - margin;
    if !(x0.is_finite() && y0.is_finite()) {
        return Err(VerifyError::InvalidInput(format!(
            "heightmap: the grid's corner ({x0}, {y0}) is not finite"
        )));
    }
    let nx = cells(stock.size_x + 2.0 * margin, res)?;
    let ny = cells(stock.size_y + 2.0 * margin, res)?;
    let mut heights = Vec::with_capacity(grid_cells(nx, ny, "grid")?);
    for j in 0..ny {
        #[allow(clippy::cast_precision_loss)]
        let y = y0 + j as f64 * res;
        let row = (sy0..=sy1).contains(&y);
        for i in 0..nx {
            #[allow(clippy::cast_precision_loss)]
            let x = x0 + i as f64 * res;
            heights.push(if row && (sx0..=sx1).contains(&x) {
                0.0
            } else {
                -stock.thickness
            });
        }
    }
    #[allow(clippy::cast_precision_loss)]
    let extent = (x0, x0 + nx as f64 * res, y0, y0 + ny as f64 * res);
    Ok(Heightmap {
        heights,
        ny,
        nx,
        extent,
    })
}

/// Return the height map after cutting `prog` into fresh stock (`heightmap.simulate`).
///
/// # Errors
/// [`VerifyError::Unsupported`] for a cutter without a kernel, [`VerifyError::InvalidInput`] for a bad `res`.
pub fn simulate(
    prog: &Program,
    stock: &Stock,
    tool: &Tool,
    res: f64,
) -> Result<Heightmap, VerifyError> {
    let mut hm = blank(stock, res, tool.diameter + 2.0)?;
    carve_into(
        &mut hm.heights,
        hm.ny,
        hm.nx,
        hm.extent,
        &prog.segments,
        tool,
        res,
        false,
    )?;
    Ok(hm)
}

/// Run several files one after the other on the same stock, a job with tool changes (`heightmap.simulate_files`).
/// Returns (heights after each file, extent, res); `res` `None` (or 0, as in Python) picks [`auto_res`].
///
/// # Errors
/// As [`simulate`], and [`VerifyError::InvalidInput`] for no files.
pub fn simulate_files(
    files: &[(&Program, &Tool)],
    stock: &Stock,
    res: Option<f64>,
) -> Result<(Vec<Heightmap>, Extent, f64), VerifyError> {
    let res = match res {
        Some(r) if r != 0.0 => r,
        _ => auto_res(stock),
    };
    let Some(widest) = files
        .iter()
        .map(|(_, t)| t.diameter)
        .reduce(|a, b| if b > a { b } else { a })
    else {
        return Err(VerifyError::InvalidInput(
            "simulate_files: no files".to_owned(),
        ));
    };
    let mut hm = blank(stock, res, widest + 2.0)?;
    let mut steps = Vec::with_capacity(files.len());
    for (prog, tool) in files {
        carve_into(
            &mut hm.heights,
            hm.ny,
            hm.nx,
            hm.extent,
            &prog.segments,
            tool,
            res,
            false,
        )?;
        steps.push(hm.clone());
    }
    Ok((steps, hm.extent, res))
}

/// Deepest material the tool cuts in one go and its G-code line (`heightmap.max_depth_of_cut`): the real stepdown,
/// what a pass meets, not what the file intends. Below the stock the spoilboard counts as material.
///
/// # Errors
/// As [`simulate`].
pub fn max_depth_of_cut(
    prog: &Program,
    stock: &Stock,
    tool: &Tool,
    res: f64,
) -> Result<DepthResult, VerifyError> {
    Ok(depth_and_surface(prog, stock, tool, res)?.0)
}

/// [`max_depth_of_cut`], and the surface the program leaves (`heightmap.depth_and_surface`).
///
/// # Errors
/// As [`simulate`].
pub fn depth_and_surface(
    prog: &Program,
    stock: &Stock,
    tool: &Tool,
    res: f64,
) -> Result<(DepthResult, Heightmap), VerifyError> {
    let mut hm = blank(stock, res, tool.diameter + 2.0)?;
    let worst = carve_into(
        &mut hm.heights,
        hm.ny,
        hm.nx,
        hm.extent,
        &prog.segments,
        tool,
        res,
        true,
    )?;
    Ok((worst, hm))
}

/// The stamp positions of every move below the stock top, in file order (`heightmap._steps`). Positions whose
/// kernel would leave the grid are left out.
#[derive(Default)]
struct Steps {
    ix: Vec<usize>,
    iy: Vec<usize>,
    z: Vec<f64>,
    line: Vec<usize>,
}

/// The cell index of a coordinate (`np.rint((p - origin) / res)`) when the kernel of half width `n` around it stays
/// on a grid `cells` wide, else `None`. The range is checked on the float, so no cast can saturate or wrap.
#[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
fn index(p: f64, origin: f64, res: f64, n: usize, cells: usize) -> Option<usize> {
    let i = ((p - origin) / res).round_ties_even();
    // `cells > 2 * n` (checked by the caller), so `hi >= n + 1`
    let hi = cells - n;
    #[allow(clippy::cast_precision_loss)]
    let in_range = i >= n as f64 && i < hi as f64; // false for NaN
    if !in_range {
        return None;
    }
    let i = i as usize; // a whole number in [n, hi): exact
    (i >= n && i < hi).then_some(i)
}

/// `heightmap._steps`, for a grid with room for the kernel (`nx > 2n`, `ny > 2n`).
///
/// # Errors
/// [`VerifyError::InvalidInput`] for a move below the top with a coordinate that is not finite, or moves that need
/// more than [`MAX_STEPS`] stamp positions together.
#[allow(
    clippy::cast_possible_truncation,
    clippy::cast_precision_loss,
    clippy::cast_sign_loss
)]
fn steps(
    segments: &[Segment],
    res: f64,
    origin: (f64, f64),
    n: usize,
    nx: usize,
    ny: usize,
) -> Result<Steps, VerifyError> {
    let mut out = Steps::default();
    let half = res / 2.0;
    let (x0, y0) = origin;
    let mut total = 0_usize;
    for s in segments {
        if s.start[2].min(s.end[2]) >= 0.0 || s.start[2].is_nan() || s.end[2].is_nan() {
            continue;
        }
        let a = s.start;
        let d = [s.end[0] - a[0], s.end[1] - a[1], s.end[2] - a[2]];
        if !a.iter().chain(&s.end).chain(&d).all(|v| v.is_finite()) {
            return Err(VerifyError::InvalidInput(format!(
                "heightmap: the move of line {} has a coordinate that is not finite",
                s.line
            )));
        }
        let mut q = (d[0] * d[0] + d[1] * d[1]).sqrt() / half;
        if (q - q.round_ties_even()).abs() < 1e-6 {
            // near a whole step count: the length as `np.linalg.norm` gives it (BLAS `ddot`, a fused multiply-add)
            q = d[1].mul_add(d[1], d[0] * d[0]).sqrt() / half;
        }
        let q = q.ceil();
        // `q` is at least 0 (`+inf` when the length overflows); the bound keeps the cast exact and the loop short
        if q.is_nan() || q > max_steps_f64() {
            return Err(too_many_steps(s.line, res));
        }
        let count = (q as usize).max(1);
        total = match total.checked_add(count + 1) {
            Some(t) if t <= MAX_STEPS => t,
            _ => return Err(too_many_steps(s.line, res)),
        };
        let inv = 1.0 / count as f64;
        for k in 0..=count {
            let t = if k == count { 1.0 } else { k as f64 * inv };
            let px = a[0] + d[0] * t;
            let py = a[1] + d[1] * t;
            let pz = a[2] + d[2] * t;
            if let (Some(ix), Some(iy)) = (index(px, x0, res, n, nx), index(py, y0, res, n, ny)) {
                out.ix.push(ix);
                out.iy.push(iy);
                out.z.push(pz);
                out.line.push(s.line);
            }
        }
    }
    Ok(out)
}

/// [`MAX_STEPS`] as a float (a power of two: exact).
#[allow(clippy::cast_precision_loss)]
fn max_steps_f64() -> f64 {
    MAX_STEPS as f64
}

fn too_many_steps(line: usize, res: f64) -> VerifyError {
    VerifyError::InvalidInput(format!(
        "heightmap: the moves up to line {line} need more than {MAX_STEPS} steps at res {res}"
    ))
}

/// Lower the grid by the kernel at every step (`heightmap._stamp`); of the steps on one cell only the lowest can
/// cut, so steps in a row on the same cell are stamped once with their lowest Z.
fn stamp(h: &mut [f64], cells: &[usize], z: &[f64], offs: &[isize], kv: &[f64]) {
    let mut i = 0;
    while i < cells.len() {
        let c = cells[i];
        let mut zmin = z[i];
        let mut j = i + 1;
        while j < cells.len() && cells[j] == c {
            if z[j] < zmin {
                zmin = z[j];
            }
            j += 1;
        }
        for (&o, &v) in offs.iter().zip(kv) {
            let idx = c.wrapping_add_signed(o);
            let val = zmin + v;
            if val < h[idx] {
                h[idx] = val;
            }
        }
        i = j;
    }
}

/// Cut `segments` into the height map `heights` (`ny` rows of `nx` cells, `extent` as from [`blank`]) in place,
/// as `heightmap._carve`. With `track`, return the deepest cut per pass and its line (else `(0, 0)`).
///
/// Every move is stamped with the tool's kernel every half cell along its length. With `track`, each chunk of
/// [`CHUNK`] steps gets an upper bound from the surface before the chunk, and only the steps whose bound can beat
/// the deepest cut so far are measured exactly, against that surface and the stamps before them in the chunk; the
/// first deepest step in file order wins.
///
/// # Errors
/// [`VerifyError::Unsupported`] for a cutter without a kernel, [`VerifyError::InvalidInput`] for a bad `res`, an
/// extent that is not finite, a `heights` that is not `ny * nx` long, a kernel of more than [`MAX_CELLS`] cells, a
/// move below the top with a coordinate that is not finite, or moves of more than [`MAX_STEPS`] steps.
#[allow(clippy::too_many_arguments, clippy::too_many_lines)]
pub fn carve_into(
    heights: &mut [f64],
    ny: usize,
    nx: usize,
    extent: Extent,
    segments: &[Segment],
    tool: &Tool,
    res: f64,
    track: bool,
) -> Result<DepthResult, VerifyError> {
    check_res(res)?;
    if ny.checked_mul(nx) != Some(heights.len()) {
        return Err(VerifyError::InvalidInput(format!(
            "heightmap: {} heights do not make a {ny} x {nx} grid",
            heights.len()
        )));
    }
    let (ex0, ex1, ey0, ey1) = extent;
    if ![ex0, ex1, ey0, ey1].iter().all(|v| v.is_finite()) {
        return Err(VerifyError::InvalidInput(format!(
            "heightmap: extent {extent:?} is not finite"
        )));
    }
    let k = kernel(tool, res, 0.0)?;
    let n = k.n;
    let none = DepthResult {
        depth: 0.0,
        line: 0,
    };
    // no room for the kernel anywhere on the grid: every step would be left out
    if nx <= 2 * n || ny <= 2 * n {
        return Ok(none);
    }
    let st = steps(segments, res, (ex0, ey0), n, nx, ny)?;
    let (offs, kv) = offsets(&k, nx);
    let cells: Vec<usize> = st
        .iy
        .iter()
        .zip(&st.ix)
        .map(|(&y, &x)| y * nx + x)
        .collect();
    if !track {
        stamp(heights, &cells, &st.z, &offs, &kv);
        return Ok(none);
    }
    // engagement is measured without the outermost cell ring: grid rounding makes it noisy
    let k_in = kernel(tool, res, res)?;
    let (in_offs, in_kv) = offsets(&k_in, nx);
    let size = k.size;
    #[allow(clippy::cast_possible_wrap)]
    let reach = 2 * n as isize;
    let mut worst = 0.0_f64;
    let mut worst_line = 0_usize;
    let mut bound = Vec::with_capacity(CHUNK);
    let mut cand: Vec<usize> = Vec::with_capacity(CHUNK);
    let mut win = vec![0.0_f64; size * size];
    let total = cells.len();
    let mut c0 = 0;
    while c0 < total {
        let c1 = total.min(c0 + CHUNK);
        let cc = &cells[c0..c1];
        let zz = &st.z[c0..c1];
        let xx = &st.ix[c0..c1];
        let yy = &st.iy[c0..c1];
        bound.clear();
        for (&c, &z) in cc.iter().zip(zz) {
            let mut b = f64::NEG_INFINITY;
            for (&o, &v) in in_offs.iter().zip(&in_kv) {
                let x = heights[c.wrapping_add_signed(o)] - (z + v);
                if x > b || x.is_nan() {
                    b = x;
                }
            }
            bound.push(b);
        }
        cand.clear();
        cand.extend((0..cc.len()).filter(|&i| bound[i] > worst));
        // highest bound first, then file order
        cand.sort_unstable_by(|&i, &j| {
            bound[j]
                .partial_cmp(&bound[i])
                .unwrap_or(core::cmp::Ordering::Equal)
                .then(i.cmp(&j))
        });
        let mut best = worst;
        let mut best_i: Option<usize> = None;
        for &i in &cand {
            let bi = bound[i];
            if bi < best || (bi == best && best_i.is_some_and(|b| i > b)) {
                break; // no step left can beat it
            }
            let (xi, yi) = (xx[i], yy[i]);
            for a in 0..size {
                let row = (yi - n + a) * nx + (xi - n);
                win[a * size..(a + 1) * size].copy_from_slice(&heights[row..row + size]);
            }
            // the steps before it in this chunk
            #[allow(clippy::cast_possible_wrap)]
            for ((&yj, &xj), &zj) in yy[..i].iter().zip(&xx[..i]).zip(&zz[..i]) {
                let oy = yj as isize - yi as isize;
                let ox = xj as isize - xi as isize;
                if oy.abs() > reach || ox.abs() > reach {
                    continue;
                }
                let sz = size as isize;
                // window cell (a, b) sees the kernel cell (a - oy, b - ox) of step j
                let (a0, a1) = (oy.max(0), sz.min(sz + oy));
                let (b0, b1) = (ox.max(0), sz.min(sz + ox));
                #[allow(clippy::cast_sign_loss)]
                for a in a0..a1 {
                    let krow = ((a - oy) * sz) as usize;
                    let wrow = (a * sz) as usize;
                    for b in b0..b1 {
                        let val = zj + k.k[krow + (b - ox) as usize];
                        let w = &mut win[wrow + b as usize];
                        if val < *w {
                            *w = val;
                        }
                    }
                }
            }
            let zi = zz[i];
            let mut doc = f64::NEG_INFINITY;
            for (w, &kin) in win.iter().zip(&k_in.k) {
                if kin.is_infinite() {
                    continue; // win - inf: never the maximum
                }
                let x = w - (zi + kin);
                if x > doc || x.is_nan() {
                    doc = x;
                }
                if doc.is_nan() {
                    break;
                }
            }
            if doc > best || (best_i.is_some_and(|b| i < b) && doc == best) {
                best = doc; // the first deepest, as in file order
                best_i = Some(i);
            }
        }
        if let Some(bi) = best_i {
            worst = best;
            worst_line = st.line[c0 + bi];
        }
        stamp(heights, cc, zz, &offs, &kv);
        c0 = c1;
    }
    Ok(DepthResult {
        depth: worst,
        line: worst_line,
    })
}
