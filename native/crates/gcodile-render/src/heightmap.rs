//! The milled result (`gcodile/sim.py::render`'s right panel) and the removal heightmap export.

use crate::{RenderError, encode_png};

/// A height map as plain data: `heights[iy * nx + ix]` is the surface Z (0 = stock top) of the cell whose
/// lower-left corner is `(x0 + ix * res, y0 + iy * res)`. The same cells as `gcodile-verify`'s `Heightmap`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeightGrid<'a> {
    pub heights: &'a [f64],
    pub nx: usize,
    pub ny: usize,
    /// `(x0, x1, y0, y1)` in G-code coordinates.
    pub extent: (f64, f64, f64, f64),
}

impl HeightGrid<'_> {
    fn check(&self) -> Result<(), RenderError> {
        let n = self.nx.checked_mul(self.ny);
        if self.nx == 0 || self.ny == 0 || n != Some(self.heights.len()) {
            return Err(RenderError::InvalidInput(format!(
                "a {} x {} grid needs {} cells, got {}",
                self.nx,
                self.ny,
                self.nx.saturating_mul(self.ny),
                self.heights.len()
            )));
        }
        let w = u32::try_from(self.nx).ok().filter(|&v| v <= 1 << 15);
        let h = u32::try_from(self.ny).ok().filter(|&v| v <= 1 << 15);
        if w.is_none() || h.is_none() {
            return Err(RenderError::InvalidInput(
                "the grid is wider than 32768 cells".to_owned(),
            ));
        }
        Ok(())
    }
}

/// Copper at `t` in 0..=1 (matplotlib's `copper`).
fn copper(t: f64) -> [f64; 3] {
    let t = t.clamp(0.0, 1.0);
    [(1.25 * t).min(1.0), 0.7812 * t, 0.4975 * t]
}

/// The cells' lowest value per `k x k` block, so a cut stays visible when the picture is smaller than the grid
/// (`sim.render`). Returns `(cells, nx, ny)` with the rows that do not fill a block dropped.
fn min_blocks(g: &HeightGrid<'_>, k: usize) -> (Vec<f64>, usize, usize) {
    let (nx, ny) = (g.nx / k, g.ny / k);
    let mut out = vec![f64::INFINITY; nx * ny];
    for j in 0..ny * k {
        for i in 0..nx * k {
            let o = &mut out[(j / k) * nx + i / k];
            *o = o.min(g.heights[j * g.nx + i]);
        }
    }
    (out, nx, ny)
}

