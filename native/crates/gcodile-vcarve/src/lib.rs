//! V-carving kernels: [`simplify`], the native twin of `gcodile/vcarve.py:simplify`, and [`medial_paths`], the
//! native twin of `gcodile/medial.py:medial_paths_from_rings` (ADR 0016).
//!
//! Phase 5a, first slice of the full V-carve: the V-bit's final path and its walk, the twins of `vcarve.py`'s
//! [`carve_lines`] (with `medial.py`'s [`clip`]), [`cut_in_levels`] and [`closed_walk`], and `passes.py`'s
//! [`Cutting`]; [`carve_moves`] is the V-bit's toolpath of a V-carving without floor clearing (`VEngrave`, `VCarve`
//! with `clear_floor` off). They take the simplified outline and the cap region from the caller, as GEOS gives
//! them in Python, and agree with Python within `1e-6` mm (`tests/carve_parity.rs`).
//!
//! Slice 2a: the operations from their specs, [`vcarve`] and [`vengrave`], with the cap
//! region, the V-engraving's region and the open-path warning built on `gcodile-geom`. Slice 2b: the simplified
//! outline ([`simplify_outline`]), the thin-stroke warning ([`thin_strokes`]) and the widest place of a refused
//! V-engraving ([`widest`]), on `gcodile-geom`'s ports of GEOS. They agree with Python within `1e-6` mm and give the
//! same refusals (`tests/op_parity.rs`). Slice 3: the floor clearing ([`plan`], `VCarve.plan`): end mills through
//! `gcodile-ops`' pocket, the V-bit's floor rows and inside-corner passes ([`passes`]), and the floor left uncut.
//! On `gcodile-geom`'s offsets these differ from GEOS's by a few 1e-4 mm (`tests/plan_parity.rs`).
//!
//! A core crate (ADR 0014): no I/O, no threads, no clock, no third-party type in the public API.

use core::fmt;

use gcodile_model::Move;

mod canonical;
mod carve;
mod floor;
pub mod medial;
mod op;
mod outline;
pub mod passes;
mod walk;

pub use canonical::{TIE, canonical};
pub use carve::{JOIN, MEDIAL_ERROR, OUTLINE, SIMPLIFY, carve_lines, carve_moves};
pub use floor::{CarvePlan, UNCUT};
pub use medial::{ClipPart, INT_LIMIT, MedialPath, SCALE, clip, medial_paths};
pub use op::{
    OpError, QUAD, SPECK, THIN_LONG, Widest, cap_region, open_paths, opened, plan, thin_missed,
    thin_strokes, vcarve, vengrave, vengrave_depth, vengrave_region, widest,
};
pub use outline::simplify_outline;
pub use walk::{Cutting, Line3, closed_walk, cut_in_levels};

/// Errors of [`medial_paths`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum VCarveError {
    /// The input cannot be carved as given; the message says why (the same words as the Python code).
    Input(String),
}

impl fmt::Display for VCarveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Input(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for VCarveError {}

/// Errors of the V-carve kernels.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum SimplifyError {
    /// The wall slope `tan` must be finite and greater than zero.
    InvalidTan(f64),
}

impl fmt::Display for SimplifyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidTan(tan) => {
                write!(
                    f,
                    "simplify: tan must be finite and greater than 0, got {tan}"
                )
            }
        }
    }
}

impl std::error::Error for SimplifyError {}

/// Leave out points of straight or nearly straight runs of feed moves; return the moves that stay.
///
/// A point may go when the path without it stays within `tol` mm of height: sideways that is `tol * tan`, as a V
/// wall turns a sideways error into a height error. Same result as `gcodile/vcarve.py:simplify`.
///
/// # Errors
/// [`SimplifyError::InvalidTan`] when `tan` is not finite or not greater than zero.
pub fn simplify(moves: &[Move], tan: f64, tol: f64) -> Result<Vec<Move>, SimplifyError> {
    let kept = simplify_indices(moves, tan, tol)?;
    Ok(kept.into_iter().map(|k| moves[k]).collect())
}

