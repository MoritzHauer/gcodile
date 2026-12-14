// SPDX-License-Identifier: LGPL-2.1-only
// This file is a port of GEOS's TopologyPreservingSimplifier (GEOS 3.14, https://libgeos.org),
// Copyright (C) the GEOS contributors, licensed under the GNU LGPL 2.1. Unlike the rest of
// gcodile (MIT), this file is under the LGPL 2.1: see ../../LICENSE-LGPL-2.1.txt.

//! `TopologyPreservingSimplifier` with `TaggedLinesSimplifier`, `TaggedLineStringSimplifier`, `TaggedLineString`,
//! `TaggedLineSegment`, `LineSegmentIndex` and `ComponentJumpChecker` (GEOS 3.14, `src/simplify/`), for a polygon:
//! the result shapely's `simplify(tol, preserve_topology=True)` gives, vertex for vertex.
//!
//! The segment indexes are GEOS's quadtrees in GEOS; here they are flat lists. Every query result only feeds an
//! "is there any" test, and the quadtree returns every indexed segment whose box meets the query's (filtered
//! again by that test, as GEOS's visitor does), so the order and the shape of the index never change a result.

use gcodile_model::{Point2, Polygon2D, Ring2D};

use super::algorithm::{
    Envelope, Intersection, RayCrossingCounter, STRAIGHT, envelopes_meet, orientation_index,
    point_to_segment, same,
};

/// `TaggedLineSegment`: a segment with the ring it came from and its index there (`None` for the segments a
/// simplification makes).
#[derive(Debug, Clone, Copy)]
struct Segment {
    p0: Point2,
    p1: Point2,
    parent: Option<usize>,
    index: usize,
}

/// `TaggedLineString`: one ring of the input, its segments (ids into the arena) and the result so far.
struct Line {
    pts: Vec<Point2>,
    segs: Vec<usize>,
    result: Vec<usize>,
    minimum_size: usize,
    is_ring: bool,
}

impl Line {
    /// `TaggedLineString::getResultSize`.
    fn result_size(&self) -> usize {
        if self.result.is_empty() {
            0
        } else {
            self.result.len() + 1
        }
    }
}

struct Simplifier {
    arena: Vec<Segment>,
    in_input: Vec<bool>,
    in_output: Vec<bool>,
    lines: Vec<Line>,
    tolerance: f64,
}

impl Simplifier {
    fn push(&mut self, seg: Segment) -> usize {
        self.arena.push(seg);
        self.in_input.push(false);
        self.in_output.push(false);
        self.arena.len() - 1
    }

    /// `LineSegmentIndex::query` then the caller's test, over the input (`output == false`) or output index.
    fn any_in_index(
        &self,
        output: bool,
        query: (Point2, Point2),
        mut test: impl FnMut(usize) -> bool,
    ) -> bool {
        let index = if output {
            &self.in_output
        } else {
            &self.in_input
        };
        (0..self.arena.len()).any(|id| {
            index[id] && {
                let s = self.arena[id];
                envelopes_meet(s.p0, s.p1, query.0, query.1) && test(id)
            }
        })
    }

    /// `TaggedLineStringSimplifier::hasInvalidIntersection`.
    fn has_invalid_intersection(&self, id: usize, flat: (Point2, Point2)) -> bool {
        let s = self.arena[id];
        if (same(s.p0, flat.0) && same(s.p1, flat.1)) || (same(s.p0, flat.1) && same(s.p1, flat.0))
        {
            return true;
        }
        Intersection::compute(s.p0, s.p1, flat.0, flat.1).is_interior()
    }

    fn has_output_intersection(&self, flat: (Point2, Point2)) -> bool {
        self.any_in_index(true, flat, |id| self.has_invalid_intersection(id, flat))
    }

    /// `TaggedLineStringSimplifier::hasInputIntersection`, with `exclude` the line and section being collapsed.
    fn has_input_intersection(
        &self,
        exclude: Option<(usize, usize, usize)>,
        flat: (Point2, Point2),
    ) -> bool {
        self.any_in_index(false, flat, |id| {
            if !self.has_invalid_intersection(id, flat) {
                return false;
            }
            // an intersection with a segment of the section being collapsed does not count
            !exclude.is_some_and(|(line, start, end)| {
                is_in_line_section(line, start, end, &self.arena[id])
            })
        })
    }

    /// `TaggedLineString::getComponentPoint`.
    fn component_point(&self, line: usize) -> Point2 {
        let l = &self.lines[line];
        match l.result.first() {
            Some(&id) => self.arena[id].p0,
            None => l.pts[1],
        }
    }

