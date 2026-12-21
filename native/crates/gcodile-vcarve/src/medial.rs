//! The medial axis of a region, the native twin of `gcodile/medial.py:medial_paths_from_rings` (ADR 0016).
//!
//! The lines come from the Voronoi diagram of the outline's segments: straight where two edges or two corners face
//! each other, a parabola between a corner and an edge. Every point carries its exact distance to the outline,
//! computed from the two outline parts and not from the diagram. The diagram is built by boostvoronoi (a Rust port of
//! Boost.Polygon's Voronoi, which pyvoronoi wraps) on the same integer grid as the Python code (`SCALE`,
//! `INT_LIMIT`). Nothing of boostvoronoi leaves this module: [`diagram`] reads it into plain vectors and drops it.

use std::collections::BTreeMap;

use gcodile_model::numeric::Hypot;
use gcodile_model::{Region, Ring2D};

use crate::VCarveError;
use crate::walk::{py_max, py_min};

/// Diagram units per mm: the outline is rounded to 0.01 um (`medial.py:SCALE`).
pub const SCALE: f64 = 100_000.0;
/// Boost's Voronoi takes 32-bit integers; a factor of two is kept in hand (`medial.py:INT_LIMIT`).
pub const INT_LIMIT: i64 = 1 << 30;
/// [`INT_LIMIT`] as a float, for the size check.
const INT_LIMIT_F: f64 = 1_073_741_824.0;

const TOO_SMALL: &str = "the outline has a part too small for the medial axis (under 0.00001 mm)";
/// The deepest the curve refinement splits (`medial.py:_refine`).
const MAX_DEPTH: u32 = 20;
/// Diagram edges shorter than this (mm) are left out.
const DEGENERATE: f64 = 1e-9;

/// One line of the medial axis, as `gcodile/medial.py:MedialPath`.
///
/// `xy` are its points in order (mm), `rho` their distance to the outline. Between two points the true line and its
/// distance differ from the straight line by at most the `xy_error` asked for. `a` and `b` number the junctions at
/// its ends (lines that meet share the number).
#[derive(Debug, Clone, PartialEq)]
pub struct MedialPath {
    pub xy: Vec<[f64; 2]>,
    pub rho: Vec<f64>,
    pub a: usize,
    pub b: usize,
}

fn input(msg: impl Into<String>) -> VCarveError {
    VCarveError::Input(msg.into())
}

