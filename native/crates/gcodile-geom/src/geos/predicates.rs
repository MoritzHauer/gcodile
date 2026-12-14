// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's IsValidOp, PolygonTopologyAnalyzer, PolygonIntersectionAnalyzer, PolygonRing,
// PolygonNodeTopology, Orientation::isCCW, PointLocation and DistanceOp's facet distances (GEOS 3.14,
// https://libgeos.org), Copyright (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of
// gcodile (MIT), this file is under the LGPL 2.1: see ../../LICENSE-LGPL-2.1.txt.

//! The predicates `gcodile-vcarve`'s outline simplification decides with, as GEOS 3.14 decides them:
//! [`is_valid`] (`IsValidOp` on one polygon), [`contains_point`] (a polygon's interior), [`distance_to_boundary`] and
//! [`ring_distance`] (`DistanceOp` between facets). [`covers`] is not a port: GEOS answers it with `RelateNG`,
//! far too large to port for one predicate. It is decided exactly on GEOS's primitives instead (see there).
//!
//! GEOS finds segment pairs through monotone chains and a spatial index; these ports test every pair whose boxes
//! meet, from a sweep along x. The pairs only ever feed a yes/no answer (or a minimum), which the order the pairs
//! come in does not change.

use std::collections::BTreeMap;
use std::iter::once;

use gcodile_model::{Point2, Polygon2D, Ring2D};

use super::algorithm::{
    Envelope, Intersection, Kind, LEFT, Location, RIGHT, STRAIGHT, locate_point_in_ring,
    orientation_index, point_to_segment, same,
};
use super::interior_point_area::polygon_interior_point;

/// The ring with its first point repeated last, as GEOS stores it.
pub(crate) fn closed(ring: &Ring2D) -> Vec<Point2> {
    let mut pts = ring.points.clone();
    if let Some(&first) = pts.first() {
        pts.push(first);
    }
    pts
}

/// Every pair `(i, j)`, `i < j`, of `boxes` that meet (`Envelope::intersects`), from a sweep along x.
fn meeting_pairs(boxes: &[Envelope], mut f: impl FnMut(usize, usize) -> bool) -> bool {
    let mut order: Vec<usize> = (0..boxes.len()).collect();
    order.sort_by(|&a, &b| boxes[a].min_x.total_cmp(&boxes[b].min_x));
    for (k, &i) in order.iter().enumerate() {
        for &j in &order[k + 1..] {
            if boxes[j].min_x > boxes[i].max_x {
                break;
            }
            if boxes[i].intersects(&boxes[j]) && f(i.min(j), i.max(j)) {
                return true;
            }
        }
    }
    false
}

/// `Quadrant::quadrant(dx, dy)` of `p` seen from `origin` (`NE` 0, `NW` 1, `SW` 2, `SE` 3).
fn quadrant(origin: Point2, p: Point2) -> i32 {
    let dx = p.x - origin.x;
    let dy = p.y - origin.y;
    match (dx >= 0.0, dy >= 0.0) {
        (true, true) => 0,
        (true, false) => 3,
        (false, true) => 1,
        (false, false) => 2,
    }
}

/// `PolygonNodeTopology::isAngleGreater`.
fn is_angle_greater(origin: Point2, p: Point2, q: Point2) -> bool {
    let (quadrant_p, quadrant_q) = (quadrant(origin, p), quadrant(origin, q));
    if quadrant_p != quadrant_q {
        return quadrant_p > quadrant_q;
    }
    orientation_index(origin, q, p) == LEFT
}

/// `PolygonNodeTopology::compareAngle`.
fn compare_angle(origin: Point2, p: Point2, q: Point2) -> i32 {
    let (quadrant_p, quadrant_q) = (quadrant(origin, p), quadrant(origin, q));
    if quadrant_p > quadrant_q {
        return 1;
    }
    if quadrant_p < quadrant_q {
        return -1;
    }
    match orientation_index(origin, q, p) {
        LEFT => 1,
        RIGHT => -1,
        _ => 0,
    }
}

