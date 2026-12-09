//! The line following, the twin of `gcodile/ops.py`'s `Trace.generate`.

use core::cmp::Ordering;

use gcodile_geom::GeomError;
use gcodile_model::{LibraryData, Move, Point2, Stock, Toolpath, TraceSpec};

use crate::path::{densify, norm, or_preset, signed_area, simplify};
use crate::pocket::{TIE, cmp_left_top, left_top};
use crate::{OpsError, RETRACT};

/// mm between the points of a densified line (`_densify_open(..., 0.5)`).
const DENSIFY_STEP: f64 = 0.5;
/// mm off a straight line that `_simplify` still merges.
const SIMPLIFY_TOL: f64 = 1e-3;

/// `np.allclose(a, b)` of two points: every coordinate within `1e-8 + 1e-5 x |b|` (numpy's defaults, relative to
/// the second argument).
fn allclose(a: Point2, b: Point2) -> bool {
    let close = |x: f64, y: f64| (x - y).abs() <= 1e-8 + 1e-5 * y.abs();
    close(a.x, b.x) && close(a.y, b.y)
}

/// `_densify_open`: each segment of the open line cut into equal steps of at most `max_step` mm, the end point of
/// each step kept after the first point.
fn densify_open(pts: &[Point2], max_step: f64) -> Vec<Point2> {
    let mut out: Vec<Point2> = pts.iter().take(1).copied().collect();
    for w in pts.windows(2) {
        let (a, b) = (w[0], w[1]);
        let (dx, dy) = (b.x - a.x, b.y - a.y);
        // np.ceil of a float, then int(); the coordinates are finite here, so is the step count
        let steps = (norm(dx, dy) / max_step).ceil();
        let steps = if steps >= 1.0 {
            steps.min(1e9) as usize
        } else {
            1
        };
        let nf = steps as f64;
        for k in 1..=steps {
            let kf = k as f64;
            // numpy: a + (b - a) * k / n, evaluated left to right
            out.push(Point2::new(a.x + dx * kf / nf, a.y + dy * kf / nf));
        }
    }
    out
}

/// `_trace_line`: a line to trace, densified. An open one as given; a closed one (ends within `np.allclose`) as a
/// ring run counter-clockwise from its left-top point and closed exactly on it.
fn trace_line(pts: &[Point2]) -> Vec<Point2> {
    let n = pts.len();
    if n < 2 || !allclose(pts[0], pts[n - 1]) {
        return densify_open(pts, DENSIFY_STEP);
    }
    let mut ring = pts[..n - 1].to_vec();
    if signed_area(&ring) < 0.0 {
        ring.reverse();
    }
    let mut ring = densify(&ring, DENSIFY_STEP);
    let start = left_top(&ring);
    ring.rotate_left(start);
    ring.push(ring[0]);
    ring
}

fn dist(a: Point2, b: Point2) -> f64 {
    norm(a.x - b.x, a.y - b.y)
}