/// The medial axis lines inside `region`, the same as `gcodile/medial.py:medial_paths_from_rings`.
///
/// `xy_error`: how far a line and its distance together may be off between two points (mm, finite and above 0).
/// With `max_rho`, lines that are further than that from the outline over their whole length are left out.
///
/// # Errors
/// [`VCarveError::Input`] for a region the diagram cannot hold, with the Python code's messages: a part too small
/// once rounded to the grid, a region too large for 32-bit integers, an outline that crosses or touches itself on
/// the grid, or a line of the diagram that is partly inside and partly outside the region.
pub fn medial_paths(
    region: &Region,
    xy_error: f64,
    max_rho: Option<f64>,
) -> Result<Vec<MedialPath>, VCarveError> {
    if region.polygons.is_empty() {
        return Ok(Vec::new());
    }
    if !xy_error.is_finite() || xy_error <= 0.0 {
        return Err(input(format!(
            "the medial axis needs an xy_error that is finite and greater than 0, got {xy_error}"
        )));
    }
    let mut raw: Vec<Vec<Vec<[f64; 2]>>> = Vec::with_capacity(region.polygons.len());
    for poly in &region.polygons {
        let rings: Vec<Vec<[f64; 2]>> = core::iter::once(&poly.outer)
            .chain(&poly.holes)
            .map(closed_ring)
            .collect();
        if rings.iter().any(|r| r.len() < 4) {
            return Err(input(TOO_SMALL));
        }
        raw.push(rings);
    }
    let all = || raw.iter().flatten().flatten();
    if all().any(|p| !p[0].is_finite() || !p[1].is_finite()) {
        return Err(input("the outline has a point that is not a finite number"));
    }
    let (mut x0, mut y0) = (f64::INFINITY, f64::INFINITY);
    let (mut x1, mut y1) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
    for p in all() {
        x0 = x0.min(p[0]);
        y0 = y0.min(p[1]);
        x1 = x1.max(p[0]);
        y1 = y1.max(p[1]);
    }
    // work near zero: the full integer range for the outline
    let origin = [middle(x0, x1), middle(y0, y1)];
    let size = (x1 - x0).max(y1 - y0);
    if size / 2.0 * SCALE >= INT_LIMIT_F {
        return Err(input(format!(
            "the region is too large for the medial axis: {size:.0} mm (limit {:.0} mm)",
            2.0 * INT_LIMIT_F / SCALE
        )));
    }

    // the outline as the diagram sees it: on its grid, without repeated points, open (the first point not repeated)
    let mut grid: Vec<Vec<Vec<[i64; 2]>>> = Vec::with_capacity(raw.len());
    for rings in &raw {
        let mut out = Vec::with_capacity(rings.len());
        for ring in rings {
            let mut pts: Vec<[i64; 2]> = Vec::with_capacity(ring.len());
            for p in ring {
                let q = [to_grid(p[0] - origin[0]), to_grid(p[1] - origin[1])];
                if pts.last() != Some(&q) {
                    pts.push(q);
                }
            }
            if pts.len() < 4 {
                return Err(input(TOO_SMALL));
            }
            pts.pop();
            out.push(pts);
        }
        grid.push(out);
    }
    if let Err(at) = validate(&grid) {
        return Err(input(format!(
            "the outline crosses or touches itself near X{:.3} Y{:.3}",
            at[0] + origin[0],
            at[1] + origin[1]
        )));
    }

    let mut segments: Vec<[i32; 4]> = Vec::new();
    for ring in grid.iter().flatten() {
        for (k, a) in ring.iter().enumerate() {
            let b = ring[(k + 1) % ring.len()];
            let mut seg = [0_i32; 4];
            for (slot, v) in seg.iter_mut().zip([a[0], a[1], b[0], b[1]]) {
                *slot = i32::try_from(v).map_err(|_| {
                    input("the region is too large for the medial axis (beyond 32-bit integers)")
                })?;
            }
            segments.push(seg);
        }
    }
    let segs_mm: Vec<[[f64; 2]; 2]> = segments
        .iter()
        .map(|s| {
            [
                [f64::from(s[0]) / SCALE, f64::from(s[1]) / SCALE],
                [f64::from(s[2]) / SCALE, f64::from(s[3]) / SCALE],
            ]
        })
        .collect();
    let shapes = Shapes::new(&grid);
    let d = diagram(&segments)?;

    let site = |cell: usize| -> Option<Site> {
        let &(index, kind) = d.cells.get(cell)?;
        let [a, b] = *segs_mm.get(index)?;
        Some(match kind {
            SiteKind::Start => Site::Point(a),
            SiteKind::End => Site::Point(b),
            SiteKind::Segment => Site::Segment(a, b),
        })
    };

    let mut out = Vec::new();
    for (i, e) in d.edges.iter().enumerate() {
        let Some(t) = e.twin else { continue };
        if !e.primary || i > t {
            continue;
        }
        let Some(twin) = d.edges.get(t) else { continue };
        let (Some(start), Some(end)) = (e.v0, twin.v0) else {
            continue;
        };
        let (Some(&va), Some(&vb)) = (d.vertices.get(start), d.vertices.get(end)) else {
            continue;
        };
        if (vb[0] - va[0]).hypot_exact(vb[1] - va[1]) < DEGENERATE {
            continue;
        }
        let (Some(s1), Some(s2)) = (e.cell.and_then(site), twin.cell.and_then(site)) else {
            continue;
        };
        let both_edges = matches!((s1, s2), (Site::Segment(..), Site::Segment(..)));
        let curve = if e.linear {
            Some(Curve::Straight { va, vb, site: s1 })
        } else {
            match (s1, s2) {
                (Site::Point(focus), Site::Segment(a, b))
                | (Site::Segment(a, b), Site::Point(focus)) => Curve::parabola(va, vb, focus, a, b),
                _ => None,
            }
        };
        let Some(curve) = curve else { continue };
        // two edges facing each other: the distance changes evenly along the line
        let mut us = Vec::new();
        if e.linear && both_edges {
            us.push(1.0);
        } else {
            refine(&curve, 0.0, 1.0, xy_error, 0, &mut us);
        }
        let mut pts: Vec<[f64; 3]> = Vec::with_capacity(us.len() + 1);
        pts.push(curve.at(0.0));
        pts.extend(us.iter().map(|&u| curve.at(u)));
        // the ends are the diagram's junctions exactly, so that lines meet
        let last = pts.len() - 1;
        pts[0][0] = va[0];
        pts[0][1] = va[1];
        pts[last][0] = vb[0];
        pts[last][1] = vb[1];
        // inside or outside: a line never crosses the outline, so every point between its ends must agree
        let look = [0.25, 0.5, 0.75].map(|u| curve.at(u));
        let inside = look.map(|q| shapes.contains([q[0], q[1]]));
        let all_in = inside.iter().all(|&b| b);
        if all_in != inside.iter().any(|&b| b) {
            return Err(input(format!(
                "the medial axis is not clear near X{:.3} Y{:.3}",
                look[1][0] + origin[0],
                look[1][1] + origin[1]
            )));
        }
        if !all_in {
            continue;
        }
        if let Some(cap) = max_rho
            && pts.iter().map(|p| p[2]).fold(f64::INFINITY, f64::min) > cap
        {
            continue;
        }
        out.push(MedialPath {
            xy: pts
                .iter()
                .map(|p| [p[0] + origin[0], p[1] + origin[1]])
                .collect(),
            rho: pts.iter().map(|p| p[2].max(0.0)).collect(),
            a: start,
            b: end,
        });
    }
    Ok(out)
}

/// One part of a medial line between two distances, from [`clip`].
#[derive(Debug, Clone, PartialEq)]
pub struct ClipPart {
    pub xy: Vec<[f64; 2]>,
    pub rho: Vec<f64>,
    /// The part starts at the line's start.
    pub at_start: bool,
    /// The part ends at the line's end.
    pub at_end: bool,
}

