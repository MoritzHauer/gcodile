//! Rows, ladders and the line work around them, the native twin of `gcodile/passes.py` (everything but `Cutting`,
//! which is in `walk`): `polylines`, `hatch`, `serpentine`, `cut_rows`, `ladder` and `cut_chains`, on lines
//! clipped by a [`Region`] (phase 5a, V-carve sub-slice 3).
//!
//! Where Python asks GEOS for a line's intersection with an area, or for `line_merge`, this does the same on plain
//! segments: a segment is cut where it crosses the area's rings and each piece is judged by its midpoint.

use std::collections::BTreeMap;

use gcodile_model::Region;
use gcodile_model::numeric::Hypot;

use crate::walk::Cutting;

/// mm: longest feed move at depth between two floor rows (`passes.py:LINK`).
pub const LINK: f64 = 10.0;
/// mm: a corner's ladder pass carries on from the one above only this close to its end (`passes.py:NEAR`).
pub const NEAR: f64 = 1.0;

/// A 2D point.
pub type Pt = [f64; 2];
/// A 2D polyline.
pub type Poly = Vec<Pt>;
/// Passes cut one after the other without lifting: (depth, points).
pub type Chain = Vec<(f64, Poly)>;

/// mm: a point this close to a ring's segment lies on the boundary.
const ON_EDGE: f64 = 1e-9;

fn dist(a: Pt, b: Pt) -> f64 {
    (a[0] - b[0]).hypot_exact(a[1] - b[1])
}

/// `dist(a, b) < r` (`strict`) or `dist(a, b) <= r`, for `r` above 0. The `hypot` is at least the larger coordinate
/// difference, so only a pair that close in both coordinates needs it; the answer is the one it gives.
fn within(a: Pt, b: Pt, r: f64, strict: bool) -> bool {
    let (dx, dy) = (a[0] - b[0], a[1] - b[1]);
    if dx.abs().max(dy.abs()) > r * (1.0 + 1e-9) {
        return false;
    }
    let d = dx.hypot_exact(dy);
    if strict { d < r } else { d <= r }
}

/// A ring's points with its closing point (GEOS's closed ring).
pub(crate) fn closed(points: impl Iterator<Item = Pt>) -> Poly {
    let mut pts: Poly = points.collect();
    if pts.len() > 1 && pts.first() != pts.last() {
        pts.push(pts[0]);
    }
    pts
}

/// Every ring of the region as a closed polyline (`region.boundary`).
#[must_use]
pub fn boundary_lines(region: &Region) -> Vec<Poly> {
    region
        .polygons
        .iter()
        .flat_map(|p| std::iter::once(&p.outer).chain(&p.holes))
        .map(|r| closed(r.points.iter().map(|q| [q.x, q.y])))
        .filter(|r| r.len() >= 2)
        .collect()
}

/// Where a point lies against a region.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Loc {
    Exterior,
    Boundary,
    Interior,
}

/// `den.abs() > 1e-14 * (r * s[0].hypot_exact(s[1]))` (`r` is a length): the `hypot` lies between the larger coordinate and
/// that times the root of 2, so only a `den` between the two products needs it.
fn not_parallel(den: f64, r: f64, s: [f64; 2]) -> bool {
    let m = s[0].abs().max(s[1].abs());
    let (lo, hi) = (
        1e-14 * (r * m) * (1.0 - 1e-9),
        1e-14 * (r * m) * 1.4143 * (1.0 + 1e-9),
    );
    if den.abs() > hi {
        return true;
    }
    if den.abs() <= lo {
        return false;
    }
    den.abs() > 1e-14 * (r * s[0].hypot_exact(s[1]))
}

/// Whether `p` lies within `tol` of the segment `a`-`b`.
fn near_segment(p: Pt, a: Pt, b: Pt, tol: f64) -> bool {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let len2 = dx * dx + dy * dy;
    let t = if len2 > 0.0 {
        (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len2).clamp(0.0, 1.0)
    } else {
        0.0
    };
    within(
        [p[0] - a[0] - t * dx, p[1] - a[1] - t * dy],
        [0.0, 0.0],
        tol,
        false,
    )
}