/// `PolygonNodeTopology::compareBetween`.
fn compare_between(origin: Point2, p: Point2, e0: Point2, e1: Point2) -> i32 {
    let comp0 = compare_angle(origin, p, e0);
    if comp0 == 0 {
        return 0;
    }
    let comp1 = compare_angle(origin, p, e1);
    if comp1 == 0 {
        return 0;
    }
    if comp0 > 0 && comp1 < 0 { 1 } else { -1 }
}

/// `PolygonNodeTopology::isCrossing`: whether the edges `a0`-`node`-`a1` and `b0`-`node`-`b1` cross at `node`.
fn is_crossing(node: Point2, a0: Point2, a1: Point2, b0: Point2, b1: Point2) -> bool {
    let (a_lo, a_hi) = if is_angle_greater(node, a0, a1) {
        (a1, a0)
    } else {
        (a0, a1)
    };
    let comp_between0 = compare_between(node, b0, a_lo, a_hi);
    if comp_between0 == 0 {
        return false;
    }
    let comp_between1 = compare_between(node, b1, a_lo, a_hi);
    if comp_between1 == 0 {
        return false;
    }
    comp_between0 != comp_between1
}

/// `PolygonNodeTopology::isBetween`.
fn is_between(origin: Point2, p: Point2, e0: Point2, e1: Point2) -> bool {
    if !is_angle_greater(origin, p, e0) {
        return false;
    }
    !is_angle_greater(origin, p, e1)
}

/// `PolygonNodeTopology::isInteriorSegment`.
fn is_interior_segment(node: Point2, a0: Point2, a1: Point2, b: Point2) -> bool {
    let (a_lo, a_hi, is_interior_between) = if is_angle_greater(node, a0, a1) {
        (a1, a0, false)
    } else {
        (a0, a1, true)
    };
    is_between(node, b, a_lo, a_hi) == is_interior_between
}

/// `Orientation::isCCW` on a closed ring (the "pointed cap" test of GEOS 3.14).
pub(crate) fn is_ccw(ring: &[Point2]) -> bool {
    if ring.len() < 4 {
        return false;
    }
    let n_pts = ring.len() - 1;
    let mut up_hi = ring[0];
    let mut up_low: Option<Point2> = None;
    let mut prev_y = up_hi.y;
    let mut i_up_hi = 0;
    for (i, p) in ring.iter().enumerate().take(n_pts + 1).skip(1) {
        let py = p.y;
        if py > prev_y && py >= up_hi.y {
            i_up_hi = i;
            up_hi = *p;
            up_low = Some(ring[i - 1]);
        }
        prev_y = py;
    }
    if i_up_hi == 0 {
        return false;
    }
    let mut i_down_low = i_up_hi;
    loop {
        i_down_low = (i_down_low + 1) % n_pts;
        if i_down_low == i_up_hi || ring[i_down_low].y != up_hi.y {
            break;
        }
    }
    let down_low = ring[i_down_low];
    let i_down_hi = if i_down_low > 0 {
        i_down_low - 1
    } else {
        n_pts - 1
    };
    let down_hi = ring[i_down_hi];
    if same(up_hi, down_hi) {
        let up_low = up_low.expect("set with i_up_hi");
        if same(up_low, up_hi) || same(down_low, up_hi) || same(up_low, down_low) {
            return false;
        }
        return orientation_index(up_low, up_hi, down_low) == LEFT;
    }
    down_hi.x - up_hi.x < 0.0
}

/// `PointLocation::isOnSegment`.
fn is_on_segment(p: Point2, p0: Point2, p1: Point2) -> bool {
    if !Envelope::of(p0, p1).covers_point(p) {
        return false;
    }
    if same(p, p0) {
        return true;
    }
    orientation_index(p0, p1, p) == STRAIGHT
}

