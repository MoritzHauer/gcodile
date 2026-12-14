//! Path helpers shared by the operations (`gcodile/ops.py`'s `_densify` and `_simplify`), and the numpy
//! arithmetic they rest on, in numpy's floating-point order.

use gcodile_model::{Move, Point2};

/// The depth levels of an operation as positive depths below the stock top: `depth` spread evenly over passes of at
/// most `stepdown` (`ceil(depth / stepdown - 1e-9)` of them, no thin last pass), as every Python `generate` computes
/// them. `label` names the operation in the refusal of a stepdown that gives no number of passes.
pub(crate) fn depth_levels(
    label: &str,
    depth: f64,
    stepdown: f64,
) -> Result<Vec<f64>, crate::OpsError> {
    let passes = (depth / stepdown - 1e-9).ceil();
    if passes.is_nan() || passes.is_infinite() {
        return Err(crate::OpsError::Input(format!(
            "{label}: depth {depth} and stepdown {stepdown} give no number of passes"
        )));
    }
    let n_passes = if passes > 0.0 { passes as usize } else { 0 };
    Ok((0..n_passes)
        .map(|i| depth * (i + 1) as f64 / n_passes as f64)
        .collect())
}

/// Python's `x or default` on an optional number: unset and zero both take the default.
pub(crate) fn or_preset(v: Option<f64>, preset: f64) -> f64 {
    v.filter(|&x| x != 0.0).unwrap_or(preset)
}

/// The shoelace area of a ring: positive when it runs counter-clockwise.
pub(crate) fn signed_area(points: &[Point2]) -> f64 {
    let n = points.len();
    let mut sum = 0.0;
    for i in 0..n {
        let (a, b) = (points[i], points[(i + 1) % n]);
        sum += a.x * b.y - b.x * a.y;
    }
    0.5 * sum
}

/// `np.linalg.norm` of a 2-vector: `sqrt(dx*dx + dy*dy)`, not `hypot` (the rounding differs).
pub(crate) fn norm(dx: f64, dy: f64) -> f64 {
    (dx * dx + dy * dy).sqrt()
}

/// numpy's pairwise summation of a contiguous float64 array (`np.sum`, `DOUBLE_pairwise_sum`).
pub(crate) fn pairwise_sum(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut res = 0.0;
        for &v in a {
            res += v;
        }
        res
    } else if n <= 128 {
        let mut r = [0.0; 8];
        r.copy_from_slice(&a[..8]);
        let full = n - n % 8;
        let mut i = 8;
        while i < full {
            for (j, rj) in r.iter_mut().enumerate() {
                *rj += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for &v in &a[full..] {
            res += v;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise_sum(&a[..n2]) + pairwise_sum(&a[n2..])
    }
}

/// `np.remainder(a, b)` for floats (`npy_divmod`): the sign of `b`, and a zero remainder signed like `b`.
pub(crate) fn remainder(a: f64, b: f64) -> f64 {
    let m = a % b;
    if b == 0.0 {
        return m;
    }
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) { m + b } else { m }
    } else {
        0.0_f64.copysign(b)
    }
}

/// `np.searchsorted(a, key, side="right")`: numpy's binary search, also on an array that is not quite sorted.
pub(crate) fn searchsorted_right(a: &[f64], key: f64) -> usize {
    let (mut lo, mut hi) = (0, a.len());
    while lo < hi {
        let mid = lo + ((hi - lo) >> 1);
        if key < a[mid] {
            hi = mid;
        } else {
            lo = mid + 1;
        }
    }
    lo
}

