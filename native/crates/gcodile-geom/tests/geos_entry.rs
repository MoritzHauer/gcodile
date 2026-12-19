//! The pure-geometry part of `tests/test_geos_entry.py` (the phase 5a entry gate,
//! `docs/architecture/target/geometry-and-tolerances.md`, "Entry tests for GEOS-dependent behaviour"): the same
//! inputs and the same backend-neutral assertions (areas, part and hole counts, gaps closed or not, chord deviation
//! from the true arc, Hausdorff distance to the recorded references within ADR 0016's bound), never vertices.
//!
//! Python-only for now, as they need the full gcodile pipeline: the trace sites (`trace.py:130`, `:145`), text
//! outlines (`shapes.py:106`), `plain_letter` (`pieces.py:102`), the SVG readers (`motifs.py`, `drawing.py`,
//! `formats/svg.py`), the mask contours (`milled.py:309`) and the laser check (`laser/check.py:201`). Their geometry
//! (the bow-tie and self-touching repairs, the recorded outlines) is held here.

use std::f64::consts::PI;

use gcodile_geom::{
    ArcSteps, BufferStyle, Cap, Join, area, buffer, buffer_paths, difference, hausdorff_distance,
    repair, union,
};
use gcodile_model::{PathSet, Point2, Polygon2D, Region, Ring2D};

const REFERENCES: &str = include_str!("../../../../tests/fixtures/geos_entry/references.json");

/// mm, the seam of `gcodile/ops.py:160` (0.1 µm), written out so a changed SEAM fails here.
const SEAM: f64 = 1e-4;
/// Segments per quarter circle of the V-carve offsets, `gcodile/vcarve.py:37`.
const QUAD: u32 = 64;
/// The same for `reached`, `gcodile/vcarve.py:45`.
const REACH_QUAD: u32 = 16;
/// shapely's default mitre limit, which `ops.py:160` uses.
const MITRE: Join = Join::Mitre { limit: 5.0 };

/// ADR 0016's diagnostic bound on the Hausdorff distance to a GEOS result: max(0.02 mm, 0.002 x offset).
fn bound(offset: f64) -> f64 {
    0.02_f64.max(0.002 * offset)
}

/// How far a round offset's chords fall short of the true arc, per mm of radius.
fn chord_error(segments_per_quarter: u32) -> f64 {
    1.0 - (PI / (4.0 * f64::from(segments_per_quarter))).cos()
}

fn ring(pts: &[(f64, f64)]) -> Ring2D {
    Ring2D {
        points: pts.iter().map(|&(x, y)| Point2::new(x, y)).collect(),
    }
}

fn poly(outer: &[(f64, f64)], holes: &[&[(f64, f64)]]) -> Region {
    Region {
        polygons: vec![Polygon2D {
            outer: ring(outer),
            holes: holes.iter().map(|h| ring(h)).collect(),
        }],
    }
}

fn rect(x0: f64, y0: f64, x1: f64, y1: f64) -> Region {
    poly(&[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], &[])
}

fn style(join: Join, quad: u32) -> BufferStyle {
    BufferStyle {
        join,
        arc: ArcSteps::QuadSegs(quad),
    }
}

fn parts(g: &Region) -> Vec<&Polygon2D> {
    g.polygons
        .iter()
        .filter(|p| {
            area(&Region {
                polygons: vec![(*p).clone()],
            }) > 1e-9
        })
        .collect()
}

fn holes(g: &Region) -> usize {
    parts(g).iter().map(|p| p.holes.len()).sum()
}

fn rings(g: &Region) -> impl Iterator<Item = &Ring2D> {
    g.polygons
        .iter()
        .flat_map(|p| std::iter::once(&p.outer).chain(&p.holes))
}

fn segments(r: &Ring2D) -> impl Iterator<Item = (Point2, Point2)> + '_ {
    let n = r.points.len();
    (0..n).map(move |i| (r.points[i], r.points[(i + 1) % n]))
}

