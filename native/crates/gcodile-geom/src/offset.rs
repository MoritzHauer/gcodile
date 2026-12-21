//! Offsets (GEOS `buffer`) of regions and of open lines.
//!
//! Each ring is offset on its own into a raw curve, the way Clipper does it: the edges moved sideways by the
//! distance, a join where they open apart (round, mitre or bevel), and the corner point itself where they cross,
//! so the small loops there wind the wrong way. The area of all raw curves with positive winding is the offset
//! ([`crate::overlay::positive_fill`]). Arcs are built as GEOS builds them, so the chord error is the one the
//! Python engine's tolerances were tuned against.

use core::f64::consts::{FRAC_PI_2, PI};

use gcodile_model::numeric::Hypot;
use gcodile_model::{PathSet, Point2, Region};

use crate::overlay::{Contour, distinct, positive_fill, repair};
use crate::simplify::{SIMPLIFY_FACTOR, simplify};
use crate::{GeomError, paths_finite, region_finite, signed_area};

/// How finely round joins and caps follow the arc. The chord points lie on the arc (inscribed).
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ArcSteps {
    /// Segments per quarter circle, as GEOS's `quad_segs`: an arc of angle `a` gets `round(a / (pi/2 / n))`
    /// segments, so its chords fall short of it by about `radius * (1 - cos(pi / (4 n)))`.
    QuadSegs(u32),
    /// The largest distance in mm a chord may fall short of its arc.
    Tolerance(f64),
}

/// How the offset turns round a corner that it moves away from.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Join {
    /// An arc round the corner (GEOS `join_style="round"`).
    Round,
    /// The two offset edges extended until they meet (GEOS `join_style="mitre"`). Where they would meet farther
    /// than `limit` x the distance from the corner, the mitre is cut off square to the corner's bisector at that
    /// distance, as GEOS does (`mitre_limit`, 5.0 in shapely).
    Mitre { limit: f64 },
    /// A straight line between the two offset edges (GEOS `join_style="bevel"`).
    Bevel,
}

/// The ends of an offset open line.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Cap {
    /// A half circle round the end point (GEOS `cap_style="round"`).
    Round,
    /// Cut off square at the end point (GEOS `cap_style="flat"`).
    ///
    /// Known gap: with mitre joins, a line whose first or last segment is shorter than the distance and that turns
    /// sharply there can come out up to 0.59 mm larger than GEOS's (`buffer_paths`). The engine never offsets lines
    /// with flat caps and mitre joins: it uses mitre joins only on polygon buffers (`inlay.py`, `plate.py`,
    /// `ops.py`).
    Flat,
}

/// The joins of an offset and the arc steps of its round joins and caps.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BufferStyle {
    pub join: Join,
    pub arc: ArcSteps,
}

impl Default for BufferStyle {
    /// GEOS's defaults: round joins, 8 segments a quarter circle.
    fn default() -> Self {
        Self {
            join: Join::Round,
            arc: ArcSteps::QuadSegs(8),
        }
    }
}

impl BufferStyle {
    fn check(&self) -> Result<(), GeomError> {
        match self.arc {
            ArcSteps::QuadSegs(0) => {
                return Err(GeomError::Style("quad_segs must be at least 1".into()));
            }
            ArcSteps::Tolerance(t) if !(t.is_finite() && t > 0.0) => {
                return Err(GeomError::Style(format!(
                    "arc tolerance must be finite and above 0, got {t}"
                )));
            }
            _ => {}
        }
        if let Join::Mitre { limit } = self.join
            && !(limit.is_finite() && limit > 0.0)
        {
            return Err(GeomError::Style(format!(
                "mitre limit must be finite and above 0, got {limit}"
            )));
        }
        Ok(())
    }

