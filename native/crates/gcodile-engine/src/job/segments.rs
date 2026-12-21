//! Exact curves to polylines, and outlines to regions: the core's reading of a job v3 operation's `segments`
//! (`gcodile/model/segments.py`, the same rules, step for step).

use serde_json::Value;

pub const TOLERANCE: f64 = 0.05;
pub const CLOSE: f64 = 0.01;
pub const PRECISION: usize = 4;
const MAX_ARC_POINTS: f64 = 100_000.0;

pub type Point = [f64; 2];

/// A segment that is not one of the three shapes (the message says which item).
#[derive(Debug, Clone, PartialEq)]
pub struct SegmentError(pub String);

fn num(v: &Value) -> Option<f64> {
    v.as_f64().filter(|x| x.is_finite())
}

fn point(v: Option<&Value>, whence: &str) -> Result<Point, SegmentError> {
    let bad = || {
        SegmentError(format!(
            "{whence} must be a point [x, y] of two finite numbers"
        ))
    };
    let arr = v.and_then(Value::as_array).ok_or_else(bad)?;
    if arr.len() != 2 {
        return Err(bad());
    }
    Ok([num(&arr[0]).ok_or_else(bad)?, num(&arr[1]).ok_or_else(bad)?])
}

fn dist(a: Point, b: Point) -> f64 {
    (a[0] - b[0]).hypot(a[1] - b[1])
}

fn arc(a: Point, b: Point, bulge: f64, tol: f64) -> Result<Vec<Point>, SegmentError> {
    let chord = dist(a, b);
    if bulge.abs() < 1e-12 || chord < 1e-12 {
        return Ok(vec![b]);
    }
    let theta = 4.0 * bulge.atan();
    let r = chord / (2.0 * (theta / 2.0).sin().abs());
    let (mx, my) = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0);
    let (ux, uy) = ((b[0] - a[0]) / chord, (b[1] - a[1]) / chord);
    let off = (chord / 2.0) / (theta / 2.0).tan();
    let (cx, cy) = (mx - uy * off, my + ux * off);
    let step = if tol >= r {
        std::f64::consts::FRAC_PI_2
    } else if tol / r > 1e-6 {
        2.0 * (1.0 - tol / r).acos()
    } else {
        4.0 * (tol / (2.0 * r)).sqrt().asin()
    };
    let n = (theta.abs() / step).ceil().max(1.0);
    if n > MAX_ARC_POINTS {
        return Err(SegmentError(format!(
            "an arc of radius {} mm would need {n:.0} points at tolerance {} mm; give a larger tolerance",
            gcodile_model::format_g(r),
            gcodile_model::format_g(tol)
        )));
    }
    let a0 = (a[1] - cy).atan2(a[0] - cx);
    let n = n as usize;
    let mut pts: Vec<Point> = (1..n)
        .map(|i| {
            let ang = a0 + theta * i as f64 / n as f64;
            [cx + r * ang.cos(), cy + r * ang.sin()]
        })
        .collect();
    pts.push(b);
    Ok(pts)
}

fn mid(a: Point, b: Point) -> Point {
    [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]
}

fn cubic(p0: Point, p1: Point, p2: Point, p3: Point, tol: f64, depth: u32, out: &mut Vec<Point>) {
    let off = |p: Point| {
        let (dx, dy) = (p3[0] - p0[0], p3[1] - p0[1]);
        let n = dx.hypot(dy);
        if n < 1e-12 {
            return dist(p, p0);
        }
        (dx * (p[1] - p0[1]) - dy * (p[0] - p0[0])).abs() / n
    };
    if depth >= 16 || off(p1).max(off(p2)) <= tol {
        out.push(p3);
        return;
    }
    let (a, b, c) = (mid(p0, p1), mid(p1, p2), mid(p2, p3));
    let (d, e) = (mid(a, b), mid(b, c));
    let m = mid(d, e);
    cubic(p0, a, d, m, tol, depth + 1, out);
    cubic(m, e, c, p3, tol, depth + 1, out);
}

/// The polyline of one subpath (unrounded), its start point first.
fn flatten(sub: &Value, tol: f64, whence: &str) -> Result<Vec<Point>, SegmentError> {
    let items = sub
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or_else(|| SegmentError(format!("{whence} must be a non-empty list of segments")))?;
    let mut pts: Vec<Point> = Vec::new();
    for (i, seg) in items.iter().enumerate() {
        let at = format!("{whence} item {i}");
        let Some(obj) = seg.as_object().filter(|o| o.contains_key("to")) else {
            return Err(SegmentError(format!(
                "{at} must be an object with a 'to' point"
            )));
        };
        let to = point(obj.get("to"), &format!("{at} 'to'"))?;
        if i == 0 {
            pts.push(to);
            continue;
        }
        let last = *pts.last().expect("a start point");
        if let Some(b) = obj.get("bulge") {
            let b = num(b)
                .ok_or_else(|| SegmentError(format!("{at} 'bulge' must be a finite number")))?;
            pts.extend(arc(last, to, b, tol)?);
        } else if obj.contains_key("c1") || obj.contains_key("c2") {
            let c1 = point(obj.get("c1"), &format!("{at} 'c1'"))?;
            let c2 = point(obj.get("c2"), &format!("{at} 'c2'"))?;
            cubic(last, c1, c2, to, tol, 0, &mut pts);
        } else {
            pts.push(to);
        }
    }
    Ok(pts)
}