/// `IsValidOp::isNonRepeatedSizeAtLeast`.
fn is_non_repeated_size_at_least(ring: &[Point2], min_size: usize) -> bool {
    let mut num_pts = 0;
    let mut prev: Option<Point2> = None;
    for &pt in ring {
        if num_pts >= min_size {
            return true;
        }
        if prev.is_none_or(|q| !same(pt, q)) {
            num_pts += 1;
        }
        prev = Some(pt);
    }
    num_pts >= min_size
}

/// `PolygonTopologyAnalyzer::isRingNested`: whether the closed ring `test` lies inside the closed ring `target`.
fn is_ring_nested(test: &[Point2], target: &[Point2]) -> bool {
    let p0 = test[0];
    match locate_point_in_ring(p0, target) {
        Location::Exterior => false,
        Location::Interior => true,
        Location::Boundary => {
            let p1 = find_non_equal_vertex(test, p0);
            is_incident_segment_in_ring(p0, p1, target)
        }
    }
}

/// `PolygonTopologyAnalyzer::findNonEqualVertex`.
fn find_non_equal_vertex(ring: &[Point2], p: Point2) -> Point2 {
    let mut i = 1;
    while same(ring[i], p) && i < ring.len() - 1 {
        i += 1;
    }
    ring[i]
}

/// `PolygonTopologyAnalyzer::isIncidentSegmentInRing`.
fn is_incident_segment_in_ring(p0: Point2, p1: Point2, ring: &[Point2]) -> bool {
    let index = intersecting_seg_index(ring, p0);
    let mut r_prev = find_ring_vertex_prev(ring, index, p0);
    let mut r_next = find_ring_vertex_next(ring, index, p0);
    let is_interior_on_right = !is_ccw(ring);
    if !is_interior_on_right {
        std::mem::swap(&mut r_prev, &mut r_next);
    }
    is_interior_segment(p0, r_prev, r_next, p1)
}

/// `PolygonTopologyAnalyzer::intersectingSegIndex`.
fn intersecting_seg_index(ring: &[Point2], pt: Point2) -> usize {
    for i in 0..ring.len() - 1 {
        if is_on_segment(pt, ring[i], ring[i + 1]) {
            return if same(pt, ring[i + 1]) { i + 1 } else { i };
        }
    }
    unreachable!("a point on the ring's boundary lies on one of its segments")
}

/// `PolygonTopologyAnalyzer::findRingVertexPrev`.
fn find_ring_vertex_prev(ring: &[Point2], index: usize, node: Point2) -> Point2 {
    let mut i_prev = index;
    while same(ring[i_prev], node) {
        i_prev = if i_prev == 0 {
            ring.len() - 2
        } else {
            i_prev - 1
        };
    }
    ring[i_prev]
}

/// `PolygonTopologyAnalyzer::findRingVertexNext`.
fn find_ring_vertex_next(ring: &[Point2], index: usize, node: Point2) -> Point2 {
    let mut i_next = index + 1;
    while same(ring[i_next], node) {
        i_next = if i_next >= ring.len() - 2 {
            0
        } else {
            i_next + 1
        };
    }
    ring[i_next]
}

/// `RepeatedPointRemover::removeRepeatedPoints`.
fn without_repeats(ring: &[Point2]) -> Vec<Point2> {
    let mut out: Vec<Point2> = Vec::with_capacity(ring.len());
    for &p in ring {
        if out.last().is_none_or(|&q| !same(p, q)) {
            out.push(p);
        }
    }
    out
}

/// `PolygonRing` of one polygon: ring 0 is the shell (id -1), ring `k` the hole `k - 1` (id `k - 1`).
struct PolygonRings {
    touches: Vec<BTreeMap<i64, (usize, Point2)>>,
    touch_set_root: Vec<Option<usize>>,
}

