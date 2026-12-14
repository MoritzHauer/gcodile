// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's MaximumInscribedCircle, ExactMaxInscribedCircle, IndexedPointInAreaLocator,
// IndexedFacetDistance (for a point), FacetSequence, FacetSequenceTreeBuilder, TemplateSTRtree,
// TemplateSTRtreeDistance, Angle, Triangle::inCentre and Area::ofRing (GEOS 3.14, https://libgeos.org), Copyright
// (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of gcodile (MIT), this file is under
// the LGPL 2.1: see ../../LICENSE-LGPL-2.1.txt.

//! `MaximumInscribedCircle`, which shapely's `maximum_inscribed_circle` runs: the exact incircle of a triangle or
//! a convex quadrilateral, else a branch-and-bound search over square cells that refines the cell whose circle
//! could be largest first, until no cell could beat the best centre found by more than the tolerance.
//!
//! Which of two equally good candidates GEOS keeps depends on the order of its containers: the cells wait in a
//! `std::priority_queue`, and the boundary point nearest a centre comes from an R-tree (`TemplateSTRtree`) built
//! with `std::sort`. Both are ported with the libstdc++ algorithms shapely's Linux wheels run (`super::stl`), so
//! equals come out in GEOS's order. The quadrilateral case calls `atan2`, `sin` and `cos`, which give GEOS's bits
//! only where Rust's `f64` methods call the same C library as GEOS (glibc on Linux; not on wasm32).

use gcodile_model::{Point2, Polygon2D};

use super::algorithm::{
    Envelope, Intersection, Kind, LEFT, Location, RayCrossingCounter, closest_point,
    orientation_index, point_distance, point_to_segment, projection_factor, same,
};
use super::interior_point_area::polygon_interior_point;
use super::predicates::{closed, is_ccw};
use super::stl;

/// `MaximumInscribedCircle::Cell`.
#[derive(Debug, Clone, Copy)]
struct Cell {
    x: f64,
    y: f64,
    h_size: f64,
    distance: f64,
    max_dist: f64,
}

impl Cell {
    fn new(x: f64, y: f64, h_size: f64, distance: f64) -> Self {
        Self {
            x,
            y,
            h_size,
            distance,
            max_dist: distance + h_size * std::f64::consts::SQRT_2,
        }
    }
}

/// `Cell::operator<`, the order of the `std::priority_queue<Cell>`: by `maxDist`, greatest first.
fn cell_less(a: &Cell, b: &Cell) -> bool {
    a.max_dist < b.max_dist
}

/// `FacetSequence` of a ring: its points `start..end` (one point, or the segments between them).
#[derive(Debug, Clone, Copy)]
struct Facet {
    ring: usize,
    start: usize,
    end: usize,
}

/// A node of the `TemplateSTRtree` over the facets: a facet, or the nodes `children` of the node list.
#[derive(Debug, Clone, Copy)]
struct Node {
    env: Envelope,
    facet: Option<usize>,
    children: (usize, usize),
}

/// `TemplateSTRNodePair` of a boundary node and the query point (always a leaf), and its distance.
#[derive(Debug, Clone, Copy)]
struct NodePair {
    node: usize,
    distance: f64,
}

/// `Envelope::expandToInclude(const Envelope&)`.
fn expand_env(a: &mut Envelope, b: &Envelope) {
    if b.min_x < a.min_x {
        a.min_x = b.min_x;
    }
    if b.max_x > a.max_x {
        a.max_x = b.max_x;
    }
    if b.min_y < a.min_y {
        a.min_y = b.min_y;
    }
    if b.max_y > a.max_y {
        a.max_y = b.max_y;
    }
}

/// `Envelope::distance` from a box to a point, with `std::max` and `std::min` as written (the point's width, 0,
/// is left out: subtracting it changes no finite value).
fn env_distance(e: &Envelope, p: Point2) -> f64 {
    let max = |a: f64, b: f64| if a < b { b } else { a };
    let min = |a: f64, b: f64| if b < a { b } else { a };
    let dx = max(
        0.0,
        max(e.max_x, p.x) - min(e.min_x, p.x) - (e.max_x - e.min_x),
    );
    let dy = max(
        0.0,
        max(e.max_y, p.y) - min(e.min_y, p.y) - (e.max_y - e.min_y),
    );
    (dx * dx + dy * dy).sqrt()
}

