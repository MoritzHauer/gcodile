//! The optional arc fit (ADR 0005, ADR 0013): runs of short cutting moves that lie on an arc, written as G2/G3 with
//! I J centres. A port of `fit_arcs` and `_arc_through` in `gcodile/post.py`, with the same constants and the same
//! greedy search (doubling, then halving between the last fit and the first miss).
//!
//! The numpy reductions are reproduced in their order of operations (`np.sum`'s pairwise summation, `np.cumsum`,
//! `np.remainder`, the dot product of `@`), so that on the reference platform the fit usually decides as the
//! Python one does; ADR 0013 gates arcs-on output on the path and the verdict, not on the bytes, since `hypot` and
//! `atan2` may differ by an ULP between numpy's and Rust's math libraries.

use std::f64::consts::PI;

use gcodile_model::Move;
use gcodile_model::numeric::Hypot;

/// mm: an arc stays this close to the moves it replaces (Grbl's own `$12` default).
pub const ARC_TOL: f64 = 0.002;
/// One arc turns at most a quarter circle.
pub const ARC_MAX_SWEEP: f64 = PI / 2.0;
/// An arc replaces at least this many moves.
pub const ARC_MIN_MOVES: usize = 3;
/// mm: flatter runs stay lines.
pub const ARC_MAX_R: f64 = 1000.0;
/// mm: start and end radius as written may differ this much (Grbl refuses more than 0.005).
pub const ARC_RADIUS_MISMATCH: f64 = 0.002;
/// mm between start and end as written: one that ends where it starts is a full circle.
pub const ARC_MIN_CHORD: f64 = 0.01;

/// A G2/G3 that replaces `moves[first..first + len]` (cutting moves at one feed): it ends where the last of them
/// ends, around the centre (`cx`, `cy`), clockwise or not, with Z linear along it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FitArc {
    /// Index of the first move it replaces.
    pub first: usize,
    /// How many moves it replaces, at least [`ARC_MIN_MOVES`].
    pub len: usize,
    pub cx: f64,
    pub cy: f64,
    pub clockwise: bool,
}

impl FitArc {
    /// The moves it replaces, out of the slice it was fitted on.
    #[must_use]
    pub fn moves<'a>(&self, moves: &'a [Move]) -> &'a [Move] {
        &moves[self.first..self.first + self.len]
    }
}

/// One item of [`fit_arcs`]'s result: a move kept as a line (its index), or an arc.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Fitted {
    Line(usize),
    Arc(FitArc),
}