impl PolygonRings {
    fn id(ring: usize) -> i64 {
        i64::try_from(ring).expect("ring count") - 1
    }

    /// `PolygonRing::isOnlyTouch`.
    fn is_only_touch(&self, ring: usize, other: usize, pt: Point2) -> bool {
        self.touches[ring]
            .get(&Self::id(other))
            .is_none_or(|&(_, at)| same(at, pt))
    }

    /// `PolygonRing::addTouch(ring0, ring1, pt)`: true when the two rings now touch at two places.
    fn add_touch(&mut self, ring0: usize, ring1: usize, pt: Point2) -> bool {
        if !self.is_only_touch(ring0, ring1, pt) || !self.is_only_touch(ring1, ring0, pt) {
            return true;
        }
        self.touches[ring0]
            .entry(Self::id(ring1))
            .or_insert((ring1, pt));
        self.touches[ring1]
            .entry(Self::id(ring0))
            .or_insert((ring0, pt));
        false
    }

    /// `PolygonRing::findHoleCycleLocation(polyRings)`: whether the touching rings enclose a piece of the interior.
    fn has_hole_cycle(&mut self) -> bool {
        (0..self.touches.len())
            .any(|ring| self.touch_set_root[ring].is_none() && self.find_hole_cycle(ring))
    }

    /// `PolygonRing::findHoleCycleLocation()`.
    fn find_hole_cycle(&mut self, root: usize) -> bool {
        self.touch_set_root[root] = Some(root);
        let mut stack: Vec<(usize, Point2)> = Vec::new();
        for &(ring, pt) in self.touches[root].values() {
            self.touch_set_root[ring] = Some(root);
            stack.push((ring, pt));
        }
        while let Some((ring, current)) = stack.pop() {
            let touches: Vec<(usize, Point2)> = self.touches[ring].values().copied().collect();
            for (touch_ring, pt) in touches {
                if same(current, pt) {
                    continue;
                }
                if self.touch_set_root[touch_ring] == Some(root) {
                    return true;
                }
                self.touch_set_root[touch_ring] = Some(root);
                stack.push((touch_ring, pt));
            }
        }
        false
    }
}

/// `IsValidOp::isValid(const Polygon*)`, which shapely's `is_valid` calls: finite coordinates, rings of at least
/// four points (repeats not counted), no ring crossing or touching itself or another ring along a segment or at
/// two places, holes inside the shell and not inside each other, and an interior in one piece.
pub fn is_valid(polygon: &Polygon2D) -> bool {
    let rings: Vec<Vec<Point2>> = once(&polygon.outer)
        .chain(&polygon.holes)
        .map(closed)
        .collect();
    if rings[0].is_empty() {
        return true;
    }
    if rings
        .iter()
        .flatten()
        .any(|p| !(p.x.is_finite() && p.y.is_finite()))
    {
        return false;
    }
    if rings
        .iter()
        .any(|r| !r.is_empty() && !is_non_repeated_size_at_least(r, 4))
    {
        return false;
    }
    let Some(mut poly_rings) = analyze_intersections(&rings) else {
        return false;
    };
    let shell = &rings[0];
    let shell_env = Envelope::of_points(shell).expect("a shell");
    let holes: Vec<&Vec<Point2>> = rings[1..].iter().filter(|h| !h.is_empty()).collect();
    // checkHolesInShell
    for hole in &holes {
        let hole_env = Envelope::of_points(hole).expect("a hole");
        if !envelope_covers(&shell_env, &hole_env) || !is_ring_nested(hole, shell) {
            return false;
        }
    }
    // checkHolesNotNested
    for (i, hole) in holes.iter().enumerate() {
        let hole_env = Envelope::of_points(hole).expect("a hole");
        for (j, test_hole) in holes.iter().enumerate() {
            let test_env = Envelope::of_points(test_hole).expect("a hole");
            if i != j && envelope_covers(&test_env, &hole_env) && is_ring_nested(hole, test_hole) {
                return false;
            }
        }
    }
    // checkInteriorConnected (a double touch has already returned)
    !poly_rings.has_hole_cycle()
}

