#![allow(
    dead_code, // each test file uses one of the operations
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! The removed-material gate for flat cutters (ADR 0016's hard gate; docs/architecture/target/geometry-and-tolerances.md,
//! "Removed material for flat cutters"). Shared by `profile_parity.rs`, `pocket_parity.rs` and `trace_parity.rs`.
//!
//! Two toolpaths of one case, the recorded Python one and the Rust one, are swept with the real cutter on one grid by
//! `gcodile-verify`'s exact sweep (`sweep::surface`) and compared with one engine-free ideal surface, made from the
//! drawing and the cutter radius alone, with distance fields on the same grid:
//! - the ideal height is `-depth` where the cutter can reach and 0 elsewhere (a flat cutter leaves vertical walls);
//! - Profile: the cutter centre may follow the contour at distance `r` from the outer ring of the part (outside: the
//!   unbounded side; inside: the part itself; on: the ring), so the cut is every point within `r` of that contour, and
//!   a corner or a notch the disc cannot enter stays standing, as an expected leftover and not an error. The tab
//!   cores (cells whose whole reach lies inside a tab span) are at the tab top; the zone around a tab end is left out;
//! - Pocket: the opening of the cutting shape (the shape plus its clearance, islands standing) by the cutter disc,
//!   i.e. every point within `r` of a centre whose distance to the wall is at least `r`;
//! - Trace: every point within `r` of a drawn line.
//!
//! A cell within `2 cells` of an edge of the ideal cut is not judged (the grid cannot say which side it is on).
//!
//! Metrics (a subset of `bench/metrics.py`'s, as far as they mean something for flat cuts; `wall_rms` has no flat
//! counterpart because the walls are vertical, so `floor_rms` stands in for it: the RMS error over the cells that
//! should be cut): `floor_rms`, `max_gouge`, `max_left`, `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2`,
//! `parts_lost`, and the checker's `worst_bite`. Rule per metric: Rust <= Python + max(1e-3, 1 % of Python).

use gcodile_dialect::Segment;
use gcodile_model::{Finding, Point2, Tool, Toolpath, canonical_code};
use gcodile_verify::sweep::{cuts_from_segments, surface};

/// A cell counts as cut outside or as uncut beyond this (`bench/metrics.py` `CUT_TOL`).
pub const CUT_TOL: f64 = 0.05;
/// A part whose deepest cut is under this share of its ideal depth is lost (`bench/metrics.py` `LOST`).
const LOST: f64 = 0.5;
pub const CELL: f64 = 0.1;
/// Most cells of a grid; a larger area gets larger cells.
const MAX_CELLS: f64 = 500_000.0;

/// The finding codes whose `value` is the deepest bite of a file (`bench/metrics.py` `BITE_CODES`, ADR 0015).
pub fn worst_bite(findings: &[Finding]) -> Option<f64> {
    findings
        .iter()
        .filter(|f| {
            matches!(
                canonical_code(&f.code),
                "check.cut.too_deep" | "check.info.vbit_cut_depth" | "check.info.cut_depth"
            )
        })
        .filter_map(|f| f.value)
        .fold(None, |m: Option<f64>, v| Some(m.map_or(v, |m| m.max(v))))
}

/// What the operation asked for, in the terms of the ideal surface.
pub enum Ideal<'a> {
    /// The outer ring of the part; `side` is `outside`, `inside` or `on`.
    Profile {
        ring: &'a [Point2],
        side: &'a str,
        tabs: Option<Tabs>,
    },
    /// The shape (islands are holes) and its clearance polygons, all as rings of (outer, holes) per polygon.
    Pocket {
        shape: Vec<Polygon<'a>>,
        clearance: Vec<Polygon<'a>>,
    },
    /// The drawn lines.
    Trace { lines: &'a [Vec<Point2>] },
}

pub type Polygon<'a> = Vec<&'a [Point2]>;

/// Tab centres on the contour, the tab width and the height of the tab top (negative: below the stock top).
pub struct Tabs {
    /// The middle of each tab and whether its span is straight (a bend inside the span gives no exact core).
    pub centres: Vec<(Point2, bool)>,
    pub width: f64,
    pub top: f64,
}

/// The metrics of one toolpath.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Metrics {
    pub floor_rms: f64,
    pub max_gouge: f64,
    pub max_left: f64,
    pub floor_uncut_mm2: f64,
    pub outside_cut_mm2: f64,
    pub area_symdiff_mm2: f64,
    pub parts_lost: f64,
    pub worst_bite: Option<f64>,
}

