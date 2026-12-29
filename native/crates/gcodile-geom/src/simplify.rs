// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's BufferInputLineSimplifier (GEOS 3.14, https://libgeos.org),
// Copyright (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of
// gcodile (MIT), this file is under the LGPL 2.1: see ../LICENSE-LGPL-2.1.txt.

//! The port of GEOS's `BufferInputLineSimplifier` (GEOS 3.14, `src/operation/buffer/BufferInputLineSimplifier.cpp`):
//! before a ring or line is offset, GEOS deletes vertices that make a shallow concavity on the side being offset,
//! with a tolerance of |distance| / 100 (`OffsetCurveBuilder::SIMPLIFY_FACTOR`, so a factor of 0.01). A notch much
//! smaller than the distance then leaves no mark in the offset (a mitre on a tiny notch would reach `limit` x the
//! distance out). The logic is GEOS's, quirks included: the first two points are never deleted; a vertex goes only
//! when it turns toward the offset side, lies within the tolerance of the chord over it, and (`isShallowSampled`,
//! which GEOS calls with the middle point) lies within the tolerance of every segment from the window's first point
//! to every n-th input point up to the last, n = the window length / 10 (`NUM_PTS_TO_CHECK`), at least 1.

use gcodile_model::Point2;
use gcodile_model::numeric::Hypot;

/// GEOS's `OffsetCurveBuilder::SIMPLIFY_FACTOR`: the tolerance is the offset distance divided by this.
pub(crate) const SIMPLIFY_FACTOR: f64 = 100.0;
const NUM_PTS_TO_CHECK: usize = 10;

fn point_to_segment(p: Point2, a: Point2, b: Point2) -> f64 {
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len2 = dx * dx + dy * dy;
    if len2 <= 0.0 {
        return (p.x - a.x).hypot_exact(p.y - a.y);
    }
    let t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2;
    if t <= 0.0 {
        return (p.x - a.x).hypot_exact(p.y - a.y);
    }
    if t >= 1.0 {
        return (p.x - b.x).hypot_exact(p.y - b.y);
    }
    (p.x - a.x - t * dx).hypot_exact(p.y - a.y - t * dy)
}

/// `Orientation::index` as a sign: 1 counter-clockwise, -1 clockwise, 0 collinear. GEOS decides it exactly (double-
/// double); here it is plain f64. They can differ only for points within rounding of a straight line, where
/// deleting the middle one or not leaves the same geometry.
fn orientation(p0: Point2, p1: Point2, p2: Point2) -> i8 {
    let det = (p1.x - p0.x) * (p2.y - p0.y) - (p1.y - p0.y) * (p2.x - p0.x);
    if det > 0.0 {
        1
    } else if det < 0.0 {
        -1
    } else {
        0
    }
}

/// `line` simplified as GEOS's `BufferInputLineSimplifier::simplify(line, tol)`: a positive `tol` deletes shallow
/// counter-clockwise turns (the left side is offset), a negative one clockwise turns (the right side). A closed
/// ring is passed with its closing point repeated, as GEOS holds it.
pub(crate) fn simplify(line: &[Point2], tol: f64) -> Vec<Point2> {
    let tol_abs = tol.abs();
    let turn: i8 = if tol < 0.0 { -1 } else { 1 };
    let n = line.len();
    let mut deleted = vec![false; n];
    let next = |deleted: &[bool], i: usize| {
        let mut k = i + 1;
        while k < n && deleted[k] {
            k += 1;
        }
        k
    };
    let shallow = |p0: Point2, p1: Point2, p2: Point2| point_to_segment(p1, p0, p2) < tol_abs;
    let deletable = |i0: usize, i1: usize, i2: usize| {
        let (p0, p1, p2) = (line[i0], line[i1], line[i2]);
        if orientation(p0, p1, p2) != turn || !shallow(p0, p1, p2) {
            return false;
        }
        // isShallowSampled(p0, p1, i0, i2): GEOS passes the middle point where the signature names p2
        let inc = ((i2 - i0) / NUM_PTS_TO_CHECK).max(1);
        (i0..i2).step_by(inc).all(|i| shallow(p0, p1, line[i]))
    };
    loop {
        let mut changed = false;
        let mut index = 1;
        let mut mid = next(&deleted, index);
        let mut last = next(&deleted, mid);
        while last < n {
            if deletable(index, mid, last) {
                deleted[mid] = true;
                changed = true;
                index = last;
            } else {
                index = mid;
            }
            mid = next(&deleted, index);
            last = next(&deleted, mid);
        }
        if !changed {
            break;
        }
    }
    line.iter()
        .zip(&deleted)
        .filter(|(_, d)| !**d)
        .map(|(p, _)| *p)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pts(v: &[(f64, f64)]) -> Vec<Point2> {
        v.iter().map(|&(x, y)| Point2::new(x, y)).collect()
    }

    #[test]
    fn deletes_only_shallow_turns_on_the_offset_side() {
        // a dent of 0.001 into a straight edge, pointing left of the direction of travel (a clockwise turn at the
        // dent), close to the previous point as GEOS's sampling asks
        let line = pts(&[
            (0.0, 0.0),
            (1.0, 0.0),
            (1.002, 0.001),
            (1.004, 0.0),
            (3.0, 0.0),
        ]);
        assert_eq!(simplify(&line, -0.01).len(), 4); // right side offset: the clockwise turn goes
        assert!(simplify(&line, 0.01).contains(&line[2])); // left side offset: it stays
        assert_eq!(simplify(&line, -0.0005), line); // deeper than the tolerance: it stays
        // the first two points never go
        let start = pts(&[(0.0, 0.0), (0.001, 0.0005), (0.002, 0.0), (3.0, 0.0)]);
        assert_eq!(simplify(&start, -0.01), start);
    }
}