/// Every subpath as (points, closed), rounded like the extension's `rings_mm`: repeated points dropped, a closed ring
/// without its repeated end point, subpaths of fewer than two points left out.
///
/// # Errors
/// [`SegmentError`] for an item that is none of the three shapes.
pub fn rings(
    subpaths: &Value,
    tol: f64,
    close: f64,
) -> Result<Vec<(Vec<Point>, bool)>, SegmentError> {
    let subs = subpaths
        .as_array()
        .ok_or_else(|| SegmentError("segments must be a list of subpaths".to_owned()))?;
    let mut out = Vec::new();
    for (k, sub) in subs.iter().enumerate() {
        let mut pts: Vec<Point> = Vec::new();
        for [x, y] in flatten(sub, tol, &format!("subpath {k}"))? {
            let p = [
                gcodile_model::round_to(x, PRECISION),
                gcodile_model::round_to(y, PRECISION),
            ];
            if pts.last() != Some(&p) {
                pts.push(p);
            }
        }
        if pts.len() < 2 {
            continue;
        }
        let closed = dist(pts[0], pts[pts.len() - 1]) <= close;
        if closed {
            pts.pop();
        }
        out.push((pts, closed));
    }
    Ok(out)
}

/// Signed area (counter-clockwise positive).
#[must_use]
pub fn area(pts: &[Point]) -> f64 {
    let n = pts.len();
    0.5 * (0..n)
        .map(|i| {
            let (a, b) = (pts[i], pts[(i + 1) % n]);
            a[0] * b[1] - b[0] * a[1]
        })
        .sum::<f64>()
}

/// Whether `pt` lies inside `ring` (even-odd crossing test).
#[must_use]
pub fn inside(pt: Point, ring: &[Point]) -> bool {
    let (x, y) = (pt[0], pt[1]);
    let mut hit = false;
    for i in 0..ring.len() {
        let ([x1, y1], [x2, y2]) = (ring[i], ring[(i + 1) % ring.len()]);
        if (y1 > y) != (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1) {
            hit = !hit;
        }
    }
    hit
}

/// A closed shape's rings grouped as the extension groups them: the largest is the outline.
#[derive(Debug, Clone, PartialEq)]
pub struct Region {
    pub outer: Vec<Point>,
    pub holes: Vec<Vec<Point>>,
    pub open: bool,
    pub separate: bool,
}

#[must_use]
pub fn region_of(found: &[(Vec<Point>, bool)]) -> Option<Region> {
    if found.is_empty() {
        return None;
    }
    let mut ordered: Vec<&(Vec<Point>, bool)> = found.iter().collect();
    // Python's sort is stable on the key -abs(area)
    ordered.sort_by(|a, b| area(&b.0).abs().total_cmp(&area(&a.0).abs()));
    let outer = ordered[0].0.clone();
    let holes: Vec<Vec<Point>> = ordered[1..].iter().map(|r| r.0.clone()).collect();
    Some(Region {
        open: !found.iter().all(|r| r.1),
        separate: holes.iter().any(|h| !inside(h[0], &outer)),
        outer,
        holes,
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_half_circle_arc_stays_within_the_tolerance_and_ends_on_its_end_point() {
        // bulge 1 is a half circle (tan(pi / 4)); from (0, 0) to (0, 20): radius 10
        let found = rings(
            &json!([[{"to": [0, 0]}, {"to": [0, 20], "bulge": 1}]]),
            0.05,
            0.01,
        )
        .expect("rings");
        let (pts, closed) = &found[0];
        assert!(!closed && pts.first() == Some(&[0.0, 0.0]) && pts.last() == Some(&[0.0, 20.0]));
        for p in pts {
            assert!((p[0].hypot(p[1] - 10.0) - 10.0).abs() < 1e-3, "{p:?}");
        }
        assert!(pts.len() > 8);
    }

    #[test]
    fn a_closed_ring_drops_its_repeated_end_and_the_largest_ring_is_the_outline() {
        let sq = |a: f64, b: f64| json!([{"to": [a, a]}, {"to": [b, a]}, {"to": [b, b]}, {"to": [a, b]}, {"to": [a, a]}]);
        let found = rings(&json!([sq(2.0, 4.0), sq(0.0, 10.0)]), 0.05, 0.01).expect("rings");
        assert!(found.iter().all(|(p, c)| p.len() == 4 && *c));
        let region = region_of(&found).expect("region");
        assert_eq!(
            (
                region.outer[0],
                region.holes.len(),
                region.separate,
                region.open
            ),
            ([0.0, 0.0], 1, false, false)
        );
    }

    #[test]
    fn items_that_are_no_segments_are_named() {
        let e = rings(&json!([[{"to": [0, 0]}, {"bulge": 1}]]), 0.05, 0.01).expect_err("no 'to'");
        assert_eq!(e.0, "subpath 0 item 1 must be an object with a 'to' point");
        let e = rings(&json!([[{"to": [0]}]]), 0.05, 0.01).expect_err("bad point");
        assert_eq!(
            e.0,
            "subpath 0 item 0 'to' must be a point [x, y] of two finite numbers"
        );
        assert!(rings(&json!("x"), 0.05, 0.01).is_err());
    }
}