/// A region's rings for point and segment tests: the segments on a uniform grid, so that a test looks at the
/// segments near it only.
pub struct Rings {
    rings: Vec<Poly>,
    edges: Vec<(Pt, Pt)>,
    cells: Vec<Vec<u32>>,
    /// Per edge, the first cell of its box in x and y: a query visits an edge in the one cell where its box meets the
    /// query's box first, so no edge is seen twice and nothing is sorted.
    first: Vec<(u32, u32)>,
    origin: Pt,
    size: f64,
    nx: usize,
    ny: usize,
}

impl Rings {
    #[must_use]
    pub fn new(region: &Region) -> Self {
        let rings = boundary_lines(region);
        let edges: Vec<(Pt, Pt)> = rings
            .iter()
            .flat_map(|r| r.windows(2).map(|w| (w[0], w[1])))
            .collect();
        let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
        for (a, b) in &edges {
            for p in [a, b] {
                for k in 0..2 {
                    lo[k] = lo[k].min(p[k]);
                    hi[k] = hi[k].max(p[k]);
                }
            }
        }
        if edges.is_empty() {
            return Self {
                rings,
                edges,
                cells: vec![],
                first: vec![],
                origin: [0.0; 2],
                size: 1.0,
                nx: 0,
                ny: 0,
            };
        }
        let (w, h) = ((hi[0] - lo[0]).max(1e-6), (hi[1] - lo[1]).max(1e-6));
        let size = (w * h / edges.len() as f64)
            .sqrt()
            .max(w.max(h) / 512.0)
            .max(1e-6)
            * 2.0;
        let (nx, ny) = (
            ((w / size).ceil() as usize + 1).max(1),
            ((h / size).ceil() as usize + 1).max(1),
        );
        let edges_len = edges.len();
        let mut me = Self {
            rings,
            edges,
            cells: vec![Vec::new(); nx * ny],
            first: Vec::with_capacity(edges_len),
            origin: lo,
            size,
            nx,
            ny,
        };
        for i in 0..me.edges.len() {
            let (a, b) = me.edges[i];
            let (x0, x1) = (a[0].min(b[0]) - ON_EDGE, a[0].max(b[0]) + ON_EDGE);
            let (y0, y1) = (a[1].min(b[1]) - ON_EDGE, a[1].max(b[1]) + ON_EDGE);
            let (ix0, ix1, iy0, iy1) = (me.ix(x0), me.ix(x1), me.iy(y0), me.iy(y1));
            me.first.push((ix0 as u32, iy0 as u32));
            for iy in iy0..=iy1 {
                for ix in ix0..=ix1 {
                    me.cells[iy * nx + ix].push(i as u32);
                }
            }
        }
        me
    }

    fn ix(&self, x: f64) -> usize {
        (((x - self.origin[0]) / self.size).floor().max(0.0) as usize).min(self.nx - 1)
    }

    fn iy(&self, y: f64) -> usize {
        (((y - self.origin[1]) / self.size).floor().max(0.0) as usize).min(self.ny - 1)
    }

    /// Calls `f` with every segment whose cells the box touches, once each, in no particular order, until `f` returns
    /// `false`; whether it ran to the end.
    fn visit_box(&self, lo: Pt, hi: Pt, mut f: impl FnMut(u32) -> bool) -> bool {
        if self.edges.is_empty() {
            return true;
        }
        let (ix0, ix1, iy0, iy1) = (
            self.ix(lo[0]),
            self.ix(hi[0]),
            self.iy(lo[1]),
            self.iy(hi[1]),
        );
        for iy in iy0..=iy1 {
            for ix in ix0..=ix1 {
                for &i in &self.cells[iy * self.nx + ix] {
                    // an edge sits in every cell of its box: take it where that box meets the query's first
                    let (fx, fy) = self.first[i as usize];
                    if (fx as usize).max(ix0) == ix && (fy as usize).max(iy0) == iy && !f(i) {
                        return false;
                    }
                }
            }
        }
        true
    }

