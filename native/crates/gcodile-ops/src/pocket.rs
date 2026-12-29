//! The offset-ring area clearing, the twin of `gcodile/ops.py`'s `Pocket.generate` and `Pocket.cutting_shape`.

use core::cmp::Ordering;

use gcodile_geom::{ArcSteps, BufferStyle, Join, area, buffer, union};
use gcodile_model::{
    CutDirection, LibraryData, Move, PocketSpec, Point2, Polygon2D, Region, Stock, Toolpath,
    format_g,
};

use crate::path::{
    densify, depth_levels, norm, or_preset, searchsorted_right, signed_area, simplify,
};
use crate::{OpsError, RETRACT};

/// Segments per quarter circle of every pocket buffer (shapely's default `quad_segs=16`).
const QUAD_SEGS: u32 = 16;
/// mm between the points of a densified ring, so the ramp can change Z along an edge.
const DENSIFY_STEP: f64 = 0.5;
/// mm off a straight line that `_simplify` still merges.
const SIMPLIFY_TOL: f64 = 1e-3;
/// mm: hairline gaps between a pocket and its relief are closed (`gcodile/ops.py`'s `SEAM`).
pub const SEAM: f64 = 1e-4;
/// mm: distances and coordinates this close count as equal in the canonical cut order (`gcodile/ops.py`'s `TIE`).
pub const TIE: f64 = 1e-9;
/// mm²: smaller buffer leftovers are no region and no ring.
const MIN_AREA: f64 = 1e-9;
/// mm: how far a link may stray outside its region and still count as inside (`regions[ri].buffer(1e-3)`).
const REACH: f64 = 1e-3;

const ROUND: BufferStyle = BufferStyle {
    join: Join::Round,
    arc: ArcSteps::QuadSegs(QUAD_SEGS),
};
/// `buffer(..., join_style="mitre")` with shapely's default mitre limit 5.
const MITRE: BufferStyle = BufferStyle {
    join: Join::Mitre { limit: 5.0 },
    arc: ArcSteps::QuadSegs(QUAD_SEGS),
};

/// Python's `repr(value)` of a float (`f"{value}"`): the shortest round-trip digits, `.0` on whole numbers,
/// exponent form below 1e-4 and from 1e16.
fn py_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_owned();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.to_owned();
    }
    let sci = format!("{value:e}");
    let (mantissa, exp) = sci.split_once('e').unwrap_or((sci.as_str(), "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if value == 0.0 || (-4..16).contains(&exp) {
        let plain = format!("{value}");
        if plain.contains('.') {
            plain
        } else {
            plain + ".0"
        }
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{mantissa}e{sign}{:02}", exp.unsigned_abs())
    }
}

/// `Pocket.cutting_shape`: the shape, or with a relief the union of both, out by [`SEAM`] and back in with mitre
/// joins, which closes a hairline gap or hole between them (narrower than 2 x `SEAM`) and keeps the corners.
///
/// # Errors
/// [`OpsError::Geom`] for a non-finite coordinate.
pub fn cutting_shape(spec: &PocketSpec) -> Result<Region, OpsError> {
    let Some(clearance) = &spec.clearance else {
        return Ok(spec.shape.clone());
    };
    let merged = union(&spec.shape, clearance)?;
    let out = buffer(&merged, SEAM, &MITRE)?;
    Ok(buffer(&out, -SEAM, &MITRE)?)
}

fn poly_area(p: &Polygon2D) -> f64 {
    area(&Region {
        polygons: vec![p.clone()],
    })
}

/// shapely's `orient`: conventional = `sign=-1.0`, the exterior clockwise and the holes counter-clockwise; climb =
/// `sign=1.0`, the reverse.
fn orient(mut p: Polygon2D, direction: CutDirection) -> Polygon2D {
    let sign = match direction {
        CutDirection::Conventional => -1.0,
        CutDirection::Climb => 1.0,
    };
    if sign * signed_area(&p.outer.points) < 0.0 {
        p.outer.points.reverse();
    }
    for h in &mut p.holes {
        if sign * signed_area(&h.points) > 0.0 {
            h.points.reverse();
        }
    }
    p
}