/// [`simplify`] as indices: the ascending indices into `moves` of the moves that stay, so a host that keeps its own
/// move objects can pick them without rebuilding any.
///
/// # Errors
/// [`SimplifyError::InvalidTan`] when `tan` is not finite or not greater than zero.
pub fn simplify_indices(moves: &[Move], tan: f64, tol: f64) -> Result<Vec<usize>, SimplifyError> {
    if !tan.is_finite() || tan <= 0.0 {
        return Err(SimplifyError::InvalidTan(tan));
    }
    let len = moves.len();
    let scale = |k: usize| {
        let m = &moves[k];
        [m.x / tan, m.y / tan, m.z]
    };
    let mut out: Vec<usize> = Vec::with_capacity(len);
    let mut run: Vec<[f64; 3]> = Vec::new();
    let mut keep: Vec<bool> = Vec::new();
    let mut stack: Vec<(usize, usize)> = Vec::new();
    let mut i = 0;
    while i < len {
        let (Some(feed), Some(prev)) = (moves[i].feed, out.last().copied()) else {
            out.push(i);
            i += 1;
            continue;
        };
        // a run of feed moves with the same feed (exact comparison, as Python's `==`)
        let mut j = i + 1;
        while j < len && moves[j].feed == Some(feed) {
            j += 1;
        }
        if j == i + 1 {
            // a single feed move (a plunge, say): the run is two points, both stay
            out.push(i);
            i = j;
            continue;
        }
        // run index 0 is the last move kept so far, run index r >= 1 is move i + r - 1
        run.clear();
        run.push(scale(prev));
        run.extend((i..j).map(scale));
        keep.clear();
        keep.resize(run.len(), false);
        douglas_peucker(&run, tol, &mut keep, &mut stack);
        for (r, &k) in keep.iter().enumerate().skip(1) {
            if k {
                out.push(i + r - 1);
            }
        }
        i = j;
    }
    Ok(out)
}

