//! The final path of a V-carving, the native twin of `gcodile/vcarve.py:carve_lines` and of the V-bit's toolpath of
//! `VCarve.plan` without floor clearing (phase 5a, first slice).
//!
//! The two areas this path is built from come from the caller: the simplified outline the medial axis is built on
//! (`vcarve.py:simplify_outline`) and the cap region, where the bit's centre can be at `max_depth`
//! (`vcarve.py:cap_region`). Both go in [`canonical`] order first, as in Python, so the order and start points
//! GEOS (or `gcodile-geom`) gives their rings do not reach the path.

use gcodile_model::numeric::Hypot;
use gcodile_model::{Move, Region, VProfile};

use crate::canonical::canonical;
use crate::medial::{clip, medial_paths};
use crate::walk::{Cutting, Line3, cut_in_levels, py_max};
use crate::{SimplifyError, VCarveError, simplify};

/// mm of height: points that change the cut by less are left out (`vcarve.py:SIMPLIFY`).
pub const SIMPLIFY: f64 = 0.0001;
/// mm the outline may move inward before the medial axis is built (`vcarve.py:OUTLINE`).
pub const OUTLINE: f64 = 0.02;
/// mm of height the medial lines may be off between two points (`vcarve.py:MEDIAL_ERROR`).
pub const MEDIAL_ERROR: f64 = 0.0003;
/// mm: a medial line that ends this close to the cap contour is joined to it (`vcarve.py:JOIN`).
pub const JOIN: f64 = 0.02;

/// `hypot(a - b) > r` for `r` above 0, without the `hypot` when one coordinate difference alone is past `r` (the
/// `hypot` is at least as large).
fn beyond(a: [f64; 2], b: [f64; 2], r: f64) -> bool {
    let (dx, dy) = (a[0] - b[0], a[1] - b[1]);
    if !(dx.is_nan() || dy.is_nan()) && dx.abs().max(dy.abs()) > r * (1.0 + 1e-9) {
        return true;
    }
    dx.hypot_exact(dy) > r
}

/// A ring of the cap region as `np.asarray(ring.coords)[:, :2]` (closed), without points closer than 1e-9 mm to
/// the one before.
fn cap_rings(cap: &Region) -> Vec<Vec<[f64; 2]>> {
    let mut out = Vec::new();
    for poly in &cap.polygons {
        for ring in core::iter::once(&poly.outer).chain(&poly.holes) {
            let mut pts: Vec<[f64; 2]> = ring.points.iter().map(|p| [p.x, p.y]).collect();
            if pts.is_empty() {
                continue;
            }
            if pts.len() == 1 || pts[0] != pts[pts.len() - 1] {
                pts.push(pts[0]);
            }
            let mut kept = vec![pts[0]];
            for w in pts.windows(2) {
                if beyond(w[1], w[0], 1e-9) {
                    kept.push(w[1]);
                }
            }
            out.push(kept);
        }
    }
    out
}

/// Python's `round(x, 12)`: to the nearest of 12 decimals, from the exact binary value.
fn round12(x: f64) -> f64 {
    format!("{x:.12}").parse().unwrap_or(x)
}

