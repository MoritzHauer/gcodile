// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's DD, CGAlgorithmsDD, Distance, LineIntersector and RayCrossingCounter (GEOS 3.14,
// https://libgeos.org), Copyright (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of
// gcodile (MIT), this file is under the LGPL 2.1: see ../../LICENSE-LGPL-2.1.txt.

//! The robust primitives the GEOS ports build on, operation for operation as GEOS 3.14 computes them, so a port
//! gives GEOS's results to the bit: the double-double orientation test with its floating-point filter
//! (`CGAlgorithmsDD::orientationIndex`), the double-double line intersection, `Distance::pointToSegment`,
//! `LineIntersector::computeIntersection` and `RayCrossingCounter` (linear rings only).

use gcodile_model::Point2;

/// `Orientation::CLOCKWISE` / `RIGHT`.
pub(crate) const RIGHT: i32 = -1;
/// `Orientation::COUNTERCLOCKWISE` / `LEFT`.
pub(crate) const LEFT: i32 = 1;
/// `Orientation::COLLINEAR` / `STRAIGHT`.
pub(crate) const STRAIGHT: i32 = 0;

/// `geos::math::DD`: a double-double number, `hi + lo`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Dd {
    hi: f64,
    lo: f64,
}

/// `DD::SPLIT`: 2^27 + 1.
const SPLIT: f64 = 134_217_729.0;

impl Dd {
    pub(crate) fn new(x: f64) -> Self {
        Self { hi: x, lo: 0.0 }
    }

    fn add(self, y: Self) -> Self {
        let (s_hi, s_lo) = (self.hi, self.lo);
        let (yhi, ylo) = (y.hi, y.lo);
        let big_s = s_hi + yhi;
        let big_t = s_lo + ylo;
        let mut e = big_s - s_hi;
        let f = big_t - s_lo;
        let mut s = big_s - e;
        let mut t = big_t - f;
        s = (yhi - e) + (s_hi - s);
        t = (ylo - f) + (s_lo - t);
        e = s + big_t;
        let big_h = big_s + e;
        let h = e + (big_s - big_h);
        e = t + h;
        let zhi = big_h + e;
        let zlo = e + (big_h - zhi);
        Self { hi: zhi, lo: zlo }
    }

    fn sub(self, y: Self) -> Self {
        self.add(Self {
            hi: -y.hi,
            lo: -y.lo,
        })
    }

    fn mul(self, y: Self) -> Self {
        let (hi, lo) = (self.hi, self.lo);
        let (yhi, ylo) = (y.hi, y.lo);
        let mut big_c = SPLIT * hi;
        let mut hx = big_c - hi;
        let mut c = SPLIT * yhi;
        hx = big_c - hx;
        let tx = hi - hx;
        let mut hy = c - yhi;
        big_c = hi * yhi;
        hy = c - hy;
        let ty = yhi - hy;
        c = ((((hx * hy - big_c) + hx * ty) + tx * hy) + tx * ty) + (hi * ylo + lo * yhi);
        let zhi = big_c + c;
        hx = big_c - zhi;
        let zlo = c + hx;
        Self { hi: zhi, lo: zlo }
    }

    fn div(self, y: Self) -> Self {
        let (hi, lo) = (self.hi, self.lo);
        let (yhi, ylo) = (y.hi, y.lo);
        let big_c = hi / yhi;
        let mut c = SPLIT * big_c;
        let mut hc = c - big_c;
        let mut u = SPLIT * yhi;
        hc = c - hc;
        let tc = big_c - hc;
        let mut hy = u - yhi;
        let big_u = big_c * yhi;
        hy = u - hy;
        let ty = yhi - hy;
        u = (((hc * hy - big_u) + hc * ty) + tc * hy) + tc * ty;
        c = ((((hi - big_u) - u) + lo) - big_c * ylo) / yhi;
        u = big_c + c;
        Self {
            hi: u,
            lo: (big_c - u) + c,
        }
    }

    /// `DD::doubleValue` (`ToDouble`).
    fn to_f64(self) -> f64 {
        self.hi + self.lo
    }