/// `_left_top`: the left-most point, the top-most of those within [`TIE`] of it; of points within `TIE` of that one
/// in y as well, the first.
pub(crate) fn left_top(pts: &[Point2]) -> usize {
    let min_x = pts.iter().map(|p| p.x).fold(f64::INFINITY, f64::min);
    let near = |p: &Point2| p.x <= min_x + TIE;
    let max_y = pts
        .iter()
        .filter(|p| near(p))
        .map(|p| p.y)
        .fold(f64::NEG_INFINITY, f64::max);
    pts.iter()
        .position(|p| near(p) && p.y >= max_y - TIE)
        .unwrap_or(0)
}

/// `_cmp_left_top`: left-most first, then top-most first; within [`TIE`] two points are equal.
pub(crate) fn cmp_left_top(a: Point2, b: Point2) -> Ordering {
    if (a.x - b.x).abs() > TIE {
        return if a.x < b.x {
            Ordering::Less
        } else {
            Ordering::Greater
        };
    }
    if (a.y - b.y).abs() > TIE {
        return if a.y > b.y {
            Ordering::Less
        } else {
            Ordering::Greater
        };
    }
    Ordering::Equal
}

/// `_first_nearest`: the first index whose distance is within [`TIE`] of the smallest.
fn first_nearest(d: &[f64]) -> usize {
    let min = d.iter().copied().fold(f64::INFINITY, f64::min);
    d.iter().position(|&v| v <= min + TIE).unwrap_or(0)
}

/// GEOS's `Distance::pointToSegment`.
fn point_segment(p: Point2, a: Point2, b: Point2) -> f64 {
    if a == b {
        return norm(p.x - a.x, p.y - a.y);
    }
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len2 = dx * dx + dy * dy;
    let r = ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2;
    if r <= 0.0 {
        return norm(p.x - a.x, p.y - a.y);
    }
    if r >= 1.0 {
        return norm(p.x - b.x, p.y - b.y);
    }
    let s = ((a.y - p.y) * dx - (a.x - p.x) * dy) / len2;
    s.abs() * len2.sqrt()
}

/// The distance from `p` to the closed ring `ring` (`ring.distance(Point(p))`).
fn ring_distance(p: Point2, ring: &[Point2]) -> f64 {
    let n = ring.len();
    (0..n)
        .map(|i| point_segment(p, ring[i], ring[(i + 1) % n]))
        .fold(f64::INFINITY, f64::min)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Locate {
    Inside,
    On,
    Outside,
}

fn locate_ring(p: Point2, ring: &[Point2]) -> Locate {
    let n = ring.len();
    let mut inside = false;
    for i in 0..n {
        let (a, b) = (ring[i], ring[(i + 1) % n]);
        let cross = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x);
        if cross == 0.0
            && p.x >= a.x.min(b.x)
            && p.x <= a.x.max(b.x)
            && p.y >= a.y.min(b.y)
            && p.y <= a.y.max(b.y)
        {
            return Locate::On;
        }
        if (a.y > p.y) != (b.y > p.y) {
            let x = a.x + (p.y - a.y) * (b.x - a.x) / (b.y - a.y);
            if p.x < x {
                inside = !inside;
            }
        }
    }
    if inside {
        Locate::Inside
    } else {
        Locate::Outside
    }
}

fn locate_polygon(p: Point2, poly: &Polygon2D) -> Locate {
    match locate_ring(p, &poly.outer.points) {
        Locate::Inside => {}
        other => return other,
    }
    for h in &poly.holes {
        match locate_ring(p, &h.points) {
            Locate::Outside => {}
            Locate::On => return Locate::On,
            Locate::Inside => return Locate::Outside,
        }
    }
    Locate::Inside
}

fn locate_region(p: Point2, region: &Region) -> Locate {
    let mut best = Locate::Outside;
    for poly in &region.polygons {
        match locate_polygon(p, poly) {
            Locate::Inside => return Locate::Inside,
            Locate::On => best = Locate::On,
            Locate::Outside => {}
        }
    }
    best
}

/// `polygon.distance(Point(p))`: 0 inside or on it, else the distance to its nearest ring.
fn polygon_distance(p: Point2, poly: &Polygon2D) -> f64 {
    if locate_polygon(p, poly) != Locate::Outside {
        return 0.0;
    }
    core::iter::once(&poly.outer)
        .chain(&poly.holes)
        .map(|r| ring_distance(p, &r.points))
        .fold(f64::INFINITY, f64::min)
}

fn cross(ax: f64, ay: f64, bx: f64, by: f64) -> f64 {
    ax * by - ay * bx
}