/// The line following of `spec` on `stock`, with the cutter, preset and safe height from `library`: the twin of
/// `Trace.generate(job)`.
///
/// The tool centre follows each line to the depth, in passes of at most the stepdown spread evenly: an open line
/// back and forth, one pass each way, without lifting; a closed one (first point = last point, within
/// `np.allclose`) lap after lap. The groove is as wide as the cutter.
///
/// The order is canonical, as in Python: a closed line runs counter-clockwise from its left-most, top-most point;
/// an open one is entered at its nearer end, the left-top one of equally near ends. The first move goes to the
/// left-top one of all entry points; the next line is the nearest, of equally near lines the one entered left-top
/// first, and of lines entered at the same point the one whose first step goes left-top first. Values within
/// [`TIE`] count as equal.
///
/// # Errors
/// [`OpsError::UnknownName`] for a tool or preset the library lacks; [`OpsError::Input`] for a machine that is no
/// mill, no line of two points or more, or a stepdown that gives no number of passes; [`OpsError::Geom`] for a
/// non-finite coordinate (Python fails there with a `ValueError`).
pub fn trace(spec: &TraceSpec, stock: &Stock, library: &LibraryData) -> Result<Toolpath, OpsError> {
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

    if spec
        .lines
        .lines
        .iter()
        .flatten()
        .any(|p| !(p.x.is_finite() && p.y.is_finite()))
    {
        return Err(GeomError::NonFinite.into());
    }
    let mut todo: Vec<Vec<Point2>> = spec
        .lines
        .lines
        .iter()
        .map(|ln| trace_line(ln))
        .filter(|p| p.len() >= 2)
        .collect();
    if todo.is_empty() {
        return Err(OpsError::Input(format!(
            "{}: no line to follow",
            spec.label
        )));
    }
    let passes = (spec.depth / stepdown - 1e-9).ceil();
    if passes.is_nan() || passes.is_infinite() {
        return Err(OpsError::Input(format!(
            "{}: depth {} and stepdown {stepdown} give no number of passes",
            spec.label, spec.depth
        )));
    }
    let n_passes = if passes > 0.0 { passes as usize } else { 0 };
    let levels: Vec<f64> = (0..n_passes)
        .map(|i| -spec.depth * (i + 1) as f64 / n_passes as f64)
        .collect();

    let ends: Vec<Point2> = todo.iter().flat_map(|p| [p[0], p[p.len() - 1]]).collect();
    let mut here = ends[left_top(&ends)];
    let mut moves = vec![Move::at(here, safe, None)];
    while !todo.is_empty() {
        // each line entered at its nearer end, the left-top one of equally near ends (a closed line at its start)
        for p in &mut todo {
            let (first, last) = (p[0], p[p.len() - 1]);
            let (d0, d1) = (dist(first, here), dist(last, here));
            if d1 < d0 - TIE || (d1 <= d0 + TIE && cmp_left_top(last, first) == Ordering::Less) {
                p.reverse();
            }
        }
        // the nearest line; of equally near ones the one entered left-top first, then the one going left-top first
        let gap: Vec<f64> = todo.iter().map(|p| dist(p[0], here)).collect();
        let min_gap = gap.iter().copied().fold(f64::INFINITY, f64::min);
        let near: Vec<usize> = (0..todo.len())
            .filter(|&i| gap[i] <= min_gap + TIE)
            .collect();
        let entries: Vec<Point2> = near.iter().map(|&i| todo[i][0]).collect();
        let mut j = near[left_top(&entries)];
        let same: Vec<usize> = near
            .iter()
            .copied()
            .filter(|&i| cmp_left_top(todo[i][0], todo[j][0]) == Ordering::Equal)
            .collect();
        if same.len() > 1 {
            let steps: Vec<Point2> = same.iter().map(|&i| todo[i][1]).collect();
            j = same[left_top(&steps)];
        }
        let mut pts = todo.remove(j);
        let closed = allclose(pts[0], pts[pts.len() - 1]);
        moves.push(Move::at(pts[0], safe, None));
        moves.push(Move::at(pts[0], RETRACT, None));
        moves.push(Move::at(pts[0], 0.0, Some(plunge)));
        for &z in &levels {
            moves.push(Move::at(pts[0], z, Some(plunge)));
            moves.extend(pts[1..].iter().map(|&p| Move::at(p, z, Some(feed))));
            if !closed {
                pts.reverse();
            }
        }
        let last = moves[moves.len() - 1];
        here = Point2::new(last.x, last.y);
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

    fn pts(p: &[(f64, f64)]) -> Vec<Point2> {
        p.iter().map(|&(x, y)| Point2::new(x, y)).collect()
    }

    #[test]
    fn allclose_is_relative_to_the_second_point() {
        let a = Point2::new(100.0, 0.0);
        assert!(allclose(Point2::new(100.0009, 0.0), a));
        assert!(!allclose(Point2::new(100.0011, 0.0), a));
        assert!(allclose(Point2::new(0.0, 5e-9), Point2::new(0.0, 0.0)));
    }

    #[test]
    fn densify_open_keeps_each_end_point() {
        let d = densify_open(&pts(&[(0.0, 0.0), (1.0, 0.0), (1.0, 0.2)]), 0.5);
        assert_eq!(d, pts(&[(0.0, 0.0), (0.5, 0.0), (1.0, 0.0), (1.0, 0.2)]));
        assert_eq!(densify_open(&pts(&[(3.0, 4.0)]), 0.5).len(), 1);
        assert!(densify_open(&[], 0.5).is_empty());
    }

    #[test]
    fn a_closed_line_runs_counter_clockwise_from_its_left_top_point() {
        // clockwise, drawn from the bottom right corner
        let ring = trace_line(&pts(&[
            (2.0, 0.0),
            (0.0, 0.0),
            (0.0, 1.0),
            (2.0, 1.0),
            (2.0, 0.0),
        ]));
        assert_eq!(ring[0], Point2::new(0.0, 1.0));
        assert_eq!(ring[1], Point2::new(0.0, 0.5));
        assert_eq!(ring[ring.len() - 1], ring[0]);
        assert!(signed_area(&ring[..ring.len() - 1]) > 0.0);
    }
}