/// `PolygonTopologyAnalyzer`'s noding with `PolygonIntersectionAnalyzer` (inverted rings invalid): `None` when two
/// segments meet in a way a valid polygon's rings never do, or two rings touch at two places; otherwise the rings'
/// touches, for the hole cycle test. Rings come closed, ring 0 the shell.
fn analyze_intersections(rings: &[Vec<Point2>]) -> Option<PolygonRings> {
    // the shell's PolygonRing exists only when the polygon has holes; without one, no touch is recorded
    let has_holes = rings.len() > 1;
    let strings: Vec<(usize, Vec<Point2>)> = rings
        .iter()
        .enumerate()
        .filter(|(_, r)| !r.is_empty())
        .map(|(k, r)| (k, without_repeats(r)))
        .collect();
    let segments: Vec<(usize, usize)> = strings
        .iter()
        .enumerate()
        .flat_map(|(s, (_, pts))| (0..pts.len() - 1).map(move |i| (s, i)))
        .collect();
    let boxes: Vec<Envelope> = segments
        .iter()
        .map(|&(s, i)| Envelope::of(strings[s].1[i], strings[s].1[i + 1]))
        .collect();
    let mut poly_rings = PolygonRings {
        touches: vec![BTreeMap::new(); rings.len()],
        touch_set_root: vec![None; rings.len()],
    };
    let invalid = meeting_pairs(&boxes, |a, b| {
        let ((s0, i0), (s1, i1)) = (segments[a], segments[b]);
        let (ss0, ss1) = (&strings[s0].1, &strings[s1].1);
        let (p00, p01, p10, p11) = (ss0[i0], ss0[i0 + 1], ss1[i1], ss1[i1 + 1]);
        let li = Intersection::compute(p00, p01, p10, p11);
        if !li.has_intersection() {
            return false;
        }
        let same_string = s0 == s1;
        if li.is_proper() || li.kind == Kind::Collinear {
            return true;
        }
        let int_pt = li.points[0];
        if same_string && is_adjacent_in_ring(ss0, i0, i1) {
            return false;
        }
        if same_string {
            return true;
        }
        if same(int_pt, p01) || same(int_pt, p11) {
            return false;
        }
        let e00 = if same(int_pt, p00) {
            prev_coordinate_in_ring(ss0, i0)
        } else {
            p00
        };
        let e10 = if same(int_pt, p10) {
            prev_coordinate_in_ring(ss1, i1)
        } else {
            p10
        };
        if is_crossing(int_pt, e00, p01, e10, p11) {
            return true;
        }
        has_holes && poly_rings.add_touch(strings[s0].0, strings[s1].0, int_pt)
    });
    (!invalid).then_some(poly_rings)
}

/// `PolygonIntersectionAnalyzer::prevCoordinateInRing`.
fn prev_coordinate_in_ring(ring: &[Point2], seg_index: usize) -> Point2 {
    ring[if seg_index == 0 {
        ring.len() - 2
    } else {
        seg_index - 1
    }]
}

/// `PolygonIntersectionAnalyzer::isAdjacentInRing`.
fn is_adjacent_in_ring(ring: &[Point2], seg_index0: usize, seg_index1: usize) -> bool {
    let delta = seg_index0.abs_diff(seg_index1);
    delta <= 1 || delta >= ring.len() - 2
}

