//! Booleans and the `buffer(0)` repair through i_overlay. Nothing of i_overlay leaves this module: regions go in
//! as plain contours and come back as [`Region`]s.

use gcodile_model::{Point2, Polygon2D, Region, Ring2D};
use i_overlay::core::fill_rule::FillRule;
use i_overlay::core::overlay_rule::OverlayRule;
use i_overlay::core::solver::Solver;
use i_overlay::float::overlay::{FloatOverlay, OverlayOptions};

use crate::{GeomError, region_finite, signed_area};

/// A closed contour as i_overlay takes it (closed implicitly).
pub(crate) type Contour = Vec<[f64; 2]>;

/// The ring's points without consecutive duplicates (the closing point included).
pub(crate) fn distinct(points: &[Point2]) -> Vec<Point2> {
    let mut out: Vec<Point2> = Vec::with_capacity(points.len());
    for &p in points {
        if out.last() != Some(&p) {
            out.push(p);
        }
    }
    while out.len() > 1 && out.first() == out.last() {
        out.pop();
    }
    out
}

/// A ring oriented as GEOS's buffer orients it: by its signed area, a zero area counting as clockwise. Outer
/// rings come back counter-clockwise, holes clockwise.
pub(crate) fn oriented(points: &[Point2], hole: bool) -> Vec<Point2> {
    let mut pts = distinct(points);
    let ccw = signed_area(&pts) > 0.0;
    if ccw == hole {
        pts.reverse();
    }
    pts
}

/// Every ring of `region`, oriented (outer rings counter-clockwise, holes clockwise).
pub(crate) fn oriented_rings(region: &Region) -> Vec<Vec<Point2>> {
    let mut out = Vec::new();
    for poly in &region.polygons {
        out.push(oriented(&poly.outer.points, false));
        out.extend(poly.holes.iter().map(|h| oriented(&h.points, true)));
    }
    out
}

pub(crate) fn contour(points: &[Point2]) -> Contour {
    points.iter().map(|p| [p.x, p.y]).collect()
}

fn contours(region: &Region) -> Vec<Contour> {
    oriented_rings(region)
        .iter()
        .filter(|r| r.len() >= 3)
        .map(|r| contour(r))
        .collect()
}

fn options() -> OverlayOptions<f64, i64> {
    // OGC-valid output, as GEOS gives: a hole that touches its outer ring at a point stays a hole
    OverlayOptions::ogc()
}

fn to_region(shapes: Vec<Vec<Contour>>) -> Region {
    let ring = |c: Contour| Ring2D {
        points: c.into_iter().map(Point2::from).collect(),
    };
    Region {
        polygons: shapes
            .into_iter()
            .filter(|s| !s.is_empty())
            .map(|s| {
                let mut it = s.into_iter();
                let outer = it.next().map(ring).unwrap_or(Ring2D { points: vec![] });
                Polygon2D {
                    outer,
                    holes: it.map(ring).collect(),
                }
            })
            .collect(),
    }
}

/// The area of `contours` with positive winding (counter-clockwise counts +1), as one valid region.
pub(crate) fn positive_fill(contours: &[Contour]) -> Region {
    if contours.iter().all(|c| c.len() < 3) {
        return Region { polygons: vec![] };
    }
    let shapes =
        FloatOverlay::<[f64; 2], i64>::from_subj_custom(contours, options(), Solver::default())
            .overlay(OverlayRule::Subject, FillRule::Positive);
    to_region(shapes)
}

fn boolean(a: &Region, b: &Region, rule: OverlayRule) -> Result<Region, GeomError> {
    if !region_finite(a) || !region_finite(b) {
        return Err(GeomError::NonFinite);
    }
    let (subj, clip) = (contours(a), contours(b));
    match (subj.is_empty(), clip.is_empty()) {
        (true, true) => return Ok(Region { polygons: vec![] }),
        (false, true) | (true, false) => {
            // i_overlay needs both sides only to place the integer grid; answer the trivial cases directly
            let kept = match rule {
                OverlayRule::Intersect => Vec::new(),
                OverlayRule::Difference => subj,
                _ => [subj, clip].concat(),
            };
            return Ok(positive_fill(&kept));
        }
        (false, false) => {}
    }
    let shapes = FloatOverlay::<[f64; 2], i64>::from_subj_and_clip_custom(
        &subj,
        &clip,
        options(),
        Solver::default(),
    )
    .overlay(rule, FillRule::Positive);
    Ok(to_region(shapes))
}

/// The area in `a` or `b` (GEOS `union`). Each input is read as [`repair`] reads it.
///
/// # Errors
/// [`GeomError::NonFinite`] when a coordinate is not finite.
pub fn union(a: &Region, b: &Region) -> Result<Region, GeomError> {
    boolean(a, b, OverlayRule::Union)
}

/// The area in `a` and not in `b` (GEOS `difference`). Each input is read as [`repair`] reads it.
///
/// # Errors
/// [`GeomError::NonFinite`] when a coordinate is not finite.
pub fn difference(a: &Region, b: &Region) -> Result<Region, GeomError> {
    boolean(a, b, OverlayRule::Difference)
}

/// The area in both `a` and `b` (GEOS `intersection`). Each input is read as [`repair`] reads it.
///
/// # Errors
/// [`GeomError::NonFinite`] when a coordinate is not finite.
pub fn intersection(a: &Region, b: &Region) -> Result<Region, GeomError> {
    boolean(a, b, OverlayRule::Intersect)
}

/// A valid region with the area GEOS's `buffer(0)` keeps: every ring is oriented by its signed area (a zero area
/// counts as clockwise), outer rings counter-clockwise and holes clockwise, and the area with positive winding
/// stays. A bow-tie keeps one lobe, the one the ring runs round in the direction of its signed area (clockwise when
/// that is zero), not both, as an even-odd or non-zero fill would; a ring that runs into itself and back out leaves a hole touching the outer ring; polygons
/// that overlap merge.
///
/// # Errors
/// [`GeomError::NonFinite`] when a coordinate is not finite.
pub fn repair(region: &Region) -> Result<Region, GeomError> {
    if !region_finite(region) {
        return Err(GeomError::NonFinite);
    }
    Ok(positive_fill(&contours(region)))
}
