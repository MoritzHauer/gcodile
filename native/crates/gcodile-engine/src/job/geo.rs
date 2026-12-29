//! The few shapely idioms `package.to_job` is written in, on `gcodile-geom`'s public API.

use gcodile_geom::{
    ArcSteps, BufferStyle, Cap, GeomError, Join, area, buffer, buffer_paths, contains_point,
    covers, difference, is_valid, ring_distance, union,
};
use gcodile_model::{PathSet, Point2, Polygon2D, Region, Ring2D};

use super::segments::Point;

/// shapely's default buffer style: round joins, 16 segments a quarter circle.
pub const STYLE: BufferStyle = BufferStyle {
    join: Join::Round,
    arc: ArcSteps::QuadSegs(16),
};

pub fn ring(pts: &[Point]) -> Ring2D {
    Ring2D {
        points: pts.iter().map(|p| Point2::new(p[0], p[1])).collect(),
    }
}

pub fn polygon(outer: &[Point], holes: &[Vec<Point>]) -> Polygon2D {
    Polygon2D {
        outer: ring(outer),
        holes: holes.iter().map(|h| ring(h)).collect(),
    }
}

pub fn region(p: &Polygon2D) -> Region {
    Region {
        polygons: vec![p.clone()],
    }
}

pub fn rect(w: f64, h: f64) -> Polygon2D {
    polygon(&[[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]], &[])
}

/// shapely's `Polygon(shell, holes)` that is valid and has an area: what `to_job` asks of a drawn shape.
pub fn usable(p: &Polygon2D) -> bool {
    p.outer.points.len() >= 3
        && p.holes.iter().all(|h| h.points.len() >= 3)
        && is_valid(p)
        && area(&region(p)) > 0.0
}

pub fn is_empty(r: &Region) -> bool {
    r.polygons.iter().all(|p| p.outer.points.is_empty())
}

pub fn grow(r: &Region, d: f64) -> Result<Region, GeomError> {
    buffer(r, d, &STYLE)
}

/// `page.covers(region)`: every polygon of the region lies in the page.
pub fn page_covers(page: &Polygon2D, r: &Region) -> bool {
    r.polygons.iter().all(|p| covers(page, p))
}

/// The area within `d` of the lines (`unary_union(lines).buffer(d)`).
pub fn around_lines(lines: &[Vec<Point>], d: f64) -> Result<Region, GeomError> {
    let paths = PathSet {
        lines: lines
            .iter()
            .map(|l| l.iter().map(|p| Point2::new(p[0], p[1])).collect())
            .collect(),
    };
    buffer_paths(&paths, d, &STYLE, Cap::Round)
}

pub fn polygon_area(p: &Polygon2D) -> f64 {
    area(&region(p))
}

/// Shapely's symmetric difference of two regions.
pub fn sym_diff(a: &Region, b: &Region) -> Result<Region, GeomError> {
    union(&difference(a, b)?, &difference(b, a)?)
}

/// `a.distance(b)` for two polygons: 0 when they touch, overlap or one holds the other.
pub fn polygon_distance(a: &Polygon2D, b: &Polygon2D) -> f64 {
    let d = ring_distance(&a.outer, &b.outer);
    if d == 0.0 {
        return 0.0;
    }
    if let (Some(&pa), Some(&pb)) = (a.outer.points.first(), b.outer.points.first())
        && (contains_point(b, pa) || contains_point(a, pb))
    {
        return 0.0;
    }
    d
}

/// The length of a closed ring's outline.
pub fn ring_length(pts: &[Point]) -> f64 {
    let n = pts.len();
    (0..n)
        .map(|i| (pts[i][0] - pts[(i + 1) % n][0]).hypot(pts[i][1] - pts[(i + 1) % n][1]))
        .sum()
}
