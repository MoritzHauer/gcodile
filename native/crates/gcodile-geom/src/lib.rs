//! Planar geometry primitives for the Rust engine: offset (buffer), booleans, the `buffer(0)` repair, area and
//! Hausdorff distance, the pure-Rust counterpart of what the Python engine gets from shapely / GEOS (ADR 0016).
//!
//! A core crate (ADR 0014): no I/O, no threads, no clock. Its public API speaks only `gcodile-model` types
//! ([`Region`], [`PathSet`]); the overlay engine, i_overlay, stays inside it, so the backend can be swapped behind
//! this one crate (ADR 0016).
//!
//! The results follow GEOS's semantics where the Python engine depends on them (`tests/test_geos_entry.py`,
//! `docs/architecture/target/geometry-and-tolerances.md`), within ADR 0016's diagnostic bound and never vertex for
//! vertex:
//! - every ring is oriented by its signed area before anything else, as GEOS's buffer does, and the area kept is the
//!   one with positive winding against that orientation. So [`repair`] keeps one lobe of a bow-tie (the one the ring
//!   runs round in the direction of its signed area; clockwise when that is zero), not both as an even-odd or
//!   non-zero fill would;
//! - round joins and caps are inscribed chords, a quarter circle in `quad_segs` segments ([`ArcSteps`]);
//! - a mitre longer than `limit` x the distance is cut off square to the corner's bisector at that distance;
//! - before an offset, shallow concavities on the offset side within |distance| / 100 are deleted, as GEOS's
//!   `BufferInputLineSimplifier` deletes them.
//!
//! The exceptions are the ports of GEOS code under `src/geos/` (LGPL 2.1, unlike the rest of the crate), which give
//! GEOS 3.14's results to the bit: [`topology_preserving_simplify`] (`TopologyPreservingSimplifier`),
//! [`interior_point`] (`InteriorPointArea`), [`maximum_inscribed_circle`] (`MaximumInscribedCircle`), and the
//! predicates [`is_valid`] (`IsValidOp`), [`contains_point`], [`distance_to_boundary`], [`ring_distance`] and [`covers`] (decided on GEOS's primitives, not ported).
//!
//! Slice scope (phase 5a, first slice): only these primitives. The medial graph and its Voronoi backend,
//! boostvoronoi, stay in `gcodile-vcarve` for now and move here in a later slice.

mod geos;
mod offset;
mod overlay;
mod simplify;

use core::fmt;

use gcodile_model::numeric::Hypot;
use gcodile_model::{PathSet, Point2, Polygon2D, Region, Ring2D};

pub use geos::{
    contains_point, covers, distance_to_boundary, interior_point, is_valid,
    maximum_inscribed_circle, ring_distance, topology_preserving_simplify,
};
pub use offset::{ArcSteps, BufferStyle, Cap, Join, buffer, buffer_paths};
pub use overlay::{difference, intersection, repair, union};

/// Errors of the geometry operations.
#[derive(Debug, Clone, PartialEq)]
pub enum GeomError {
    /// A coordinate or a distance is NaN or infinite.
    NonFinite,
    /// A style parameter is out of range; the message says which.
    Style(String),
}

impl fmt::Display for GeomError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NonFinite => f.write_str("geometry: a coordinate or distance is not finite"),
            Self::Style(msg) => write!(f, "geometry: {msg}"),
        }
    }
}

impl std::error::Error for GeomError {}

/// The signed area of a ring (shoelace): positive when it runs counter-clockwise.
fn signed_area(points: &[Point2]) -> f64 {
    let n = points.len();
    if n < 3 {
        return 0.0;
    }
    let mut sum = 0.0;
    for i in 0..n {
        let a = points[i];
        let b = points[(i + 1) % n];
        sum += a.x * b.y - b.x * a.y;
    }
    0.5 * sum
}