fn seg_dist(p: Point2, a: Point2, b: Point2) -> f64 {
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len2 = dx * dx + dy * dy;
    let t = if len2 > 0.0 {
        (((p.x - a.x) * dx + (p.y - a.y) * dy) / len2).clamp(0.0, 1.0)
    } else {
        0.0
    };
    (p.x - a.x - t * dx).hypot(p.y - a.y - t * dy)
}

fn boundary_dist(p: Point2, g: &Region) -> f64 {
    rings(g)
        .flat_map(segments)
        .map(|(a, b)| seg_dist(p, a, b))
        .fold(f64::INFINITY, f64::min)
}

fn winding_inside(p: Point2, r: &Ring2D) -> bool {
    let mut inside = false;
    for (a, b) in segments(r) {
        if (a.y > p.y) != (b.y > p.y) && p.x < a.x + (p.y - a.y) * (b.x - a.x) / (b.y - a.y) {
            inside = !inside;
        }
    }
    inside
}

/// shapely's `distance` from a point: 0 inside the region, else to its boundary.
fn distance(p: Point2, g: &Region) -> f64 {
    let inside = g
        .polygons
        .iter()
        .any(|q| winding_inside(p, &q.outer) && !q.holes.iter().any(|h| winding_inside(p, h)));
    if inside { 0.0 } else { boundary_dist(p, g) }
}

fn perimeter(g: &Region) -> f64 {
    rings(g)
        .flat_map(segments)
        .map(|(a, b)| (b.x - a.x).hypot(b.y - a.y))
        .sum()
}

fn signed(r: &Ring2D) -> f64 {
    0.5 * segments(r).map(|(a, b)| a.x * b.y - b.x * a.y).sum::<f64>()
}

