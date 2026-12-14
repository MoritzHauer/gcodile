//! The toolpath top view: `gcodile/sim.py::render`'s left panel.
//!
//! Rapids dashed grey, cutting moves coloured by their lower Z (viridis reversed: deep is bright, so a holding tab,
//! which lifts the cut, shows as a purple stretch), the stock outline black, the zero X0 Y0 as a red cross.

use gcodile_model::{Move, Stock};
use tiny_skia::{Color, LineCap, Paint, PathBuilder, Pixmap, Stroke, StrokeDash, Transform};

use crate::RenderError;

/// Rapid (`G0`) move colour: matplotlib's `"0.6"`.
const RAPID: (u8, u8, u8) = (153, 153, 153);
/// The zero marker: red.
const ZERO: (u8, u8, u8) = (255, 0, 0);
/// Viridis at eighths; [`viridis_r`] interpolates between them.
const VIRIDIS: [(f32, f32, f32); 9] = [
    (68.0, 1.0, 84.0),
    (71.0, 44.0, 122.0),
    (59.0, 82.0, 139.0),
    (44.0, 114.0, 142.0),
    (33.0, 145.0, 140.0),
    (39.0, 173.0, 129.0),
    (92.0, 200.0, 99.0),
    (170.0, 220.0, 50.0),
    (253.0, 231.0, 37.0),
];

/// Options of [`toolpath_png`].
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RenderOptions {
    /// Pixels along the longer side of the picture (16 to 8192).
    pub max_px: u32,
    /// Background colour, RGB.
    pub background: [u8; 3],
}

impl Default for RenderOptions {
    fn default() -> Self {
        Self {
            max_px: 900,
            background: [255, 255, 255],
        }
    }
}

/// The mapping from G-code coordinates (mm, Y to the back) to pixels (Y down).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct View {
    pub width: u32,
    pub height: u32,
    /// Pixels per mm.
    pub scale: f64,
    /// G-code X of the left edge and Y of the top edge, in mm.
    pub x0: f64,
    pub y1: f64,
}

impl View {
    /// The view that holds the stock, the zero point and every move, with a margin of 4 % (at least 1 mm).
    ///
    /// # Errors
    /// [`RenderError::InvalidInput`] for a non-finite stock or move, or `max_px` outside 16..=8192.
    pub fn fit(stock: &Stock, moves: &[Move], max_px: u32) -> Result<Self, RenderError> {
        if !(16..=8192).contains(&max_px) {
            return Err(RenderError::InvalidInput(format!(
                "max_px must be 16 to 8192, got {max_px}"
            )));
        }
        let (sx0, sy0, sx1, sy1) = stock.bounds();
        let (mut x0, mut y0, mut x1, mut y1) =
            (sx0.min(0.0), sy0.min(0.0), sx1.max(0.0), sy1.max(0.0));
        if ![x0, y0, x1, y1].iter().all(|v| v.is_finite()) {
            return Err(RenderError::InvalidInput(
                "the stock is not finite".to_owned(),
            ));
        }
        for m in moves {
            if !(m.x.is_finite() && m.y.is_finite() && m.z.is_finite()) {
                return Err(RenderError::InvalidInput(
                    "a move has a non-finite coordinate".to_owned(),
                ));
            }
            x0 = x0.min(m.x);
            x1 = x1.max(m.x);
            y0 = y0.min(m.y);
            y1 = y1.max(m.y);
        }
        let pad = (0.04 * (x1 - x0).max(y1 - y0)).max(1.0);
        let (x0, y0, x1, y1) = (x0 - pad, y0 - pad, x1 + pad, y1 + pad);
        let scale = f64::from(max_px) / (x1 - x0).max(y1 - y0);
        #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        let px = |mm: f64| ((mm * scale).ceil() as u32).max(1);
        Ok(Self {
            width: px(x1 - x0),
            height: px(y1 - y0),
            scale,
            x0,
            y1,
        })
    }

    /// Pixel position of a G-code point.
    #[must_use]
    #[allow(clippy::cast_possible_truncation)]
    pub fn to_px(&self, x: f64, y: f64) -> (f32, f32) {
        (
            ((x - self.x0) * self.scale) as f32,
            ((self.y1 - y) * self.scale) as f32,
        )
    }
}

/// Matplotlib's `viridis_r` at `t` in 0..=1 (0 = the lowest Z, bright yellow; 1 = the highest, purple).
fn viridis_r(t: f64) -> (u8, u8, u8) {
    #[allow(clippy::cast_possible_truncation)]
    let s = (1.0 - t.clamp(0.0, 1.0)) as f32 * 8.0;
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let i = (s.floor() as usize).min(7);
    let f = s - i as f32;
    let (a, b) = (VIRIDIS[i], VIRIDIS[i + 1]);
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let ch = |p: f32, q: f32| (p + (q - p) * f).round() as u8;
    (ch(a.0, b.0), ch(a.1, b.1), ch(a.2, b.2))
}

