//! The V-bit's walk over its final path, the native twin of `gcodile/passes.py:Cutting` and
//! `gcodile/vcarve.py:closed_walk` / `cut_in_levels` (phase 5a).
//!
//! The whole final path is cut several times, each time a stepdown deeper and never below its final depth; each
//! connected part as one closed walk per level, without lifting: branches are run out and back, and the next level
//! starts with a plunge where the walk ended.
//!
//! Where choices are equal, the geometry decides, not an order of node numbers: a walk starts at the deepest end,
//! the left-top one of ends within `TIE` of that depth (`gcodile/ops.py`'s rule, ADR 0016).

use std::collections::HashMap;

use gcodile_model::Move;
use gcodile_model::numeric::Hypot;

use crate::canonical::{TIE, left_top};

/// mm above the stock top where rapids stop and feed moves begin (`gcodile/ops.py`'s `RETRACT`, the same as
/// `gcodile-ops`' `RETRACT`, which a unit test holds it to; this crate does not depend on `gcodile-ops` yet).
const RETRACT: f64 = 1.0;

/// A 3D polyline: final heights (mm, negative into the material).
pub type Line3 = Vec<[f64; 3]>;

/// The moves of one tool, as `gcodile/passes.py:Cutting`: rapids only above the stock, over to a start at safe
/// height, down to `RETRACT` above the top, then a plunge at the plunge feed.
#[derive(Debug, Clone, PartialEq)]
pub struct Cutting {
    pub safe_z: f64,
    pub feed: f64,
    pub plunge: f64,
    pub moves: Vec<Move>,
    pub pos: Option<[f64; 3]>,
    /// mm fed downwards at the plunge feed through space that is already cut.
    pub descent: f64,
}

impl Cutting {
    #[must_use]
    pub const fn new(safe_z: f64, feed: f64, plunge: f64) -> Self {
        Self {
            safe_z,
            feed,
            plunge,
            moves: Vec::new(),
            pos: None,
            descent: 0.0,
        }
    }

    /// Up to the safe height, if below it.
    pub fn lift(&mut self) {
        if let Some([x, y, z]) = self.pos
            && z < self.safe_z
        {
            self.moves.push(rapid(x, y, self.safe_z));
            self.pos = Some([x, y, self.safe_z]);
        }
    }

    /// Go to (x, y, z) from above. `cut_to` = the height the stock is already cut down to here.
    pub fn enter(&mut self, x: f64, y: f64, z: f64, cut_to: f64) {
        self.lift();
        self.moves.push(rapid(x, y, self.safe_z));
        self.moves.push(rapid(x, y, RETRACT));
        self.moves.push(Move {
            x,
            y,
            z,
            feed: Some(self.plunge),
        });
        self.descent += py_max(0.0, -py_max(cut_to, z));
        self.pos = Some([x, y, z]);
    }

    /// Feed in a straight line. Going down, the feed is lowered until the bit sinks no faster than the plunge feed.
    ///
    /// # Panics
    /// When the tool has no position yet (Python asserts the same).
    pub fn to(&mut self, x: f64, y: f64, z: f64) {
        let [px, py, pz] = self.pos.expect("Cutting.to needs a position");
        let (dx, dy, dz) = (x - px, y - py, z - pz);
        let length = (dx * dx + dy * dy + dz * dz).sqrt();
        if length < 1e-9 {
            return;
        }
        let mut feed = self.feed;
        if dz < 0.0 && -dz * feed > self.plunge * length {
            // below 1 um sideways the G-code (3 decimals) shows a plain plunge: give it the plunge feed
            feed = if dx * dx + dy * dy > 1e-6 {
                py_max(1.0, (self.plunge * length / -dz).floor())
            } else {
                self.plunge
            };
        }
        self.moves.push(Move {
            x,
            y,
            z,
            feed: Some(feed),
        });
        self.pos = Some([x, y, z]);
    }

    /// Feed through the points in order.
    pub fn along(&mut self, pts: &[[f64; 3]]) {
        for p in pts {
            self.to(p[0], p[1], p[2]);
        }
    }

    /// Whether the tool stands at (x, y), within `tol` on both axes.
    #[must_use]
    pub fn at(&self, x: f64, y: f64, tol: f64) -> bool {
        self.pos
            .is_some_and(|p| (p[0] - x).abs() <= tol && (p[1] - y).abs() <= tol)
    }
}

const fn rapid(x: f64, y: f64, z: f64) -> Move {
    Move {
        x,
        y,
        z,
        feed: None,
    }
}