/// `_densify`: each edge of the closed ring cut into equal steps of at most `max_step` mm, the start point of each
/// step kept (the ring stays implicitly closed).
pub(crate) fn densify(pts: &[Point2], max_step: f64) -> Vec<Point2> {
    let n = pts.len();
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let a = pts[i];
        let b = pts[(i + 1) % n];
        let (dx, dy) = (b.x - a.x, b.y - a.y);
        // np.ceil of a float, then int(); a NaN or huge step count is clamped, never a panic
        let steps = (norm(dx, dy) / max_step).ceil();
        let steps = if steps.is_finite() && steps >= 1.0 {
            steps.min(1e9) as usize
        } else {
            1
        };
        let nf = steps as f64;
        for k in 0..steps {
            let kf = k as f64;
            // numpy: a + (b - a) * k / n, evaluated left to right
            out.push(Point2::new(a.x + dx * kf / nf, a.y + dy * kf / nf));
        }
    }
    out
}

/// `_simplify`: drop feed moves that lie on a straight line between their neighbours (`tol` mm off the line,
/// and not turning back), when all three share one feed.
///
/// The lengths are `sqrt` of the sum of squares where Python calls `math.hypot`, which rounds differently in the
/// last place; that only matters for a point exactly on the `tol` boundary.
pub(crate) fn simplify(moves: &[Move], tol: f64) -> Vec<Move> {
    let mut out: Vec<Move> = moves.iter().take(2).copied().collect();
    for &m in moves.iter().skip(2) {
        let a = out[out.len() - 2];
        let b = out[out.len() - 1];
        if !(a.is_rapid() || b.is_rapid() || m.is_rapid()) && a.feed == b.feed && b.feed == m.feed {
            let (ux, uy, uz) = (b.x - a.x, b.y - a.y, b.z - a.z);
            let (vx, vy, vz) = (m.x - a.x, m.y - a.y, m.z - a.z);
            let (cx, cy, cz) = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx);
            let cross = (cx * cx + cy * cy + cz * cz).sqrt();
            let ahead = ux * (m.x - b.x) + uy * (m.y - b.y) + uz * (m.z - b.z);
            if cross <= tol * (vx * vx + vy * vy + vz * vz).sqrt() && ahead >= 0.0 {
                let last = out.len() - 1;
                out[last] = m;
                continue;
            }
        }
        out.push(m);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numpy_helpers() {
        assert_eq!(remainder(-1.0, 10.0), 9.0);
        assert_eq!(remainder(11.0, 10.0), 1.0);
        assert!(remainder(10.0, 10.0).is_sign_positive());
        assert_eq!(searchsorted_right(&[0.0, 1.0, 1.0, 2.0], 1.0), 3);
        assert_eq!(searchsorted_right(&[0.0, 1.0, 2.0], -1.0), 0);
        assert_eq!(searchsorted_right(&[0.0, 1.0, 2.0], 5.0), 3);
        assert!((pairwise_sum(&[0.1; 300]) - 30.0).abs() < 1e-9);
    }

    #[test]
    fn densify_keeps_each_start_point() {
        let sq = [
            Point2::new(0.0, 0.0),
            Point2::new(1.0, 0.0),
            Point2::new(1.0, 1.0),
        ];
        let d = densify(&sq, 0.5);
        // 1 mm -> 2 steps, 1 mm -> 2 steps, sqrt(2) mm -> 3 steps
        assert_eq!(d.len(), 7);
        assert_eq!(d[1], Point2::new(0.5, 0.0));
        assert_eq!(d[4], Point2::new(1.0, 1.0));
    }

    #[test]
    fn simplify_drops_collinear_feed_moves_only() {
        let mv = |x: f64, feed: Option<f64>| Move {
            x,
            y: 0.0,
            z: 0.0,
            feed,
        };
        let moves = [
            mv(0.0, None),
            mv(0.0, Some(100.0)),
            mv(1.0, Some(100.0)),
            mv(2.0, Some(100.0)),
            mv(3.0, Some(200.0)),
            mv(1.0, Some(200.0)),
        ];
        let s = simplify(&moves, 1e-3);
        let xs: Vec<f64> = s.iter().map(|m| m.x).collect();
        assert_eq!(xs, [0.0, 0.0, 2.0, 3.0, 1.0]);
    }
}