    /// Whether the region holds nothing.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.edges.is_empty()
    }

    /// `locate(p)`: even-odd crossing count over all rings, with a ring's own segments counting as the boundary.
    #[must_use]
    pub fn locate(&self, p: Pt) -> Loc {
        if self.edges.is_empty() {
            return Loc::Exterior;
        }
        let on_edge = !self.visit_box(
            [p[0] - ON_EDGE, p[1] - ON_EDGE],
            [p[0] + ON_EDGE, p[1] + ON_EDGE],
            |i| {
                let (a, b) = self.edges[i as usize];
                !near_segment(p, a, b, ON_EDGE)
            },
        );
        if on_edge {
            return Loc::Boundary;
        }
        let mut inside = false;
        self.visit_box([p[0], p[1]], [f64::INFINITY, p[1]], |i| {
            let (a, b) = self.edges[i as usize];
            if (a[1] > p[1]) != (b[1] > p[1]) {
                let x = a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]);
                if x > p[0] {
                    inside = !inside;
                }
            }
            true
        });
        if inside { Loc::Interior } else { Loc::Exterior }
    }

    /// The parameters `0 < t < 1` where segment `a`-`b` meets a ring's segment, collinear overlaps by their ends.
    fn crossings(&self, a: Pt, b: Pt) -> Vec<f64> {
        let r = [b[0] - a[0], b[1] - a[1]];
        let rr = r[0] * r[0] + r[1] * r[1];
        let mut ts = Vec::new();
        let lo = [a[0].min(b[0]), a[1].min(b[1])];
        let hi = [a[0].max(b[0]), a[1].max(b[1])];
        self.visit_box(lo, hi, |i| {
            let (c, d) = self.edges[i as usize];
            let s = [d[0] - c[0], d[1] - c[1]];
            let den = r[0] * s[1] - r[1] * s[0];
            let ac = [c[0] - a[0], c[1] - a[1]];
            if not_parallel(den, rr.sqrt(), s) {
                let t = (ac[0] * s[1] - ac[1] * s[0]) / den;
                let u = (ac[0] * r[1] - ac[1] * r[0]) / den;
                if (0.0..=1.0).contains(&u) && t > 0.0 && t < 1.0 {
                    ts.push(t);
                }
            } else if rr > 0.0 && (ac[0] * r[1] - ac[1] * r[0]).abs() <= ON_EDGE * rr.sqrt() {
                for q in [c, d] {
                    let t = ((q[0] - a[0]) * r[0] + (q[1] - a[1]) * r[1]) / rr;
                    if t > 0.0 && t < 1.0 {
                        ts.push(t);
                    }
                }
            }
            true
        });
        ts.sort_by(f64::total_cmp);
        ts
    }

    /// The pieces of segment `a`-`b` with where each lies: (t0, t1, location of its midpoint).
    fn pieces(&self, a: Pt, b: Pt) -> Vec<(f64, f64, Loc)> {
        let mut ts = vec![0.0];
        ts.extend(self.crossings(a, b));
        ts.push(1.0);
        let at = |t: f64| -> Pt {
            if t == 0.0 {
                a
            } else if t == 1.0 {
                b
            } else {
                [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]
            }
        };
        let mut out = Vec::new();
        for w in ts.windows(2) {
            if w[1] - w[0] <= 0.0 {
                continue;
            }
            let (p, q) = (at(w[0]), at(w[1]));
            if within(p, q, 1e-12, true) {
                continue;
            }
            out.push((
                w[0],
                w[1],
                self.locate([(p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0]),
            ));
        }
        out
    }

    /// Whether the segment (or the point, when its ends coincide) lies within the region, boundary included.
    #[must_use]
    pub fn covers_link(&self, a: Pt, b: Pt) -> bool {
        if within(a, b, 1e-12, false) {
            return self.locate(a) != Loc::Exterior;
        }
        if self.locate(a) == Loc::Exterior || self.locate(b) == Loc::Exterior {
            return false;
        }
        self.pieces(a, b)
            .iter()
            .all(|&(_, _, l)| l != Loc::Exterior)
    }

    /// The parts of the polylines inside the region (boundary counts as inside), or outside it, as polylines;
    /// pieces that run on across a vertex stay one polyline.
    #[must_use]
    pub fn clip(&self, lines: &[Poly], inside: bool) -> Vec<Poly> {
        let mut out: Vec<Poly> = Vec::new();
        for line in lines {
            let from = out.len();
            let mut cur: Option<Poly> = None;
            for w in line.windows(2) {
                let (a, b) = (w[0], w[1]);
                for (t0, t1, loc) in self.pieces(a, b) {
                    let keep = if inside {
                        loc != Loc::Exterior
                    } else {
                        loc == Loc::Exterior
                    };
                    if keep {
                        let at = |t: f64| -> Pt {
                            if t == 0.0 {
                                a
                            } else if t == 1.0 {
                                b
                            } else {
                                [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]
                            }
                        };
                        let (p, q) = (at(t0), at(t1));
                        match cur.as_mut() {
                            Some(c) if c.last().is_some_and(|&l| within(l, p, 1e-12, true)) => {
                                c.push(q)
                            }
                            _ => {
                                if let Some(c) = cur.take() {
                                    out.push(c);
                                }
                                cur = Some(vec![p, q]);
                            }
                        }
                    } else if let Some(c) = cur.take() {
                        out.push(c);
                    }
                }
            }
            if let Some(c) = cur.take() {
                out.push(c);
            }
            // a ring that starts and ends inside comes back in two pieces: join them at its start
            if out.len() - from >= 2 && line.first() == line.last() {
                let (head, tail) = (out[from].clone(), out[out.len() - 1].clone());
                if head.first() == line.first() && tail.last() == line.first() {
                    let mut joined = tail;
                    joined.extend_from_slice(&head[1..]);
                    out.remove(from);
                    let n = out.len() - 1;
                    out[n] = joined;
                }
            }
        }
        out
    }
}