    /// `OrientationDD`: the sign as `RIGHT`, `LEFT` or `STRAIGHT`, by `DD`'s `<` and `>` against zero.
    fn orientation(self) -> i32 {
        if self.hi < 0.0 || (self.hi == 0.0 && self.lo < 0.0) {
            return RIGHT;
        }
        if self.hi > 0.0 || (self.hi == 0.0 && self.lo > 0.0) {
            return LEFT;
        }
        STRAIGHT
    }
}

/// `CGAlgorithmsDD::orientationIndexFilter`: the sign of the orientation determinant when the plain double
/// computation is sure of it (Ozaki et al.), `None` when it is not.
fn orientation_index_filter(pa: Point2, pb: Point2, pc: Point2) -> Option<i32> {
    let detleft = (pa.x - pc.x) * (pb.y - pc.y);
    let detright = (pa.y - pc.y) * (pb.x - pc.x);
    let det = detleft - detright;
    let error = (detleft + detright).abs() * 3.330_669_062_177_372_4e-16;
    if det.abs() >= error {
        return Some(i32::from(det > 0.0) - i32::from(det < 0.0));
    }
    None
}

/// `Orientation::index` (`CGAlgorithmsDD::orientationIndex`): `LEFT` when `q` is left of `p1`→`p2`, `RIGHT` when
/// right, `STRAIGHT` when on the line. GEOS throws on a non-finite `q`; the callers here never pass one.
pub(crate) fn orientation_index(p1: Point2, p2: Point2, q: Point2) -> i32 {
    if let Some(index) = orientation_index_filter(p1, p2, q) {
        return index;
    }
    let dx1 = Dd::new(p2.x).add(Dd::new(-p1.x));
    let dy1 = Dd::new(p2.y).add(Dd::new(-p1.y));
    let dx2 = Dd::new(q.x).add(Dd::new(-p2.x));
    let dy2 = Dd::new(q.y).add(Dd::new(-p2.y));
    let mx1y2 = dx1.mul(dy2);
    let my1x2 = dy1.mul(dx2);
    mx1y2.sub(my1x2).orientation()
}

/// `CGAlgorithmsDD::intersection`: where the lines through `p1`, `p2` and `q1`, `q2` cross, `None` when that is
/// not finite (parallel lines).
pub(crate) fn line_intersection(p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Option<Point2> {
    let (q1x, q1y, q2x, q2y) = (Dd::new(q1.x), Dd::new(q1.y), Dd::new(q2.x), Dd::new(q2.y));
    let (p1x, p1y, p2x, p2y) = (Dd::new(p1.x), Dd::new(p1.y), Dd::new(p2.x), Dd::new(p2.y));
    let px = p1y.sub(p2y);
    let py = p2x.sub(p1x);
    let pw = p1x.mul(p2y).sub(p2x.mul(p1y));
    let qx = q1y.sub(q2y);
    let qy = q2x.sub(q1x);
    let qw = q1x.mul(q2y).sub(q2x.mul(q1y));
    let x = py.mul(qw).sub(qy.mul(pw));
    let y = qx.mul(pw).sub(px.mul(qw));
    let w = px.mul(qy).sub(qx.mul(py));
    let x_int = x.div(w).to_f64();
    let y_int = y.div(w).to_f64();
    if !x_int.is_finite() || !y_int.is_finite() {
        return None;
    }
    Some(Point2::new(x_int, y_int))
}

/// `Coordinate::distance`.
pub(crate) fn point_distance(a: Point2, b: Point2) -> f64 {
    let dx = a.x - b.x;
    let dy = a.y - b.y;
    (dx * dx + dy * dy).sqrt()
}

/// `Coordinate::equals2D` (`operator==`).
pub(crate) fn same(a: Point2, b: Point2) -> bool {
    a.x == b.x && a.y == b.y
}

/// `Distance::pointToSegment`.
pub(crate) fn point_to_segment(p: Point2, a: Point2, b: Point2) -> f64 {
    if same(a, b) {
        return point_distance(p, a);
    }
    let len2 = (b.x - a.x) * (b.x - a.x) + (b.y - a.y) * (b.y - a.y);
    let r = ((p.x - a.x) * (b.x - a.x) + (p.y - a.y) * (b.y - a.y)) / len2;
    if r <= 0.0 {
        return point_distance(p, a);
    }
    if r >= 1.0 {
        return point_distance(p, b);
    }
    let s = ((a.y - p.y) * (b.x - a.x) - (a.x - p.x) * (b.y - a.y)) / len2;
    s.abs() * len2.sqrt()
}

/// `LineSegment::projectionFactor`.
pub(crate) fn projection_factor(p: Point2, p0: Point2, p1: Point2) -> f64 {
    if same(p, p0) {
        return 0.0;
    }
    if same(p, p1) {
        return 1.0;
    }
    if same(p0, p1) {
        return 0.0;
    }
    let dx = p1.x - p0.x;
    let dy = p1.y - p0.y;
    let len2 = dx * dx + dy * dy;
    ((p.x - p0.x) * dx + (p.y - p0.y) * dy) / len2
}

/// `LineSegment::closestPoint`.
pub(crate) fn closest_point(p: Point2, p0: Point2, p1: Point2) -> Point2 {
    let factor = projection_factor(p, p0, p1);
    if factor > 0.0 && factor < 1.0 {
        return Point2::new(p0.x + factor * (p1.x - p0.x), p0.y + factor * (p1.y - p0.y));
    }
    if point_distance(p0, p) < point_distance(p1, p) {
        return p0;
    }
    p1
}

/// `Envelope`: an axis-aligned box. `None` stands for GEOS's null envelope.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Envelope {
    pub(crate) min_x: f64,
    pub(crate) max_x: f64,
    pub(crate) min_y: f64,
    pub(crate) max_y: f64,
}