/// `reach.covers(LineString([a, b]))`: no part of the segment outside the region. The segment is cut where it
/// meets a ring, and every end and the middle of every piece must lie inside or on the region.
fn covers_segment(region: &Region, a: Point2, b: Point2) -> bool {
    if locate_region(a, region) == Locate::Outside || locate_region(b, region) == Locate::Outside {
        return false;
    }
    if a == b {
        return true;
    }
    let (ux, uy) = (b.x - a.x, b.y - a.y);
    let len2 = ux * ux + uy * uy;
    let mut ts = vec![0.0, 1.0];
    for poly in &region.polygons {
        for ring in core::iter::once(&poly.outer).chain(&poly.holes) {
            let pts = &ring.points;
            let n = pts.len();
            for i in 0..n {
                let (c, d) = (pts[i], pts[(i + 1) % n]);
                let (vx, vy) = (d.x - c.x, d.y - c.y);
                let (wx, wy) = (c.x - a.x, c.y - a.y);
                let den = cross(ux, uy, vx, vy);
                if den == 0.0 {
                    if cross(wx, wy, ux, uy) == 0.0 {
                        // collinear: the edge's ends where they fall on the segment
                        for e in [c, d] {
                            let t = ((e.x - a.x) * ux + (e.y - a.y) * uy) / len2;
                            if t > 0.0 && t < 1.0 {
                                ts.push(t);
                            }
                        }
                    }
                    continue;
                }
                let t = cross(wx, wy, vx, vy) / den;
                let u = cross(wx, wy, ux, uy) / den;
                if (0.0..=1.0).contains(&u) && t > 0.0 && t < 1.0 {
                    ts.push(t);
                }
            }
        }
    }
    ts.sort_by(f64::total_cmp);
    ts.windows(2).all(|w| {
        let t = f64::midpoint(w[0], w[1]);
        locate_region(Point2::new(a.x + ux * t, a.y + uy * t), region) != Locate::Outside
    })
}

/// The region a ring piece lies in (`min(regions, key=distance to its representative point)`): the one with the
/// smallest largest distance to the piece's exterior points. The piece lies inside its own region, so that distance
/// is about 0 there and not elsewhere; it needs no interior point.
fn home_of(piece: &Polygon2D, regions: &[Polygon2D]) -> usize {
    if regions.len() == 1 {
        return 0;
    }
    let mut best = (0, f64::INFINITY);
    for (i, r) in regions.iter().enumerate() {
        let mut worst: f64 = 0.0;
        for &p in &piece.outer.points {
            worst = worst.max(polygon_distance(p, r));
            if worst >= best.1 {
                break;
            }
        }
        if worst < best.1 {
            best = (i, worst);
        }
    }
    best.0
}

/// `_lap`: one closed lap from `pts[0]`, ramping from `z_from` to `z_to` over the first `ramp_length` mm. After a
/// ramp the ramp section is cut again at full depth, so the lap ends at the ramp end.
fn lap(
    pts: &[Point2],
    z_from: f64,
    z_to: f64,
    ramp_length: f64,
    feed: f64,
    plunge: f64,
) -> Vec<Move> {
    let n = pts.len();
    let closed: Vec<Point2> = pts.iter().copied().chain(pts.first().copied()).collect();
    let mut s = Vec::with_capacity(n + 1);
    let mut acc = 0.0; // np.cumsum: sequential
    s.push(0.0);
    for w in closed.windows(2) {
        acc += norm(w[1].x - w[0].x, w[1].y - w[0].y);
        s.push(acc);
    }
    let length = s[s.len() - 1];
    let ramp = if z_to < z_from - 1e-9 {
        // Python's min(ramp_length, length / 2)
        if length / 2.0 < ramp_length {
            length / 2.0
        } else {
            ramp_length
        }
    } else {
        0.0
    };
    let mut seq = closed;
    let mut s_seq = s.clone();
    if ramp > 0.0 {
        let k = searchsorted_right(&s, ramp).max(1);
        seq.extend_from_slice(&pts[1..k]);
        s_seq.extend(s[1..k].iter().map(|&v| length + v));
    }
    let mut moves = Vec::with_capacity(seq.len());
    let mut last_z = z_from;
    for (p, sv) in seq.into_iter().zip(s_seq) {
        let z = if ramp > 0.0 && sv < ramp {
            z_from + (z_to - z_from) * sv / ramp
        } else {
            z_to
        };
        let f = if z < last_z - 1e-6 { plunge } else { feed };
        moves.push(Move::at(p, z, Some(f)));
        last_z = z;
    }
    moves
}