/// The milled result as a shaded PNG: copper by depth (stock top to `-thickness - 1`), lit from the front-left
/// (azimuth 315, altitude 45, soft blend, as matplotlib's `LightSource.shade`), north up.
///
/// `max_px` is the most cells along the longer side (900 in Python); a bigger grid is reduced by block minima.
///
/// # Errors
/// [`RenderError::InvalidInput`] for a grid whose cells do not match its size, [`RenderError::Encode`].
pub fn shaded_png(
    grid: &HeightGrid<'_>,
    thickness: f64,
    max_px: usize,
) -> Result<Vec<u8>, RenderError> {
    grid.check()?;
    let k = grid.nx.max(grid.ny).div_ceil(max_px.max(1)).max(1);
    let (z, nx, ny) = min_blocks(grid, k);
    if nx == 0 || ny == 0 {
        return Err(RenderError::InvalidInput(
            "the grid is smaller than one block".to_owned(),
        ));
    }
    #[allow(clippy::cast_precision_loss)]
    let ve = 3.0 / k as f64;
    // cell size is 1 in matplotlib's default (dx = dy = 1), so the slope is per cell
    let at = |j: isize, i: isize| {
        let jj = j.clamp(0, ny as isize - 1) as usize;
        let ii = i.clamp(0, nx as isize - 1) as usize;
        z[jj * nx + ii]
    };
    let (az, alt) = ((90.0_f64 - 315.0).to_radians(), 45.0_f64.to_radians());
    let light = [az.cos() * alt.cos(), az.sin() * alt.cos(), alt.sin()];
    let mut inten = vec![0.0; nx * ny];
    for j in 0..ny {
        for i in 0..nx {
            let (jj, ii) = (j as isize, i as isize);
            let dzdy = (at(jj + 1, ii) - at(jj - 1, ii)) / 2.0 * ve;
            let dzdx = (at(jj, ii + 1) - at(jj, ii - 1)) / 2.0 * ve;
            let norm = (dzdx * dzdx + dzdy * dzdy + 1.0).sqrt();
            inten[j * nx + i] = (-dzdx * light[0] - dzdy * light[1] + light[2]) / norm;
        }
    }
    let (lo, hi) = inten
        .iter()
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), &v| {
            (a.min(v), b.max(v))
        });
    let (vmin, vmax) = (-thickness - 1.0, 0.0);
    let mut rgba = vec![255u8; nx * ny * 4];
    for j in 0..ny {
        for i in 0..nx {
            let c = copper((z[j * nx + i] - vmin) / (vmax - vmin));
            let s = if hi > lo {
                (inten[j * nx + i] - lo) / (hi - lo)
            } else {
                0.5
            };
            // matplotlib's blend_soft
            let row = ny - 1 - j; // north up
            for (n, &v) in c.iter().enumerate() {
                let o = 2.0 * s * v + v * v * (1.0 - 2.0 * s);
                #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
                {
                    rgba[(row * nx + i) * 4 + n] = (o.clamp(0.0, 1.0) * 255.0).round() as u8;
                }
            }
        }
    }
    #[allow(clippy::cast_possible_truncation)]
    encode_png(
        nx as u32,
        ny as u32,
        png::ColorType::Rgba,
        png::BitDepth::Eight,
        &rgba,
    )
}

/// The removed depth per cell in mm, `max(0, -z)`, in the grid's order (`ny` rows from `y0`, `nx` cells each),
/// as `f32`. Cells outside the stock, over the spoilboard, read `thickness`.
///
/// # Errors
/// [`RenderError::InvalidInput`] for a grid whose cells do not match its size.
#[allow(clippy::cast_possible_truncation)]
pub fn removal_depths(grid: &HeightGrid<'_>) -> Result<Vec<f32>, RenderError> {
    grid.check()?;
    Ok(grid.heights.iter().map(|&z| (-z).max(0.0) as f32).collect())
}

/// The removal heightmap as a 16-bit greyscale PNG, north up: 65535 is untouched stock top (Z 0), 0 is the
/// spoilboard level (Z `-thickness`, cut through), linear in between; a cell below `-thickness` clamps to 0.
///
/// # Errors
/// [`RenderError::InvalidInput`] for a grid whose cells do not match its size or a `thickness` that is not
/// finite and positive, [`RenderError::Encode`].
pub fn removal_gray16_png(grid: &HeightGrid<'_>, thickness: f64) -> Result<Vec<u8>, RenderError> {
    grid.check()?;
    if !(thickness.is_finite() && thickness > 0.0) {
        return Err(RenderError::InvalidInput(format!(
            "thickness must be finite and greater than 0, got {thickness}"
        )));
    }
    let mut data = Vec::with_capacity(grid.heights.len() * 2);
    for row in (0..grid.ny).rev() {
        for &z in &grid.heights[row * grid.nx..(row + 1) * grid.nx] {
            #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
            let v = (((z + thickness) / thickness).clamp(0.0, 1.0) * 65535.0).round() as u16;
            data.extend_from_slice(&v.to_be_bytes());
        }
    }
    #[allow(clippy::cast_possible_truncation)]
    encode_png(
        grid.nx as u32,
        grid.ny as u32,
        png::ColorType::Grayscale,
        png::BitDepth::Sixteen,
        &data,
    )
}