/// The parts of a line where `lo <= rho <= hi`, cut exactly at the crossings (rho is taken as changing evenly
/// between two points), as `gcodile/medial.py:clip`.
#[must_use]
pub fn clip(path: &MedialPath, lo: f64, hi: f64) -> Vec<ClipPart> {
    let (xy, rho) = (&path.xy, &path.rho);
    let mut parts: Vec<ClipPart> = Vec::new();
    let mut cur_xy: Vec<[f64; 2]> = Vec::new();
    let mut cur_rho: Vec<f64> = Vec::new();
    let mut first = false;
    let close = |parts: &mut Vec<ClipPart>,
                 cur_xy: &mut Vec<[f64; 2]>,
                 cur_rho: &mut Vec<f64>,
                 first: &mut bool,
                 at_end: bool| {
        if cur_xy.len() > 1
            && fsum(
                cur_xy
                    .windows(2)
                    .map(|w| (w[1][0] - w[0][0]).hypot_exact(w[1][1] - w[0][1])),
            ) > 1e-9
        {
            parts.push(ClipPart {
                xy: core::mem::take(cur_xy),
                rho: core::mem::take(cur_rho),
                at_start: *first,
                at_end,
            });
        }
        cur_xy.clear();
        cur_rho.clear();
        *first = false;
    };
    for k in 0..rho.len().saturating_sub(1) {
        let (r0, r1) = (rho[k], rho[k + 1]);
        // the stretch [ua, ub] of this segment that lies between lo and hi
        let (ua, ub) = if r1 == r0 {
            if lo <= r0 && r0 <= hi {
                (0.0, 1.0)
            } else {
                (1.0, 0.0)
            }
        } else {
            let (u_lo, u_hi) = ((lo - r0) / (r1 - r0), (hi - r0) / (r1 - r0));
            (
                py_max(0.0, py_min(u_lo, u_hi)),
                py_min(1.0, py_max(u_lo, u_hi)),
            )
        };
        if ub - ua <= 1e-12 {
            close(&mut parts, &mut cur_xy, &mut cur_rho, &mut first, false);
            continue;
        }
        let at = |u: f64| {
            (
                [
                    xy[k][0] + u * (xy[k + 1][0] - xy[k][0]),
                    xy[k][1] + u * (xy[k + 1][1] - xy[k][1]),
                ],
                r0 + u * (r1 - r0),
            )
        };
        if ua > 0.0 || cur_xy.is_empty() {
            close(&mut parts, &mut cur_xy, &mut cur_rho, &mut first, false);
            let (p, r) = at(ua);
            cur_xy.push(p);
            cur_rho.push(r);
            first = k == 0 && ua == 0.0;
        }
        let (p, r) = at(ub);
        cur_xy.push(p);
        cur_rho.push(r);
        if ub < 1.0 {
            close(&mut parts, &mut cur_xy, &mut cur_rho, &mut first, false);
        }
    }
    close(&mut parts, &mut cur_xy, &mut cur_rho, &mut first, true);
    parts
}

/// Python's `math.fsum`: the correctly rounded sum (Shewchuk's partials, as `Modules/mathmodule.c` for finite
/// numbers).
fn fsum(xs: impl Iterator<Item = f64>) -> f64 {
    let mut partials: Vec<f64> = Vec::new();
    for mut x in xs {
        let mut i = 0;
        for j in 0..partials.len() {
            let mut y = partials[j];
            if x.abs() < y.abs() {
                core::mem::swap(&mut x, &mut y);
            }
            let hi = x + y;
            let lo = y - (hi - x);
            if lo != 0.0 {
                partials[i] = lo;
                i += 1;
            }
            x = hi;
        }
        partials.truncate(i);
        partials.push(x);
    }
    let Some(mut n) = partials.len().checked_sub(1) else {
        return 0.0;
    };
    let mut hi = partials[n];
    let mut lo = 0.0;
    while n > 0 {
        let x = hi;
        n -= 1;
        let y = partials[n];
        hi = x + y;
        lo = y - (hi - x);
        if lo != 0.0 {
            break;
        }
    }
    // half-even rounding across the partials
    if n > 0 && ((lo < 0.0 && partials[n - 1] < 0.0) || (lo > 0.0 && partials[n - 1] > 0.0)) {
        let y = lo * 2.0;
        let x = hi + y;
        if y == x - hi {
            hi = x;
        }
    }
    hi
}

/// The middle of `lo` and `hi`, as `medial.py` takes it; without overflow for coordinates near `f64::MAX`.
fn middle(lo: f64, hi: f64) -> f64 {
    let m = (lo + hi) / 2.0;
    if m.is_finite() {
        m
    } else {
        lo + (hi - lo) / 2.0
    }
}

/// A ring's points, closed (the first point repeated at the end), as `medial.py:_closed_ring_array`.
fn closed_ring(ring: &Ring2D) -> Vec<[f64; 2]> {
    let mut pts: Vec<[f64; 2]> = ring.points.iter().map(|p| [p.x, p.y]).collect();
    let close = match (pts.first(), pts.last()) {
        (Some(f), Some(l)) => pts.len() == 1 || f != l,
        _ => false,
    };
    if close {
        pts.push(pts[0]);
    }
    pts
}

/// mm (relative to the origin) to the diagram's grid, rounding half to even as `np.round`. The caller has checked
/// the range (|v| * SCALE < `INT_LIMIT`).
#[allow(clippy::cast_possible_truncation)]
fn to_grid(v: f64) -> i64 {
    (v * SCALE).round_ties_even() as i64
}

// ------------------------------------------------------------------------------------------------ the diagram

/// Which part of an outline segment a Voronoi cell belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SiteKind {
    Start,
    End,
    Segment,
}

/// One edge of the diagram in plain data: its first vertex, its twin, its cell, and the two flags the walk needs.
#[derive(Debug, Clone, Copy)]
struct Edge {
    v0: Option<usize>,
    twin: Option<usize>,
    cell: Option<usize>,
    primary: bool,
    linear: bool,
}

/// The Voronoi diagram in plain vectors: vertices in mm (relative to the origin), cells as (segment index, part).
struct Diagram {
    vertices: Vec<[f64; 2]>,
    edges: Vec<Edge>,
    cells: Vec<(usize, SiteKind)>,
}

/// boostvoronoi hands some links back as `Option`, some as `Result`; both are read as an `Option` here.
trait Lenient<T> {
    fn lenient(self) -> Option<T>;
}

impl<T> Lenient<T> for Option<T> {
    fn lenient(self) -> Option<T> {
        self
    }
}

impl<T, E> Lenient<T> for Result<T, E> {
    fn lenient(self) -> Option<T> {
        self.ok()
    }
}