/// Iterative Douglas-Peucker on `a` (at least two points): marks the points that stay in `keep`.
///
/// Follows the numpy code step by step in the same operation order: `u` is clamped to the segment (0 for a segment
/// of zero length), the error is `|a[k] - (a[lo] + u * delta)|`, and of equal errors the first wins, as `np.argmax`
/// does (a NaN error wins at once and is never above `tol`). Of the points within [`TIE`] of the largest error, the
/// first is kept (`err >= max - TIE`), so a difference of an ULP or two upstream does not pick another point.
///
/// The arithmetic here is plain IEEE-754, left to right, without fused multiply-add, so it gives the same bits on
/// every target (`wasm32` included). numpy's `@` goes through BLAS, which may fuse multiply-adds or sum in another
/// order, so its dot products can differ by an ULP or two, and so can a platform libm's `hypot` upstream (the
/// medial points); the TIE rule keeps such near-ties (runs held at a level's floor have many) on the same point.
/// Only a difference across TIE itself still picks the other point (ADR 0016, "a Douglas-Peucker tie shifts a feed
/// run").
fn douglas_peucker(a: &[[f64; 3]], tol: f64, keep: &mut [bool], stack: &mut Vec<(usize, usize)>) {
    let last = a.len() - 1;
    keep[0] = true;
    keep[last] = true;
    stack.clear();
    stack.push((0, last));
    while let Some((lo, hi)) = stack.pop() {
        if hi - lo < 2 {
            continue;
        }
        let p0 = a[lo];
        let delta = sub(a[hi], p0);
        let den = dot(delta, delta);
        let err_at = |p: [f64; 3]| {
            let u = if den > 0.0 {
                (dot(sub(p, p0), delta) / den).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let foot = [
                p0[0] + u * delta[0],
                p0[1] + u * delta[1],
                p0[2] + u * delta[2],
            ];
            norm(sub(p, foot))
        };
        let mut best_k = lo + 1;
        let mut best_err = f64::NEG_INFINITY;
        for (k, &p) in a.iter().enumerate().take(hi).skip(lo + 1) {
            let err = err_at(p);
            if err.is_nan() {
                best_k = k;
                best_err = err;
                break;
            }
            if err > best_err {
                best_k = k;
                best_err = err;
            }
        }
        if best_err > tol {
            // the first point within TIE of the largest error (`np.argmax(err >= err[k] - TIE)`)
            let floor = best_err - TIE;
            best_k = (lo + 1..best_k)
                .find(|&k| err_at(a[k]) >= floor)
                .unwrap_or(best_k);
            keep[best_k] = true;
            stack.push((lo, best_k));
            stack.push((best_k, hi));
        }
    }
}

fn sub(p: [f64; 3], q: [f64; 3]) -> [f64; 3] {
    [p[0] - q[0], p[1] - q[1], p[2] - q[2]]
}

fn dot(p: [f64; 3], q: [f64; 3]) -> f64 {
    p[0] * q[0] + p[1] * q[1] + p[2] * q[2]
}

fn norm(p: [f64; 3]) -> f64 {
    (p[0] * p[0] + p[1] * p[1] + p[2] * p[2]).sqrt()
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOL: f64 = 0.0001;

    fn rapid(x: f64, y: f64, z: f64) -> Move {
        Move {
            x,
            y,
            z,
            feed: None,
        }
    }

    fn feed(x: f64, y: f64, z: f64, f: f64) -> Move {
        Move {
            x,
            y,
            z,
            feed: Some(f),
        }
    }

    fn kept(moves: &[Move], tan: f64, tol: f64) -> Vec<usize> {
        simplify_indices(moves, tan, tol).expect("valid tan")
    }

    #[test]
    fn empty_input_stays_empty() {
        assert!(kept(&[], 1.0, TOL).is_empty());
        assert!(simplify(&[], 1.0, TOL).expect("valid tan").is_empty());
    }

    #[test]
    fn single_move_is_kept() {
        assert_eq!(kept(&[feed(1.0, 2.0, -0.5, 300.0)], 1.0, TOL), vec![0]);
        assert_eq!(kept(&[rapid(1.0, 2.0, 5.0)], 1.0, TOL), vec![0]);
    }

    #[test]
    fn rapid_moves_are_all_kept() {
        let pts: Vec<Move> = (0..5_i32).map(|k| rapid(f64::from(k), 0.0, 5.0)).collect();
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 1, 2, 3, 4]);
    }

    #[test]
    fn leading_feed_move_is_kept_verbatim() {
        // the first move starts `out`, so it never joins a run, even with a feed
        let pts = [
            feed(0.0, 0.0, 0.0, 100.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 2]);
    }

    #[test]
    fn collinear_run_collapses_to_its_ends() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, -1.0, 100.0),
            feed(2.0, 0.0, -2.0, 100.0),
            feed(3.0, 0.0, -3.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 3]);
    }

    #[test]
    fn sharp_corner_is_kept() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
            feed(2.0, 1.0, 0.0, 100.0),
            feed(2.0, 2.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 2, 4]);
    }

    #[test]
    fn feed_change_ends_a_run() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
            feed(3.0, 0.0, 0.0, 200.0),
            feed(4.0, 0.0, 0.0, 200.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 2, 4]);
    }

    #[test]
    fn rapid_splits_runs_and_is_kept() {
        let pts = [
            rapid(0.0, 0.0, 5.0),
            feed(0.0, 0.0, 0.0, 100.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
            rapid(2.0, 0.0, 5.0),
            rapid(5.0, 0.0, 5.0),
            feed(5.0, 0.0, 0.0, 100.0),
            feed(6.0, 0.0, 0.0, 100.0),
            feed(7.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 1, 3, 4, 5, 6, 8]);
    }

    #[test]
    fn zero_length_segment_measures_from_its_start() {
        // the run's ends coincide (den == 0): u = 0, the error is the distance from the start
        let out_and_back = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(0.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&out_and_back, 1.0, TOL), vec![0, 1, 2]);
        let standing = [
            rapid(0.0, 0.0, 0.0),
            feed(0.0, 0.0, 0.0, 100.0),
            feed(0.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&standing, 1.0, TOL), vec![0, 2]);
    }

    #[test]
    fn equal_errors_keep_the_earliest_point() {
        // points 1 and 2 are both exactly 1 off the chord; np.argmax takes 1, and then 2 is only 0.447 off
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 1.0, 0.0, 100.0),
            feed(2.0, 1.0, 0.0, 100.0),
            feed(3.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, 0.5), vec![0, 1, 3]);
    }

    #[test]
    fn near_tie_errors_keep_the_earlier_point() {
        // point 2 is 1e-15 further off the chord than point 1: an exact argmax would take 2, the TIE rule
        // (first point within TIE of the largest error) keeps 1, so an ULP of upstream noise picks the same point
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 1.0, 0.0, 100.0),
            feed(2.0, 1.0 + 1e-15, 0.0, 100.0),
            feed(3.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, 0.5), vec![0, 1, 3]);
    }

    #[test]
    fn tan_scales_the_sideways_tolerance() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.00015, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 1, 2]);
        assert_eq!(kept(&pts, 2.0, TOL), vec![0, 2]);
    }

    #[test]
    fn height_error_is_not_scaled() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, -0.00015, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 10.0, TOL), vec![0, 1, 2]);
    }

    #[test]
    fn nan_feed_never_joins_a_run() {
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 0.0, f64::NAN),
            feed(2.0, 0.0, 0.0, f64::NAN),
            feed(3.0, 0.0, 0.0, f64::NAN),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 1, 2, 3]);
    }

    #[test]
    fn invalid_tan_is_an_error() {
        let pts = [rapid(0.0, 0.0, 0.0)];
        for tan in [0.0, -0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let err = simplify_indices(&pts, tan, TOL).expect_err("invalid tan");
            assert!(matches!(err, SimplifyError::InvalidTan(_)));
            assert!(err.to_string().contains("tan must be finite"));
        }
    }

    #[test]
    fn nan_error_wins_over_an_earlier_bump_and_never_splits() {
        // point 1 is 5 off the chord, point 2's error is NaN: as np.argmax, the NaN wins and NaN > tol is false
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 5.0, 100.0),
            feed(2.0, f64::NAN, 0.0, 100.0),
            feed(3.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 3]);
    }

    #[test]
    fn infinite_coordinate_mid_run() {
        // (0, 3): point 2 is infinitely far off and splits; (0, 2): the chord is infinite, u = inf / inf = NaN
        let pts = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 1.0, 1.0, 100.0),
            feed(2.0, f64::INFINITY, 2.0, 100.0),
            feed(3.0, 3.0, 3.0, 100.0),
        ];
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 2, 3]);
    }

    #[test]
    fn tolerance_edge_values() {
        let straight = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 0.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
            feed(4.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&straight, 1.0, 0.0), vec![0, 3]);
        assert_eq!(kept(&straight, 1.0, -0.0), vec![0, 3]);
        assert_eq!(kept(&straight, 1.0, -1.0), vec![0, 1, 2, 3]);
        let bump = [
            rapid(0.0, 0.0, 0.0),
            feed(1.0, 0.0, 5.0, 100.0),
            feed(2.0, 0.0, 0.0, 100.0),
            feed(4.0, 0.0, 0.0, 100.0),
        ];
        assert_eq!(kept(&bump, 1.0, TOL), vec![0, 1, 2, 3]);
        assert_eq!(kept(&bump, 1.0, f64::NAN), vec![0, 3]);
        assert_eq!(kept(&bump, 1.0, f64::INFINITY), vec![0, 3]);
    }

    #[test]
    fn simplify_moves_matches_indices() {
        let moves = [
            rapid(0.0, 0.0, 5.0),
            feed(0.0, 0.0, 0.0, 100.0),
            feed(1.0, 0.0, -0.1, 100.0),
            feed(2.0, 0.0, -0.2, 100.0),
            feed(2.0, 1.0, -0.3, 100.0),
            feed(2.0, 2.0, -0.4, 50.0),
            rapid(2.0, 2.0, 5.0),
        ];
        let idx = kept(&moves, 0.5, TOL);
        let expected: Vec<Move> = idx.iter().map(|&k| moves[k]).collect();
        assert_eq!(simplify(&moves, 0.5, TOL).expect("valid tan"), expected);
        assert_eq!(idx, vec![0, 1, 3, 4, 5, 6]);
    }

    #[test]
    fn long_noisy_run_keeps_only_points_off_the_line() {
        // a straight line with one bump: only the bump's corners stay
        let mut pts = vec![rapid(0.0, 0.0, 0.0)];
        for k in 1..=20_i32 {
            let x = f64::from(k);
            let z = if k == 10 { -1.0 } else { 0.0 };
            pts.push(feed(x, 0.0, z, 100.0));
        }
        assert_eq!(kept(&pts, 1.0, TOL), vec![0, 9, 10, 11, 20]);
    }
}