    /// The number of chords for an arc of `angle` radians and `radius` mm (0: no arc, a straight line).
    fn segments(&self, angle: f64, radius: f64) -> usize {
        let n = match self.arc {
            // GEOS (OffsetSegmentGenerator::addDirectedFillet): rounded to the nearest whole number
            ArcSteps::QuadSegs(q) => (angle / (FRAC_PI_2 / f64::from(q)) + 0.5).floor(),
            ArcSteps::Tolerance(t) if t >= radius => 1.0,
            ArcSteps::Tolerance(t) => (angle / (2.0 * (1.0 - t / radius).acos())).ceil(),
        };
        // a full circle at the finest step stays far below this; the cap guards against a huge radius / tolerance
        n.clamp(0.0, 1e6) as usize
    }
}

/// Below this the cross product of two unit directions counts as zero (straight on, or straight back).
const PARALLEL: f64 = 1e-12;
/// GEOS's `OffsetSegmentGenerator::OFFSET_SEGMENT_SEPARATION_FACTOR`.
const OFFSET_SEGMENT_SEPARATION_FACTOR: f64 = 1e-3;

fn unit(a: Point2, b: Point2) -> (f64, f64) {
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len = dx.hypot_exact(dy);
    (dx / len, dy / len)
}

fn at(p: Point2, (dx, dy): (f64, f64), s: f64) -> [f64; 2] {
    [p.x + s * dx, p.y + s * dy]
}

/// Chords round `c` from `p1` (direction `u1`) through `sweep` radians, the end point left out.
fn arc(out: &mut Contour, c: Point2, r: f64, u1: (f64, f64), sweep: f64, style: &BufferStyle) {
    let n = style.segments(sweep.abs(), r);
    let a1 = u1.1.atan2(u1.0);
    for k in 1..n {
        let a = a1 + sweep * (k as f64) / (n as f64);
        out.push([c.x + r * a.cos(), c.y + r * a.sin()]);
    }
}

/// The corner at `c` between direction `e1` (in) and `e2` (out), offset to the outside `u1` / `u2` by `r`.
fn join(
    out: &mut Contour,
    c: Point2,
    e: [(f64, f64); 2],
    u: [(f64, f64); 2],
    r: f64,
    sweep: f64,
    style: &BufferStyle,
) {
    let ([e1, e2], [u1, u2]) = (e, u);
    let v1 = at(c, u1, r);
    let v2 = at(c, u2, r);
    out.push(v1);
    // GEOS (addOutsideTurn): offset points closer than OFFSET_SEGMENT_SEPARATION_FACTOR x the distance make one
    // vertex, which keeps a nearly straight corner from a mitre computed on almost parallel lines
    if (v2[0] - v1[0]).hypot_exact(v2[1] - v1[1]) < r * OFFSET_SEGMENT_SEPARATION_FACTOR {
        return;
    }
    match style.join {
        Join::Round => arc(out, c, r, u1, sweep, style),
        Join::Bevel => {}
        Join::Mitre { limit } => {
            let sum = (u1.0 + u2.0, u1.1 + u2.1);
            let len = sum.0.hypot_exact(sum.1);
            if len > PARALLEL && 2.0 / len <= limit {
                // the offset edges meet 1 / cos(half the turn) = 2 / |u1 + u2| times r from the corner
                out.pop();
                out.push(at(c, sum, 2.0 * r / (len * len)));
            } else {
                // GEOS (addLimitedMitreJoin): cut square to the bisector `b`, limit * r out from the corner
                let b = if len > PARALLEL {
                    (sum.0 / len, sum.1 / len)
                } else {
                    e1
                };
                let reach = limit * r;
                let dot = |p: (f64, f64), q: (f64, f64)| p.0 * q.0 + p.1 * q.1;
                let (d1, d2) = (dot(e1, b), dot(e2, b));
                if d1.abs() > PARALLEL && d2.abs() > PARALLEL {
                    let t1 = (reach - r * dot(u1, b)) / d1;
                    let t2 = (reach - r * dot(u2, b)) / d2;
                    out.pop();
                    out.push([v1[0] + t1 * e1.0, v1[1] + t1 * e1.1]);
                    out.push([v2[0] + t2 * e2.0, v2[1] + t2 * e2.1]);
                }
            }
        }
    }
    if out.last() != Some(&v2) {
        out.push(v2);
    }
}