/// The polygon's boundary as `MaximumInscribedCircle` queries it: `IndexedPointInAreaLocator` over its rings and
/// `IndexedFacetDistance`, an R-tree (`TemplateSTRtree`, 4 children a node) of runs of up to 6 segments.
struct Boundary {
    rings: Vec<Vec<Point2>>,
    facets: Vec<Facet>,
    nodes: Vec<Node>,
}

impl Boundary {
    /// `FacetSequenceTreeBuilder::build`.
    fn new(rings: Vec<Vec<Point2>>) -> Self {
        const FACET_SEQUENCE_SIZE: usize = 6;
        const NODE_CAPACITY: usize = 4;
        let mut facets = Vec::new();
        for (ring, pts) in rings.iter().enumerate() {
            let size = pts.len();
            let mut i = 0;
            while size > 0 && i < size {
                let mut end = i + FACET_SEQUENCE_SIZE + 1;
                if end >= size - 1 {
                    end = size;
                }
                facets.push(Facet {
                    ring,
                    start: i,
                    end,
                });
                i += FACET_SEQUENCE_SIZE;
            }
        }
        let mut nodes: Vec<Node> = facets
            .iter()
            .enumerate()
            .map(|(k, f)| Node {
                env: Envelope::of_points(&rings[f.ring][f.start..f.end])
                    .expect("a facet has points"),
                facet: Some(k),
                children: (0, 0),
            })
            .collect();
        // TemplateSTRtreeImpl::build: parents of each level, sorted along x into slices, each sorted along y
        let x_less = |a: &Node, b: &Node| a.env.min_x + a.env.max_x < b.env.min_x + b.env.max_x;
        let y_less = |a: &Node, b: &Node| a.env.min_y + a.env.max_y < b.env.min_y + b.env.max_y;
        let mut begin = 0;
        let mut number = nodes.len();
        while number > 1 {
            let min_leaf_count = (number as f64 / NODE_CAPACITY as f64).ceil();
            let slices = min_leaf_count.sqrt().ceil() as usize;
            let per_slice = (number as f64 / slices as f64).ceil() as usize;
            stl::sort(&mut nodes[begin..begin + number], &x_less);
            let mut start = begin;
            for _ in 0..slices {
                let in_slice = (begin + number - start).min(per_slice);
                let end = start + in_slice;
                stl::sort(&mut nodes[start..end], &y_less);
                let mut first = start;
                while first != end {
                    let last = first + NODE_CAPACITY.min(end - first);
                    let mut env = nodes[first].env;
                    for child in &nodes[first + 1..last] {
                        expand_env(&mut env, &child.env);
                    }
                    nodes.push(Node {
                        env,
                        facet: None,
                        children: (first, last),
                    });
                    first = last;
                }
                start = end;
            }
            begin += number;
            number = nodes.len() - begin;
        }
        Self {
            rings,
            facets,
            nodes,
        }
    }

    /// `FacetSequence::distance` to the query point (`computeDistancePointLine`, or the points' distance).
    fn facet_distance(&self, k: usize, p: Point2) -> f64 {
        let f = self.facets[k];
        let pts = &self.rings[f.ring];
        if f.end - f.start == 1 {
            return point_distance(pts[f.start], p);
        }
        let mut min = f64::INFINITY;
        for w in pts[f.start..f.end].windows(2) {
            let d = point_to_segment(p, w[0], w[1]);
            if d < min {
                min = d;
                if min <= 0.0 {
                    return min;
                }
            }
        }
        min
    }

    fn pair(&self, node: usize, p: Point2) -> NodePair {
        let distance = match self.nodes[node].facet {
            Some(k) => self.facet_distance(k, p),
            None => env_distance(&self.nodes[node].env, p),
        };
        NodePair { node, distance }
    }

