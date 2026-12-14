//! The outline the medial axis is built on, the native twin of `gcodile/vcarve.py:simplify_outline` (phase 5a, slice
//! 2b): each part simplified with GEOS's `TopologyPreservingSimplifier`, shrunk by as far as it reaches out of the
//! drawn part and cut back to it, kept only when it is still the same part.
//!
//! The simplification, the point tests and distances and the validity and `covers` checks are `gcodile-geom`'s ports
//! of GEOS, so they give GEOS's results to the bit. The shrink, the cut back to the drawn part and the 1e-9 mm
//! widening `_same_part` checks against are `gcodile-geom` offsets and booleans, within ADR 0016's bound of GEOS's.

use gcodile_geom::{
    ArcSteps, BufferStyle, GeomError, Join, buffer, contains_point, covers, distance_to_boundary,
    intersection, is_valid, ring_distance, topology_preserving_simplify,
};
use gcodile_model::{Point2, Polygon2D, Region, Ring2D};

use crate::carve::OUTLINE;

fn round2() -> BufferStyle {
    BufferStyle {
        join: Join::Round,
        arc: ArcSteps::QuadSegs(2),
    }
}

fn one(polygon: &Polygon2D) -> Region {
    Region {
        polygons: vec![polygon.clone()],
    }
}

/// The only part of `region`, `None` when it has none or several (shapely's `isinstance(g, Polygon)`).
fn single(mut region: Region) -> Option<Polygon2D> {
    if region.polygons.len() == 1 {
        region.polygons.pop()
    } else {
        None
    }
}

/// The points of a polygon's rings, each ring closed (`shapely.get_coordinates(poly.boundary)`).
fn boundary_points(polygon: &Polygon2D) -> impl Iterator<Item = Point2> + '_ {
    core::iter::once(&polygon.outer)
        .chain(&polygon.holes)
        .flat_map(|r| r.points.iter().copied().chain(r.points.first().copied()))
}

/// numpy's `max` of distances, `None` when there are none. The distances are finite (from finite coordinates), so
/// numpy's NaN rule does not arise.
fn np_max(values: impl Iterator<Item = f64>) -> Option<f64> {
    values.fold(None, |m, v| Some(m.map_or(v, |m: f64| m.max(v))))
}

/// shapely's `equals_exact(a, b, 0)`: the same rings, point for point.
fn equals_exact(a: &Polygon2D, b: &Polygon2D) -> bool {
    a == b
}

/// The outline the medial axis is built on (`vcarve.py:simplify_outline`) and whether any part of `region` changed
/// (Python's `simple is not region`; unchanged, the region comes back as it is). `tol` `None` is [`OUTLINE`].
///
/// Each part is simplified by `tol / 2`, shrunk by as much as the simplified outline reaches out of the drawn one (at
/// most `0.4 tol`) and cut back to the drawn part, so its outline only ever moves inward, by at most `tol`. A part
/// that comes out with another shape (split, lost, a hole closed or joined to another, an outline point more than
/// `tol` away) is kept as it was, and so is a part simplifying leaves unchanged.
///
/// # Errors
/// [`GeomError::NonFinite`] for a coordinate that is not finite.
pub fn simplify_outline(region: &Region, tol: Option<f64>) -> Result<(Region, bool), GeomError> {
    let tol = tol.unwrap_or(OUTLINE);
    let mut out = Vec::new();
    let mut changed = false;
    for poly in region
        .polygons
        .iter()
        .filter(|p| !p.outer.points.is_empty())
    {
        if let Some(s) = topology_preserving_simplify(poly, tol / 2.0)
            && !equals_exact(&s, poly)
        {
            let shrink = reach_out(poly, &s).min(0.4 * tol);
            let shrunk = if shrink > 1e-9 {
                buffer(&one(&s), -shrink, &round2())?
            } else {
                one(&s)
            };
            if let Some(s) = single(intersection(&shrunk, &one(poly))?)
                && same_part(poly, &s, tol)?
            {
                out.push(s);
                changed = true;
                continue;
            }
        }
        out.push(poly.clone());
    }
    if !changed {
        return Ok((region.clone(), false));
    }
    Ok((Region { polygons: out }, true))
}

/// How far the simplified `s` reaches out of `poly` (`vcarve.py:_reach_out`): it keeps outline points of `poly`, so
/// it is outside only where it bridges a dent, as far as the dent's points lie inside it.
fn reach_out(poly: &Polygon2D, s: &Polygon2D) -> f64 {
    np_max(
        boundary_points(poly)
            .filter(|&p| contains_point(s, p))
            .map(|p| distance_to_boundary(s, p)),
    )
    .unwrap_or(0.0)
}

/// Whether `s` is `poly` with its outline moved inward by at most `tol` and nothing else changed
/// (`vcarve.py:_same_part`). The drawn part widened by 1e-9 mm is one polygon (an outward offset of one connected
/// part); should it not be, the part counts as changed.
fn same_part(poly: &Polygon2D, s: &Polygon2D, tol: f64) -> Result<bool, GeomError> {
    if s.outer.points.is_empty() || !is_valid(s) || s.holes.len() != poly.holes.len() {
        return Ok(false);
    }
    let Some(wide) = single(buffer(&one(poly), 1e-9, &round2())?) else {
        return Ok(false);
    };
    if !covers(&wide, s) {
        return Ok(false);
    }
    let far = np_max(boundary_points(poly).map(|p| distance_to_boundary(s, p))).unwrap_or(f64::NAN);
    if far > tol + 1e-9 {
        return Ok(false);
    }
    // every hole is still there, with its own outline nearby
    for hole in &poly.holes {
        let mut kept = false;
        for s_hole in &s.holes {
            if ring_distance(s_hole, hole) <= tol + 1e-9 && hole_covers(s_hole, hole)? {
                kept = true;
                break;
            }
        }
        if !kept {
            return Ok(false);
        }
    }
    Ok(true)
}

/// `Polygon(s_hole).buffer(1e-9, quad_segs=2).covers(Polygon(hole))`.
fn hole_covers(s_hole: &Ring2D, hole: &Ring2D) -> Result<bool, GeomError> {
    let area = |r: &Ring2D| Polygon2D {
        outer: r.clone(),
        holes: vec![],
    };
    Ok(single(buffer(&one(&area(s_hole)), 1e-9, &round2())?)
        .is_some_and(|wide| covers(&wide, &area(hole))))
}
