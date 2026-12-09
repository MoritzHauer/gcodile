//! The profile cut with holding tabs, the twin of `gcodile/ops.py`'s `Profile.generate`.

use gcodile_geom::{ArcSteps, BufferStyle, Join, buffer};
use gcodile_model::{
    CutDirection, LibraryData, Move, Point2, ProfileSide, ProfileSpec, Region, Stock, Toolpath,
};

use crate::path::{densify, norm, pairwise_sum, remainder, searchsorted_right, simplify};
use crate::{OpsError, RETRACT};

/// Segments per quarter circle of the offset (`buffer(offset, quad_segs=16)`).
const QUAD_SEGS: u32 = 16;
/// mm between the points of the densified ring, so the ramp and the tabs can change Z along an edge.
const DENSIFY_STEP: f64 = 0.5;
/// mm off a straight line that `_simplify` still merges.
const SIMPLIFY_TOL: f64 = 1e-3;

/// Python's `x or default` on an optional number: unset and zero both take the default.
fn or_preset(v: Option<f64>, preset: f64) -> f64 {
    v.filter(|&x| x != 0.0).unwrap_or(preset)
}

fn signed_area(points: &[Point2]) -> f64 {
    let n = points.len();
    let mut sum = 0.0;
    for i in 0..n {
        let (a, b) = (points[i], points[(i + 1) % n]);
        sum += a.x * b.y - b.x * a.y;
    }
    0.5 * sum
}

/// Where the ring starts (`_ring`): its left-most point, away from the heart's notch and point, and among equal
/// left-most points the top-most (`np.lexsort((-y, x))[0]`). The rule depends on the points alone, not on the
/// order a backend returns them in, so GEOS's ring and `gcodile-geom`'s start at the same point.
fn start_index(coords: &[Point2]) -> usize {
    let mut best = 0;
    for (i, p) in coords.iter().enumerate() {
        let b = coords[best];
        if p.x < b.x || (p.x == b.x && p.y > b.y) {
            best = i;
        }
    }
    best
}

/// `Profile._ring`: the tool centre's ring, oriented for the cut direction and started on its left-most point.
fn ring(spec: &ProfileSpec, radius: f64) -> Result<Vec<Point2>, OpsError> {
    let too_small = || {
        OpsError::Input(format!(
            "{}: contour is too small for the tool or falls apart",
            spec.label
        ))
    };
    let offset = match spec.side {
        ProfileSide::Outside => radius,
        ProfileSide::Inside => -radius,
        ProfileSide::On => 0.0,
    };
    let mut coords = if offset == 0.0 {
        spec.shape.outer.points.clone()
    } else {
        let region = Region {
            polygons: vec![spec.shape.clone()],
        };
        let style = BufferStyle {
            join: Join::Round,
            arc: ArcSteps::QuadSegs(QUAD_SEGS),
        };
        let mut geom = buffer(&region, offset, &style)?;
        if geom.polygons.len() != 1 {
            return Err(too_small());
        }
        geom.polygons.swap_remove(0).outer.points
    };
    if coords.is_empty() {
        return Err(too_small());
    }
    let want_ccw = (spec.side != ProfileSide::Inside) == (spec.direction == CutDirection::Climb);
    if (signed_area(&coords) > 0.0) != want_ccw {
        coords.reverse();
    }
    let start = start_index(&coords);
    coords.rotate_left(start);
    Ok(coords)
}

