//! The canonical order of an area's parts and rings, the native twin of `gcodile/vcarve.py:canonical` and of
//! `gcodile/ops.py`'s left-top rule (`_left_top`, `_cmp_left_top`), so the order GEOS (or `gcodile-geom`) gives
//! rings in never reaches the toolpath (ADR 0016).

use core::cmp::Ordering;

use gcodile_model::{Point2, Polygon2D, Region, Ring2D};

/// mm: distances and coordinates this close count as equal in the canonical order (`gcodile/ops.py:TIE`, the same
/// as `gcodile-ops`' `TIE`).
pub const TIE: f64 = 1e-9;

/// `_left_top`: the index of the left-most point, the top-most of those within [`TIE`] of it; of points within
/// `TIE` of that one in y as well, the first. 0 for no points.
pub(crate) fn left_top(pts: &[[f64; 2]]) -> usize {
    let min_x = pts.iter().map(|p| p[0]).fold(f64::INFINITY, f64::min);
    let near = |p: &[f64; 2]| p[0] <= min_x + TIE;
    let max_y = pts
        .iter()
        .filter(|p| near(p))
        .map(|p| p[1])
        .fold(f64::NEG_INFINITY, f64::max);
    pts.iter()
        .position(|p| near(p) && p[1] >= max_y - TIE)
        .unwrap_or(0)
}

/// `_cmp_left_top`: left-most first, then top-most first; within [`TIE`] two points are equal.
fn cmp_left_top(a: [f64; 2], b: [f64; 2]) -> Ordering {
    if (a[0] - b[0]).abs() > TIE {
        return if a[0] < b[0] {
            Ordering::Less
        } else {
            Ordering::Greater
        };
    }
    if (a[1] - b[1]).abs() > TIE {
        return if a[1] > b[1] {
            Ordering::Less
        } else {
            Ordering::Greater
        };
    }
    Ordering::Equal
}

/// A ring clockwise (or counter-clockwise), closed, from its left-top point. The ring may come closed or open.
fn ring(r: &Ring2D, clockwise: bool) -> Vec<[f64; 2]> {
    let mut pts: Vec<[f64; 2]> = r.points.iter().map(|p| [p.x, p.y]).collect();
    if pts.len() > 1 && pts[0] == pts[pts.len() - 1] {
        pts.pop();
    }
    if pts.is_empty() {
        return pts;
    }
    // the shoelace sum's sign: positive counter-clockwise
    let n = pts.len();
    let area: f64 = (0..n)
        .map(|k| {
            let (p, q) = (pts[k], pts[(k + 1) % n]);
            p[0] * q[1] - q[0] * p[1]
        })
        .sum();
    if (area > 0.0) == clockwise {
        pts.reverse();
    }
    let k = left_top(&pts);
    let mut out = Vec::with_capacity(n + 1);
    out.extend_from_slice(&pts[k..]);
    out.extend_from_slice(&pts[..=k]);
    out
}

/// A ring's points.
type Pts = Vec<[f64; 2]>;

fn ring2d(pts: Pts) -> Ring2D {
    Ring2D {
        points: pts.into_iter().map(|[x, y]| Point2::new(x, y)).collect(),
    }
}

/// `region`'s parts and rings in an order of the geometry alone, as `gcodile/vcarve.py:canonical`: every outline
/// clockwise and every hole counter-clockwise, each ring closed and from its left-top point, the parts by their
/// outline's left-top point and each part's holes by theirs (values within [`TIE`] equal; ties keep the given
/// order, a stable sort as Python's).
#[must_use]
pub fn canonical(region: &Region) -> Region {
    let start = |r: &[[f64; 2]]| r.first().copied().unwrap_or([f64::NAN, f64::NAN]);
    let mut parts: Vec<(Pts, Vec<Pts>)> = region
        .polygons
        .iter()
        .map(|p| {
            let mut holes: Vec<Pts> = p.holes.iter().map(|h| ring(h, false)).collect();
            holes.sort_by(|a, b| cmp_left_top(start(a), start(b)));
            (ring(&p.outer, true), holes)
        })
        .collect();
    parts.sort_by(|a, b| cmp_left_top(start(&a.0), start(&b.0)));
    Region {
        polygons: parts
            .into_iter()
            .map(|(outer, holes)| Polygon2D {
                outer: ring2d(outer),
                holes: holes.into_iter().map(ring2d).collect(),
            })
            .collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn region(rings: &[&[[f64; 2]]]) -> Region {
        Region {
            polygons: vec![Polygon2D {
                outer: ring2d(rings[0].to_vec()),
                holes: rings[1..].iter().map(|r| ring2d(r.to_vec())).collect(),
            }],
        }
    }

    fn pts(r: &Ring2D) -> Vec<[f64; 2]> {
        r.points.iter().map(|p| [p.x, p.y]).collect()
    }

    #[test]
    fn outline_clockwise_hole_counter_clockwise_from_the_left_top() {
        let outer: &[[f64; 2]] = &[[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0], [0.0, 0.0]];
        let hole: &[[f64; 2]] = &[[1.0, 1.0], [1.0, 2.0], [2.0, 2.0], [2.0, 1.0]];
        let c = canonical(&region(&[outer, hole]));
        assert_eq!(
            pts(&c.polygons[0].outer),
            vec![[0.0, 4.0], [4.0, 4.0], [4.0, 0.0], [0.0, 0.0], [0.0, 4.0]]
        );
        assert_eq!(
            pts(&c.polygons[0].holes[0]),
            vec![[1.0, 2.0], [1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0]]
        );
    }

    #[test]
    fn parts_left_top_first() {
        let a = region(&[&[[5.0, 0.0], [6.0, 0.0], [6.0, 1.0]]]);
        let b = region(&[&[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]]);
        let both = Region {
            polygons: [a.polygons, b.polygons].concat(),
        };
        let c = canonical(&both);
        assert_eq!(c.polygons[0].outer.points[0], Point2::new(0.0, 0.0));
        assert_eq!(c.polygons[1].outer.points[0], Point2::new(5.0, 0.0));
    }

    #[test]
    fn left_top_takes_the_first_of_near_ties() {
        let p = [[1.0, 0.0], [0.0, 1.0], [0.5e-9, 1.0 + 0.5e-9], [0.0, 1.0]];
        assert_eq!(left_top(&p), 1);
    }
}