/// The final path of a V-carving as 3D polylines, as `gcodile/vcarve.py:carve_lines`: the medial lines where the bit
/// is above `max_depth`, and the cap contours at `max_depth`. Lines that meet share their end point exactly.
///
/// `simple` is the outline the medial axis is built on: `simplify_outline(region)`, which is the region itself when
/// `simplified` is false. `cap` is `cap_region(region, profile, max_depth, reference_z)`. Both are taken in
/// [`canonical`] order, whatever order they come in. A medial line that ends up to `JOIN` (`JOIN + OUTLINE` on a
/// simplified outline) short of its cap contour is joined to it at full depth.
///
/// # Errors
/// [`VCarveError::Input`] when the medial axis of `simple` cannot be built ([`medial_paths`]).
pub fn carve_lines(
    simple: &Region,
    simplified: bool,
    cap: &Region,
    profile: &VProfile,
    max_depth: f64,
    reference_z: f64,
) -> Result<Vec<Line3>, VCarveError> {
    let (t, r0) = (profile.tan(), profile.r0());
    let xy_error = MEDIAL_ERROR * t;
    let cap_rho = r0 + (max_depth + reference_z) * t;
    let lo = py_max(0.0, r0 + reference_z * t); // the bit is at the stock top here: nothing to cut above
    let reach = if simplified { JOIN + OUTLINE } else { JOIN };
    let mut lines: Vec<Line3> = Vec::new();
    let mut loose: Vec<(usize, bool)> = Vec::new(); // (line, at its end): ends on the cap contour
    for path in medial_paths(&canonical(simple), xy_error, Some(cap_rho))? {
        for part in clip(&path, lo, cap_rho) {
            let z: Vec<f64> = part
                .rho
                .iter()
                .map(|&rho| {
                    // `np.minimum(0.0, v)`, except at its edges: numpy keeps a NaN `v` and gives -0.0 for `v` = -0.0,
                    // this gives 0.0 for both. `rho` is a finite medial radius, so `v` is never NaN, and a -0.0 depth
                    // is the stock top either way (a line at the top is dropped below; posted, both are `Z0`)
                    let v = reference_z - (rho - r0) / t;
                    if v < 0.0 { v } else { 0.0 }
                })
                .collect();
            if z.iter().copied().fold(f64::INFINITY, f64::min) > -1e-9 {
                continue;
            }
            lines.push(
                part.xy
                    .iter()
                    .zip(&z)
                    .map(|(p, &z)| [p[0], p[1], z])
                    .collect(),
            );
            let n = lines.len() - 1;
            if (part.rho[0] - cap_rho).abs() < 1e-9 {
                loose.push((n, false));
            }
            if (part.rho[part.rho.len() - 1] - cap_rho).abs() < 1e-9 {
                loose.push((n, true));
            }
        }
    }
    let rings = cap_rings(&canonical(cap));
    let mut cuts: Vec<Vec<(f64, [f64; 2])>> = vec![Vec::new(); rings.len()]; // (place along the ring, point)
    for &(i, at_end) in &loose {
        let k = if at_end { lines[i].len() - 1 } else { 0 };
        let p = [lines[i][k][0], lines[i][k][1]];
        let mut best: (f64, Option<usize>, f64, [f64; 2]) = (reach, None, 0.0, p);
        for (n, ring) in rings.iter().enumerate() {
            let mut near: Option<(f64, usize, f64)> = None; // (distance, segment, u)
            for (j, w) in ring.windows(2).enumerate() {
                let (a, b) = (w[0], w[1]);
                let v = [b[0] - a[0], b[1] - a[1]];
                let pa = [p[0] - a[0], p[1] - a[1]];
                let u =
                    ((pa[0] * v[0] + pa[1] * v[1]) / (v[0] * v[0] + v[1] * v[1])).clamp(0.0, 1.0);
                let q = [a[0] + u * v[0], a[1] + u * v[1]];
                // the distance is at least the larger coordinate difference: a segment that far from both the nearest
                // so far and the best junction cannot become `near` with a distance below `best`, so its hypot is
                // not taken
                let bound = near.map_or(best.0, |(dn, _, _)| dn.min(best.0));
                if (q[0] - p[0]).abs().max((q[1] - p[1]).abs()) > bound * (1.0 + 1e-9) {
                    continue;
                }
                let d = (q[0] - p[0]).hypot_exact(q[1] - p[1]);
                if near.is_none_or(|(dn, _, _)| d < dn) {
                    near = Some((d, j, u));
                }
            }
            let Some((d, j, u)) = near else { continue };
            if d < best.0 {
                // a corner of the ring within reach is the junction itself
                let (a, b) = (ring[j], ring[j + 1]);
                let v = [b[0] - a[0], b[1] - a[1]];
                let uj = if (a[0] - p[0]).hypot_exact(a[1] - p[1]) < 1e-6 {
                    0.0
                } else if (b[0] - p[0]).hypot_exact(b[1] - p[1]) < 1e-6 {
                    1.0
                } else {
                    u
                };
                #[allow(clippy::cast_precision_loss)]
                let place = j as f64 + uj;
                best = (d, Some(n), place, [a[0] + uj * v[0], a[1] + uj * v[1]]);
            }
        }
        let (_, Some(n), place, q) = best else {
            continue;
        };
        cuts[n].push((place, q));
        let end = [q[0], q[1], -max_depth];
        if (q[0] - p[0]).hypot_exact(q[1] - p[1]) > 0.0 {
            if at_end {
                lines[i].push(end);
            } else {
                lines[i].insert(0, end);
            }
        }
    }
    for (ring, at) in rings.iter().zip(&cuts) {
        if ring.len() < 4 {
            continue;
        }
        if at.is_empty() {
            lines.push(ring.iter().map(|p| [p[0], p[1], -max_depth]).collect());
            continue;
        }
        // split the ring at its junctions; a junction between two corners becomes a point of the ring
        #[allow(clippy::cast_precision_loss)]
        let period = (ring.len() - 1) as f64;
        // {round(p, 12) % period: q}: the first place keeps its position, the last point its value
        let mut places: Vec<(f64, [f64; 2])> = Vec::new();
        for &(p, q) in at {
            let key = round12(p) % period;
            match places.iter_mut().find(|e| e.0 == key) {
                Some(e) => e.1 = q,
                None => places.push((key, q)),
            }
        }
        places.sort_by(|a, b| a.0.total_cmp(&b.0));
        #[allow(clippy::cast_precision_loss)]
        let mut pts: Vec<(f64, [f64; 2])> = ring[..ring.len() - 1]
            .iter()
            .enumerate()
            .map(|(k, &p)| (k as f64, p))
            .collect();
        pts.extend(places.iter().filter(|(p, _)| p.fract() != 0.0).copied());
        pts.sort_by(|a, b| a.0.total_cmp(&b.0)); // stable, as Python's sort
        let marks: Vec<usize> = places
            .iter()
            .map(|(p, _)| {
                pts.iter()
                    .position(|e| e.0 == *p)
                    .expect("every place is a point")
            })
            .collect();
        let len = pts.len();
        for (m, &m0) in marks.iter().enumerate() {
            let m1 = marks.get(m + 1).copied().unwrap_or(marks[0] + len);
            lines.push(
                (m0..=m1)
                    .map(|k| {
                        let p = pts[k % len].1;
                        [p[0], p[1], -max_depth]
                    })
                    .collect(),
            );
        }
    }
    Ok(lines)
}

/// The V-bit's moves for the final path `lines` without floor clearing, as `VCarve.plan` makes them with
/// `clear_floor` off (and so `VEngrave`): cut level by level as closed walks ([`cut_in_levels`]), then the points of
/// straight runs left out ([`simplify`], `SIMPLIFY`).
///
/// # Errors
/// [`SimplifyError::InvalidTan`] when `tan` is not finite or not greater than zero.
pub fn carve_moves(
    lines: &[Line3],
    safe_z: f64,
    feed: f64,
    plunge: f64,
    stepdown: f64,
    tan: f64,
) -> Result<Vec<Move>, SimplifyError> {
    let mut c = Cutting::new(safe_z, feed, plunge);
    cut_in_levels(&mut c, lines, stepdown, 0.0);
    simplify(&c.moves, tan, SIMPLIFY)
}