impl Envelope {
    pub(crate) fn of(a: Point2, b: Point2) -> Self {
        Self {
            min_x: a.x.min(b.x),
            max_x: a.x.max(b.x),
            min_y: a.y.min(b.y),
            max_y: a.y.max(b.y),
        }
    }

    /// The envelope of `points`, `None` when there are none.
    pub(crate) fn of_points(points: &[Point2]) -> Option<Self> {
        let first = points.first()?;
        let mut env = Self::of(*first, *first);
        for &p in &points[1..] {
            env.expand(p);
        }
        Some(env)
    }

    /// `Envelope::expandToInclude`.
    pub(crate) fn expand(&mut self, p: Point2) {
        if p.x < self.min_x {
            self.min_x = p.x;
        }
        if p.x > self.max_x {
            self.max_x = p.x;
        }
        if p.y < self.min_y {
            self.min_y = p.y;
        }
        if p.y > self.max_y {
            self.max_y = p.y;
        }
    }

    /// `Envelope::intersects(const CoordinateXY&)` (and `contains` of a point, which is the same test).
    pub(crate) fn covers_point(&self, p: Point2) -> bool {
        p.x >= self.min_x && p.x <= self.max_x && p.y >= self.min_y && p.y <= self.max_y
    }

    /// `Envelope::intersects(const Envelope&)`.
    pub(crate) fn intersects(&self, o: &Self) -> bool {
        !(o.min_x > self.max_x
            || o.max_x < self.min_x
            || o.min_y > self.max_y
            || o.max_y < self.min_y)
    }

    pub(crate) fn width(&self) -> f64 {
        self.max_x - self.min_x
    }

    pub(crate) fn height(&self) -> f64 {
        self.max_y - self.min_y
    }
}

/// `Envelope::intersects(p1, p2, q)`: whether `q` is in the box of `p1`, `p2`.
fn envelope_covers(p1: Point2, p2: Point2, q: Point2) -> bool {
    (q.x >= p1.x.min(p2.x) && q.x <= p1.x.max(p2.x))
        && (q.y >= p1.y.min(p2.y) && q.y <= p1.y.max(p2.y))
}

/// `Envelope::intersects(p1, p2, q1, q2)`: whether the boxes of the two segments meet.
pub(crate) fn envelopes_meet(p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> bool {
    let minq = q1.x.min(q2.x);
    let maxq = q1.x.max(q2.x);
    let minp = p1.x.min(p2.x);
    let maxp = p1.x.max(p2.x);
    if minp > maxq || maxp < minq {
        return false;
    }
    let minq = q1.y.min(q2.y);
    let maxq = q1.y.max(q2.y);
    let minp = p1.y.min(p2.y);
    let maxp = p1.y.max(p2.y);
    !(minp > maxq || maxp < minq)
}

/// `LineIntersector`'s result kind.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kind {
    None,
    Point,
    Collinear,
}