    /// `TemplateSTRtreeDistance::nearestNeighbour` of the point: the facet it is nearest, the first popped of
    /// equals.
    fn nearest_facet(&self, p: Point2) -> usize {
        let pair_less = |a: &NodePair, b: &NodePair| a.distance > b.distance;
        let root = self.nodes.len() - 1;
        let mut lower_bound = f64::INFINITY;
        let mut min_pair: Option<NodePair> = None;
        let mut queue = Vec::new();
        stl::heap_push(&mut queue, self.pair(root, p), &pair_less);
        while lower_bound > 0.0 {
            let Some(pair) = stl::heap_pop(&mut queue, &pair_less) else {
                break;
            };
            if min_pair.is_some() && pair.distance >= lower_bound {
                break;
            }
            let node = self.nodes[pair.node];
            if node.facet.is_some() {
                lower_bound = pair.distance;
                min_pair = Some(pair);
            } else {
                // expandToQueue: the point is a leaf, so the boundary node is expanded
                for child in node.children.0..node.children.1 {
                    let sp = self.pair(child, p);
                    if lower_bound == f64::INFINITY || sp.distance < lower_bound {
                        stl::heap_push(&mut queue, sp, &pair_less);
                    }
                }
            }
        }
        let node = min_pair.expect("a boundary has facets").node;
        self.nodes[node].facet.expect("a leaf")
    }

    /// `IndexedPointInAreaLocator::locate`: the crossings of every ring counted together.
    fn locate(&self, p: Point2) -> Location {
        let mut rcc = RayCrossingCounter::new(p);
        for w in self.rings.iter().flat_map(|r| r.windows(2)) {
            rcc.count_segment(w[0], w[1]);
        }
        rcc.location()
    }

    /// `IndexedFacetDistance::distance` to a point.
    fn distance(&self, p: Point2) -> f64 {
        self.facet_distance(self.nearest_facet(p), p)
    }

    /// `IndexedFacetDistance::nearestPoints(...)[0]`: on the nearest facet, the `LineSegment::closestPoint` of
    /// its first nearest segment.
    fn nearest_point(&self, p: Point2) -> Point2 {
        let f = self.facets[self.nearest_facet(p)];
        let pts = &self.rings[f.ring];
        if f.end - f.start == 1 {
            return pts[f.start];
        }
        let mut best: Option<(f64, Point2)> = None;
        for w in pts[f.start..f.end].windows(2) {
            let d = point_to_segment(p, w[0], w[1]);
            if best.is_none_or(|(min, _)| d < min) {
                best = Some((d, closest_point(p, w[0], w[1])));
                if d <= 0.0 {
                    break;
                }
            }
        }
        best.expect("a facet has a segment").1
    }

    /// `MaximumInscribedCircle::distanceToBoundary`: negative outside the polygon.
    fn signed_distance(&self, x: f64, y: f64) -> f64 {
        let p = Point2::new(x, y);
        let dist = self.distance(p);
        if self.locate(p) == Location::Exterior {
            -dist
        } else {
            dist
        }
    }
}

/// `Area::ofRingSigned`, on a closed ring.
fn ring_area_signed(ring: &[Point2]) -> f64 {
    let n = ring.len();
    if n < 3 {
        return 0.0;
    }
    let x0 = ring[0].x;
    let (mut p0, mut p1, mut p2) = (Point2::new(0.0, 0.0), ring[0], ring[1]);
    p2.x -= x0;
    let mut sum = 0.0;
    for &next in &ring[2..] {
        p0.y = p1.y;
        p1 = p2;
        p2 = next;
        p2.x -= x0;
        sum += p1.x * (p0.y - p2.y);
    }
    sum / 2.0
}

/// `Polygon::getArea`.
fn area(rings: &[Vec<Point2>]) -> f64 {
    let mut area = 0.0;
    area += ring_area_signed(&rings[0]).abs();
    for hole in &rings[1..] {
        area -= ring_area_signed(hole).abs();
    }
    area
}

/// `Angle::angle(p0, p1)`.
fn angle(p0: Point2, p1: Point2) -> f64 {
    (p1.y - p0.y).atan2(p1.x - p0.x)
}

const MATH_PI: f64 = std::f64::consts::PI;
const PI_TIMES_2: f64 = 2.0 * MATH_PI;

/// `Angle::bisector`.
fn bisector(tip1: Point2, tail: Point2, tip2: Point2) -> f64 {
    // angleBetweenOriented
    let (a1, a2) = (angle(tail, tip1), angle(tail, tip2));
    let mut ang_del = a2 - a1;
    if ang_del <= -MATH_PI {
        ang_del += PI_TIMES_2;
    } else if ang_del > MATH_PI {
        ang_del -= PI_TIMES_2;
    }
    // normalize
    let mut ang_bi = angle(tail, tip1) + ang_del / 2.0;
    while ang_bi > MATH_PI {
        ang_bi -= PI_TIMES_2;
    }
    while ang_bi <= -MATH_PI {
        ang_bi += PI_TIMES_2;
    }
    ang_bi
}