/// `Envelope::covers(const Envelope&)`.
fn envelope_covers(env: &Envelope, other: &Envelope) -> bool {
    other.min_x >= env.min_x
        && other.max_x <= env.max_x
        && other.min_y >= env.min_y
        && other.max_y <= env.max_y
}
/// `SimplePointInAreaLocator::locatePointInPolygon` (the same as `IndexedPointInAreaLocator` and `RelateNG` give
/// for a point and a valid polygon): on a ring's boundary, else inside the shell and outside every hole.
fn locate(p: Point2, rings: &[Vec<Point2>]) -> Location {
    if rings[0].is_empty() {
        return Location::Exterior;
    }
    match locate_point_in_ring(p, &rings[0]) {
        Location::Interior => {}
        other => return other,
    }
    for hole in rings[1..].iter().filter(|h| !h.is_empty()) {
        match locate_point_in_ring(p, hole) {
            Location::Boundary => return Location::Boundary,
            Location::Interior => return Location::Exterior,
            Location::Exterior => {}
        }
    }
    Location::Interior
}

fn closed_rings(polygon: &Polygon2D) -> Vec<Vec<Point2>> {
    once(&polygon.outer)
        .chain(&polygon.holes)
        .map(closed)
        .collect()
}

/// shapely's `contains(polygon, point)`: whether `p` lies in the polygon's interior (not on its boundary).
pub fn contains_point(polygon: &Polygon2D, p: Point2) -> bool {
    locate(p, &closed_rings(polygon)) == Location::Interior
}

/// shapely's `distance(point, polygon.boundary)`: `DistanceOp`'s minimum of `Distance::pointToSegment` over the
/// boundary's segments. Infinite for an empty polygon (shapely gives NaN there).
pub fn distance_to_boundary(polygon: &Polygon2D, p: Point2) -> f64 {
    closed_rings(polygon)
        .iter()
        .flat_map(|r| r.windows(2))
        .map(|w| point_to_segment(p, w[0], w[1]))
        .fold(f64::INFINITY, f64::min)
}

/// `Distance::segmentToSegment`.
fn segment_to_segment(a: Point2, b: Point2, c: Point2, d: Point2) -> f64 {
    if same(a, b) {
        return point_to_segment(a, c, d);
    }
    if same(c, d) {
        return point_to_segment(d, a, b);
    }
    let mut no_intersection = false;
    if Envelope::of(a, b).intersects(&Envelope::of(c, d)) {
        let denom = (b.x - a.x) * (d.y - c.y) - (b.y - a.y) * (d.x - c.x);
        if denom == 0.0 {
            no_intersection = true;
        } else {
            let r_num = (a.y - c.y) * (d.x - c.x) - (a.x - c.x) * (d.y - c.y);
            let s_num = (a.y - c.y) * (b.x - a.x) - (a.x - c.x) * (b.y - a.y);
            let s = s_num / denom;
            let r = r_num / denom;
            if !(0.0..=1.0).contains(&r) || !(0.0..=1.0).contains(&s) {
                no_intersection = true;
            }
        }
    } else {
        no_intersection = true;
    }
    if no_intersection {
        return point_to_segment(a, c, d).min(
            point_to_segment(b, c, d).min(point_to_segment(c, a, b).min(point_to_segment(d, a, b))),
        );
    }
    0.0
}

/// shapely's `distance(ring_a, ring_b)` between two rings (closed implicitly): `DistanceOp`'s minimum of
/// `Distance::segmentToSegment` over all segment pairs. Infinite when a ring is empty.
pub fn ring_distance(a: &Ring2D, b: &Ring2D) -> f64 {
    let (a, b) = (closed(a), closed(b));
    let mut min = f64::INFINITY;
    for s in a.windows(2) {
        for t in b.windows(2) {
            min = min.min(segment_to_segment(s[0], s[1], t[0], t[1]));
        }
    }
    min
}