type Key = (u64, u64);

fn key(p: Pt) -> Key {
    (p[0].to_bits(), p[1].to_bits())
}

/// The sort order of GEOS's node map: x, then y.
fn node_order(a: Pt, b: Pt) -> core::cmp::Ordering {
    a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1]))
}

/// `shapely.line_merge` (GEOS `LineMerger`): lines joined where exactly two of them end at a point, each result
/// started at the lowest end point that is no such junction, loops at their lowest point.
#[must_use]
pub fn line_merge(lines: &[Poly]) -> Vec<Poly> {
    let lines: Vec<&Poly> = lines.iter().filter(|l| l.len() >= 2).collect();
    // directed edges leaving each node: (edge, forward)
    let mut nodes: BTreeMap<Key, (Pt, Vec<(usize, bool)>)> = BTreeMap::new();
    let mut ordered: Vec<Key> = Vec::new();
    for (i, l) in lines.iter().enumerate() {
        let (a, b) = (l[0], l[l.len() - 1]);
        for (p, fwd) in [(a, true), (b, false)] {
            nodes
                .entry(key(p))
                .or_insert_with(|| (p, Vec::new()))
                .1
                .push((i, fwd));
        }
    }
    ordered.extend(nodes.keys().copied());
    ordered.sort_by(|a, b| node_order(nodes[a].0, nodes[b].0));
    let angle = |&(i, fwd): &(usize, bool)| -> f64 {
        let l = lines[i];
        let (p, q) = if fwd {
            (l[0], l[1])
        } else {
            (l[l.len() - 1], l[l.len() - 2])
        };
        let a = (q[1] - p[1]).atan2(q[0] - p[0]);
        if a < 0.0 {
            a + 2.0 * core::f64::consts::PI
        } else {
            a
        }
    };
    for (_, out) in nodes.values_mut() {
        out.sort_by(|a, b| angle(a).total_cmp(&angle(b)));
    }
    let mut marked = vec![false; lines.len()];
    let mut result: Vec<Poly> = Vec::new();
    let end_of = |i: usize, fwd: bool| -> Pt {
        if fwd {
            lines[i][lines[i].len() - 1]
        } else {
            lines[i][0]
        }
    };
    let mut build = |start: (usize, bool), marked: &mut Vec<bool>| {
        let mut pts: Poly = Vec::new();
        let mut cur = start;
        loop {
            let l = lines[cur.0];
            let seg: Vec<Pt> = if cur.1 {
                l.to_vec()
            } else {
                l.iter().rev().copied().collect()
            };
            if pts.is_empty() {
                pts.extend(seg);
            } else {
                pts.extend(seg.into_iter().skip(1));
            }
            marked[cur.0] = true;
            let to = end_of(cur.0, cur.1);
            let out = &nodes[&key(to)].1;
            if out.len() != 2 {
                break;
            }
            // the other directed edge at the node
            let next = *out
                .iter()
                .find(|&&(j, f)| !(j == cur.0 && f != cur.1))
                .unwrap_or(&out[0]);
            if next == start {
                break;
            }
            cur = next;
        }
        result.push(pts);
    };
    for k in &ordered {
        let out = nodes[k].1.clone();
        if out.len() != 2 {
            for e in out {
                if !marked[e.0] {
                    build(e, &mut marked);
                }
            }
        }
    }
    for k in &ordered {
        let out = nodes[k].1.clone();
        for e in out {
            if !marked[e.0] {
                build(e, &mut marked);
            }
        }
    }
    result
}