/// `Angle::project`, with `sinCosSnap`.
fn project_by_angle(p: Point2, angle: f64, dist: f64) -> Point2 {
    let (mut sin, mut cos) = (angle.sin(), angle.cos());
    if sin.abs() < 5e-16 {
        sin = 0.0;
    }
    if cos.abs() < 5e-16 {
        cos = 0.0;
    }
    Point2::new(p.x + dist * cos, p.y + dist * sin)
}

/// `ExactMaxInscribedCircle::isConvex`.
fn is_convex(ring: &[Point2]) -> bool {
    let n = ring.len();
    if n < 4 {
        return false;
    }
    let mut ring_orient = 0;
    for i in 0..n - 1 {
        let i1 = (i + 1) % (n - 1);
        let i2 = (i + 2) % (n - 1);
        let orient = orientation_index(ring[i], ring[i1], ring[i2]);
        if orient == 0 {
            continue;
        }
        if ring_orient == 0 {
            ring_orient = orient;
        } else if orient != ring_orient {
            return false;
        }
    }
    true
}

/// `ExactMaxInscribedCircle::computeTriangle`: the incentre, and its projection on the first side.
fn triangle(ring: &[Point2]) -> (Point2, Point2) {
    let (p0, p1, p2) = (ring[0], ring[1], ring[2]);
    let len0 = point_distance(p1, p2);
    let len1 = point_distance(p0, p2);
    let len2 = point_distance(p0, p1);
    let circum = len0 + len1 + len2;
    let centre = Point2::new(
        (len0 * p0.x + len1 * p1.x + len2 * p2.x) / circum,
        (len0 * p0.y + len1 * p1.y + len2 * p2.y) / circum,
    );
    // LineSegment::project
    let radius = if same(centre, p0) || same(centre, p1) {
        centre
    } else {
        let r = projection_factor(centre, p0, p1);
        Point2::new(p0.x + r * (p1.x - p0.x), p0.y + r * (p1.y - p0.y))
    };
    (centre, radius)
}

/// `ExactMaxInscribedCircle::computeConvexQuadrilateral`: of the points where neighbouring corner bisectors
/// meet inside the ring, the one farthest from its nearest edge, the first of equals as in GEOS. `None` where GEOS
/// throws (a concave corner).
///
/// Equals are common: the two ends of a rectangle's bisector segment lie equally far from its edges. Which of them
/// comes out farther by the last bit depends on `atan2`, `sin` and `cos`, so on the C library (an FMA variant glibc
/// picks at run time, Rust's own libm on wasm32, another platform's): there the centre can be the other end, at the
/// same radius. This keeps GEOS's rule rather than breaking the tie some other way, which would leave GEOS where
/// it agrees with glibc; callers that compare a centre accept either end (`gcodile-vcarve`'s `tests/op_parity.rs`).
fn convex_quadrilateral(ring: &[Point2]) -> Option<(Point2, Point2)> {
    let mut ring_cw = ring.to_vec();
    if is_ccw(ring) {
        ring_cw.reverse();
    }
    let env = Envelope::of_points(&ring_cw)?;
    let diameter = (env.width() * env.width() + env.height() * env.height()).sqrt();
    let len = 2.0 * diameter;
    let size = ring_cw.len();
    let mut bisectors = [(ring_cw[0], ring_cw[0]); 4];
    for (index, bisector_seg) in bisectors.iter_mut().enumerate() {
        let base = ring_cw[index];
        let prev = ring_cw[if index == 0 { size - 2 } else { index - 1 }];
        let next = ring_cw[index + 1];
        if orientation_index(prev, base, next) == LEFT {
            return None;
        }
        *bisector_seg = (
            base,
            project_by_angle(base, bisector(prev, base, next), len),
        );
    }
    let mut max_dist = -1.0;
    let (mut centre, mut radius) = (Point2::new(0.0, 0.0), Point2::new(0.0, 0.0));
    for i in 0..4 {
        let (b1, b2) = (bisectors[i], bisectors[(i + 1) % 4]);
        let li = Intersection::compute(b1.0, b1.1, b2.0, b2.1);
        if li.kind == Kind::None {
            continue;
        }
        let node = li.points[0];
        // isPointInConvexRing
        if ring_cw
            .windows(2)
            .any(|w| orientation_index(w[0], w[1], node) == LEFT)
        {
            continue;
        }
        // nearestEdgePt
        let mut nearest = Point2::new(0.0, 0.0);
        let mut min_dist = -1.0;
        for w in ring_cw.windows(2) {
            let r = closest_point(node, w[0], w[1]);
            let dist = point_distance(node, r);
            if min_dist < 0.0 || dist < min_dist {
                min_dist = dist;
                nearest = r;
            }
        }
        let dist = point_distance(node, nearest);
        if max_dist < 0.0 || dist > max_dist {
            centre = node;
            radius = nearest;
            max_dist = dist;
        }
    }
    Some((centre, radius))
}