/// The Voronoi diagram of the segments (grid units), read out of boostvoronoi. The only place that touches it.
fn diagram(segments: &[[i32; 4]]) -> Result<Diagram, VCarveError> {
    use boostvoronoi::prelude as bv;

    let lines: Vec<bv::Line<i32>> = segments
        .iter()
        .map(|s| {
            bv::Line::new(
                bv::Point { x: s[0], y: s[1] },
                bv::Point { x: s[2], y: s[3] },
            )
        })
        .collect();
    let built = bv::Builder::<i32, f64>::default()
        .with_segments(lines.iter())
        .and_then(|b| b.build())
        .map_err(|e| input(format!("the medial axis could not be built: {e:?}")))?;

    let vertices = built
        .vertices()
        .iter()
        .map(|v| {
            let v = v.get();
            [v.x() / SCALE, v.y() / SCALE]
        })
        .collect();
    let mut cells = Vec::with_capacity(built.cells().len());
    for c in built.cells() {
        let c = c.get();
        let kind = match c.source_category() {
            boostvoronoi::SourceCategory::SegmentStart => SiteKind::Start,
            boostvoronoi::SourceCategory::SegmentEnd => SiteKind::End,
            boostvoronoi::SourceCategory::Segment => SiteKind::Segment,
            // only segments go in, so no cell belongs to a lone point
            _ => {
                return Err(input(
                    "the medial axis diagram has a cell of an unknown kind",
                ));
            }
        };
        cells.push((c.source_index(), kind));
    }
    let edges = built
        .edges()
        .iter()
        .map(|e| {
            let e = e.get();
            Edge {
                v0: e.vertex0().lenient().map(|v| v.0),
                twin: e.twin().lenient().map(|t| t.0),
                cell: e.cell().lenient().map(|c| c.0),
                primary: e.is_primary(),
                linear: e.is_linear(),
            }
        })
        .collect();
    Ok(Diagram {
        vertices,
        edges,
        cells,
    })
}

// ------------------------------------------------------------------------------------------------ the curves

/// The outline part on one side of a diagram edge (mm, relative to the origin).
#[derive(Debug, Clone, Copy)]
enum Site {
    Point([f64; 2]),
    Segment([f64; 2], [f64; 2]),
}

/// A line of the diagram: u in 0..1 -> (x, y, distance to the outline part).
#[derive(Debug, Clone, Copy)]
enum Curve {
    /// `medial.py:_straight`: from `va` to `vb`, the distance to `site`.
    Straight {
        va: [f64; 2],
        vb: [f64; 2],
        site: Site,
    },
    /// `medial.py:_parabola`: between a corner and an edge, by its place along the edge.
    Parabola {
        base: [f64; 2],
        d: [f64; 2],
        n: [f64; 2],
        dist: f64,
        sf: f64,
        sa: f64,
        sb: f64,
    },
}

impl Curve {
    /// The parabola between the corner `focus` and the edge `a`-`b`, from `va` to `vb`; `None` when the corner lies
    /// on the edge's line.
    fn parabola(
        va: [f64; 2],
        vb: [f64; 2],
        focus: [f64; 2],
        a: [f64; 2],
        b: [f64; 2],
    ) -> Option<Self> {
        let raw = sub(b, a);
        let len = raw[0].hypot_exact(raw[1]);
        let d = [raw[0] / len, raw[1] / len];
        let mut n = [-d[1], d[0]];
        let fo = sub(focus, a);
        let mut dist = dot(fo, n);
        if dist.abs() < 1e-12 || !dist.is_finite() {
            return None;
        }
        if dist < 0.0 {
            n = [-n[0], -n[1]];
            dist = -dist;
        }
        Some(Self::Parabola {
            base: a,
            d,
            n,
            dist,
            sf: dot(fo, d),
            sa: dot(sub(va, a), d),
            sb: dot(sub(vb, a), d),
        })
    }

    fn at(&self, u: f64) -> [f64; 3] {
        match *self {
            Self::Straight { va, vb, site } => {
                let p = [va[0] + u * (vb[0] - va[0]), va[1] + u * (vb[1] - va[1])];
                let rho = match site {
                    Site::Point(q) => (p[0] - q[0]).hypot_exact(p[1] - q[1]),
                    Site::Segment(a, b) => dist_seg(p, a, b),
                };
                [p[0], p[1], rho]
            }
            Self::Parabola {
                base,
                d,
                n,
                dist,
                sf,
                sa,
                sb,
            } => {
                let s = sa + u * (sb - sa);
                let t = s - sf;
                let rho = t * t / (2.0 * dist) + dist / 2.0;
                [
                    base[0] + s * d[0] + rho * n[0],
                    base[1] + s * d[1] + rho * n[1],
                    rho,
                ]
            }
        }
    }
}

/// Distance of `p` to the segment `a`-`b` (`medial.py:_dist_seg`).
fn dist_seg(p: [f64; 2], a: [f64; 2], b: [f64; 2]) -> f64 {
    let v = sub(b, a);
    let u = (dot(sub(p, a), v) / dot(v, v)).clamp(0.0, 1.0);
    let q = [a[0] + u * v[0], a[1] + u * v[1]];
    (p[0] - q[0]).hypot_exact(p[1] - q[1])
}

/// Parameters between `u0` and `u1` (`u1` included) so that straight lines between the points stay within `tol` of
/// the curve, sideways error plus distance error (`medial.py:_refine`), appended to `out` in order.
fn refine(curve: &Curve, u0: f64, u1: f64, tol: f64, depth: u32, out: &mut Vec<f64>) {
    let (p0, p1) = (curve.at(u0), curve.at(u1));
    let off = |w: f64| {
        let q = curve.at(u0 + w * (u1 - u0));
        let dx = q[0] - ((1.0 - w) * p0[0] + w * p1[0]);
        let dy = q[1] - ((1.0 - w) * p0[1] + w * p1[1]);
        let dr = q[2] - ((1.0 - w) * p0[2] + w * p1[2]);
        dx.hypot_exact(dy) + dr.abs()
    };
    // a parabola is furthest from its chord in the middle; the look off-centre is for the other curves
    if depth >= MAX_DEPTH || (off(0.5) <= tol && off(0.25) <= tol && off(0.75) <= tol) {
        out.push(u1);
        return;
    }
    let um = (u0 + u1) / 2.0;
    refine(curve, u0, um, tol, depth + 1, out);
    refine(curve, um, u1, tol, depth + 1, out);
}