/// A light validity check: outer rings counter-clockwise, holes clockwise, every ring at least 3 points, and no two
/// segments of the region crossing properly (touching at a point, as OGC allows, is fine).
fn assert_valid(g: &Region) {
    for p in &g.polygons {
        assert!(p.outer.points.len() >= 3 && signed(&p.outer) > 0.0);
        assert!(
            p.holes
                .iter()
                .all(|h| h.points.len() >= 3 && signed(h) < 0.0)
        );
    }
    let segs: Vec<(Point2, Point2)> = rings(g).flat_map(segments).collect();
    let orient =
        |a: Point2, b: Point2, c: Point2| (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
    for (i, &(a, b)) in segs.iter().enumerate() {
        for &(c, d) in &segs[i + 1..] {
            let (o1, o2) = (orient(a, b, c), orient(a, b, d));
            let (o3, o4) = (orient(c, d, a), orient(c, d, b));
            let proper = o1 * o2 < 0.0 && o3 * o4 < 0.0;
            assert!(!proper, "segments {a:?}-{b:?} and {c:?}-{d:?} cross");
        }
    }
}

fn approx(got: f64, want: f64, rel: f64, abs: f64) -> bool {
    (got - want).abs() <= abs.max(rel * want.abs())
}

/// `same_shape` of the Python tests: valid, the same parts and holes, the area, Hausdorff within the bound.
fn same_shape(got: &Region, want: &Region, offset: f64) -> f64 {
    assert_valid(got);
    assert_eq!(parts(got).len(), parts(want).len());
    assert_eq!(holes(got), holes(want));
    assert!(
        approx(area(got), area(want), 1e-4, 1e-6),
        "area {} against {}",
        area(got),
        area(want)
    );
    let h = hausdorff_distance(got, want);
    assert!(h <= bound(offset), "Hausdorff {h} above {}", bound(offset));
    h
}

// ---------------------------------------------------------------- inputs with a ring defect

/// The bow-tie of the Python tests (`BOWTIE`, SVG `M 10 10 L 30 30 L 30 10 L 10 30 Z`), Y up on a 40 mm page:
/// the ring crosses itself at (20, 20). GEOS keeps the left lobe, 100 of 200 mm².
const BOWTIE: [(f64, f64); 4] = [(10.0, 30.0), (30.0, 10.0), (30.0, 30.0), (10.0, 10.0)];
const BOWTIE_LOBE: [(f64, f64); 3] = [(10.0, 10.0), (10.0, 30.0), (20.0, 20.0)];

#[test]
fn bowtie_keeps_one_lobe() {
    let got = repair(&poly(&BOWTIE, &[])).unwrap();
    let h = same_shape(&got, &poly(&BOWTIE_LOBE, &[]), 0.0);
    assert!(approx(area(&got), 100.0, 1e-9, 0.0));
    println!("bow-tie: Hausdorff {h:.3e} mm");
}

/// The other bow-ties measured on GEOS 3.14.1: a zero signed area counts as clockwise, so the lobe kept is the
/// one the ring runs round clockwise (run the other way, the right lobe); with unequal lobes, the larger one,
/// whichever way the ring runs. The thin bow-tie is the laser check's (`M 10 10 L 30 13 L 30 10 L 10 13 Z`).
#[test]
fn bowtie_lobe_follows_the_signed_area() {
    let reversed: Vec<(f64, f64)> = BOWTIE.iter().rev().copied().collect();
    same_shape(
        &repair(&poly(&reversed, &[])).unwrap(),
        &poly(&[(20.0, 20.0), (30.0, 30.0), (30.0, 10.0)], &[]),
        0.0,
    );
    let thin = [(10.0, 30.0), (30.0, 27.0), (30.0, 30.0), (10.0, 27.0)];
    same_shape(
        &repair(&poly(&thin, &[])).unwrap(),
        &poly(&[(10.0, 30.0), (20.0, 28.5), (10.0, 27.0)], &[]),
        0.0,
    );
    let thin_back: Vec<(f64, f64)> = thin.iter().rev().copied().collect();
    same_shape(
        &repair(&poly(&thin_back, &[])).unwrap(),
        &poly(&[(20.0, 28.5), (30.0, 30.0), (30.0, 27.0)], &[]),
        0.0,
    );
    let uneven = [(0.0, 0.0), (10.0, 10.0), (10.0, 0.0), (0.0, 30.0)];
    let big = poly(&[(0.0, 0.0), (0.0, 30.0), (7.5, 7.5)], &[]);
    same_shape(&repair(&poly(&uneven, &[])).unwrap(), &big, 0.0);
    let uneven_back: Vec<(f64, f64)> = uneven.iter().rev().copied().collect();
    same_shape(&repair(&poly(&uneven_back, &[])).unwrap(), &big, 0.0);
}

#[test]
fn self_touching_ring_leaves_one_hole() {
    // `TOUCH`, Y up: the outline runs into the square and back out through (15, 15), cutting a triangle out of it
    let touching = [
        (5.0, 35.0),
        (25.0, 35.0),
        (25.0, 15.0),
        (15.0, 15.0),
        (17.0, 25.0),
        (13.0, 25.0),
        (15.0, 15.0),
        (5.0, 15.0),
    ];
    let want = poly(
        &[(5.0, 15.0), (25.0, 15.0), (25.0, 35.0), (5.0, 35.0)],
        &[&[(15.0, 15.0), (17.0, 25.0), (13.0, 25.0)]],
    );
    let got = repair(&poly(&touching, &[])).unwrap();
    let h = same_shape(&got, &want, 0.0);
    assert_eq!(got.polygons.len(), 1);
    assert!(approx(area(&got), 380.0, 1e-9, 0.0));
    println!("self-touching: Hausdorff {h:.3e} mm");
}

// ---------------------------------------------------------------- the recorded references

/// Polygon and multipolygon WKT, enough for `references.json`.
fn parse_wkt(wkt: &str) -> Region {
    let body = wkt.split_once('(').expect("WKT body").1;
    let multi = wkt.trim_start().starts_with("MULTIPOLYGON");
    let mut polygons = Vec::new();
    let mut rings_now: Vec<Ring2D> = Vec::new();
    let mut depth = 1usize;
    let mut text = String::new();
    for ch in body.chars() {
        match ch {
            '(' => {
                depth += 1;
                text.clear();
            }
            ')' => {
                let ring_depth = if multi { 3 } else { 2 };
                if depth == ring_depth {
                    let mut pts: Vec<Point2> = text
                        .split(',')
                        .map(|xy| {
                            let mut it = xy
                                .split_whitespace()
                                .map(|v| v.parse::<f64>().expect("number"));
                            Point2::new(it.next().expect("x"), it.next().expect("y"))
                        })
                        .collect();
                    if pts.len() > 1 && pts.first() == pts.last() {
                        pts.pop();
                    }
                    rings_now.push(Ring2D { points: pts });
                } else if depth == ring_depth - 1 {
                    let mut it = rings_now.drain(..);
                    let outer = it.next().expect("outer ring");
                    polygons.push(Polygon2D {
                        outer,
                        holes: it.collect(),
                    });
                }
                depth -= 1;
            }
            _ => text.push(ch),
        }
    }
    Region { polygons }
}

fn reference(name: &str) -> Region {
    let refs: serde_json::Value = serde_json::from_str(REFERENCES).unwrap();
    parse_wkt(refs[name]["wkt"].as_str().unwrap())
}

#[test]
fn references_hold_through_repair() {
    // `buffer(0)` of an already valid outline is a no-op on GEOS: the same shape here, within ADR 0016's bound
    for (name, n_parts, n_holes) in [
        ("text_g_cmss10", 1, 2),
        ("plain_letter_I", 1, 0),
        ("trace_saddle", 3, 0),
    ] {
        let want = reference(name);
        assert_eq!(
            (parts(&want).len(), holes(&want)),
            (n_parts, n_holes),
            "{name}"
        );
        let got = repair(&want).unwrap();
        let h = same_shape(&got, &want, 0.0);
        println!(
            "{name}: Hausdorff {h:.3e} mm, area {:.6} against {:.6}",
            area(&got),
            area(&want)
        );
    }
    let letter = reference("plain_letter_I");
    let xs = letter.polygons[0].outer.points.iter().map(|p| p.x);
    let (x0, x1) = xs.fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), x| {
        (a.min(x), b.max(x))
    });
    assert!(x1 - x0 >= 34.0); // min_size: the bars made it wide enough
}

