// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's InteriorPointArea (GEOS 3.14, https://libgeos.org),
// Copyright (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of
// gcodile (MIT), this file is under the LGPL 2.1: see ../../LICENSE-LGPL-2.1.txt.

//! `InteriorPointArea`, which shapely's `representative_point` (`GEOSPointOnSurface`) and GEOS's
//! `MaximumInscribedCircle` (its first guess) use: the middle of the widest section of a horizontal scan line
//! through the polygon, at the height halfway between the two vertex heights nearest the middle of its box.

use gcodile_model::{Point2, Polygon2D, Ring2D};

/// `avg`.
fn avg(a: f64, b: f64) -> f64 {
    (a + b) / 2.0
}

/// The polygon's rings as GEOS stores them: closed, the shell first.
fn rings(polygon: &Polygon2D) -> impl Iterator<Item = Vec<Point2>> + '_ {
    std::iter::once(&polygon.outer)
        .chain(&polygon.holes)
        .map(|r: &Ring2D| {
            let mut pts = r.points.clone();
            if let Some(&first) = pts.first() {
                pts.push(first);
            }
            pts
        })
}

/// `ScanLineYOrdinateFinder::getScanLineY`.
fn scan_line_y(polygon: &Polygon2D) -> f64 {
    let ys = polygon.outer.points.iter().map(|p| p.y);
    let (mut lo_y, mut hi_y) = ys.fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), y| {
        (if y < lo { y } else { lo }, if y > hi { y } else { hi })
    });
    let centre_y = avg(lo_y, hi_y);
    for ring in rings(polygon) {
        for p in &ring {
            let y = p.y;
            if y <= centre_y {
                if y > lo_y {
                    lo_y = y;
                }
            } else if y < hi_y {
                hi_y = y;
            }
        }
    }
    avg(hi_y, lo_y)
}

/// `InteriorPointPolygon::isEdgeCrossingCounted`.
fn is_edge_crossing_counted(p0: Point2, p1: Point2, scan_y: f64) -> bool {
    if p0.y == p1.y {
        return false;
    }
    if p0.y == scan_y && p1.y < scan_y {
        return false;
    }
    if p1.y == scan_y && p0.y < scan_y {
        return false;
    }
    true
}

/// `InteriorPointPolygon::intersection`.
fn intersection(p0: Point2, p1: Point2, y: f64) -> f64 {
    let (x0, x1) = (p0.x, p1.x);
    if x0 == x1 {
        return x0;
    }
    let seg_dx = x1 - x0;
    let seg_dy = p1.y - p0.y;
    let m = seg_dy / seg_dx;
    x0 + ((y - p0.y) / m)
}

/// `InteriorPointPolygon::process`: the interior point of one non-empty polygon and the width of the section it
/// is the middle of (0 when no section is wider than that, the point then the shell's first point).
pub(crate) fn polygon_interior_point(polygon: &Polygon2D) -> (Point2, f64) {
    let scan_y = scan_line_y(polygon);
    let mut crossings: Vec<f64> = Vec::new();
    for ring in rings(polygon) {
        let (lo, hi) = ring
            .iter()
            .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), p| {
                (
                    if p.y < lo { p.y } else { lo },
                    if p.y > hi { p.y } else { hi },
                )
            });
        if ring.is_empty() || scan_y < lo || scan_y > hi {
            continue;
        }
        for w in ring.windows(2) {
            let (p0, p1) = (w[0], w[1]);
            if (p0.y > scan_y && p1.y > scan_y) || (p0.y < scan_y && p1.y < scan_y) {
                continue;
            }
            if is_edge_crossing_counted(p0, p1, scan_y) {
                crossings.push(intersection(p0, p1, scan_y));
            }
        }
    }
    let mut point = polygon.outer.points[0];
    let mut width = 0.0;
    // std::sort on doubles; no NaN comes from finite rings
    crossings.sort_by(f64::total_cmp);
    // GEOS reads past an odd count (an invalid ring); the last crossing is left out here
    for &[x1, x2] in crossings.as_chunks::<2>().0 {
        if x2 - x1 > width {
            width = x2 - x1;
            point = Point2::new(avg(x1, x2), scan_y);
        }
    }
    (point, width)
}

/// `InteriorPointArea::getInteriorPoint` of the polygons taken together (shapely's `representative_point` of a
/// (multi)polygon): the interior point of the polygon with the widest section, the first of equals. `None` when
/// every polygon is empty.
pub fn interior_point(polygons: &[Polygon2D]) -> Option<Point2> {
    let mut max_width = -1.0;
    let mut best = None;
    for polygon in polygons.iter().filter(|p| !p.outer.points.is_empty()) {
        let (point, width) = polygon_interior_point(polygon);
        if width > max_width {
            max_width = width;
            best = Some(point);
        }
    }
    best
}