fn sub(p: [f64; 2], q: [f64; 2]) -> [f64; 2] {
    [p[0] - q[0], p[1] - q[1]]
}

fn dot(p: [f64; 2], q: [f64; 2]) -> f64 {
    p[0] * q[0] + p[1] * q[1]
}

// ------------------------------------------------------------------------------------------------ inside test

/// The rounded region in mm (relative to the origin), for `shapely.contains_xy`'s test: strictly inside an outer
/// ring and strictly outside all of its holes (a point on the outline is not contained).
struct Shapes {
    polys: Vec<(Bounds, Vec<Vec<[f64; 2]>>)>,
}

#[derive(Debug, Clone, Copy)]
struct Bounds {
    x0: f64,
    y0: f64,
    x1: f64,
    y1: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Loc {
    Inside,
    Outside,
    Boundary,
}

impl Shapes {
    fn new(grid: &[Vec<Vec<[i64; 2]>>]) -> Self {
        #[allow(clippy::cast_precision_loss)] // |v| < 2^31: exact in f64
        let mm = |p: &[i64; 2]| [p[0] as f64 / SCALE, p[1] as f64 / SCALE];
        let polys = grid
            .iter()
            .map(|rings| {
                let rings: Vec<Vec<[f64; 2]>> =
                    rings.iter().map(|r| r.iter().map(mm).collect()).collect();
                let mut b = Bounds {
                    x0: f64::INFINITY,
                    y0: f64::INFINITY,
                    x1: f64::NEG_INFINITY,
                    y1: f64::NEG_INFINITY,
                };
                for p in &rings[0] {
                    b.x0 = b.x0.min(p[0]);
                    b.y0 = b.y0.min(p[1]);
                    b.x1 = b.x1.max(p[0]);
                    b.y1 = b.y1.max(p[1]);
                }
                (b, rings)
            })
            .collect();
        Self { polys }
    }

    fn contains(&self, p: [f64; 2]) -> bool {
        self.polys.iter().any(|(b, rings)| {
            p[0] > b.x0
                && p[0] < b.x1
                && p[1] > b.y0
                && p[1] < b.y1
                && locate_f(&rings[0], p) == Loc::Inside
                && rings[1..].iter().all(|h| locate_f(h, p) == Loc::Outside)
        })
    }
}

/// Where `p` lies against the closed ring `ring` (open point list), by crossing number.
fn locate_f(ring: &[[f64; 2]], p: [f64; 2]) -> Loc {
    let mut inside = false;
    for (k, &a) in ring.iter().enumerate() {
        let b = ring[(k + 1) % ring.len()];
        let cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
        if cross == 0.0
            && p[0] >= a[0].min(b[0])
            && p[0] <= a[0].max(b[0])
            && p[1] >= a[1].min(b[1])
            && p[1] <= a[1].max(b[1])
        {
            return Loc::Boundary;
        }
        if (a[1] > p[1]) != (b[1] > p[1]) {
            let x = a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]);
            if p[0] < x {
                inside = !inside;
            }
        }
    }
    if inside { Loc::Inside } else { Loc::Outside }
}

// ------------------------------------------------------------------------------------------------ validity

type P = [i64; 2];

/// The rounded region is a valid multipolygon for the diagram (the part of `shapely.is_valid` Boost needs), checked
/// exactly on the integer grid: no ring crosses or touches itself, rings touch each other at most at shared vertices
/// without crossing there, every hole lies inside its outer ring and outside the other holes, and no polygon lies in
/// another one's material. `Err` holds a point near the problem (mm, relative to the origin).
///
/// Not checked, unlike GEOS: holes that touch so as to cut a polygon's interior in two.
fn validate(grid: &[Vec<Vec<P>>]) -> Result<(), [f64; 2]> {
    #[allow(clippy::cast_precision_loss)] // |v| < 2^31: exact in f64
    let mm = |p: P| [p[0] as f64 / SCALE, p[1] as f64 / SCALE];
    let rings: Vec<&[P]> = grid.iter().flatten().map(Vec::as_slice).collect();
    validate_segments(&rings).map_err(mm)?;
    validate_shared_vertices(&rings).map_err(mm)?;
    validate_nesting(grid).map_err(mm)
}

#[derive(Debug, Clone, Copy)]
struct Seg {
    ring: usize,
    k: usize,
    a: P,
    b: P,
    x0: i64,
    x1: i64,
    y0: i64,
    y1: i64,
}

/// How two segments meet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Contact {
    None,
    /// In exactly one point.
    Point(P),
    /// Crossing, or overlapping along a stretch.
    Bad(P),
}

fn cross_i(u: P, v: P) -> i128 {
    i128::from(u[0]) * i128::from(v[1]) - i128::from(u[1]) * i128::from(v[0])
}

fn dot_i(u: P, v: P) -> i128 {
    i128::from(u[0]) * i128::from(v[0]) + i128::from(u[1]) * i128::from(v[1])
}

fn sub_i(p: P, q: P) -> P {
    [p[0] - q[0], p[1] - q[1]]
}

fn orient(a: P, b: P, c: P) -> i32 {
    match cross_i(sub_i(b, a), sub_i(c, a)).signum() {
        1 => 1,
        -1 => -1,
        _ => 0,
    }
}

/// `p`, collinear with `a`-`b`, lies within its bounding box.
fn within(a: P, b: P, p: P) -> bool {
    p[0] >= a[0].min(b[0])
        && p[0] <= a[0].max(b[0])
        && p[1] >= a[1].min(b[1])
        && p[1] <= a[1].max(b[1])
}