impl Metrics {
    fn rows(&self, rms: &'static str) -> [(&'static str, f64); 7] {
        [
            (rms, self.floor_rms),
            ("max_gouge", self.max_gouge),
            ("max_left", self.max_left),
            ("floor_uncut_mm2", self.floor_uncut_mm2),
            ("outside_cut_mm2", self.outside_cut_mm2),
            ("area_symdiff_mm2", self.area_symdiff_mm2),
            ("parts_lost", self.parts_lost),
        ]
    }
}

/// The ideal surface on a grid: the cells where it cuts, those not judged, and the height of each cell.
pub struct Ideal2D {
    pub cut: Vec<bool>,
    pub skip: Vec<bool>,
    pub z: Vec<f64>,
}

pub struct Grid {
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
    pub nx: usize,
    pub ny: usize,
}

impl Grid {
    pub fn around(pts: impl Iterator<Item = Point2>, pad: f64) -> Self {
        let (mut x0, mut y0, mut x1, mut y1) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
        for p in pts {
            x0 = x0.min(p.x);
            y0 = y0.min(p.y);
            x1 = x1.max(p.x);
            y1 = y1.max(p.y);
        }
        let (x0, y0, x1, y1) = (x0 - pad, y0 - pad, x1 + pad, y1 + pad);
        let cell = CELL.max(((x1 - x0) * (y1 - y0) / MAX_CELLS).sqrt());
        Self {
            x0,
            y0,
            cell,
            nx: ((x1 - x0) / cell).ceil() as usize,
            ny: ((y1 - y0) / cell).ceil() as usize,
        }
    }

    pub fn len(&self) -> usize {
        self.nx * self.ny
    }

    pub fn index_of(&self, p: Point2) -> Option<usize> {
        let i = ((p.x - self.x0) / self.cell).floor();
        let j = ((p.y - self.y0) / self.cell).floor();
        if i < 0.0 || j < 0.0 || i >= self.nx as f64 || j >= self.ny as f64 {
            None
        } else {
            Some(j as usize * self.nx + i as usize)
        }
    }

    /// The cells under a polyline, sampled twice per cell.
    fn trace(&self, line: &[Point2], mask: &mut [bool]) {
        for w in line.windows(2) {
            let (a, b) = (w[0], w[1]);
            let len = (b.x - a.x).hypot(b.y - a.y);
            let n = (len / (self.cell / 2.0)).ceil().max(1.0) as usize;
            for k in 0..=n {
                let t = k as f64 / n as f64;
                let p = Point2::new(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y));
                if let Some(i) = self.index_of(p) {
                    mask[i] = true;
                }
            }
        }
    }

    /// Even-odd fill of closed rings (their first point need not repeat) into `mask`.
    pub fn fill(&self, rings: &[&[Point2]], mask: &mut [bool]) {
        for j in 0..self.ny {
            let y = self.y0 + (j as f64 + 0.5) * self.cell;
            let mut xs: Vec<f64> = Vec::new();
            for ring in rings {
                let n = ring.len();
                for k in 0..n {
                    let (a, b) = (ring[k], ring[(k + 1) % n]);
                    if (a.y <= y) != (b.y <= y) {
                        xs.push(a.x + (y - a.y) / (b.y - a.y) * (b.x - a.x));
                    }
                }
            }
            xs.sort_by(f64::total_cmp);
            for pair in xs.as_chunks::<2>().0 {
                let i0 = ((pair[0] - self.x0) / self.cell - 0.5).ceil().max(0.0) as usize;
                let i1 = ((pair[1] - self.x0) / self.cell - 0.5).ceil().max(0.0) as usize;
                for i in i0..i1.min(self.nx) {
                    mask[j * self.nx + i] = true;
                }
            }
        }
    }

    /// The cells on either side of a change of `mask` (4-neighbours): the contour of the mask, to half a cell.
    fn contour(&self, mask: &[bool]) -> Vec<bool> {
        let mut out = vec![false; self.len()];
        for j in 0..self.ny {
            for i in 0..self.nx {
                let k = j * self.nx + i;
                for (di, dj) in [(1_i64, 0_i64), (0, 1)] {
                    let (ni, nj) = (i as i64 + di, j as i64 + dj);
                    if ni < self.nx as i64 && nj < self.ny as i64 {
                        let n = nj as usize * self.nx + ni as usize;
                        if mask[k] != mask[n] {
                            out[k] = true;
                            out[n] = true;
                        }
                    }
                }
            }
        }
        out
    }

    /// Distance in mm from every cell centre to the nearest cell of `features` (exact squared distance transform of
    /// Felzenszwalb and Huttenlocher, in cell units, then scaled).
    fn edt(&self, features: &[bool]) -> Vec<f64> {
        const INF: f64 = 1e15;
        let mut d: Vec<f64> = features
            .iter()
            .map(|&f| if f { 0.0 } else { INF })
            .collect();
        let n = self.nx.max(self.ny);
        let (mut f, mut out, mut v, mut z) = (
            vec![0.0; n],
            vec![0.0; n],
            vec![0_usize; n],
            vec![0.0; n + 1],
        );
        for i in 0..self.nx {
            for j in 0..self.ny {
                f[j] = d[j * self.nx + i];
            }
            dt1(&f[..self.ny], &mut out, &mut v, &mut z);
            for j in 0..self.ny {
                d[j * self.nx + i] = out[j];
            }
        }
        for j in 0..self.ny {
            f[..self.nx].copy_from_slice(&d[j * self.nx..(j + 1) * self.nx]);
            dt1(&f[..self.nx], &mut out, &mut v, &mut z);
            d[j * self.nx..(j + 1) * self.nx].copy_from_slice(&out[..self.nx]);
        }
        d.iter().map(|&s| s.sqrt() * self.cell).collect()
    }

    /// The cells of `mask` connected (4-neighbours) to cell `start`.
    pub fn component(&self, mask: &[bool], start: usize) -> Vec<bool> {
        let mut seen = vec![false; self.len()];
        if !mask[start] {
            return seen;
        }
        let mut stack = vec![start];
        seen[start] = true;
        while let Some(k) = stack.pop() {
            let (i, j) = (k % self.nx, k / self.nx);
            let mut next = Vec::with_capacity(4);
            if i > 0 {
                next.push(k - 1);
            }
            if i + 1 < self.nx {
                next.push(k + 1);
            }
            if j > 0 {
                next.push(k - self.nx);
            }
            if j + 1 < self.ny {
                next.push(k + self.nx);
            }
            for n in next {
                if mask[n] && !seen[n] {
                    seen[n] = true;
                    stack.push(n);
                }
            }
        }
        seen
    }
}