/// The pocket clearing of `spec` on `stock`, with the cutter, preset and safe height from `library`: the twin of
/// `Pocket.generate(job)`.
///
/// The tool centre follows offset rings of the cutting shape ([`cutting_shape`]): the first one tool radius inside
/// the wall, each next one `stepover` x the tool diameter further in, cut innermost first and the wall last, walls
/// clockwise and islands counter-clockwise (conventional), or the reverse (climb). One region of the area the tool
/// reaches is cleared at a time,
/// every depth level of it, in passes of at most the stepdown spread evenly; the first ring of each level is
/// entered with a ramp over `ramp_length` mm (at most half a lap). Between rings the tool moves on a feed link
/// lifted `link_clearance` mm above the floor, or retracts to safe Z when the link would leave the region.
///
/// The order is canonical, as in Python: the regions left-top first (by their left-most, top-most point) and then
/// the nearest; each ring read from its left-top point and entered at the first nearest point; of equally near
/// rings the one whose entry point is left-top first, and of rings entered at the same point the one whose own
/// left-top point comes first. Values within [`TIE`] count as equal, on every distance and both axes.
///
/// # Errors
/// [`OpsError::UnknownName`] for a tool or preset the library lacks; [`OpsError::Input`] for a machine that is no
/// mill, a stepover outside 0..0.5, a link clearance outside 0..safe Z, a pocket no part of which the tool fits,
/// or a stepdown that gives no number of passes; [`OpsError::Geom`] for a non-finite coordinate.
pub fn pocket(
    spec: &PocketSpec,
    stock: &Stock,
    library: &LibraryData,
) -> Result<Toolpath, OpsError> {
    let Some(tool) = library.tools.get(&spec.tool) else {
        let tools = &library.machine.as_mill()?.tools;
        return Err(OpsError::UnknownName(format!(
            "unknown tool '{}' (see gcodile/data/tools/{tools}.toml)",
            spec.tool
        )));
    };
    let preset = tool.preset(stock.resolve_preset(&library.materials))?;
    let stepdown = or_preset(spec.stepdown, preset.stepdown);
    let feed = or_preset(spec.feed, preset.feed);
    let plunge = or_preset(spec.plunge, preset.plunge);
    let safe = library.machine.as_mill()?.safe_z;
    if !(0.0 < spec.stepover && spec.stepover <= 0.5) {
        return Err(OpsError::Input(format!(
            "{}: stepover {} outside 0..0.5 of the tool diameter",
            spec.label,
            py_repr(spec.stepover)
        )));
    }
    if !(0.0 <= spec.link_clearance && spec.link_clearance <= safe) {
        return Err(OpsError::Input(format!(
            "{}: link clearance must be between 0 and safe Z ({} mm)",
            spec.label,
            format_g(safe)
        )));
    }

    let shape = cutting_shape(spec)?;
    let radius = tool.radius();
    let reachable = buffer(&shape, -radius, &ROUND)?; // where the tool centre may go
    if reachable.polygons.is_empty() {
        return Err(OpsError::Input(format!(
            "{}: no part of the pocket is wide enough for {}",
            spec.label, tool.id
        )));
    }
    let first_ring = reachable.clone(); // the offset of the first pass below: the same call
    let mut regions: Vec<Polygon2D> = reachable
        .polygons
        .into_iter()
        .filter(|p| poly_area(p) >= MIN_AREA)
        .map(|p| orient(p, spec.direction))
        .collect();
    if regions.is_empty() {
        // Python fails here on `regions[0]`; nothing the tool fits is left
        return Err(OpsError::Input(format!(
            "{}: no part of the pocket is wide enough for {}",
            spec.label, tool.id
        )));
    }
    // left-top first, not in the backend's order (a stable sort, as Python's)
    let starts: Vec<Point2> = regions
        .iter()
        .map(|r| r.outer.points[left_top(&r.outer.points)])
        .collect();
    let mut order: Vec<usize> = (0..regions.len()).collect();
    order.sort_by(|&a, &b| cmp_left_top(starts[a], starts[b]));
    regions = order.iter().map(|&i| regions[i].clone()).collect();

    let mut rings: Vec<Vec<(usize, Vec<Point2>)>> = vec![Vec::new(); regions.len()]; // per region: (offset no, points)
    let mut k = 0usize;
    loop {
        let d = radius + k as f64 * spec.stepover * tool.diameter;
        let g = if k == 0 {
            first_ring.clone()
        } else {
            buffer(&shape, -d, &ROUND)?
        };
        if g.polygons.is_empty() {
            break;
        }
        for poly in g.polygons {
            if poly.outer.points.is_empty() || poly_area(&poly) < MIN_AREA {
                continue; // degenerate buffer leftovers
            }
            let poly = orient(poly, spec.direction);
            let home = home_of(&poly, &regions);
            for ring in core::iter::once(&poly.outer).chain(&poly.holes) {
                let mut pts = densify(&ring.points, DENSIFY_STEP);
                let start = left_top(&pts);
                pts.rotate_left(start);
                rings[home].push((k, pts));
            }
        }
        k += 1;
    }

    let levels: Vec<f64> = depth_levels(&spec.label, spec.depth, stepdown)?
        .into_iter()
        .map(|d| -d)
        .collect();
    let first = &regions[0].outer.points;
    let mut moves = vec![Move::at(first[left_top(first)], safe, None)];
    let mut here = first[left_top(first)];
    let mut todo: Vec<usize> = (0..regions.len()).collect();
    while !todo.is_empty() {
        // one region at a time, all depths, nearest region next
        let d: Vec<f64> = todo
            .iter()
            .map(|&i| ring_distance(here, &regions[i].outer.points))
            .collect();
        let ri = todo.remove(first_nearest(&d));
        let reach = buffer(
            &Region {
                polygons: vec![regions[ri].clone()],
            },
            REACH,
            &ROUND,
        )?;
        let mut kks: Vec<usize> = rings[ri].iter().map(|(k, _)| *k).collect();
        kks.sort_unstable();
        kks.dedup();
        let mut inside = false; // tool in the material (false = above the stock)
        for (li, &z) in levels.iter().enumerate() {
            let z_top = if li == 0 { 0.0 } else { levels[li - 1] };
            let mut entered = false; // this depth level has been ramped into
            for &kk in kks.iter().rev() {
                // innermost first
                let mut group: Vec<&[Point2]> = rings[ri]
                    .iter()
                    .filter(|(k, _)| *k == kk)
                    .map(|(_, p)| p.as_slice())
                    .collect();
                while !group.is_empty() {
                    let entry: Vec<usize> = group
                        .iter()
                        .map(|p| {
                            let d: Vec<f64> =
                                p.iter().map(|q| norm(q.x - here.x, q.y - here.y)).collect();
                            first_nearest(&d)
                        })
                        .collect();
                    let gap: Vec<f64> = group
                        .iter()
                        .zip(&entry)
                        .map(|(p, &e)| norm(p[e].x - here.x, p[e].y - here.y))
                        .collect();
                    let min_gap = gap.iter().copied().fold(f64::INFINITY, f64::min);
                    let near: Vec<usize> = (0..group.len())
                        .filter(|&i| gap[i] <= min_gap + TIE)
                        .collect();
                    let near_pts: Vec<Point2> = near.iter().map(|&i| group[i][entry[i]]).collect();
                    let mut j = near[left_top(&near_pts)];
                    let same: Vec<usize> = near
                        .iter()
                        .copied()
                        .filter(|&i| {
                            cmp_left_top(group[i][entry[i]], group[j][entry[j]]) == Ordering::Equal
                        })
                        .collect();
                    if same.len() > 1 {
                        // rings that meet at the entry point: the one that starts left-top first
                        let starts: Vec<Point2> = same.iter().map(|&i| group[i][0]).collect();
                        j = same[left_top(&starts)];
                    }
                    let mut pts = group.remove(j).to_vec();
                    pts.rotate_left(entry[j]);
                    let p0 = pts[0];
                    if inside && !covers_segment(&reach, here, p0) {
                        moves.push(Move::at(here, safe, None));
                        inside = false;
                    }
                    if inside {
                        let floor = moves[moves.len() - 1].z;
                        if spec.link_clearance != 0.0 && norm(p0.x - here.x, p0.y - here.y) > 1e-6 {
                            // A feed link may cross uncleared material, so do not turn it into a rapid. The
                            // surrounding laps finish the small lifted strip.
                            let lifted = floor + spec.link_clearance;
                            moves.push(Move::at(here, lifted, Some(plunge)));
                            moves.push(Move::at(p0, lifted, Some(feed)));
                            moves.push(Move::at(p0, floor, Some(plunge)));
                        } else {
                            moves.push(Move::at(p0, floor, Some(feed)));
                        }
                    } else {
                        moves.push(Move::at(p0, safe, None));
                        moves.push(Move::at(p0, RETRACT, None));
                        moves.push(Move::at(p0, z_top, Some(plunge)));
                        inside = true;
                        entered = false;
                    }
                    if entered {
                        moves.extend(lap(&pts, z, z, 0.0, feed, plunge));
                    } else {
                        let z_from = moves[moves.len() - 1].z;
                        moves.extend(lap(&pts, z_from, z, spec.ramp_length, feed, plunge));
                        entered = true;
                    }
                    let last = moves[moves.len() - 1];
                    here = Point2::new(last.x, last.y);
                }
            }
        }
        moves.push(Move::at(here, safe, None));
    }
    let rpm = spec.rpm.filter(|&r| r != 0).unwrap_or(preset.rpm);
    Ok(Toolpath {
        tool_id: tool.id.clone(),
        rpm,
        moves: simplify(&moves, SIMPLIFY_TOL),
        label: spec.label.clone(),
        findings: Vec::new(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use gcodile_model::Ring2D;

    fn ring(pts: &[(f64, f64)]) -> Vec<Point2> {
        pts.iter().map(|&(x, y)| Point2::new(x, y)).collect()
    }

    #[test]
    fn python_repr_of_a_stepover() {
        assert_eq!(py_repr(0.6), "0.6");
        assert_eq!(py_repr(0.0), "0.0");
        assert_eq!(py_repr(-1.0), "-1.0");
        assert_eq!(py_repr(1e-5), "1e-05");
        assert_eq!(py_repr(f64::NAN), "nan");
    }

    #[test]
    fn left_top_takes_the_top_of_near_ties() {
        let pts = ring(&[
            (0.0, 0.0),
            (5.0, 9.0),
            (1e-10, 3.0),
            (0.0, 3.0 + 5e-10),
            (1.0, 4.0),
        ]);
        assert_eq!(left_top(&pts), 2); // within TIE of the left-most and of the top-most, the first
        assert_eq!(cmp_left_top(pts[2], pts[3]), Ordering::Equal);
        assert_eq!(cmp_left_top(pts[0], pts[3]), Ordering::Greater);
        assert_eq!(first_nearest(&[3.0, 1.0 + 5e-10, 1.0]), 1);
    }

    #[test]
    fn covers_a_segment_only_inside() {
        // a U: the segment across its mouth leaves it
        let u = Region {
            polygons: vec![Polygon2D {
                outer: Ring2D {
                    points: ring(&[
                        (0.0, 0.0),
                        (10.0, 0.0),
                        (10.0, 10.0),
                        (7.0, 10.0),
                        (7.0, 3.0),
                        (3.0, 3.0),
                        (3.0, 10.0),
                        (0.0, 10.0),
                    ]),
                },
                holes: vec![],
            }],
        };
        let p = |x, y| Point2::new(x, y);
        assert!(covers_segment(&u, p(1.0, 1.0), p(9.0, 1.0)));
        assert!(covers_segment(&u, p(0.0, 0.0), p(10.0, 0.0))); // on the boundary
        assert!(!covers_segment(&u, p(1.0, 8.0), p(9.0, 8.0)));
        assert!(covers_segment(&u, p(3.0, 3.0), p(3.0, 3.0)));
        assert!(!covers_segment(&u, p(5.0, 5.0), p(5.0, 5.0)));
    }

    #[test]
    fn lap_ramps_then_repeats_the_ramp() {
        let sq = ring(&[(0.0, 0.0), (0.0, 4.0), (4.0, 4.0), (4.0, 0.0)]);
        let m = lap(&sq, 0.0, -1.0, 6.0, 100.0, 50.0);
        // the lap back to the start, then the ramp section (one more point) again at full depth
        assert_eq!(m.len(), 5 + 1);
        assert_eq!((m[0].z, m[0].feed), (0.0, Some(100.0)));
        assert_eq!((m[1].z, m[1].feed), (-4.0 / 6.0, Some(50.0)));
        assert!(m[2..].iter().all(|v| v.z == -1.0));
        assert_eq!((m[5].x, m[5].y, m[5].feed), (0.0, 4.0, Some(100.0)));
    }
}