fn contact(p1: P, p2: P, q1: P, q2: P) -> Contact {
    let (o1, o2) = (orient(p1, p2, q1), orient(p1, p2, q2));
    let (o3, o4) = (orient(q1, q2, p1), orient(q1, q2, p2));
    if o1 == 0 && o2 == 0 {
        // collinear: compare along the axis the segment p is not flat on
        let axis = usize::from(p1[0] == p2[0]);
        let (pl, ph) = (p1[axis].min(p2[axis]), p1[axis].max(p2[axis]));
        let (ql, qh) = (q1[axis].min(q2[axis]), q1[axis].max(q2[axis]));
        let (lo, hi) = (pl.max(ql), ph.min(qh));
        if lo > hi {
            return Contact::None;
        }
        let at = if p1[axis] == lo { p1 } else { p2 };
        return if lo == hi {
            Contact::Point(at)
        } else {
            Contact::Bad(at)
        };
    }
    if o1 * o2 < 0 && o3 * o4 < 0 {
        return Contact::Bad(p1);
    }
    for (o, a, b, p) in [
        (o1, p1, p2, q1),
        (o2, p1, p2, q2),
        (o3, q1, q2, p1),
        (o4, q1, q2, p2),
    ] {
        if o == 0 && within(a, b, p) {
            return Contact::Point(p);
        }
    }
    Contact::None
}

/// Every pair of segments that meets is checked: neighbours in a ring only at their shared vertex (no spike back),
/// other segments of the same ring never, segments of different rings only at a vertex of both.
fn validate_segments(rings: &[&[P]]) -> Result<(), P> {
    let mut segs: Vec<Seg> = Vec::new();
    for (r, ring) in rings.iter().enumerate() {
        for (k, &a) in ring.iter().enumerate() {
            let b = ring[(k + 1) % ring.len()];
            segs.push(Seg {
                ring: r,
                k,
                a,
                b,
                x0: a[0].min(b[0]),
                x1: a[0].max(b[0]),
                y0: a[1].min(b[1]),
                y1: a[1].max(b[1]),
            });
        }
    }
    segs.sort_by_key(|s| s.x0);
    for (i, s) in segs.iter().enumerate() {
        for t in &segs[i + 1..] {
            if t.x0 > s.x1 {
                break;
            }
            if t.y0 > s.y1 || t.y1 < s.y0 {
                continue;
            }
            match contact(s.a, s.b, t.a, t.b) {
                Contact::None => {}
                Contact::Bad(p) => return Err(p),
                Contact::Point(p) => {
                    if s.ring == t.ring {
                        let n = rings[s.ring].len();
                        let adjacent = t.k == (s.k + 1) % n || s.k == (t.k + 1) % n;
                        if !adjacent {
                            return Err(p);
                        }
                    } else if !((p == s.a || p == s.b) && (p == t.a || p == t.b)) {
                        return Err(p);
                    }
                }
            }
        }
    }
    Ok(())
}

/// Where two rings share a vertex, the second one's two edges there lie on the same side of the first one's.
fn validate_shared_vertices(rings: &[&[P]]) -> Result<(), P> {
    // ordered, so the point an error names does not depend on hashing
    let mut at: BTreeMap<P, Vec<(usize, usize)>> = BTreeMap::new();
    for (r, ring) in rings.iter().enumerate() {
        for (k, &p) in ring.iter().enumerate() {
            at.entry(p).or_default().push((r, k));
        }
    }
    let around = |r: usize, k: usize| {
        let ring = rings[r];
        let n = ring.len();
        (ring[(k + n - 1) % n], ring[(k + 1) % n])
    };
    for (&v, uses) in &at {
        if uses.len() < 2 {
            continue;
        }
        for (i, &(ra, ka)) in uses.iter().enumerate() {
            for &(rb, kb) in &uses[i + 1..] {
                if ra == rb {
                    return Err(v);
                }
                let (a_prev, a_next) = around(ra, ka);
                let (b_prev, b_next) = around(rb, kb);
                let u = sub_i(a_prev, v);
                let w = sub_i(a_next, v);
                let between = |d: P| {
                    let same_as_u = cross_i(u, d) == 0 && dot_i(u, d) > 0;
                    !same_as_u && before(u, d, w)
                };
                if between(sub_i(b_prev, v)) != between(sub_i(b_next, v)) {
                    return Err(v);
                }
            }
        }
    }
    Ok(())
}

/// 0 for directions in [0, pi) counter-clockwise from `u`, 1 for [pi, 2 pi).
fn half(u: P, x: P) -> u8 {
    let c = cross_i(u, x);
    u8::from(!(c > 0 || (c == 0 && dot_i(u, x) > 0)))
}

/// Direction `x` comes before `y` turning counter-clockwise from `u`.
fn before(u: P, x: P, y: P) -> bool {
    let (hx, hy) = (half(u, x), half(u, y));
    if hx == hy { cross_i(x, y) > 0 } else { hx < hy }
}

/// Where `p` lies against the closed ring `ring`, exactly.
fn locate_i(ring: &[P], p: P) -> Loc {
    let mut inside = false;
    for (k, &a) in ring.iter().enumerate() {
        let b = ring[(k + 1) % ring.len()];
        if orient(a, b, p) == 0 && within(a, b, p) {
            return Loc::Boundary;
        }
        if (a[1] > p[1]) != (b[1] > p[1]) {
            // p is left of the upward crossing at its height: the sign of the cross product, by the edge's direction
            let o = orient(a, b, p);
            if (b[1] > a[1] && o > 0) || (b[1] < a[1] && o < 0) {
                inside = !inside;
            }
        }
    }
    if inside { Loc::Inside } else { Loc::Outside }
}