fn dt1(f: &[f64], d: &mut [f64], v: &mut [usize], z: &mut [f64]) {
    let n = f.len();
    let mut k = 0;
    v[0] = 0;
    z[0] = f64::NEG_INFINITY;
    z[1] = f64::INFINITY;
    for q in 1..n {
        loop {
            let p = v[k];
            let s =
                ((f[q] + (q * q) as f64) - (f[p] + (p * p) as f64)) / (2.0 * (q as f64 - p as f64));
            if s <= z[k] {
                k -= 1;
            } else {
                k += 1;
                v[k] = q;
                z[k] = s;
                z[k + 1] = f64::INFINITY;
                break;
            }
        }
    }
    k = 0;
    for (q, out) in d.iter_mut().enumerate().take(n) {
        while z[k + 1] < q as f64 {
            k += 1;
        }
        *out = (q as f64 - v[k] as f64).powi(2) + f[v[k]];
    }
}

/// The cells within `r` of the cells of `centres`, and those too close to that edge to judge.
fn reach(grid: &Grid, centres: &[bool], r: f64, margin: f64) -> (Vec<bool>, Vec<bool>) {
    let d = grid.edt(centres);
    (
        d.iter().map(|&x| x <= r).collect(),
        d.iter().map(|&x| (x - r).abs() <= margin).collect(),
    )
}