/// shapely's `covers(a, b)` for two valid polygons: whether no point of `b` lies outside `a`. GEOS decides it with
/// `RelateNG`; this decides the same question on GEOS's exact primitives (the DD orientation test, the
/// `LineIntersector`, the ray-crossing point location and `InteriorPointArea`). `b` lies in `a` exactly when `a`'s
/// boundary does not enter `b`'s interior (which then lies wholly inside `a` or wholly outside it) and `b`'s
/// interior point is not outside `a`. `a`'s boundary enters it when a vertex of `a`, or the midpoint of a piece
/// of `a`'s edges cut where `b`'s edges meet them, lies inside `b`; a piece that runs along an edge of `b` does
/// not. Only a piece shorter than the rounding of its midpoint could be judged otherwise than `RelateNG` judges it.
pub fn covers(a: &Polygon2D, b: &Polygon2D) -> bool {
    let (ra, rb) = (closed_rings(a), closed_rings(b));
    if ra[0].is_empty() || rb[0].is_empty() {
        return false;
    }
    let (env_a, env_b) = (
        Envelope::of_points(&ra[0]).expect("a shell"),
        Envelope::of_points(&rb[0]).expect("a shell"),
    );
    if !envelope_covers(&env_a, &env_b)
        || ra
            .iter()
            .flatten()
            .any(|&p| locate(p, &rb) == Location::Interior)
    {
        return false;
    }
    // (b's segment, ring, segment index) of every segment of a and b
    let segments: Vec<(bool, usize, usize)> = [&ra, &rb]
        .iter()
        .enumerate()
        .flat_map(|(set, rings)| {
            rings.iter().enumerate().flat_map(move |(r, pts)| {
                (0..pts.len().saturating_sub(1)).map(move |i| (set == 1, r, i))
            })
        })
        .collect();
    let point = |of_b: bool, r: usize, i: usize| if of_b { rb[r][i] } else { ra[r][i] };
    let ends = |(of_b, r, i): (bool, usize, usize)| (point(of_b, r, i), point(of_b, r, i + 1));
    let boxes: Vec<Envelope> = segments
        .iter()
        .map(|&s| {
            let (p0, p1) = ends(s);
            Envelope::of(p0, p1)
        })
        .collect();
    // where b's edges meet each edge of a, and the stretches where they run along it
    let mut cuts: Vec<Vec<Point2>> = vec![Vec::new(); segments.len()];
    let mut along: Vec<Vec<[Point2; 2]>> = vec![Vec::new(); segments.len()];
    meeting_pairs(&boxes, |i, j| {
        if segments[i].0 == segments[j].0 {
            return false;
        }
        let k = if segments[i].0 { j } else { i };
        let ((p0, p1), (q0, q1)) = (ends(segments[i]), ends(segments[j]));
        let li = Intersection::compute(p0, p1, q0, q1);
        match li.kind {
            Kind::None => {}
            Kind::Point => cuts[k].push(li.points[0]),
            Kind::Collinear => {
                cuts[k].extend(li.points);
                along[k].push(li.points);
            }
        }
        false
    });
    let enters = segments
        .iter()
        .zip(cuts)
        .zip(&along)
        .any(|((&s, mut cut), along)| {
            if s.0 {
                return false;
            }
            let (p0, p1) = ends(s);
            let at = |u: &Point2| (u.x - p0.x) * (p1.x - p0.x) + (u.y - p0.y) * (p1.y - p0.y);
            cut.push(p0);
            cut.push(p1);
            cut.sort_by(|u, v| at(u).total_cmp(&at(v)));
            cut.dedup_by(|u, v| same(*u, *v));
            cut.windows(2).any(|w| {
                // on b's boundary (and its rounded midpoint could miss the line)
                let on_b = along.iter().any(|o| {
                    let (lo, hi) = (at(&o[0]).min(at(&o[1])), at(&o[0]).max(at(&o[1])));
                    lo <= at(&w[0]) && at(&w[1]) <= hi
                });
                let mid = Point2::new((w[0].x + w[1].x) / 2.0, (w[0].y + w[1].y) / 2.0);
                !on_b && locate(mid, &rb) == Location::Interior
            })
        });
    !enters && locate(polygon_interior_point(b).0, &ra) != Location::Exterior
}