/// Where `p` lies against `against[0]` with the other rings of `against` as holes: `None` on one of their outlines.
fn locate_in(against: &[Vec<P>], p: P) -> Option<Loc> {
    if against.iter().any(|r| locate_i(r, p) == Loc::Boundary) {
        return None;
    }
    let inside = locate_i(&against[0], p) == Loc::Inside
        && against[1..].iter().all(|h| locate_i(h, p) == Loc::Outside);
    Some(if inside { Loc::Inside } else { Loc::Outside })
}

/// Where `ring` lies against `against[0]`, with the other rings of `against` as holes, by its first point that is not
/// on any of them. When every point is on one of them, the middle of its first edge tells: rings meet only at
/// vertices of both (`validate_segments`), so that middle is off them. It is taken on the doubled grid, exactly
/// (|2 v| < 2^32). `None` only if that middle is on an outline too, which the checks before rule out.
fn first_clear(ring: &[P], against: &[Vec<P>]) -> Option<(P, Loc)> {
    if let Some(found) = ring
        .iter()
        .find_map(|&p| locate_in(against, p).map(|loc| (p, loc)))
    {
        return Some(found);
    }
    let (a, b) = (*ring.first()?, *ring.get(1)?);
    let doubled: Vec<Vec<P>> = against
        .iter()
        .map(|r| r.iter().map(|q| [2 * q[0], 2 * q[1]]).collect())
        .collect();
    let mid = [a[0] + b[0], a[1] + b[1]];
    let at = [mid[0] / 2, mid[1] / 2];
    locate_in(&doubled, mid).map(|loc| (at, loc))
}

fn bounds_i(ring: &[P]) -> [i64; 4] {
    ring.iter()
        .fold([i64::MAX, i64::MAX, i64::MIN, i64::MIN], |b, p| {
            [
                b[0].min(p[0]),
                b[1].min(p[1]),
                b[2].max(p[0]),
                b[3].max(p[1]),
            ]
        })
}