/// Python's `max(a, b)`: `a` unless `b` is greater.
pub(crate) fn py_max(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// Python's `min(a, b)`: `a` unless `b` is smaller.
pub(crate) fn py_min(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

/// A walk from `start` back to `start` over every edge of a connected graph: (edge number, forwards), as
/// `gcodile/vcarve.py:closed_walk`. Edges that lead to a dead end are walked out and back; an edge of a loop is
/// walked once where possible. Nodes are numbered `0..n`.
#[must_use]
pub fn closed_walk(edges: &[(usize, usize)], start: usize) -> Vec<(usize, bool)> {
    let n = edges.iter().map(|&(a, b)| a.max(b) + 1).max().unwrap_or(0);
    let mut present = vec![false; n];
    for &(a, b) in edges {
        present[a] = true;
        present[b] = true;
    }
    if edges.is_empty() || start >= n || !present[start] {
        return Vec::new();
    }
    let mut adj: Vec<Vec<(usize, usize)>> = vec![Vec::new(); n];
    for (i, &(a, b)) in edges.iter().enumerate() {
        adj[a].push((i, b));
        adj[b].push((i, a));
    }
    // spanning tree from the start
    let mut parent: Vec<Option<Option<(usize, usize)>>> = vec![None; n];
    parent[start] = Some(None);
    let mut order = vec![start];
    let mut k = 0;
    while k < order.len() {
        let node = order[k];
        for &(i, other) in &adj[node] {
            if parent[other].is_none() {
                parent[other] = Some(Some((i, node)));
                order.push(other);
            }
        }
        k += 1;
    }
    // make every junction even: a junction with an odd number of ways gets its tree edge twice
    let mut degree = vec![0usize; n];
    for &(a, b) in edges {
        degree[a] += 1;
        degree[b] += 1;
    }
    let mut copies = vec![1usize; edges.len()];
    for &node in order.iter().rev() {
        if let Some(Some((i, up))) = parent[node]
            && degree[node] % 2 == 1
        {
            copies[i] += 1;
            degree[node] += 1;
            degree[up] += 1;
        }
    }
    // Hierholzer: follow unused edges until stuck, splice the detours in
    let mut left = copies;
    let mut next = vec![0usize; n];
    let mut stack: Vec<(usize, Option<(usize, bool)>)> = vec![(start, None)];
    let mut walk: Vec<(usize, bool)> = Vec::new();
    while let Some(&(node, came)) = stack.last() {
        while next[node] < adj[node].len() && left[adj[node][next[node]].0] == 0 {
            next[node] += 1;
        }
        if next[node] == adj[node].len() {
            stack.pop();
            if let Some(c) = came {
                walk.push(c);
            }
            continue;
        }
        let (i, other) = adj[node][next[node]];
        left[i] -= 1;
        let (a, b) = edges[i];
        let forwards = if a == b {
            true
        } else {
            a == node && b == other
        };
        stack.push((other, Some((i, forwards))));
    }
    walk.reverse();
    walk
}

/// Edge numbers grouped by connected part, in the order of each part's first edge (`vcarve.py:_components`).
fn components(edges: &[(usize, usize)], n: usize) -> Vec<Vec<usize>> {
    let mut root: Vec<usize> = (0..n).collect();
    let find = |root: &mut Vec<usize>, mut x: usize| {
        while root[x] != x {
            root[x] = root[root[x]];
            x = root[x];
        }
        x
    };
    for &(a, b) in edges {
        let rb = find(&mut root, b);
        let ra = find(&mut root, a);
        root[ra] = rb;
    }
    let mut index: HashMap<usize, usize> = HashMap::new();
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for (i, &(a, _)) in edges.iter().enumerate() {
        let r = find(&mut root, a);
        let g = *index.entry(r).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[g].push(i);
    }
    groups
}

/// The polyline with extra points where its height crosses one of `levels` (`vcarve.py:_split_z`).
fn split_z(pts: &[[f64; 3]], levels: [f64; 2]) -> Line3 {
    let mut out = vec![pts[0]];
    for w in pts.windows(2) {
        let (p, q) = (w[0], w[1]);
        let mut us: Vec<f64> = levels
            .iter()
            .filter(|&&lv| (p[2] - lv) * (q[2] - lv) < 0.0)
            .map(|&lv| (lv - p[2]) / (q[2] - p[2]))
            .collect();
        us.sort_by(f64::total_cmp);
        for u in us {
            if 1e-12 < u && u < 1.0 - 1e-12 {
                out.push([
                    p[0] + u * (q[0] - p[0]),
                    p[1] + u * (q[1] - p[1]),
                    p[2] + u * (q[2] - p[2]),
                ]);
            }
        }
        out.push(q);
    }
    out
}

/// The node numbers of points by their exact (x, y), in the order they are first seen (`cut_in_levels`' `key`).
struct Nodes {
    key: HashMap<(u64, u64), usize>,
    xy: Vec<[f64; 2]>,
}

impl Nodes {
    fn node(&mut self, p: [f64; 3]) -> usize {
        // as Python's float keys: -0.0 is 0.0
        let bits = |v: f64| if v == 0.0 { 0 } else { v.to_bits() };
        let next = self.xy.len();
        let k = *self.key.entry((bits(p[0]), bits(p[1]))).or_insert(next);
        if k == next {
            self.xy.push([p[0], p[1]]);
        }
        k
    }
}

fn dist2(a: [f64; 2], b: [f64; 2]) -> f64 {
    (a[0] - b[0]).hypot_exact(a[1] - b[1])
}

/// Cut 3D polylines (final heights, ends that touch are joined) level by level as closed walks, as
/// `gcodile/vcarve.py:cut_in_levels`. `cut_to` only matters for the count of descents through cut space.
///
/// # Panics
/// When a line has fewer than two points.
pub fn cut_in_levels(c: &mut Cutting, lines: &[Line3], stepdown: f64, cut_to: f64) {
    if lines.is_empty() {
        return;
    }
    let deepest = lines
        .iter()
        .map(|ln| ln.iter().map(|p| p[2]).fold(f64::INFINITY, py_min))
        .fold(f64::INFINITY, py_min);
    #[allow(clippy::cast_possible_truncation)]
    let levels = ((-deepest / stepdown - 1e-9).ceil() as i64).max(1);
    let mut nodes = Nodes {
        key: HashMap::new(),
        xy: Vec::new(),
    };
    let fin: Vec<(usize, usize)> = lines
        .iter()
        .map(|ln| (nodes.node(ln[0]), nodes.node(ln[ln.len() - 1])))
        .collect();
    let groups = components(&fin, nodes.xy.len());
    // nearest part next, starting from the tool's position (or the front left)
    let mut here = c.pos.map_or([0.0, 0.0], |p| [p[0], p[1]]);
    let mut todo: Vec<usize> = (0..groups.len()).collect();
    while !todo.is_empty() {
        let mut best = (f64::NAN, 0usize);
        for (t, &g) in todo.iter().enumerate() {
            let gap = groups[g]
                .iter()
                .map(|&i| {
                    let ln = &lines[i];
                    let (s, e) = (ln[0], ln[ln.len() - 1]);
                    py_min(dist2([s[0], s[1]], here), dist2([e[0], e[1]], here))
                })
                .fold(f64::INFINITY, py_min);
            if t == 0 || gap < best.0 {
                best = (gap, t);
            }
        }
        let g = todo.remove(best.1);
        for level in 1..=levels {
            #[allow(clippy::cast_precision_loss)]
            let (above, floor) = ((-(level - 1)) as f64 * stepdown, (-level) as f64 * stepdown);
            // the stretches that are deeper than the level before, as edges between their end points
            let mut sub: Vec<Line3> = Vec::new();
            for &i in &groups[g] {
                let pts = split_z(&lines[i], [above, floor]);
                let deep: Vec<bool> = pts
                    .windows(2)
                    .map(|w| (w[0][2] + w[1][2]) / 2.0 < above - 1e-9)
                    .collect();
                let mut k = 0;
                while k < deep.len() {
                    if !deep[k] {
                        k += 1;
                        continue;
                    }
                    let mut j = k;
                    while j < deep.len() && deep[j] {
                        j += 1;
                    }
                    sub.push(pts[k..=j].to_vec());
                    k = j;
                }
            }
            if sub.is_empty() {
                break;
            }
            let sub_edges: Vec<(usize, usize)> = sub
                .iter()
                .map(|s| (nodes.node(s[0]), nodes.node(s[s.len() - 1])))
                .collect();
            let mut zmin: HashMap<usize, f64> = HashMap::new();
            for (s, &(a, b)) in sub.iter().zip(&sub_edges) {
                let za = zmin.get(&a).copied().unwrap_or(0.0);
                zmin.insert(a, py_min(za, s[0][2]));
                let zb = zmin.get(&b).copied().unwrap_or(0.0);
                zmin.insert(b, py_min(zb, s[s.len() - 1][2]));
            }
            let mut parts = components(&sub_edges, nodes.xy.len());
            while !parts.is_empty() {
                // carry on where the tool stands if that part goes deeper, else the nearest part
                let at = |c: &Cutting, n: usize| c.at(nodes.xy[n][0], nodes.xy[n][1], 1e-9);
                let stay = c.pos.is_some()
                    && parts.iter().any(|p| {
                        p.iter().any(|&i| {
                            let (a, b) = sub_edges[i];
                            at(c, a) || at(c, b)
                        })
                    });
                let pick = if stay {
                    parts
                        .iter()
                        .position(|p| {
                            p.iter().any(|&i| {
                                let (a, b) = sub_edges[i];
                                at(c, a) || at(c, b)
                            })
                        })
                        .expect("a part where the tool stands")
                } else {
                    let from = c.pos.map_or(here, |p| [p[0], p[1]]);
                    let mut best = (f64::NAN, 0usize);
                    for (t, p) in parts.iter().enumerate() {
                        let d = p
                            .iter()
                            .flat_map(|&i| {
                                let (a, b) = sub_edges[i];
                                [a, b]
                            })
                            .map(|n| dist2(nodes.xy[n], from))
                            .fold(f64::INFINITY, py_min);
                        if t == 0 || d < best.0 {
                            best = (d, t);
                        }
                    }
                    best.1
                };
                let part = parts.remove(pick);
                // by position, as Python's `sorted(..., key=lambda n: xy[n])`
                let mut ends: Vec<usize> = part
                    .iter()
                    .flat_map(|&i| [sub_edges[i].0, sub_edges[i].1])
                    .collect();
                ends.sort_by(|&a, &b| {
                    let (p, q) = (nodes.xy[a], nodes.xy[b]);
                    // Python's float order (-0.0 equals 0.0); two nodes never share a position
                    (p[0], p[1])
                        .partial_cmp(&(q[0], q[1]))
                        .unwrap_or(core::cmp::Ordering::Equal)
                });
                ends.dedup();
                let here_node = if stay {
                    ends.iter().copied().find(|&n| at(c, n))
                } else {
                    None
                };
                let start = here_node.unwrap_or_else(|| deepest_left_top(&ends, &zmin, &nodes.xy));
                let z0 = py_max(zmin[&start], floor);
                let [sx, sy] = nodes.xy[start];
                if here_node.is_some() && c.pos.is_some_and(|p| p[2] <= 0.0) {
                    c.to(sx, sy, z0); // plunge in place to the next level
                } else {
                    c.enter(sx, sy, z0, if level > 1 { above } else { cut_to });
                }
                let local: HashMap<usize, usize> =
                    ends.iter().enumerate().map(|(k, &n)| (n, k)).collect();
                let local_edges: Vec<(usize, usize)> = part
                    .iter()
                    .map(|&i| (local[&sub_edges[i].0], local[&sub_edges[i].1]))
                    .collect();
                for (i, forwards) in closed_walk(&local_edges, local[&start]) {
                    let s = &sub[part[i]];
                    let pts: Line3 = if forwards {
                        s.clone()
                    } else {
                        s.iter().rev().copied().collect()
                    };
                    let clamped: Line3 = pts[1..]
                        .iter()
                        .map(|p| [p[0], p[1], np_maximum(p[2], floor)])
                        .collect();
                    c.along(&clamped);
                }
            }
        }
        if let Some(p) = c.pos {
            here = [p[0], p[1]];
        }
    }
    c.lift();
}

/// `vcarve.py:_deepest_left_top`: the deepest of `ends`, the left-top one of ends within [`TIE`] of that depth.
fn deepest_left_top(ends: &[usize], zmin: &HashMap<usize, f64>, xy: &[[f64; 2]]) -> usize {
    let low = ends.iter().map(|n| zmin[n]).fold(f64::INFINITY, f64::min);
    let deep: Vec<usize> = ends
        .iter()
        .copied()
        .filter(|n| zmin[n] <= low + TIE)
        .collect();
    let pts: Vec<[f64; 2]> = deep.iter().map(|&n| xy[n]).collect();
    deep[left_top(&pts)]
}

/// numpy's `maximum(a, b)` on two numbers that are not NaN.
fn np_maximum(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retract_is_gcodile_ops_one() {
        assert_eq!(RETRACT, gcodile_ops::RETRACT);
    }

    #[test]
    fn a_branch_is_walked_out_and_back() {
        // a path 0 - 1 - 2 from its middle
        let walk = closed_walk(&[(0, 1), (1, 2)], 1);
        assert_eq!(walk, vec![(0, false), (0, true), (1, true), (1, false)]);
    }

    #[test]
    fn a_loop_is_walked_once() {
        let walk = closed_walk(&[(0, 1), (1, 2), (2, 0)], 0);
        assert_eq!(walk, vec![(0, true), (1, true), (2, true)]);
    }

    #[test]
    fn no_walk_from_a_missing_start() {
        assert!(closed_walk(&[(0, 1)], 5).is_empty());
        assert!(closed_walk(&[], 0).is_empty());
    }

    #[test]
    fn a_plunge_is_slowed_to_the_plunge_feed() {
        let mut c = Cutting::new(5.0, 1000.0, 100.0);
        c.enter(0.0, 0.0, 0.0, 0.0);
        c.to(1.0, 0.0, -1.0);
        assert_eq!(c.moves.last().and_then(|m| m.feed), Some(141.0));
        c.to(1.0, 0.0, -2.0);
        assert_eq!(c.moves.last().and_then(|m| m.feed), Some(100.0));
    }
}