#[test]
fn rounded_box_is_valid_without_repair() {
    // gcodile/pieces.py:54: rounded_box(36, 8, 3.9) is a box's round buffer, quad_segs 16; its buffer(0) is a no-op
    let (w, h, r) = (36.0, 8.0, 3.9);
    let bar = buffer(
        &rect(-w / 2.0 + r, -h / 2.0 + r, w / 2.0 - r, h / 2.0 - r),
        r,
        &style(Join::Round, 16),
    )
    .unwrap();
    assert_valid(&bar);
    assert_eq!((parts(&bar).len(), holes(&bar)), (1, 0));
    let exact = (w - 2.0 * r) * (h - 2.0 * r) + 2.0 * r * (w - 2.0 * r + h - 2.0 * r) + PI * r * r;
    assert!(area(&bar) <= exact && exact - area(&bar) <= perimeter(&bar) * r * chord_error(16));
    let fixed = repair(&bar).unwrap();
    assert!(approx(area(&fixed), area(&bar), 1e-6, 0.0));
    assert!(hausdorff_distance(&fixed, &bar) <= 1e-9);
}

// ---------------------------------------------------------------- the 0.1 µm mitre seam

/// `Pocket.cutting_shape` (`gcodile/ops.py:160`): the union with the relief, out by SEAM and back, mitre joins.
fn seam_pocket(shape: &Region, clearance: &Region) -> Region {
    let merged = union(shape, clearance).unwrap();
    let out = buffer(&merged, SEAM, &style(MITRE, 8)).unwrap();
    buffer(&out, -SEAM, &style(MITRE, 8)).unwrap()
}