fn paint(rgb: (u8, u8, u8)) -> Paint<'static> {
    let mut p = Paint::default();
    p.set_color_rgba8(rgb.0, rgb.1, rgb.2, 255);
    p.anti_alias = true;
    p
}

/// Draw the top view of `moves` over `stock` and return it as PNG bytes.
///
/// The first move has no start and draws nothing. A rapid move (`feed: None`) is a dashed grey line; a cutting move
/// is coloured by the lower Z of its two ends, from the lowest (bright) to the highest (purple) Z of all cutting
/// moves.
///
/// # Errors
/// [`RenderError::InvalidInput`] as [`View::fit`], [`RenderError::Encode`] when the PNG encoder fails.
pub fn toolpath_png(
    stock: &Stock,
    moves: &[Move],
    opts: &RenderOptions,
) -> Result<Vec<u8>, RenderError> {
    let view = View::fit(stock, moves, opts.max_px)?;
    let mut pm = Pixmap::new(view.width, view.height)
        .ok_or_else(|| RenderError::InvalidInput("empty picture".to_owned()))?;
    let [r, g, b] = opts.background;
    pm.fill(Color::from_rgba8(r, g, b, 255));
    // about matplotlib's 130 dpi: 1 pt = 1.8 px at 900 px; keep the widths in px so a small picture stays legible
    let line = |pt: f32| (pt * 1.8).max(1.0);

    let segs: Vec<(&Move, &Move)> = moves.windows(2).map(|w| (&w[0], &w[1])).collect();
    let (mut zmin, mut zmax) = (f64::INFINITY, f64::NEG_INFINITY);
    for (a, b) in &segs {
        if !b.is_rapid() {
            let z = a.z.min(b.z);
            zmin = zmin.min(z);
            zmax = zmax.max(z);
        }
    }

    let mut rapid = Stroke {
        width: line(0.6),
        ..Stroke::default()
    };
    rapid.dash = StrokeDash::new(vec![4.0 * rapid.width, 2.0 * rapid.width], 0.0);
    let rapid_paint = paint(RAPID);
    let cut = Stroke {
        width: line(1.2),
        line_cap: LineCap::Round,
        ..Stroke::default()
    };
    for (a, b) in &segs {
        let mut pb = PathBuilder::new();
        let (ax, ay) = view.to_px(a.x, a.y);
        let (bx, by) = view.to_px(b.x, b.y);
        pb.move_to(ax, ay);
        pb.line_to(bx, by);
        let Some(path) = pb.finish() else { continue };
        if b.is_rapid() {
            pm.stroke_path(&path, &rapid_paint, &rapid, Transform::identity(), None);
        } else {
            let z = a.z.min(b.z);
            let t = if zmax > zmin {
                (z - zmin) / (zmax - zmin)
            } else {
                0.5
            };
            pm.stroke_path(
                &path,
                &paint(viridis_r(t)),
                &cut,
                Transform::identity(),
                None,
            );
        }
    }

    // the stock outline (G-code coordinates, Y up)
    let (sx0, sy0, sx1, sy1) = stock.bounds();
    let (px0, py0) = view.to_px(sx0, sy1);
    let (px1, py1) = view.to_px(sx1, sy0);
    let mut pb = PathBuilder::new();
    pb.move_to(px0, py0);
    pb.line_to(px1, py0);
    pb.line_to(px1, py1);
    pb.line_to(px0, py1);
    pb.close();
    if let Some(path) = pb.finish() {
        let outline = Stroke {
            width: line(1.0),
            ..Stroke::default()
        };
        pm.stroke_path(
            &path,
            &paint((0, 0, 0)),
            &outline,
            Transform::identity(),
            None,
        );
    }

    // zero X0 Y0: a red cross
    let (zx, zy) = view.to_px(0.0, 0.0);
    let arm = line(7.0);
    let mut pb = PathBuilder::new();
    pb.move_to(zx - arm, zy);
    pb.line_to(zx + arm, zy);
    pb.move_to(zx, zy - arm);
    pb.line_to(zx, zy + arm);
    if let Some(path) = pb.finish() {
        let cross = Stroke {
            width: line(2.0),
            ..Stroke::default()
        };
        pm.stroke_path(&path, &paint(ZERO), &cross, Transform::identity(), None);
    }

    pm.encode_png()
        .map_err(|e| RenderError::Encode(e.to_string()))
}