/// `np.sum` of a contiguous float64 array: numpy's pairwise sum (8 accumulators in blocks of up to 128, halves
/// above that, rounded down to a multiple of 8). numpy adds it to the identity 0, which changes no nonzero sum.
fn np_sum(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut res = -0.0;
        for v in a {
            res += v;
        }
        res
    } else if n <= 128 {
        let mut r = [a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]];
        let mut i = 8;
        while i < n - n % 8 {
            for (k, acc) in r.iter_mut().enumerate() {
                *acc += a[i + k];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for v in &a[i..] {
            res += v;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        np_sum(&a[..n2]) + np_sum(&a[n2..])
    }
}

/// `np.max`: NaN as soon as any value is NaN.
fn np_max(values: impl Iterator<Item = f64>) -> f64 {
    let mut out = f64::NEG_INFINITY;
    for v in values {
        if v.is_nan() {
            return v;
        }
        if v > out {
            out = v;
        }
    }
    out
}

/// `np.remainder(a, b)` for float64: the sign of `b`, as Python's `%`.
fn np_remainder(a: f64, b: f64) -> f64 {
    let m = a % b;
    if m == 0.0 {
        0.0_f64.copysign(b)
    } else if (b < 0.0) != (m < 0.0) {
        m + b
    } else {
        m
    }
}

/// `v @ v` of a 2-vector as numpy computes it through BLAS `ddot` (a fused multiply-add in its tail loop on the
/// x86_64 kernels).
fn dot2(v: [f64; 2]) -> f64 {
    v[1].mul_add(v[1], v[0] * v[0])
}

/// The arc that follows the polyline `pts` (k + 1 points, x y z) within `tol`, or None: every point lies within
/// the tolerance of the circle through the first, middle and last point, every move's chord bulges from it by
/// little enough that the two add up to at most `tol`, the points turn one way round the centre by at most
/// [`ARC_MAX_SWEEP`], and Z changes linearly with the angle (within `tol`). Returns (centre x, centre y, clockwise).
#[must_use]
pub fn arc_through(pts: &[[f64; 3]], tol: f64) -> Option<(f64, f64, bool)> {
    let n = pts.len();
    if n < 2 {
        return None;
    }
    let (a, m, b) = (pts[0], pts[n / 2], pts[n - 1]);
    // the circle through the first, middle and last point
    let ab = [b[0] - a[0], b[1] - a[1]];
    let am = [m[0] - a[0], m[1] - a[1]];
    let den = 2.0 * (ab[0] * am[1] - ab[1] * am[0]);
    if den.abs() < 1e-12 {
        return None;
    }
    let (sb, sm) = (dot2(ab), dot2(am));
    let cx = a[0] + (am[1] * sb - ab[1] * sm) / den;
    let cy = a[1] + (ab[0] * sm - am[0] * sb) / den;
    let dist: Vec<f64> = pts
        .iter()
        .map(|p| (p[0] - cx).hypot_exact(p[1] - cy))
        .collect();
    let r = dist[0];
    if r > ARC_MAX_R {
        return None;
    }
    let radial = np_max(dist.iter().map(|d| (d - r).abs()));
    if radial > tol {
        return None;
    }
    // the middle point lies right of the chord on an arc that turns left
    let clockwise = den > 0.0;
    let mut turn: Vec<f64> = Vec::with_capacity(n - 1);
    let mut prev = (pts[0][1] - cy).atan2(pts[0][0] - cx);
    for p in &pts[1..] {
        let ang = (p[1] - cy).atan2(p[0] - cx);
        let step = np_remainder(ang - prev + PI, 2.0 * PI) - PI;
        turn.push(if clockwise { -step } else { step });
        prev = ang;
    }
    if turn.iter().any(|t| *t <= 1e-9) {
        return None;
    }
    let total = np_sum(&turn);
    if total > ARC_MAX_SWEEP {
        return None;
    }
    let bulge = np_max(pts.windows(2).map(|w| {
        let half = (w[1][0] - w[0][0]).hypot_exact(w[1][1] - w[0][1]) / 2.0;
        let sq = r * r - half * half;
        // np.maximum(sq, 0.0) keeps a NaN
        r - (if sq >= 0.0 || sq.is_nan() { sq } else { 0.0 }).sqrt()
    }));
    if radial + bulge > tol {
        return None;
    }
    let (z0, dz) = (pts[0][2], pts[n - 1][2] - pts[0][2]);
    // np.concatenate([[0.0], np.cumsum(turn)]) / total
    let mut cum = 0.0;
    let mut along = Vec::with_capacity(n);
    along.push(0.0);
    for t in &turn {
        cum += t;
        along.push(cum / total);
    }
    let z_off = np_max(
        along
            .iter()
            .zip(pts)
            .map(|(s, p)| (z0 + dz * s - p[2]).abs()),
    );
    if z_off > tol {
        return None;
    }
    Some((cx, cy, clockwise))
}

/// `moves` with runs of at least [`ARC_MIN_MOVES`] cutting moves at one feed that lie on an arc
/// ([`arc_through`]) replaced by that arc. `start` = where the tool is before the first move (None: unknown).
#[must_use]
pub fn fit_arcs(start: Option<&Move>, moves: &[Move], tol: f64) -> Vec<Fitted> {
    let off = usize::from(start.is_some());
    let mut pts: Vec<[f64; 3]> = Vec::with_capacity(moves.len() + off);
    pts.extend(start.map(|s| [s.x, s.y, s.z]));
    pts.extend(moves.iter().map(|m| [m.x, m.y, m.z]));
    // moves[i..run[i]] all cut at the feed of moves[i]
    let mut run: Vec<usize> = (1..=moves.len()).collect();
    for k in (0..moves.len().saturating_sub(1)).rev() {
        if moves[k].feed.is_some() && moves[k + 1].feed == moves[k].feed {
            run[k] = run[k + 1];
        }
    }
    let mut out = Vec::new();
    let mut i = 0;
    while i < moves.len() {
        // an arc needs cutting moves at one feed and a known point before moves[i]
        let j = run[i];
        let fits = |n: usize| arc_through(&pts[i + off - 1..i + off + n], tol);
        let first = if moves[i].feed.is_none() || i + off == 0 || j - i < ARC_MIN_MOVES {
            None
        } else {
            fits(ARC_MIN_MOVES)
        };
        let Some(mut best) = first else {
            out.push(Fitted::Line(i));
            i += 1;
            continue;
        };
        // grow the run while it fits: doubling, then halving the step between the last fit and the first miss
        let mut good = ARC_MIN_MOVES;
        let mut bad: Option<usize> = None;
        while bad.is_none() {
            let n = (2 * good).min(j - i);
            if n == good {
                break;
            }
            match fits(n) {
                None => bad = Some(n),
                Some(got) => (good, best) = (n, got),
            }
        }
        while let Some(b) = bad {
            if b - good <= 1 {
                break;
            }
            let n = (good + b) / 2;
            match fits(n) {
                None => bad = Some(n),
                Some(got) => (good, best) = (n, got),
            }
        }
        out.push(Fitted::Arc(FitArc {
            first: i,
            len: good,
            cx: best.0,
            cy: best.1,
            clockwise: best.2,
        }));
        i += good;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numpy_helpers() {
        assert_eq!(np_remainder(-1.0, 3.0), 2.0);
        assert_eq!(np_remainder(4.0, 3.0), 1.0);
        assert!(np_remainder(3.0, 3.0).is_sign_positive());
        let v: Vec<f64> = (1..=200).map(f64::from).collect();
        assert_eq!(np_sum(&v), 20100.0);
        assert!(np_max([1.0, f64::NAN, 3.0].into_iter()).is_nan());
    }

    #[test]
    fn a_quarter_circle_of_moves_is_one_arc() {
        // 15 moves on a circle of radius 10 around (0, 0), from (10, 0) counter-clockwise by 22.5 degrees
        let pts: Vec<Move> = (0..=15)
            .map(|k| {
                let a = f64::from(k) * PI / 120.0;
                Move {
                    x: 10.0 * a.cos(),
                    y: 10.0 * a.sin(),
                    z: -1.0,
                    feed: Some(500.0),
                }
            })
            .collect();
        let fitted = fit_arcs(Some(&pts[0]), &pts[1..], ARC_TOL);
        assert_eq!(fitted.len(), 1, "{fitted:?}");
        let Fitted::Arc(arc) = fitted[0] else {
            panic!("not an arc: {fitted:?}")
        };
        assert_eq!((arc.first, arc.len, arc.clockwise), (0, 15, false));
        assert!(arc.cx.abs() < 1e-9 && arc.cy.abs() < 1e-9);
        // without a known start the first move stays a line
        assert_eq!(fit_arcs(None, &pts[1..], ARC_TOL)[0], Fitted::Line(0));
    }
}