/// The area of a region in mm²: each polygon's outer ring less its holes. Meant for valid regions (the output of
/// this crate's operations); on an invalid one it is the area the rings enclose, not the area a repair would keep.
#[must_use]
pub fn area(region: &Region) -> f64 {
    region
        .polygons
        .iter()
        .map(|p| {
            signed_area(&p.outer.points).abs()
                - p.holes
                    .iter()
                    .map(|h| signed_area(&h.points).abs())
                    .sum::<f64>()
        })
        .sum()
}

fn rings(region: &Region) -> impl Iterator<Item = &Ring2D> {
    region
        .polygons
        .iter()
        .flat_map(|p: &Polygon2D| core::iter::once(&p.outer).chain(&p.holes))
}

fn segment_distance(p: Point2, a: Point2, b: Point2) -> f64 {
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len2 = dx * dx + dy * dy;
    let t = if len2 > 0.0 {
        (((p.x - a.x) * dx + (p.y - a.y) * dy) / len2).clamp(0.0, 1.0)
    } else {
        0.0
    };
    (p.x - a.x - t * dx).hypot_exact(p.y - a.y - t * dy)
}

/// The distance from `p` to the nearest ring of `region` (its boundary, not its interior).
fn boundary_distance(p: Point2, region: &Region) -> f64 {
    let mut best = f64::INFINITY;
    for ring in rings(region) {
        let pts = &ring.points;
        for i in 0..pts.len() {
            best = best.min(segment_distance(p, pts[i], pts[(i + 1) % pts.len()]));
        }
    }
    best
}

fn directed_hausdorff(a: &Region, b: &Region) -> f64 {
    rings(a)
        .flat_map(|r| r.points.iter())
        .map(|&p| boundary_distance(p, b))
        .fold(0.0, f64::max)
}

/// The discrete Hausdorff distance between two regions, as GEOS's `hausdorff_distance` measures it: the largest
/// distance from a vertex of either region to the other region's boundary. 0 when both are empty, infinite when
/// only one is. Meant for tests and gates (ADR 0016's diagnostic bound), not for toolpaths.
#[must_use]
pub fn hausdorff_distance(a: &Region, b: &Region) -> f64 {
    let empty_a = rings(a).all(|r| r.points.is_empty());
    let empty_b = rings(b).all(|r| r.points.is_empty());
    match (empty_a, empty_b) {
        (true, true) => 0.0,
        (true, false) | (false, true) => f64::INFINITY,
        (false, false) => directed_hausdorff(a, b).max(directed_hausdorff(b, a)),
    }
}

fn paths_finite(paths: &PathSet) -> bool {
    paths
        .lines
        .iter()
        .flatten()
        .all(|p| p.x.is_finite() && p.y.is_finite())
}

fn region_finite(region: &Region) -> bool {
    rings(region)
        .flat_map(|r| r.points.iter())
        .all(|p| p.x.is_finite() && p.y.is_finite())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn square(x0: f64, y0: f64, s: f64) -> Polygon2D {
        Polygon2D {
            outer: Ring2D {
                points: vec![
                    Point2::new(x0, y0),
                    Point2::new(x0 + s, y0),
                    Point2::new(x0 + s, y0 + s),
                    Point2::new(x0, y0 + s),
                ],
            },
            holes: vec![],
        }
    }

    #[test]
    fn area_and_hausdorff_of_squares() {
        let a = Region {
            polygons: vec![square(0.0, 0.0, 10.0)],
        };
        let b = Region {
            polygons: vec![square(0.0, 0.0, 11.0)],
        };
        assert!((area(&a) - 100.0).abs() < 1e-12);
        assert!((hausdorff_distance(&a, &b) - 2f64.sqrt()).abs() < 1e-12);
        assert_eq!(hausdorff_distance(&a, &a), 0.0);
        let empty = Region { polygons: vec![] };
        assert_eq!(hausdorff_distance(&empty, &empty), 0.0);
        assert!(hausdorff_distance(&a, &empty).is_infinite());
    }
}