fn ideal_of(ideal: &Ideal<'_>, grid: &Grid, r: f64, depth: f64) -> Result<Ideal2D, String> {
    let margin = 2.0 * grid.cell;
    let n = grid.len();
    let (cut, mut skip) = match ideal {
        Ideal::Trace { lines } => {
            let mut mask = vec![false; n];
            for line in *lines {
                grid.trace(line, &mut mask);
            }
            reach(grid, &mask, r, margin)
        }
        Ideal::Pocket { shape, clearance } => {
            let mut inside = vec![false; n];
            for poly in shape.iter().chain(clearance) {
                let mut one = vec![false; n];
                grid.fill(poly, &mut one);
                for (m, o) in inside.iter_mut().zip(&one) {
                    *m |= o;
                }
            }
            let wall = grid.edt(&grid.contour(&inside));
            let centres: Vec<bool> = inside
                .iter()
                .zip(&wall)
                .map(|(&i, &w)| i && w >= r)
                .collect();
            if !centres.iter().any(|&c| c) {
                return Err("no centre fits: nothing is cuttable".to_owned());
            }
            reach(grid, &centres, r, margin)
        }
        Ideal::Profile { ring, side, .. } => {
            let mut inside = vec![false; n];
            grid.fill(&[ring], &mut inside);
            if *side == "on" {
                let mut mask = vec![false; n];
                let mut closed = ring.to_vec();
                closed.push(ring[0]);
                grid.trace(&closed, &mut mask);
                reach(grid, &mask, r, margin)
            } else {
                // the wall is the traced ring, not the mask's edge: a slit of less than a cell (the heart's notch)
                // would vanish from the mask
                let mut edge = vec![false; n];
                let mut closed = ring.to_vec();
                closed.push(ring[0]);
                grid.trace(&closed, &mut edge);
                let wall = grid.edt(&edge);
                let want_inside = *side == "inside";
                let free: Vec<bool> = inside
                    .iter()
                    .zip(&wall)
                    .map(|(&i, &w)| (i == want_inside) && w >= r)
                    .collect();
                // the centre path is the contour of the free set: outside, of the part reaching the grid's edge (a
                // closed cavity is no part of the offset's exterior ring); inside, of all of it (the offset must not
                // fall apart, and a neck of one cell would split a 4-connected walk)
                if want_inside && !free.iter().any(|&f| f) {
                    return Err("contour is too small for the tool".to_owned());
                }
                let comp = if want_inside {
                    free
                } else {
                    grid.component(&free, 0)
                };
                reach(grid, &grid.contour(&comp), r, margin)
            }
        }
    };
    let mut z: Vec<f64> = cut.iter().map(|&c| if c { -depth } else { 0.0 }).collect();
    let mut cut = cut;
    if let Ideal::Profile {
        tabs: Some(tabs), ..
    } = ideal
    {
        // the core of a straight tab: every ring point within r of the cell lies in the span, so only the tab top
        // is reachable there
        let core = tabs.width / 2.0 - margin;
        for k in 0..n {
            if !cut[k] && !skip[k] {
                continue;
            }
            let p = Point2::new(
                grid.x0 + ((k % grid.nx) as f64 + 0.5) * grid.cell,
                grid.y0 + ((k / grid.nx) as f64 + 0.5) * grid.cell,
            );
            let (near, straight) = tabs
                .centres
                .iter()
                .map(|(c, s)| ((p.x - c.x).hypot(p.y - c.y), *s))
                .fold((f64::INFINITY, false), |a, b| if b.0 < a.0 { b } else { a });
            if near <= tabs.width / 2.0 + 2.0 * r + margin {
                if straight && near <= core && cut[k] && !skip[k] {
                    z[k] = z[k].max(tabs.top);
                } else {
                    skip[k] = true;
                }
            }
        }
    }
    cut.shrink_to_fit();
    Ok(Ideal2D { cut, skip, z })
}

fn segments(tp: &Toolpath) -> Vec<Segment> {
    tp.moves
        .windows(2)
        .enumerate()
        .map(|(n, w)| Segment {
            start: [w[0].x, w[0].y, w[0].z],
            end: [w[1].x, w[1].y, w[1].z],
            rapid: w[1].is_rapid(),
            feed: w[1].feed,
            line: n + 1,
        })
        .collect()
}

pub fn swept(tp: &Toolpath, tool: &Tool, grid: &Grid) -> Result<Vec<f64>, String> {
    let cuts = cuts_from_segments(&segments(tp), tool, None, 0.0).map_err(|e| e.to_string())?;
    if cuts.is_empty() {
        return Ok(vec![0.0; grid.len()]);
    }
    let view = cuts.view().map_err(|e| e.to_string())?;
    surface(view, grid.x0, grid.y0, grid.cell, grid.nx, grid.ny).map_err(|e| e.to_string())
}