/// The raw offset curve of the closed sequence `q` (no two neighbours equal, at least 2 points) by `d` mm to the
/// right of its direction. `caps` lists the corners where an open line turns back on itself, which get `cap`
/// instead of the join.
fn raw_curve(q: &[Point2], d: f64, style: &BufferStyle, caps: &[usize], cap: Cap) -> Contour {
    let m = q.len();
    let r = d.abs();
    let side = d.signum();
    let dirs: Vec<(f64, f64)> = (0..m).map(|i| unit(q[i], q[(i + 1) % m])).collect();
    // the unit offset of each edge: its right normal, turned round for a negative distance
    let offs: Vec<(f64, f64)> = dirs.iter().map(|&(x, y)| (side * y, -side * x)).collect();
    let mut out: Contour = Vec::with_capacity(4 * m);
    for j in 0..m {
        let k = (j + m - 1) % m;
        let (e1, e2) = (dirs[k], dirs[j]);
        let (u1, u2) = (offs[k], offs[j]);
        let c = q[j];
        let cross = e1.0 * e2.1 - e1.1 * e2.0;
        let dot = e1.0 * e2.0 + e1.1 * e2.1;
        let back = cross.abs() <= PARALLEL && dot < 0.0;
        if caps.contains(&j) {
            out.push(at(c, u1, r));
            if cap == Cap::Round {
                arc(&mut out, c, r, u1, side * PI, style);
            }
            out.push(at(c, u2, r));
        } else if cross.abs() <= PARALLEL && dot > 0.0 {
            out.push(at(c, u1, r));
        } else if back || cross * d > 0.0 {
            // the offset edges open apart: join them; the sweep from u1 to u2 runs the way the line turns
            let sweep = if back { side * PI } else { cross.atan2(dot) };
            join(&mut out, c, [e1, e2], [u1, u2], r, sweep, style);
        } else {
            // the offset edges cross: through the corner, so the loop between them winds the wrong way
            out.push(at(c, u1, r));
            out.push([c.x, c.y]);
            out.push(at(c, u2, r));
        }
    }
    out
}

/// `region` offset by `distance` mm: outward when positive, inward when negative (GEOS `buffer`). The region is
/// [`repair`]ed first (a distance of 0 is just that), so an invalid one (a hole outside its shell, a self-touching
/// or self-crossing ring) is offset as GEOS's `buffer(0)` reads it; a ring the repair leaves as it was keeps its
/// own start point and direction.
///
/// Known difference: GEOS offsets a self-crossing ring as it stands, so at the crossing point it puts an outside
/// join where the repaired ring has a concave corner. For a positive distance the result then differs from GEOS by
/// up to about the join's reach (0.41 mm on a bow-tie at d = 1 with round joins); a negative distance and every
/// valid region agree. The engine offsets valid geometry only.
///
/// # Errors
/// [`GeomError::NonFinite`] when the distance or a coordinate is not finite, [`GeomError::Style`] when the style
/// is out of range.
pub fn buffer(region: &Region, distance: f64, style: &BufferStyle) -> Result<Region, GeomError> {
    if !distance.is_finite() || !region_finite(region) {
        return Err(GeomError::NonFinite);
    }
    style.check()?;
    if distance == 0.0 {
        return repair(region);
    }
    let region = input_order(region, repair(region)?);
    let curves: Vec<Contour> = simplified_rings(&region, distance)
        .iter()
        .filter(|r| r.len() >= 3)
        .map(|r| raw_curve(r, distance, style, &[], Cap::Flat))
        .collect();
    Ok(positive_fill(&curves))
}

/// How far apart, in mm, a repaired point may lie from an input point and still be the same: the repair rounds
/// coordinates through its integer grid by an ulp or so.
const SAME_POINT: f64 = 1e-9;