/// The profile cut of `spec` on `stock`, with the cutter, preset and safe height from `library`: the twin of
/// `Profile.generate(job)`.
///
/// The cutter's centre follows the contour offset by the tool radius (outside, inside, or on the line), climb or
/// conventional, from its left-most point, in depth passes of at most the stepdown, spread evenly. Each pass ramps
/// down over `ramp_length` mm of the path (at most half a lap), runs one full lap and repeats the ramp section at
/// full depth. With tabs, `tabs.count` bridges of `tabs.width` mm plus the tool diameter, evenly spaced along the
/// lap, stay standing `tabs.height` mm above the stock bottom. The depth is the final depth as given: the
/// overcut of a through cut is in it already (the caller's job, as in Python).
///
/// # Errors
/// [`OpsError::UnknownName`] for a tool or preset the library lacks, [`OpsError::Input`] for a contour the tool
/// does not fit (or that falls apart), a machine that is no mill, or a stepdown that gives no number of passes,
/// [`OpsError::Geom`] for a non-finite coordinate.
pub fn profile(
    spec: &ProfileSpec,
    stock: &Stock,
    library: &LibraryData,
) -> Result<Toolpath, OpsError> {
    let Some(tool) = library.tools.get(&spec.tool) else {
        let tools = &library.machine.as_mill()?.tools;
        return Err(OpsError::UnknownName(format!(
            "unknown tool '{}' (see gcodile/data/tools/{tools}.toml)",
            spec.tool
        )));
    };
    let preset = tool.preset(stock.resolve_preset(&library.materials))?;
    let stepdown = or_preset(spec.stepdown, preset.stepdown);
    let feed = or_preset(spec.feed, preset.feed);
    let plunge = or_preset(spec.plunge, preset.plunge);

    let pts = densify(&ring(spec, tool.radius())?, DENSIFY_STEP);
    let n = pts.len();
    let seg: Vec<f64> = (0..n)
        .map(|i| {
            let (a, b) = (pts[i], pts[(i + 1) % n]);
            norm(b.x - a.x, b.y - a.y)
        })
        .collect();
    let mut s = Vec::with_capacity(n); // arc length at each point
    let mut acc = 0.0;
    s.push(0.0);
    for &l in &seg[..n - 1] {
        acc += l;
        s.push(acc);
    }
    let length = pairwise_sum(&seg);
    // Python's min(ramp_length, length / 2)
    let ramp = if length / 2.0 < spec.ramp_length {
        length / 2.0
    } else {
        spec.ramp_length
    };

    let tab_top = spec.tabs.map(|t| -stock.thickness + t.height);
    let tab_half = spec.tabs.map_or(0.0, |t| (t.width + tool.diameter) / 2.0);
    let tab_centers: Vec<f64> = spec.tabs.map_or_else(Vec::new, |t| {
        let count = f64::from(t.count);
        (0..t.count)
            .map(|k| (f64::from(k) + 0.5) * length / count)
            .collect()
    });
    let lift_for_tabs = |z: f64, at: f64| -> f64 {
        let Some(top) = tab_top else { return z };
        let in_tab = tab_centers.iter().any(|&c| {
            let d = (at - c).abs();
            d.min(length - d) < tab_half
        });
        if in_tab { z.max(top) } else { z }
    };

    // stepdown is a maximum: spread the depth evenly, no thin last pass
    let passes = (spec.depth / stepdown - 1e-9).ceil();
    if passes.is_nan() || passes.is_infinite() {
        return Err(OpsError::Input(format!(
            "{}: depth {} and stepdown {stepdown} give no number of passes",
            spec.label, spec.depth
        )));
    }
    let n_passes = if passes > 0.0 { passes as usize } else { 0 };
    let safe_z = library.machine.as_mill()?.safe_z;

    let mut moves = vec![
        Move::at(pts[0], safe_z, None),
        Move::at(pts[0], RETRACT, None),
        Move::at(pts[0], 0.0, Some(plunge)),
    ];
    let mut idx = 0; // index of the point where the current pass starts
    let mut z_prev = 0.0;
    let mut seq: Vec<usize> = Vec::with_capacity(n * 2);
    let mut s_seq: Vec<f64> = Vec::with_capacity(n * 2);
    for i in 0..n_passes {
        let level = spec.depth * (i + 1) as f64 / n_passes as f64;
        let z_pass = -level;
        let order: Vec<usize> = (0..n).map(|j| (idx + j) % n).collect();
        let s_loc: Vec<f64> = order
            .iter()
            .map(|&j| remainder(s[j] - s[idx], length))
            .collect();
        let k = searchsorted_right(&s_loc, ramp).max(1);
        // one full lap, back to the start, then repeat the ramp section at full depth
        seq.clear();
        s_seq.clear();
        seq.extend_from_slice(&order);
        seq.push(idx);
        seq.extend_from_slice(&order[1..k]);
        s_seq.extend_from_slice(&s_loc);
        s_seq.push(length);
        s_seq.extend(s_loc[1..k].iter().map(|&v| length + v));
        for (&j, &sv) in seq.iter().zip(&s_seq) {
            let z = if ramp > 0.0 && sv < ramp {
                z_prev + (z_pass - z_prev) * sv / ramp
            } else {
                z_pass
            };
            let z = lift_for_tabs(z, s[j]);
            let last = moves[moves.len() - 1];
            let p = pts[j];
            if (p.x, p.y, z) != (last.x, last.y, last.z) {
                let f = if z < last.z - 1e-6 { plunge } else { feed };
                moves.push(Move::at(p, z, Some(f)));
            }
        }
        idx = order[k - 1];
        z_prev = z_pass;
    }
    let last = moves[moves.len() - 1];
    moves.push(Move {
        x: last.x,
        y: last.y,
        z: safe_z,
        feed: None,
    });
    let rpm = spec.rpm.filter(|&r| r != 0).unwrap_or(preset.rpm);
    Ok(Toolpath {
        tool_id: tool.id.clone(),
        rpm,
        moves: simplify(&moves, SIMPLIFY_TOL),
        label: spec.label.clone(),
        findings: Vec::new(),
    })
}