/// `passes.py:polylines`: the lines of an intersection as point arrays, pieces that touch joined, those of 1e-7 mm
/// or less left out.
#[must_use]
pub fn polylines(lines: &[Poly]) -> Vec<Poly> {
    line_merge(lines)
        .into_iter()
        .filter(|l| l.windows(2).map(|w| dist(w[0], w[1])).sum::<f64>() > 1e-7)
        .collect()
}

/// `passes.py:hatch`: rows across a region, `spacing` apart, from its front edge.
#[must_use]
pub fn hatch(region: &Region, spacing: f64) -> Vec<Poly> {
    let rings = Rings::new(region);
    if rings.is_empty() {
        return Vec::new();
    }
    let (mut x0, mut y0, mut x1, mut y1) = (
        f64::INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::NEG_INFINITY,
    );
    for r in &rings.rings {
        for p in r {
            x0 = x0.min(p[0]);
            x1 = x1.max(p[0]);
            y0 = y0.min(p[1]);
            y1 = y1.max(p[1]);
        }
    }
    let n = ((y1 + spacing - y0) / spacing).ceil().max(0.0) as usize;
    let mut rows = Vec::new();
    for k in 0..n {
        let y = y0 + k as f64 * spacing;
        let line = vec![[x0 - 1.0, y], [x1 + 1.0, y]];
        rows.extend(polylines(&rings.clip(&[line], true)));
    }
    rows
}

/// `passes.py:serpentine`: rows joined into paths, the nearest row end next. Two rows are joined by a straight
/// move at depth only where that move stays inside `reach` (the region being cleared, out by 1e-6 mm).
#[must_use]
pub fn serpentine(rows: &[Poly], reach: &Rings, start: Pt) -> Vec<Poly> {
    if rows.is_empty() {
        return Vec::new();
    }
    let mut left = vec![true; rows.len()];
    let mut here = start;
    let mut paths: Vec<Vec<Poly>> = Vec::new();
    for _ in 0..rows.len() {
        // the nearest row end, the first of equals (numpy's `argmin`)
        let mut best = (f64::INFINITY, 0, 0);
        for (i, r) in rows.iter().enumerate() {
            if !left[i] {
                continue;
            }
            for (k, end) in [r[0], r[r.len() - 1]].into_iter().enumerate() {
                let d = dist(end, here);
                if d < best.0 {
                    best = (d, i, k);
                }
            }
        }
        let (gap, i, k) = best;
        let row: Poly = if k == 1 {
            rows[i].iter().rev().copied().collect()
        } else {
            rows[i].clone()
        };
        match paths.last_mut() {
            Some(p) if gap <= LINK && reach.covers_link(here, row[0]) => p.push(row.clone()),
            _ => paths.push(vec![row.clone()]),
        }
        left[i] = false;
        here = row[row.len() - 1];
    }
    paths.into_iter().map(|p| p.concat()).collect()
}