    /// `ComponentJumpChecker::hasJump` for a section `start..=end` of `line`.
    fn has_jump_section(
        &self,
        line: usize,
        start: usize,
        end: usize,
        seg: (Point2, Point2),
    ) -> bool {
        let pts = &self.lines[line].pts;
        let Some(env) = Envelope::of_points(&pts[start..=end]) else {
            return false;
        };
        (0..self.lines.len()).any(|comp| {
            if comp == line {
                return false;
            }
            let pt = self.component_point(comp);
            if !env.covers_point(pt) {
                return false;
            }
            let mut section = RayCrossingCounter::new(pt);
            for i in start..end {
                section.count_segment(pts[i], pts[i + 1]);
            }
            let mut flat = RayCrossingCounter::new(pt);
            flat.count_segment(seg.0, seg.1);
            section.count() % 2 != flat.count() % 2
        })
    }

    /// `ComponentJumpChecker::hasJump` for two consecutive segments.
    fn has_jump_pair(
        &self,
        line: usize,
        seg1: Segment,
        seg2: Segment,
        seg: (Point2, Point2),
    ) -> bool {
        let mut env = Envelope::of(seg1.p0, seg1.p1);
        env.expand(seg2.p0);
        env.expand(seg2.p1);
        (0..self.lines.len()).any(|comp| {
            if comp == line {
                return false;
            }
            let pt = self.component_point(comp);
            if !env.covers_point(pt) {
                return false;
            }
            let mut section = RayCrossingCounter::new(pt);
            section.count_segment(seg1.p0, seg1.p1);
            section.count_segment(seg2.p0, seg2.p1);
            let mut flat = RayCrossingCounter::new(pt);
            flat.count_segment(seg.0, seg.1);
            section.count() % 2 != flat.count() % 2
        })
    }

    /// `TaggedLineStringSimplifier::isTopologyValid` for a section.
    fn is_topology_valid_section(
        &self,
        line: usize,
        start: usize,
        end: usize,
        flat: (Point2, Point2),
    ) -> bool {
        if self.has_output_intersection(flat) {
            return false;
        }
        if self.has_input_intersection(Some((line, start, end)), flat) {
            return false;
        }
        !self.has_jump_section(line, start, end, flat)
    }

    /// `TaggedLineStringSimplifier::simplify`.
    fn simplify_line(&mut self, line: usize) {
        let n = self.lines[line].pts.len();
        if n == 0 {
            return;
        }
        self.simplify_section(line, 0, n - 1, 0);
        let pts = &self.lines[line].pts;
        let closed_ring = pts.len() >= 4 && same(pts[0], pts[pts.len() - 1]);
        if self.lines[line].is_ring && closed_ring {
            self.simplify_ring_endpoint(line);
        }
    }

    fn add_copy_to_result(&mut self, line: usize, k: usize) {
        let original = self.arena[self.lines[line].segs[k]];
        let id = self.push(original);
        self.lines[line].result.push(id);
    }

    /// `TaggedLineStringSimplifier::simplifySection`.
    fn simplify_section(&mut self, line: usize, i: usize, j: usize, depth: usize) {
        let depth = depth + 1;
        if i + 1 == j {
            self.add_copy_to_result(line, i);
            return;
        }
        let mut valid = true;
        let l = &self.lines[line];
        if l.result_size() < l.minimum_size {
            let worst_case_size = depth + 1;
            if worst_case_size < l.minimum_size {
                valid = false;
            }
        }
        let (furthest, distance) = find_furthest_point(&l.pts, i, j);
        if distance < 0.0 {
            for k in i..j {
                self.add_copy_to_result(line, k);
            }
            return;
        }
        if distance > self.tolerance {
            valid = false;
        }
        if valid {
            let pts = &self.lines[line].pts;
            valid = self.is_topology_valid_section(line, i, j, (pts[i], pts[j]));
        }
        if valid {
            // flatten
            let pts = &self.lines[line].pts;
            let (p0, p1) = (pts[i], pts[j]);
            let id = self.push(Segment {
                p0,
                p1,
                parent: None,
                index: 0,
            });
            self.in_output[id] = true;
            for k in i..j {
                let seg = self.lines[line].segs[k];
                self.in_input[seg] = false;
            }
            self.lines[line].result.push(id);
            return;
        }
        self.simplify_section(line, i, furthest, depth);
        self.simplify_section(line, furthest, j, depth);
    }

    /// `TaggedLineStringSimplifier::simplifyRingEndpoint`.
    fn simplify_ring_endpoint(&mut self, line: usize) {
        let l = &self.lines[line];
        if l.result_size() <= l.minimum_size {
            return;
        }
        let first_id = l.result[0];
        let last_id = l.result[l.result.len() - 1];
        let (first, last) = (self.arena[first_id], self.arena[last_id]);
        let simp = (last.p0, first.p1);
        let end_pt = first.p0;
        if point_to_segment(end_pt, simp.0, simp.1) <= self.tolerance
            && self.is_topology_valid_pair(line, first, last, simp)
        {
            for id in [first_id, last_id] {
                self.in_input[id] = false;
                self.in_output[id] = false;
            }
            // `TaggedLineString::removeRingEndpoint`
            self.arena[first_id].p0 = last.p0;
            self.lines[line].result.pop();
            self.in_output[first_id] = true;
        }
    }