fn near(a: Point2, b: Point2) -> bool {
    (a.x - b.x).abs() <= SAME_POINT && (a.y - b.y).abs() <= SAME_POINT
}

/// `repaired` (the repair of `input`) with every ring that the repair left as it was (up to rounding) put back as
/// the input has it: the same points, start point and direction. GEOS offsets the rings as they come, and its input
/// simplification ([`simplify`]) never deletes a ring's first two points, so the start point decides what it
/// deletes.
fn input_order(input: &Region, mut repaired: Region) -> Region {
    let rings: Vec<Vec<Point2>> = input
        .polygons
        .iter()
        .flat_map(|p| core::iter::once(&p.outer).chain(&p.holes))
        .map(|r| distinct(&r.points))
        .collect();
    // every input point with its ring, by x, to find the input rings through a repaired ring's start point
    let mut by_x: Vec<(Point2, usize)> = rings
        .iter()
        .enumerate()
        .flat_map(|(i, r)| r.iter().map(move |&p| (p, i)))
        .collect();
    by_x.sort_by(|a, b| a.0.x.total_cmp(&b.0.x));
    for poly in &mut repaired.polygons {
        for ring in core::iter::once(&mut poly.outer).chain(&mut poly.holes) {
            let got = distinct(&ring.points);
            let Some(&start) = got.first() else { continue };
            let from = by_x.partition_point(|(p, _)| p.x < start.x - SAME_POINT);
            let found = by_x[from..]
                .iter()
                .take_while(|(p, _)| p.x <= start.x + SAME_POINT)
                .find(|(p, i)| near(*p, start) && same_cycle(&rings[*i], &got));
            if let Some(&(_, i)) = found {
                ring.points.clone_from(&rings[i]);
            }
        }
    }
    repaired
}

/// Whether `b` runs through the points of `a` (up to rounding) in the same cyclic order, either way round.
fn same_cycle(a: &[Point2], b: &[Point2]) -> bool {
    let n = a.len();
    if n != b.len() || n == 0 {
        return false;
    }
    (0..n).filter(|&o| near(a[o], b[0])).any(|o| {
        (0..n).all(|i| near(a[(o + i) % n], b[i])) || (0..n).all(|i| near(a[(o + n - i) % n], b[i]))
    })
}

/// Every ring of `region` simplified for an offset by `distance` as GEOS does it ([`simplify`]), then oriented
/// as [`crate::overlay::oriented_rings`] orients it (outer rings counter-clockwise, holes clockwise).
///
/// The simplification runs in the ring's own order and on the side GEOS offsets (`BufferCurveSetBuilder::addPolygon`,
/// `addPolygonRingSide`): an outer ring on its left for a positive distance and on its right for a negative one, a
/// hole on the other side, and either side turned round when the ring runs counter-clockwise by its signed area.
fn simplified_rings(region: &Region, distance: f64) -> Vec<Vec<Point2>> {
    let tol = distance.abs() / SIMPLIFY_FACTOR;
    let mut out = Vec::new();
    for poly in &region.polygons {
        let rings =
            core::iter::once((&poly.outer, false)).chain(poly.holes.iter().map(|h| (h, true)));
        for (ring, hole) in rings {
            let mut pts = distinct(&ring.points);
            if pts.len() < 3 {
                continue;
            }
            let ccw = signed_area(&pts) > 0.0;
            let right = ((distance < 0.0) != hole) != ccw;
            pts.push(pts[0]);
            let mut simple = simplify(&pts, if right { -tol } else { tol });
            simple.pop();
            if ccw == hole {
                simple.reverse();
            }
            out.push(simple);
        }
    }
    out
}