/// Holes inside their outer ring and not inside each other; no polygon in another one's material. Rings neither
/// cross nor overlap here (checked before), so one point of a ring off the other's outline tells where all of it is.
fn validate_nesting(grid: &[Vec<Vec<P>>]) -> Result<(), P> {
    for rings in grid {
        let outer = core::slice::from_ref(&rings[0]);
        for (i, hole) in rings.iter().enumerate().skip(1) {
            match first_clear(hole, outer) {
                Some((_, Loc::Inside)) => {}
                Some((p, _)) => return Err(p),
                None => return Err(hole[0]),
            }
            for other in &rings[i + 1..] {
                for (x, y) in [(hole, other), (other, hole)] {
                    match first_clear(x, core::slice::from_ref(y)) {
                        Some((_, Loc::Outside)) => {}
                        Some((p, _)) => return Err(p),
                        None => return Err(x[0]),
                    }
                }
            }
        }
    }
    let boxes: Vec<[i64; 4]> = grid.iter().map(|r| bounds_i(&r[0])).collect();
    for (i, a) in grid.iter().enumerate() {
        for (j, b) in grid.iter().enumerate() {
            let (ba, bb) = (boxes[i], boxes[j]);
            if i == j || ba[0] > bb[2] || ba[2] < bb[0] || ba[1] > bb[3] || ba[3] < bb[1] {
                continue;
            }
            match first_clear(&a[0], b) {
                Some((_, Loc::Outside)) => {}
                Some((p, _)) => return Err(p),
                None => return Err(a[0][0]),
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ring(pts: &[(i64, i64)]) -> Vec<P> {
        pts.iter().map(|&(x, y)| [x, y]).collect()
    }

    fn square(x: i64, y: i64, s: i64) -> Vec<P> {
        ring(&[(x, y), (x + s, y), (x + s, y + s), (x, y + s)])
    }

    #[test]
    fn plain_shapes_are_valid() {
        assert!(validate(&[vec![square(0, 0, 10)]]).is_ok());
        assert!(validate(&[vec![square(0, 0, 10), square(3, 3, 4)]]).is_ok());
        assert!(validate(&[vec![square(0, 0, 10)], vec![square(20, 0, 10)]]).is_ok());
        // an island inside a hole
        assert!(
            validate(&[
                vec![square(0, 0, 20), square(4, 4, 12)],
                vec![square(8, 8, 4)]
            ])
            .is_ok()
        );
        // two squares touching at one corner
        assert!(validate(&[vec![square(0, 0, 10)], vec![square(10, 10, 10)]]).is_ok());
        // a hole touching its outer ring at a shared vertex
        let outer = ring(&[(0, 0), (10, 0), (10, 10), (0, 10), (0, 5)]);
        let hole = ring(&[(0, 5), (4, 3), (4, 7)]);
        assert!(validate(&[vec![outer, hole]]).is_ok());
    }

    #[test]
    fn rings_with_every_vertex_on_another_are_placed_by_an_edge_middle() {
        // an island diamond in a hole, its four corners on the hole's four edge middles
        let hole = ring(&[
            (4, 4),
            (10, 4),
            (16, 4),
            (16, 10),
            (16, 16),
            (10, 16),
            (4, 16),
            (4, 10),
        ]);
        let diamond = ring(&[(10, 4), (16, 10), (10, 16), (4, 10)]);
        let with_hole = vec![square(0, 0, 20), hole.clone()];
        assert!(validate(&[with_hole, vec![diamond.clone()]]).is_ok());
        // the same diamond as a second hole would lie in the first one: refused
        let nested = [vec![square(0, 0, 20), hole, diamond]];
        assert!(validate(&nested).is_err());
        // a C shape and a triangle in its notch, touching it at three corners
        let c = ring(&[
            (0, 0),
            (10, 0),
            (10, 3),
            (6, 3),
            (3, 5),
            (6, 7),
            (10, 7),
            (10, 10),
            (0, 10),
        ]);
        let triangle = ring(&[(10, 3), (10, 7), (3, 5)]);
        assert!(validate(&[vec![c], vec![triangle]]).is_ok());
        // a diamond in a square's material, its corners on the square's edge middles: refused
        let square8 = ring(&[
            (0, 0),
            (5, 0),
            (10, 0),
            (10, 5),
            (10, 10),
            (5, 10),
            (0, 10),
            (0, 5),
        ]);
        let inner = ring(&[(5, 0), (10, 5), (5, 10), (0, 5)]);
        assert!(validate(&[vec![square8], vec![inner]]).is_err());
    }

    #[test]
    fn crossings_and_touches_are_found() {
        // a bow tie
        assert!(validate(&[vec![ring(&[(0, 0), (10, 10), (10, 0), (0, 10)])]]).is_err());
        // a ring touching its own edge
        assert!(validate(&[vec![ring(&[(0, 0), (10, 0), (10, 10), (5, 0), (0, 10)])]]).is_err());
        // a spike: back along the same line
        assert!(validate(&[vec![ring(&[(0, 0), (10, 0), (5, 0), (5, 5)])]]).is_err());
        // all on one line
        assert!(validate(&[vec![ring(&[(0, 0), (10, 0), (5, 0)])]]).is_err());
        // a ring that visits a vertex twice (figure eight)
        let eight = ring(&[(0, 0), (5, 5), (10, 0), (10, 10), (5, 5), (0, 10)]);
        assert!(validate(&[vec![eight]]).is_err());
    }

    #[test]
    fn bad_nesting_is_found() {
        // the hole outside its outer ring
        assert!(validate(&[vec![square(0, 0, 10), square(20, 0, 4)]]).is_err());
        // the hole crossing its outer ring
        assert!(validate(&[vec![square(0, 0, 10), square(8, 2, 4)]]).is_err());
        // a hole inside another hole
        assert!(validate(&[vec![square(0, 0, 20), square(2, 2, 16), square(6, 6, 4)]]).is_err());
        // overlapping polygons, and one inside another's material
        assert!(validate(&[vec![square(0, 0, 10)], vec![square(5, 5, 10)]]).is_err());
        assert!(validate(&[vec![square(0, 0, 10)], vec![square(2, 2, 4)]]).is_err());
        // two squares sharing an edge
        assert!(validate(&[vec![square(0, 0, 10)], vec![square(10, 0, 10)]]).is_err());
        // a hole touching the outer ring inside an edge (Boost needs segments to meet at end points only)
        assert!(validate(&[vec![square(0, 0, 10), ring(&[(0, 5), (4, 3), (4, 7)])]]).is_err());
        // a second ring crossing the first at a shared vertex
        let a = ring(&[(0, 0), (10, 0), (10, 10), (0, 10), (0, 5)]);
        let b = ring(&[(-5, 3), (0, 5), (4, 7), (-5, 7)]);
        assert!(validate(&[vec![a], vec![b]]).is_err());
    }

    #[test]
    fn integer_location_is_exact() {
        let sq = square(0, 0, 10);
        assert_eq!(locate_i(&sq, [5, 5]), Loc::Inside);
        assert_eq!(locate_i(&sq, [10, 5]), Loc::Boundary);
        assert_eq!(locate_i(&sq, [0, 0]), Loc::Boundary);
        assert_eq!(locate_i(&sq, [11, 5]), Loc::Outside);
        assert_eq!(locate_i(&sq, [-1, 0]), Loc::Outside);
        let mut cw = sq.clone();
        cw.reverse();
        assert_eq!(locate_i(&cw, [5, 5]), Loc::Inside);
        assert_eq!(locate_i(&cw, [5, 11]), Loc::Outside);
    }

    #[test]
    fn float_location_matches_contains_xy() {
        let sq = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]];
        assert_eq!(locate_f(&sq, [5.0, 5.0]), Loc::Inside);
        assert_eq!(locate_f(&sq, [10.0, 5.0]), Loc::Boundary);
        assert_eq!(locate_f(&sq, [10.5, 5.0]), Loc::Outside);
    }

    #[test]
    fn grid_rounding_is_half_to_even_like_numpy() {
        assert_eq!(to_grid(0.000_005), 0);
        assert_eq!(to_grid(0.000_015), 2);
        assert_eq!(to_grid(-0.000_025), -2);
        assert_eq!(to_grid(1.0), 100_000);
    }

    #[test]
    fn refine_keeps_straight_lines_whole_and_splits_parabolas() {
        let straight = Curve::Straight {
            va: [0.0, 0.0],
            vb: [1.0, 0.0],
            site: Site::Segment([0.0, -1.0], [1.0, -1.0]),
        };
        let mut us = Vec::new();
        refine(&straight, 0.0, 1.0, 1e-4, 0, &mut us);
        assert_eq!(us, vec![1.0]);
        let parabola =
            Curve::parabola([-2.0, 2.5], [2.0, 2.5], [0.0, 2.0], [-5.0, 0.0], [5.0, 0.0])
                .expect("the focus is off the edge");
        let mut us = Vec::new();
        refine(&parabola, 0.0, 1.0, 1e-4, 0, &mut us);
        assert!(us.len() > 8);
        assert!(us.windows(2).all(|w| w[0] < w[1]));
        assert_eq!(us.last(), Some(&1.0));
        // every point of the parabola is as far from the corner as from the edge
        for &u in &us {
            let p = parabola.at(u);
            assert!(((p[0]).hypot(p[1] - 2.0) - p[2]).abs() < 1e-12);
            assert!((p[1] - p[2]).abs() < 1e-12);
        }
        assert!(
            Curve::parabola([0.0, 0.0], [1.0, 0.0], [2.0, 0.0], [0.0, 0.0], [1.0, 0.0]).is_none()
        );
    }
}