    /// `TaggedLineStringSimplifier::isTopologyValid` for the ring endpoint.
    fn is_topology_valid_pair(
        &self,
        line: usize,
        seg1: Segment,
        seg2: Segment,
        flat: (Point2, Point2),
    ) -> bool {
        if orientation_index(flat.0, flat.1, seg1.p0) == STRAIGHT {
            return true;
        }
        if self.has_output_intersection(flat) {
            return false;
        }
        if self.has_input_intersection(None, flat) {
            return false;
        }
        !self.has_jump_pair(line, seg1, seg2, flat)
    }

    /// `TaggedLineString::getResultCoordinates`.
    fn result_coordinates(&self, line: usize) -> Vec<Point2> {
        let result = &self.lines[line].result;
        let mut pts: Vec<Point2> = result.iter().map(|&id| self.arena[id].p0).collect();
        if let Some(&last) = result.last() {
            pts.push(self.arena[last].p1);
        }
        pts
    }
}

/// `TaggedLineStringSimplifier::isInLineSection`.
fn is_in_line_section(line: usize, start: usize, end: usize, seg: &Segment) -> bool {
    if seg.parent != Some(line) {
        return false;
    }
    let index = seg.index;
    if start <= end {
        index >= start && index < end
    } else {
        index >= start || index <= end
    }
}

/// `TaggedLineStringSimplifier::findFurthestPoint`: the index and distance of the point of `i+1..j` furthest from
/// the segment `i`→`j`, the first among equals; `(i, -1)` when there is none.
fn find_furthest_point(pts: &[Point2], i: usize, j: usize) -> (usize, f64) {
    let (a, b) = (pts[i], pts[j]);
    let mut max_dist = -1.0;
    let mut max_index = i;
    for (k, &p) in pts.iter().enumerate().take(j).skip(i + 1) {
        let distance = point_to_segment(p, a, b);
        if distance > max_dist {
            max_dist = distance;
            max_index = k;
        }
    }
    (max_index, max_dist)
}

fn closed(ring: &Ring2D) -> Vec<Point2> {
    let mut pts = ring.points.clone();
    if let Some(&first) = pts.first() {
        pts.push(first);
    }
    pts
}

/// `TopologyPreservingSimplifier::simplify(polygon, tolerance)`: the polygon simplified by `tolerance` with its
/// topology kept, ring for ring (shell first, then the holes, in order) and vertex for vertex as GEOS gives it,
/// each ring closed implicitly as in `gcodile-model`. `None` when GEOS's result is not a polygon: a ring that comes
/// out with fewer than four points (GEOS then returns a collection of its rings). An empty polygon comes back as
/// it is. `tolerance` must not be negative (GEOS throws).
#[must_use]
pub fn topology_preserving_simplify(polygon: &Polygon2D, tolerance: f64) -> Option<Polygon2D> {
    if polygon.outer.points.is_empty() {
        return Some(polygon.clone());
    }
    let mut simp = Simplifier {
        arena: Vec::new(),
        in_input: Vec::new(),
        in_output: Vec::new(),
        lines: Vec::new(),
        tolerance,
    };
    // `LineStringMapBuilderFilter`: the shell, then the holes; empty rings are skipped
    let rings: Vec<&Ring2D> = core::iter::once(&polygon.outer)
        .chain(&polygon.holes)
        .collect();
    let mut line_of = Vec::with_capacity(rings.len());
    for ring in &rings {
        if ring.points.is_empty() {
            line_of.push(None);
            continue;
        }
        let pts = closed(ring);
        let line = simp.lines.len();
        let mut segs = Vec::with_capacity(pts.len() - 1);
        for (i, w) in pts.windows(2).enumerate() {
            segs.push(simp.push(Segment {
                p0: w[0],
                p1: w[1],
                parent: Some(line),
                index: i,
            }));
        }
        // a LinearRing is closed, so its minimum size is 4
        simp.lines.push(Line {
            pts,
            segs,
            result: Vec::new(),
            minimum_size: 4,
            is_ring: true,
        });
        line_of.push(Some(line));
    }
    // `TaggedLinesSimplifier::simplify`: every segment into the input index first, then line by line
    for line in &simp.lines {
        for &id in &line.segs {
            simp.in_input[id] = true;
        }
    }
    for line in 0..simp.lines.len() {
        simp.simplify_line(line);
    }
    // `GeometryTransformer::transformPolygon`
    let mut out = Vec::with_capacity(rings.len());
    for line in line_of {
        let pts = match line {
            Some(line) => simp.result_coordinates(line),
            None => Vec::new(),
        };
        out.push(pts);
    }
    let mut out = out.into_iter();
    let shell = out.next()?;
    if shell.len() < 4 {
        return None;
    }
    let mut holes = Vec::new();
    for pts in out {
        if pts.is_empty() {
            continue;
        }
        if pts.len() < 4 {
            return None;
        }
        holes.push(open(pts));
    }
    Some(Polygon2D {
        outer: open(shell),
        holes,
    })
}

fn open(mut pts: Vec<Point2>) -> Ring2D {
    pts.pop();
    Ring2D { points: pts }
}