/// `LineIntersector::computeIntersection` on two segments (no precision model): the kind of intersection, its
/// points, whether it is proper.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Intersection {
    pub(crate) kind: Kind,
    pub(crate) points: [Point2; 2],
    pub(crate) proper: bool,
    input: [[Point2; 2]; 2],
}

impl Intersection {
    pub(crate) fn compute(p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Self {
        let mut li = Self {
            kind: Kind::None,
            points: [Point2::new(0.0, 0.0); 2],
            proper: false,
            input: [[p1, p2], [q1, q2]],
        };
        li.kind = li.compute_intersect(p1, p2, q1, q2);
        li
    }

    pub(crate) fn has_intersection(&self) -> bool {
        self.kind != Kind::None
    }

    fn count(&self) -> usize {
        match self.kind {
            Kind::None => 0,
            Kind::Point => 1,
            Kind::Collinear => 2,
        }
    }

    /// `LineIntersector::isProper`.
    pub(crate) fn is_proper(&self) -> bool {
        self.has_intersection() && self.proper
    }

    /// `LineIntersector::isInteriorIntersection(inputLineIndex)`.
    pub(crate) fn is_interior_of(&self, index: usize) -> bool {
        let [a, b] = self.input[index];
        self.points[..self.count()]
            .iter()
            .any(|&p| !(same(p, a) || same(p, b)))
    }

    /// `LineIntersector::isInteriorIntersection()`.
    pub(crate) fn is_interior(&self) -> bool {
        self.is_interior_of(0) || self.is_interior_of(1)
    }

    fn compute_intersect(&mut self, p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Kind {
        self.proper = false;
        if !envelopes_meet(p1, p2, q1, q2) {
            return Kind::None;
        }
        let pq1 = orientation_index(p1, p2, q1);
        let pq2 = orientation_index(p1, p2, q2);
        if (pq1 > 0 && pq2 > 0) || (pq1 < 0 && pq2 < 0) {
            return Kind::None;
        }
        let qp1 = orientation_index(q1, q2, p1);
        let qp2 = orientation_index(q1, q2, p2);
        if (qp1 > 0 && qp2 > 0) || (qp1 < 0 && qp2 < 0) {
            return Kind::None;
        }
        if pq1 == 0 && pq2 == 0 && qp1 == 0 && qp2 == 0 {
            return self.compute_collinear(p1, p2, q1, q2);
        }
        let p = if pq1 == 0 || pq2 == 0 || qp1 == 0 || qp2 == 0 {
            self.proper = false;
            if same(p1, q1) || same(p1, q2) {
                p1
            } else if same(p2, q1) || same(p2, q2) {
                p2
            } else if pq1 == 0 {
                q1
            } else if pq2 == 0 {
                q2
            } else if qp1 == 0 {
                p1
            } else {
                p2
            }
        } else {
            self.proper = true;
            self.intersection(p1, p2, q1, q2)
        };
        self.points[0] = p;
        Kind::Point
    }

    fn compute_collinear(&mut self, p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Kind {
        let q1in_p = envelope_covers(p1, p2, q1);
        let q2in_p = envelope_covers(p1, p2, q2);
        let p1in_q = envelope_covers(q1, q2, p1);
        let p2in_q = envelope_covers(q1, q2, p2);
        let (pts, kind) = if q1in_p && q2in_p {
            ([q1, q2], Kind::Collinear)
        } else if p1in_q && p2in_q {
            ([p1, p2], Kind::Collinear)
        } else if q1in_p && p1in_q {
            (
                [q1, p1],
                if same(q1, p1) && !q2in_p && !p2in_q {
                    Kind::Point
                } else {
                    Kind::Collinear
                },
            )
        } else if q1in_p && p2in_q {
            (
                [q1, p2],
                if same(q1, p2) && !q2in_p && !p1in_q {
                    Kind::Point
                } else {
                    Kind::Collinear
                },
            )
        } else if q2in_p && p1in_q {
            (
                [q2, p1],
                if same(q2, p1) && !q1in_p && !p2in_q {
                    Kind::Point
                } else {
                    Kind::Collinear
                },
            )
        } else if q2in_p && p2in_q {
            (
                [q2, p2],
                if same(q2, p2) && !q1in_p && !p1in_q {
                    Kind::Point
                } else {
                    Kind::Collinear
                },
            )
        } else {
            return Kind::None;
        };
        self.points = pts;
        kind
    }

    /// `LineIntersector::intersection`: the DD intersection, or the nearest endpoint when that is null or outside
    /// both segments' boxes.
    fn intersection(&self, p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Point2 {
        let int_pt =
            line_intersection(p1, p2, q1, q2).unwrap_or_else(|| nearest_endpoint(p1, p2, q1, q2));
        let [[a0, a1], [b0, b1]] = self.input;
        if !(envelope_covers(a0, a1, int_pt) && envelope_covers(b0, b1, int_pt)) {
            return nearest_endpoint(p1, p2, q1, q2);
        }
        int_pt
    }
}

/// `LineIntersector::nearestEndpoint`.
fn nearest_endpoint(p1: Point2, p2: Point2, q1: Point2, q2: Point2) -> Point2 {
    let mut nearest = p1;
    let mut min_dist = point_to_segment(p1, q1, q2);
    let dist = point_to_segment(p2, q1, q2);
    if dist < min_dist {
        min_dist = dist;
        nearest = p2;
    }
    let dist = point_to_segment(q1, p1, p2);
    if dist < min_dist {
        min_dist = dist;
        nearest = q1;
    }
    let dist = point_to_segment(q2, p1, p2);
    if dist < min_dist {
        nearest = q2;
    }
    nearest
}

/// `geom::Location`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Location {
    Interior,
    Boundary,
    Exterior,
}

/// `RayCrossingCounter`, for linear segments.
#[derive(Debug, Clone, Copy)]
pub(crate) struct RayCrossingCounter {
    point: Point2,
    crossing_count: usize,
    on_segment: bool,
}

impl RayCrossingCounter {
    pub(crate) fn new(point: Point2) -> Self {
        Self {
            point,
            crossing_count: 0,
            on_segment: false,
        }
    }

    /// `RayCrossingCounter::countSegment`.
    pub(crate) fn count_segment(&mut self, p1: Point2, p2: Point2) {
        let point = self.point;
        if p1.x < point.x && p2.x < point.x {
            return;
        }
        if point.x == p2.x && point.y == p2.y {
            self.on_segment = true;
            return;
        }
        if p1.y == point.y && p2.y == point.y {
            let (minx, maxx) = if p1.x > p2.x {
                (p2.x, p1.x)
            } else {
                (p1.x, p2.x)
            };
            if point.x >= minx && point.x <= maxx {
                self.on_segment = true;
            }
            return;
        }
        if (p1.y > point.y && p2.y <= point.y) || (p2.y > point.y && p1.y <= point.y) {
            let mut sign = orientation_index(p1, p2, point);
            if sign == 0 {
                self.on_segment = true;
                return;
            }
            if p2.y < p1.y {
                sign = -sign;
            }
            if sign > 0 {
                self.crossing_count += 1;
            }
        }
    }

    pub(crate) fn count(&self) -> usize {
        self.crossing_count
    }

    pub(crate) fn is_on_segment(&self) -> bool {
        self.on_segment
    }

    /// `RayCrossingCounter::getLocation`.
    pub(crate) fn location(&self) -> Location {
        if self.on_segment {
            return Location::Boundary;
        }
        if self.crossing_count % 2 == 1 {
            return Location::Interior;
        }
        Location::Exterior
    }
}

/// `RayCrossingCounter::locatePointInRing` on a closed ring (first point repeated last).
pub(crate) fn locate_point_in_ring(point: Point2, ring: &[Point2]) -> Location {
    let mut rcc = RayCrossingCounter::new(point);
    for w in ring.windows(2) {
        rcc.count_segment(w[0], w[1]);
        if rcc.is_on_segment() {
            return rcc.location();
        }
    }
    rcc.location()
}