/// The area within `distance` mm of a set of open lines (GEOS `buffer` of a `LineString` or `MultiLineString`),
/// with `cap` at their ends. A line of one point gives a disc with round caps and nothing with flat ones; a
/// distance of 0 or less gives an empty region.
///
/// Known gap (flat caps with mitre joins): at an inside turn GEOS joins the two offset segments at their
/// intersection point (`OffsetSegmentGenerator::addInsideTurn`) and drops what lies beyond it; the raw curve here
/// runs through the corner instead and leaves that loop to the positive winding. That holds while a round cap or
/// the rest of the line covers the loop, but a flat cap within the distance of a sharp inside turn leaves part of
/// it uncovered, outside GEOS's result: up to 0.59 mm in a random comparison with shapely (pinned by an ignored
/// test). Round caps agreed to 6e-15 mm. The engine uses mitre joins only on polygon buffers (`inlay.py`,
/// `plate.py`, `ops.py`), so it never takes this path.
///
/// # Errors
/// [`GeomError::NonFinite`] when the distance or a coordinate is not finite, [`GeomError::Style`] when the style
/// is out of range.
pub fn buffer_paths(
    paths: &PathSet,
    distance: f64,
    style: &BufferStyle,
    cap: Cap,
) -> Result<Region, GeomError> {
    if !distance.is_finite() || !paths_finite(paths) {
        return Err(GeomError::NonFinite);
    }
    style.check()?;
    let mut curves: Vec<Contour> = Vec::new();
    if distance > 0.0 {
        for line in &paths.lines {
            let mut pts: Vec<Point2> = Vec::with_capacity(line.len());
            for &p in line {
                if pts.last() != Some(&p) {
                    pts.push(p);
                }
            }
            match pts.len() {
                0 => {}
                1 if cap == Cap::Round => {
                    let c = pts[0];
                    let mut disc = vec![[c.x + distance, c.y]];
                    arc(&mut disc, c, distance, (1.0, 0.0), 2.0 * PI, style);
                    curves.push(disc);
                }
                1 => {}
                _ => {
                    // out along the line on its right side and back on its left: the ends are corners that turn
                    // straight back, and get the cap. Each side is simplified on its own, as GEOS does
                    // (`OffsetCurveBuilder::computeLineBufferCurve`); both keep the end points.
                    let tol = distance / SIMPLIFY_FACTOR;
                    let mut q = simplify(&pts, -tol);
                    let left = simplify(&pts, tol);
                    let end = q.len() - 1;
                    q.extend(left[1..left.len() - 1].iter().rev());
                    curves.push(raw_curve(&q, distance, style, &[0, end], cap));
                }
            }
        }
    }
    Ok(positive_fill(&curves))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn segments_follow_geos_rounding() {
        let s = BufferStyle {
            join: Join::Round,
            arc: ArcSteps::QuadSegs(16),
        };
        assert_eq!(s.segments(FRAC_PI_2, 1.0), 16);
        assert_eq!(s.segments(PI, 1.0), 32);
        assert_eq!(s.segments(FRAC_PI_2 / 16.0 * 0.4, 1.0), 0);
        let t = BufferStyle {
            join: Join::Round,
            arc: ArcSteps::Tolerance(1.0 - (PI / 64.0).cos()),
        };
        assert!((16..=17).contains(&t.segments(FRAC_PI_2, 1.0)));
    }

    #[test]
    fn styles_out_of_range_are_errors() {
        let empty = Region { polygons: vec![] };
        for style in [
            BufferStyle {
                join: Join::Round,
                arc: ArcSteps::QuadSegs(0),
            },
            BufferStyle {
                join: Join::Round,
                arc: ArcSteps::Tolerance(0.0),
            },
            BufferStyle {
                join: Join::Mitre { limit: f64::NAN },
                arc: ArcSteps::QuadSegs(8),
            },
        ] {
            assert!(matches!(
                buffer(&empty, 1.0, &style),
                Err(GeomError::Style(_))
            ));
        }
        assert_eq!(
            buffer(&empty, f64::INFINITY, &BufferStyle::default()),
            Err(GeomError::NonFinite)
        );
    }
}