#[test]
fn seam_closes_hairline_gap() {
    // a straight gap narrower than 2 x SEAM (0.2 µm) closes into one part; a wider one stays
    for (gap, closes) in [
        (0.5 * SEAM, true),
        (1.9 * SEAM, true),
        (2.1 * SEAM, false),
        (1e-3, false),
    ] {
        let (shape, clearance) = (
            rect(0.0, 0.0, 10.0, 10.0),
            rect(10.0 + gap, 0.0, 20.0, 10.0),
        );
        let g = seam_pocket(&shape, &clearance);
        assert_valid(&g);
        assert_eq!(parts(&g).len(), if closes { 1 } else { 2 }, "gap {gap}");
        let want = 200.0 - if closes { 0.0 } else { 10.0 * gap };
        assert!(
            (area(&g) - want).abs() <= 1e-6,
            "gap {gap}: area {}",
            area(&g)
        );
        let h = hausdorff_distance(&g, &union(&shape, &clearance).unwrap());
        assert!(h <= 2.0 * SEAM, "gap {gap}: Hausdorff {h}"); // the corners stay where they were (mitre)
    }
}

#[test]
fn seam_closes_hairline_hole() {
    // the seam fills a hairline hole left between the pocket and its relief; a hole wider than 2 x SEAM stays
    let hole: &[(f64, f64)] = &[(5.0, 4.0), (15.0, 4.0), (15.0, 6.0), (5.0, 6.0)];
    let shape = poly(
        &[(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)],
        &[hole],
    );
    for (w, n_holes) in [(0.5 * SEAM, 0), (1e-3, 1)] {
        let clearance = rect(5.0, 4.0, 15.0, 6.0 - w); // fills the pocket's hole up to a strip of width w
        let g = seam_pocket(&shape, &clearance);
        assert_valid(&g);
        assert_eq!(g.polygons.len(), 1);
        assert_eq!(g.polygons[0].holes.len(), n_holes, "strip {w}");
        let want = 200.0 - if n_holes == 0 { 0.0 } else { 10.0 * w };
        assert!(
            (area(&g) - want).abs() <= 1e-6,
            "strip {w}: area {}",
            area(&g)
        );
    }
}

#[test]
fn seam_keeps_sharp_corners() {
    // mitre joins: a 10 degree spike keeps its tip where it was
    let spike = poly(
        &[
            (0.0, 0.0),
            (20.0, 0.0),
            (20.0, 20.0 * 10f64.to_radians().tan()),
        ],
        &[],
    );
    let g = seam_pocket(&spike, &Region { polygons: vec![] });
    assert_valid(&g);
    assert_eq!(g.polygons.len(), 1);
    assert!(distance(Point2::new(0.0, 0.0), &g) <= 1e-7);
    assert!(hausdorff_distance(&g, &spike) <= 2.0 * SEAM);
}

// ---------------------------------------------------------------- round caps: QUAD and REACH_QUAD

#[test]
fn cap_region_arc_within_quad_chord_error() {
    // `vcarve.cap_region` (vcarve.py:37, QUAD = 64): the inward offset of an L keeps the offset distance from the
    // reflex corner along an arc; its chords cut across that arc toward the corner by at most d x chord_error(64).
    // d = r0 + depth x tan of v-60deg-1f at depth 3 (r0 0.1 mm, tan 30 degrees).
    let region = poly(
        &[
            (0.0, 0.0),
            (30.0, 0.0),
            (30.0, 12.0),
            (12.0, 12.0),
            (12.0, 30.0),
            (0.0, 30.0),
        ],
        &[],
    );
    let d = 0.1 + 3.0 * (30f64).to_radians().tan();
    let cap = buffer(&region, -d, &style(Join::Round, QUAD)).unwrap();
    let exact = buffer(&region, -d, &style(Join::Round, 4096)).unwrap();
    assert_valid(&cap);
    assert_eq!((cap.polygons.len(), holes(&cap)), (1, 0));
    let grown = buffer(&cap, 1e-9, &BufferStyle::default()).unwrap();
    assert!(area(&difference(&exact, &grown).unwrap()) <= 1e-12); // the chords only add area, toward the corner
    let limit = d * chord_error(QUAD);
    let h = hausdorff_distance(&cap, &exact);
    assert!(h <= limit + 1e-9, "Hausdorff {h} above {limit}");
    // the arc is there: the cap boundary keeps the offset distance from the corner, to the chord error
    assert!((boundary_dist(Point2::new(12.0, 12.0), &cap) - d).abs() <= limit + 1e-9);
    let extra = area(&cap) - area(&exact);
    assert!(
        (0.0..=perimeter(&cap) * limit).contains(&extra),
        "extra area {extra}"
    );
    println!("cap QUAD {QUAD}: Hausdorff {h:.3e} mm, bound {limit:.3e} mm");
}