/// `passes.py:cut_rows`: cut paths at `depth`. With a stepdown each path is cut back and forth, one stepdown
/// deeper each way, without lifting.
pub fn cut_rows(c: &mut Cutting, paths: &[Poly], depth: f64, stepdown: Option<f64>, cut: &Rings) {
    for pts in paths {
        let mut pts = pts.clone();
        let levels = match stepdown {
            Some(s) => ((depth / s - 1e-9).ceil() as i64).max(1),
            None => 1,
        };
        for level in 1..=levels {
            let z = match stepdown {
                Some(s) => -((level as f64 * s).min(depth)),
                None => -depth,
            };
            if level == 1 {
                let cut_to = if cut.locate(pts[0]) != Loc::Exterior {
                    -depth
                } else {
                    0.0
                };
                c.enter(pts[0][0], pts[0][1], z, cut_to);
            } else {
                c.to(pts[0][0], pts[0][1], z);
            }
            let rest: Vec<[f64; 3]> = pts[1..].iter().map(|p| [p[0], p[1], z]).collect();
            c.along(&rest);
            pts.reverse();
        }
    }
    c.lift();
}

/// `passes.py:ladder`: passes of rising depth as chains. A pass carries on from the end of a pass one level above
/// when it starts within `near` of it and the straight move between them, made at the upper level, is clear there
/// (`clear(level, a, b)`).
pub fn ladder(
    depths: &[f64],
    levels: &[Vec<Poly>],
    clear: &dyn Fn(usize, Pt, Pt) -> bool,
    near: f64,
) -> Vec<Chain> {
    let mut chains: Vec<Chain> = Vec::new();
    let mut above: Vec<usize> = Vec::new();
    for (k, parts) in levels.iter().enumerate() {
        let mut here: Vec<usize> = Vec::new();
        for pts in parts {
            let mut best: Option<(f64, usize, bool)> = None;
            for &ci in &above {
                if here.contains(&ci) {
                    continue;
                }
                let tail = &chains[ci][chains[ci].len() - 1].1;
                let end = tail[tail.len() - 1];
                let last = pts[pts.len() - 1];
                // a pass whose ends are both past `near` in x or y alone is not a candidate: no `hypot` for it
                let far =
                    |q: Pt| (end[0] - q[0]).abs().max((end[1] - q[1]).abs()) > near * (1.0 + 1e-9);
                if far(pts[0]) && far(last) {
                    continue;
                }
                let (d0, d1) = (dist(end, pts[0]), dist(end, last));
                let m = d0.min(d1);
                if m <= near && best.is_none_or(|b| m < b.0) {
                    best = Some((m, ci, d1 < d0));
                }
            }
            if let Some((_, ci, flip)) = best {
                let q: Poly = if flip {
                    pts.iter().rev().copied().collect()
                } else {
                    pts.clone()
                };
                let tail = &chains[ci][chains[ci].len() - 1].1;
                let end = tail[tail.len() - 1];
                if clear(k - 1, end, q[0]) {
                    chains[ci].push((depths[k], q));
                    here.push(ci);
                    continue;
                }
            }
            chains.push(vec![(depths[k], pts.clone())]);
            here.push(chains.len() - 1);
        }
        above = here;
    }
    chains
}

/// `passes.py:cut_chains`: cut ladder chains, the nearest next. Inside a chain: over to the next pass at the level
/// of the last, then straight down to its own.
pub fn cut_chains(c: &mut Cutting, chains: Vec<Chain>, start: Pt) {
    let mut todo = chains;
    let mut here = start;
    while !todo.is_empty() {
        let mut best = (f64::INFINITY, 0);
        for (i, ch) in todo.iter().enumerate() {
            let d = dist(here, ch[0].1[0]);
            if d < best.0 {
                best = (d, i);
            }
        }
        let chain = todo.remove(best.1);
        for (n, (depth, pts)) in chain.iter().enumerate() {
            let (x, y) = (pts[0][0], pts[0][1]);
            if n == 0 {
                c.enter(x, y, -depth, -depth);
            } else {
                let z = c.pos.expect("a position")[2];
                c.to(x, y, z);
                c.to(x, y, -depth);
            }
            let rest: Vec<[f64; 3]> = pts[1..].iter().map(|p| [p[0], p[1], -depth]).collect();
            c.along(&rest);
        }
        let last = &chain[chain.len() - 1].1;
        here = last[last.len() - 1];
    }
    c.lift();
}