/// shapely's `maximum_inscribed_circle(polygon, tolerance)`: the centre of the largest circle found inside the
/// polygon and the boundary point it touches (the ends of the radius line). `tolerance` `None` is shapely's
/// default, a thousandth of the box's larger side. `None` for an empty polygon, a tolerance that is not positive,
/// and the input GEOS rejects (a non-finite box, a convex quadrilateral with a concave corner).
///
/// Of equally good centres it gives GEOS's first. Which one that is can rest on the last bit of the C library's
/// `atan2`, `sin` and `cos` (a rectangle's two bisector ends, see `convex_quadrilateral`), so off glibc the other
/// centre, at the same radius, can come out.
pub fn maximum_inscribed_circle(
    polygon: &Polygon2D,
    tolerance: Option<f64>,
) -> Option<(Point2, Point2)> {
    if polygon.outer.points.is_empty() {
        return None;
    }
    let rings: Vec<Vec<Point2>> = std::iter::once(&polygon.outer)
        .chain(&polygon.holes)
        .map(closed)
        .collect();
    let env = Envelope::of_points(&rings[0])?;
    let tolerance = tolerance.unwrap_or_else(|| env.width().max(env.height()) / 1000.0);
    if area(&rings) == 0.0 {
        return Some((rings[0][0], rings[0][0]));
    }
    // ExactMaxInscribedCircle::isSupported
    if polygon.holes.is_empty() {
        match rings[0].len() {
            4 => return Some(triangle(&rings[0])),
            5 if is_convex(&rings[0]) => return convex_quadrilateral(&rings[0]),
            _ => {}
        }
    }
    if tolerance <= 0.0 {
        return None;
    }
    let boundary = Boundary::new(rings);
    // computeApproximation
    if ![env.min_x, env.max_x, env.min_y, env.max_y]
        .iter()
        .all(|v| v.is_finite())
    {
        return None;
    }
    let mut queue = Vec::new();
    let cell_size = if env.width() < env.height() {
        env.height()
    } else {
        env.width()
    };
    if cell_size != 0.0 {
        let (cx, cy) = ((env.min_x + env.max_x) / 2.0, (env.min_y + env.max_y) / 2.0);
        stl::heap_push(
            &mut queue,
            Cell::new(cx, cy, cell_size / 2.0, boundary.signed_distance(cx, cy)),
            &cell_less,
        );
    }
    let (ip, _) = polygon_interior_point(polygon);
    let mut farthest = Cell::new(ip.x, ip.y, 0.0, boundary.signed_distance(ip.x, ip.y));
    // computeMaximumIterations; `as` truncates toward zero like the C cast
    let diameter = (env.width() * env.width() + env.height() * env.height()).sqrt();
    let factor = ((diameter / tolerance).ln() as i32).max(1);
    let max_iter = 2000 + 2000 * factor as usize;
    let mut iterations = 0;
    while iterations < max_iter {
        let Some(cell) = stl::heap_pop(&mut queue, &cell_less) else {
            break;
        };
        iterations += 1;
        if cell.max_dist < farthest.distance {
            break;
        }
        if cell.distance > farthest.distance {
            farthest = cell;
        }
        let potential_increase = cell.max_dist - farthest.distance;
        if potential_increase > tolerance {
            let h2 = cell.h_size / 2.0;
            for (dx, dy) in [(-h2, -h2), (h2, -h2), (-h2, h2), (h2, h2)] {
                let (x, y) = (cell.x + dx, cell.y + dy);
                stl::heap_push(
                    &mut queue,
                    Cell::new(x, y, h2, boundary.signed_distance(x, y)),
                    &cell_less,
                );
            }
        }
    }
    let centre = Point2::new(farthest.x, farthest.y);
    Some((centre, boundary.nearest_point(centre)))
}