pub fn metrics(grid: &Grid, ideal: &Ideal2D, h: &[f64], bite: Option<f64>) -> Metrics {
    let a = grid.cell * grid.cell;
    let (mut sq, mut n_cut) = (0.0, 0_usize);
    let (mut gouge, mut left): (f64, f64) = (0.0, 0.0);
    let (mut uncut, mut outside, mut symdiff) = (0.0, 0.0, 0.0);
    for k in 0..grid.len() {
        if ideal.skip[k] {
            continue;
        }
        let cut_here = h[k] < -CUT_TOL;
        if ideal.cut[k] {
            let err = h[k] - ideal.z[k];
            sq += err * err;
            n_cut += 1;
            gouge = gouge.max(-err);
            left = left.max(err);
            if h[k] > ideal.z[k] + CUT_TOL {
                uncut += a;
            }
        } else if cut_here {
            outside += a;
        }
        if cut_here != ideal.cut[k] {
            symdiff += a;
        }
    }
    // parts: the connected pieces of the cut region of at least 4 cells, lost when the deepest cut is under half of
    // the ideal depth
    let judged: Vec<bool> = (0..grid.len())
        .map(|k| ideal.cut[k] && !ideal.skip[k])
        .collect();
    let mut seen = vec![false; grid.len()];
    let mut lost = 0.0;
    for k in 0..grid.len() {
        if !judged[k] || seen[k] {
            continue;
        }
        let comp = grid.component(&judged, k);
        let (mut cells, mut got, mut want) = (0, 0.0_f64, 0.0_f64);
        for (m, &c) in comp.iter().enumerate() {
            if c {
                seen[m] = true;
                cells += 1;
                got = got.max(-h[m]);
                want = want.max(-ideal.z[m]);
            }
        }
        if cells >= 4 && got < LOST * want {
            lost += 1.0;
        }
    }
    Metrics {
        floor_rms: if n_cut > 0 {
            (sq / n_cut as f64).sqrt()
        } else {
            0.0
        },
        max_gouge: gouge,
        max_left: left,
        floor_uncut_mm2: uncut,
        outside_cut_mm2: outside,
        area_symdiff_mm2: symdiff,
        parts_lost: lost,
        worst_bite: bite,
    }
}

/// The metrics of the Python and the Rust toolpath of one case on one grid against one ideal surface.
///
/// # Errors
/// A cutter the exact sweep cannot do (a ball end mill), or an ideal the cutter cannot cut.
pub fn measure(
    ideal: &Ideal<'_>,
    tool: &Tool,
    depth: f64,
    python: &Toolpath,
    rust: &Toolpath,
    bites: (Option<f64>, Option<f64>),
) -> Result<(Metrics, Metrics, f64), String> {
    let r = tool.radius();
    let pts: Vec<Point2> = match ideal {
        Ideal::Profile { ring, .. } => ring.to_vec(),
        Ideal::Pocket { shape, clearance } => shape
            .iter()
            .chain(clearance)
            .flat_map(|p| p.iter().flat_map(|r| r.iter().copied()))
            .collect(),
        Ideal::Trace { lines } => lines.iter().flatten().copied().collect(),
    };
    let grid = Grid::around(pts.into_iter(), 2.0 * r + 3.0);
    let id = ideal_of(ideal, &grid, r, depth)?;
    let hp = swept(python, tool, &grid)?;
    let hr = swept(rust, tool, &grid)?;
    Ok((
        metrics(&grid, &id, &hp, bites.0),
        metrics(&grid, &id, &hr, bites.1),
        grid.cell,
    ))
}

/// Rust <= Python + max(1e-3, 1 % of Python) for every metric; the failures, as text.
pub fn violations(python: &Metrics, rust: &Metrics) -> Vec<String> {
    violations_as(python, rust, "floor_rms")
}

/// [`violations`] with the RMS error metric under another name: `floor_rms` is the RMS error over the cells that
/// should be cut, and a sloped cut (the V-bit gate) calls it `height_rms`.
pub fn violations_as(python: &Metrics, rust: &Metrics, rms: &'static str) -> Vec<String> {
    let mut bad: Vec<String> = python
        .rows(rms)
        .iter()
        .zip(rust.rows(rms))
        .filter(|((_, p), (_, r))| *r > *p + (1e-3_f64).max(0.01 * p.abs()) + 1e-12)
        .map(|((name, p), (_, r))| format!("{name}: Rust {r} > Python {p}"))
        .collect();
    if let (Some(p), Some(r)) = (python.worst_bite, rust.worst_bite)
        && r > p + (1e-3_f64).max(0.01 * p.abs()) + 1e-12
    {
        bad.push(format!("worst_bite: Rust {r} > Python {p}"));
    }
    bad
}

/// One line of the table the gate prints (and the doc quotes).
pub fn row(name: &str, cell: f64, python: &Metrics, rust: &Metrics) -> String {
    row_as(name, cell, python, rust, "floor_rms")
}

/// [`row`] with the RMS error metric under another name ([`violations_as`]).
pub fn row_as(
    name: &str,
    cell: f64,
    python: &Metrics,
    rust: &Metrics,
    rms: &'static str,
) -> String {
    let mut s = format!("{name:44} cell {cell:.2}");
    for ((k, p), (_, r)) in python.rows(rms).iter().zip(rust.rows(rms)) {
        s += &format!("  {k} {p:.4}/{r:.4}");
    }
    s += &format!(
        "  worst_bite {}/{}",
        python
            .worst_bite
            .map_or("-".to_owned(), |b| format!("{b:.4}")),
        rust.worst_bite
            .map_or("-".to_owned(), |b| format!("{b:.4}"))
    );
    s
}