#[test]
fn reached_caps_within_reach_quad_chord_error() {
    // `vcarve.reached` (vcarve.py:45, REACH_QUAD = 16): a feed move buffered with round caps of 16 segments a
    // quarter. They fall short of the true stadium by at most r x chord_error(16) and never reach beyond it.
    let r = 3.0;
    let line = PathSet {
        lines: vec![vec![Point2::new(0.0, 0.0), Point2::new(20.0, 0.0)]],
    };
    let got = buffer_paths(&line, r, &style(Join::Round, REACH_QUAD), Cap::Round).unwrap();
    let exact = buffer_paths(&line, r, &style(Join::Round, 4096), Cap::Round).unwrap();
    assert_valid(&got);
    assert_eq!(got.polygons.len(), 1);
    let grown = buffer(&exact, 1e-9, &BufferStyle::default()).unwrap();
    assert!(area(&difference(&got, &grown).unwrap()) <= 1e-12);
    let limit = r * chord_error(REACH_QUAD);
    let h = hausdorff_distance(&got, &exact);
    assert!(h <= limit + 1e-9, "Hausdorff {h} above {limit}");
    assert!(area(&got) <= area(&exact));
    assert!(approx(
        area(&got),
        area(&exact),
        2.0 * chord_error(REACH_QUAD),
        0.0
    ));
    // and against the analytic stadium: 20 x 2r + pi r²
    assert!(approx(
        area(&exact),
        40.0 * r + PI * r * r,
        2.0 * chord_error(4096),
        0.0
    ));
    println!("reach REACH_QUAD {REACH_QUAD}: Hausdorff {h:.3e} mm, bound {limit:.3e} mm");
}

#[test]
fn reached_union_is_one_part() {
    // two crossing rows of moves at the same radius merge into one reached area
    let rows = PathSet {
        lines: vec![
            vec![Point2::new(0.0, 0.0), Point2::new(20.0, 0.0)],
            vec![Point2::new(10.0, -10.0), Point2::new(10.0, 10.0)],
        ],
    };
    let got = buffer_paths(&rows, 1.0, &style(Join::Round, REACH_QUAD), Cap::Round).unwrap();
    assert_valid(&got);
    assert_eq!((got.polygons.len(), holes(&got)), (1, 0));
}

// ---------------------------------------------------------------- GEOS's buffer input simplification

/// A random case from the comparison with shapely: the second part has a notch about 0.002 mm long at
/// (12.569, 5.351). GEOS deletes it before the offset (`BufferInputLineSimplifier`, |distance| / 100 = 0.005 mm);
/// left in, its limited mitre reaches 2.5 mm into the inset and the result was 0.080 mm from GEOS's.
const NOTCHED: &str = "MULTIPOLYGON (((7.991020604 14.655024486, 2.783000000 15.515000000, 18.257000000 19.189000000, \
    15.859298538 13.355773413, 10.819112181 14.188035261, 8.332231526 9.975778799, 1.043000000 13.633000000, \
    7.991020604 14.655024486)), ((13.797832705 7.233526418, 19.624000000 16.159000000, 14.598000000 0.814000000, \
    10.301000000 3.296000000, 10.662999810 3.624146290, 11.425000000 3.526000000, 12.322216793 5.128196519, \
    12.569590319 5.352436153, 12.569000000 5.351000000, 12.570440553 5.353206875, 14.343000000 6.960000000, \
    13.797832705 7.233526418)))";
/// `wkt.loads(NOTCHED).buffer(-0.5, join_style="mitre")` on shapely 2 / GEOS 3.14.1, `rounding_precision=9`.
const NOTCHED_INSET: &str = "MULTIPOLYGON (((11.730293373 3.047838370, 12.717420814 4.810591988, \
    15.219277133 7.079750285, 14.522687859 7.429249550, 17.966655053 12.705280370, 14.314601867 1.555110029, \
    11.730293373 3.047838370)), ((10.427392908 14.508024219, 8.139076698 10.632094458, 2.684096439 13.369018011, \
    10.427392908 14.508024219)), ((10.490768430 14.615369117, 10.491942921 14.748829896, 5.318477042 15.603099553, \
    17.423865309 18.477288289, 15.548131359 13.913925701, 10.562667693 14.737151453, 10.490768430 14.615369117)))";

#[test]
fn offset_drops_a_notch_below_the_simplify_tolerance() {
    let d = 0.5;
    let got = buffer(&parse_wkt(NOTCHED), -d, &style(MITRE, 8)).unwrap();
    let h = same_shape(&got, &parse_wkt(NOTCHED_INSET), d);
    println!(
        "notched mitre inset: Hausdorff {h:.3e} mm, bound {:.3e} mm",
        bound(d)
    );
}

// ---------------------------------------------------------------- invalid input and known gaps

#[test]
fn offset_repairs_a_hole_outside_its_shell_first() {
    // a 10 mm square with a "hole" that lies outside it: GEOS ignores the hole, as its buffer(0) does
    let shell = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)];
    let hole = [(20.0, 0.0), (24.0, 0.0), (24.0, 4.0), (20.0, 4.0)];
    let got = buffer(&poly(&shell, &[&hole]), 1.0, &style(Join::Round, 16)).unwrap();
    assert_valid(&got);
    // shapely 2 / GEOS 3.14.1: `Polygon(shell, [hole]).buffer(1.0)` (quad_segs 16) is one polygon of this area
    let want = 143.136_548_490_546;
    assert_eq!((parts(&got).len(), holes(&got)), (1, 0));
    assert!(
        approx(area(&got), want, 1e-9, 1e-9),
        "area {} against {want}",
        area(&got)
    );
}

/// Random line 122 of the comparison with shapely: its first segment (1.72 mm) is shorter than the distance and
/// turns sharply at its end.
const SHORT_START: [(f64, f64); 10] = [
    (11.78, 1.794),
    (10.508, 2.945),
    (11.124, 4.703),
    (4.428, 15.309),
    (14.163, 5.767),
    (13.733, 13.208),
    (8.738, 13.199),
    (9.181, 2.81),
    (6.176, 10.372),
    (11.668, 18.585),
];
/// `LineString(SHORT_START).buffer(2.5, quad_segs=16, cap_style="flat", join_style="mitre", mitre_limit=5.0)` on
/// shapely 2 / GEOS 3.14.1, `rounding_precision=9`.
const SHORT_START_BUFFER: &str = "POLYGON ((3.898866044 11.464139387, -4.248622418 24.369196531, \
    -2.601161254 25.699468220, 7.075508215 16.214642327, 9.589822737 19.974668760, 13.746177263 17.195331240, \
    12.750423706 15.706233650, 16.092455091 15.712255329, 17.031971953 -0.545756221, 13.126613253 3.282177288, \
    11.728998711 1.737637151, 12.200806495 -9.326947634, 11.383235859 -9.501575300, 3.367573477 10.669619020, \
    3.898866044 11.464139387))";

#[test]
#[ignore = "known gap: flat-cap mitre line offsets differ from GEOS (0.59 mm), unused by the engine"]
fn flat_cap_mitre_line_with_a_short_sharp_start() {
    // GEOS joins the inside turn at (10.508, 2.945) at the offset segments' intersection; the raw curve here runs
    // through the corner, and the flat start cap leaves part of that loop uncovered (see `buffer_paths`)
    let d = 2.5;
    let line: Vec<Point2> = SHORT_START
        .iter()
        .map(|&(x, y)| Point2::new(x, y))
        .collect();
    let got = buffer_paths(
        &PathSet { lines: vec![line] },
        d,
        &style(MITRE, 16),
        Cap::Flat,
    )
    .unwrap();
    let h = same_shape(&got, &parse_wkt(SHORT_START_BUFFER), d);
    println!(
        "short sharp start, flat caps, mitre: Hausdorff {h:.3e} mm, bound {:.3e} mm",
        bound(d)
    );
}
