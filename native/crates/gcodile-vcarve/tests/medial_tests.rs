#![allow(clippy::disallowed_types, clippy::disallowed_methods)]
//! The medial walk on hand-checked shapes and against the summaries `gcodile/medial.py` recorded in
//! `tests/golden/medial-and-geos-edge/medial.json` (the paths themselves are compared from Python,
//! `tests/test_native.py`).

use std::collections::BTreeSet;

use gcodile_model::{Point2, Polygon2D, Region, Ring2D};
use gcodile_vcarve::{MedialPath, VCarveError, medial_paths};

const MEDIAL_JSON: &str = include_str!("../../../../tests/golden/medial-and-geos-edge/medial.json");

fn ring(pts: &[(f64, f64)]) -> Ring2D {
    Ring2D {
        points: pts.iter().map(|&(x, y)| Point2::new(x, y)).collect(),
    }
}

fn poly(outer: &[(f64, f64)], holes: &[&[(f64, f64)]]) -> Polygon2D {
    Polygon2D {
        outer: ring(outer),
        holes: holes.iter().map(|h| ring(h)).collect(),
    }
}

fn rect(x0: f64, y0: f64, x1: f64, y1: f64) -> Vec<(f64, f64)> {
    vec![(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
}

fn region(polys: Vec<Polygon2D>) -> Region {
    Region { polygons: polys }
}

fn length(paths: &[MedialPath]) -> f64 {
    paths
        .iter()
        .flat_map(|p| p.xy.windows(2))
        .map(|w| (w[1][0] - w[0][0]).hypot(w[1][1] - w[0][1]))
        .sum()
}

fn rho_range(paths: &[MedialPath]) -> (f64, f64) {
    paths
        .iter()
        .flat_map(|p| p.rho.iter().copied())
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), r| {
            (lo.min(r), hi.max(r))
        })
}

fn junctions(paths: &[MedialPath]) -> usize {
    paths
        .iter()
        .flat_map(|p| [p.a, p.b])
        .collect::<BTreeSet<_>>()
        .len()
}

fn message(r: Result<Vec<MedialPath>, VCarveError>) -> String {
    match r {
        Ok(p) => panic!("expected an error, got {} paths", p.len()),
        Err(e) => e.to_string(),
    }
}

#[test]
fn rectangle() {
    let reg = region(vec![poly(&rect(0.0, 0.0, 10.0, 6.0), &[])]);
    let paths = medial_paths(&reg, 1e-4, None).expect("valid");
    assert_eq!(paths.len(), 5);
    assert_eq!(junctions(&paths), 6);
    // four corner lines of 3 * sqrt(2) and the middle line of 4: all straight, two points each
    assert!(paths.iter().all(|p| p.xy.len() == 2 && p.rho.len() == 2));
    assert!((length(&paths) - (4.0 * 3.0 * 2.0_f64.sqrt() + 4.0)).abs() < 1e-9);
    let (lo, hi) = rho_range(&paths);
    assert!(lo.abs() < 1e-9 && (hi - 3.0).abs() < 1e-9);
    for p in &paths {
        for (xy, r) in p.xy.iter().zip(&p.rho) {
            let d = xy[0].min(10.0 - xy[0]).min(xy[1]).min(6.0 - xy[1]);
            assert!(
                (d - r).abs() < 1e-9,
                "rho {r} at {xy:?}, the outline is {d} away"
            );
        }
    }
}

#[test]
fn closed_and_open_rings_give_the_same_lines() {
    let open = region(vec![poly(&rect(0.0, 0.0, 10.0, 6.0), &[])]);
    let mut pts = rect(0.0, 0.0, 10.0, 6.0);
    pts.push(pts[0]);
    let closed = region(vec![poly(&pts, &[])]);
    assert_eq!(
        medial_paths(&open, 1e-4, None).expect("valid"),
        medial_paths(&closed, 1e-4, None).expect("valid")
    );
}

#[test]
fn l_shape_curves_around_the_inner_corner() {
    let reg = region(vec![poly(
        &[
            (0.0, 0.0),
            (12.0, 0.0),
            (12.0, 5.0),
            (5.0, 5.0),
            (5.0, 12.0),
            (0.0, 12.0),
        ],
        &[],
    )]);
    let paths = medial_paths(&reg, 1e-4, None).expect("valid");
    // the lines that bend: equally far from the inner corner (5, 5) and an edge
    let curved: Vec<&MedialPath> = paths.iter().filter(|p| p.xy.len() > 2).collect();
    assert!(!curved.is_empty());
    for p in curved {
        for (xy, r) in p.xy.iter().zip(&p.rho) {
            let to_corner = (xy[0] - 5.0).hypot(xy[1] - 5.0);
            assert!((to_corner - r).abs() < 1e-6, "{xy:?}: {to_corner} vs {r}");
        }
    }
    // every point lies inside the L
    for xy in paths.iter().flat_map(|p| &p.xy) {
        assert!(xy[0] >= -1e-9 && xy[1] >= -1e-9 && xy[0] <= 12.0 + 1e-9 && xy[1] <= 12.0 + 1e-9);
        assert!(!(xy[0] > 5.0 + 1e-9 && xy[1] > 5.0 + 1e-9));
    }
}

#[test]
fn a_coarser_error_needs_fewer_points() {
    let l = [
        (0.0, 0.0),
        (12.0, 0.0),
        (12.0, 5.0),
        (5.0, 5.0),
        (5.0, 12.0),
        (0.0, 12.0),
    ];
    let reg = region(vec![poly(&l, &[])]);
    let fine: usize = medial_paths(&reg, 1e-4, None)
        .expect("valid")
        .iter()
        .map(|p| p.xy.len())
        .sum();
    let coarse: usize = medial_paths(&reg, 1e-2, None)
        .expect("valid")
        .iter()
        .map(|p| p.xy.len())
        .sum();
    assert!(coarse < fine, "{coarse} vs {fine}");
}

#[test]
fn ring_with_island_and_max_rho() {
    let hole = rect(7.0, 7.0, 13.0, 13.0);
    let reg = region(vec![poly(&rect(0.0, 0.0, 20.0, 20.0), &[&hole])]);
    let paths = medial_paths(&reg, 1e-4, None).expect("valid");
    assert!(!paths.is_empty());
    let (_, hi) = rho_range(&paths);
    // the ring is 7 wide; only towards the outer corners, between two edges and the island's corner, it is wider:
    // on the diagonal t from the corner, t = sqrt(2) (7 - t)
    let widest = 7.0 * 2.0_f64.sqrt() / (1.0 + 2.0_f64.sqrt());
    assert!((hi - widest).abs() < 1e-6, "{hi} vs {widest}");
    for xy in paths.iter().flat_map(|p| &p.xy) {
        assert!(
            !(xy[0] > 7.0 + 1e-9
                && xy[0] < 13.0 - 1e-9
                && xy[1] > 7.0 + 1e-9
                && xy[1] < 13.0 - 1e-9)
        );
    }
    let capped = medial_paths(&reg, 1e-4, Some(0.5)).expect("valid");
    assert!(capped.len() < paths.len());
    assert!(
        capped
            .iter()
            .all(|p| p.rho.iter().copied().fold(f64::INFINITY, f64::min) <= 0.5)
    );
}

#[test]
fn rings_touching_another_at_every_vertex_are_valid() {
    // an island diamond in a hole, its corners on the hole's edge middles
    let hole = [
        (4.0, 4.0),
        (10.0, 4.0),
        (16.0, 4.0),
        (16.0, 10.0),
        (16.0, 16.0),
        (10.0, 16.0),
        (4.0, 16.0),
        (4.0, 10.0),
    ];
    let diamond = [(10.0, 4.0), (16.0, 10.0), (10.0, 16.0), (4.0, 10.0)];
    let island = region(vec![
        poly(&rect(0.0, 0.0, 20.0, 20.0), &[&hole]),
        poly(&diamond, &[]),
    ]);
    let paths = medial_paths(&island, 1e-3, None).expect("valid");
    assert!(!paths.is_empty());
    // a C shape and a triangle in its notch, touching it at three corners
    let c = [
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 3.0),
        (6.0, 3.0),
        (3.0, 5.0),
        (6.0, 7.0),
        (10.0, 7.0),
        (10.0, 10.0),
        (0.0, 10.0),
    ];
    let triangle = [(10.0, 3.0), (10.0, 7.0), (3.0, 5.0)];
    let notch = region(vec![poly(&c, &[]), poly(&triangle, &[])]);
    let paths = medial_paths(&notch, 1e-3, None).expect("valid");
    assert!(!paths.is_empty());
}

#[test]
fn moving_the_region_moves_the_lines() {
    let a = region(vec![poly(&rect(0.0, 0.0, 10.0, 6.0), &[])]);
    let b = region(vec![poly(&rect(100.0, 50.0, 110.0, 56.0), &[])]);
    let pa = medial_paths(&a, 1e-4, None).expect("valid");
    let pb = medial_paths(&b, 1e-4, None).expect("valid");
    assert_eq!(pa.len(), pb.len());
    for (p, q) in pa.iter().zip(&pb) {
        for (u, v) in p.xy.iter().zip(&q.xy) {
            assert!((u[0] + 100.0 - v[0]).abs() < 1e-9 && (u[1] + 50.0 - v[1]).abs() < 1e-9);
        }
        for (r, s) in p.rho.iter().zip(&q.rho) {
            assert!((r - s).abs() < 1e-9);
        }
    }
}

#[test]
fn empty_region_has_no_lines() {
    assert!(
        medial_paths(&region(vec![]), 1e-4, None)
            .expect("empty")
            .is_empty()
    );
}

#[test]
fn bad_input_is_refused_with_the_python_messages() {
    let bow = region(vec![poly(
        &[(0.0, 0.0), (10.0, 10.0), (10.0, 0.0), (0.0, 10.0)],
        &[],
    )]);
    assert!(message(medial_paths(&bow, 1e-4, None)).contains("crosses or touches itself"));
    let tiny = region(vec![poly(
        &[(0.0, 0.0), (0.000_002, 0.0), (0.0, 0.000_002)],
        &[],
    )]);
    assert!(message(medial_paths(&tiny, 1e-4, None)).contains("too small"));
    let two = region(vec![poly(&[(0.0, 0.0), (1.0, 1.0)], &[])]);
    assert!(message(medial_paths(&two, 1e-4, None)).contains("too small"));
    let big = region(vec![poly(&rect(0.0, 0.0, 22_000.0, 10.0), &[])]);
    assert_eq!(
        message(medial_paths(&big, 1e-4, None)),
        "the region is too large for the medial axis: 22000 mm (limit 21475 mm)"
    );
    let nan = region(vec![poly(&[(0.0, 0.0), (f64::NAN, 0.0), (0.0, 1.0)], &[])]);
    assert!(message(medial_paths(&nan, 1e-4, None)).contains("finite"));
    let ok = region(vec![poly(&rect(0.0, 0.0, 10.0, 6.0), &[])]);
    assert!(message(medial_paths(&ok, 0.0, None)).contains("xy_error"));
    assert!(message(medial_paths(&ok, f64::NAN, None)).contains("xy_error"));
}

fn close(what: &str, name: &str, got: f64, want: f64, tol: f64) {
    assert!(
        (got - want).abs() <= tol,
        "{name}: {what} {got} differs from the recorded {want} by more than {tol}"
    );
}

#[test]
fn matches_the_recorded_python_summaries() {
    let doc: serde_json::Value = serde_json::from_str(MEDIAL_JSON).expect("medial.json");
    let valid = doc["valid"].as_array().expect("valid cases");
    assert!(valid.len() >= 9);
    for case in valid {
        let name = case["name"].as_str().expect("name");
        let reg: Region = serde_json::from_value(case["region"].clone()).expect("region");
        let xy_error = case["xy_error"].as_f64().expect("xy_error");
        let max_rho = case["max_rho"].as_f64();
        let paths = medial_paths(&reg, xy_error, max_rho).unwrap_or_else(|e| panic!("{name}: {e}"));
        let want = |k: &str| case[k].as_f64().unwrap_or_else(|| panic!("{name}: {k}"));
        #[allow(clippy::cast_precision_loss)]
        let count = |n: usize| n as f64;
        close(
            "path_count",
            name,
            count(paths.len()),
            want("path_count"),
            0.0,
        );
        close(
            "junction_count",
            name,
            count(junctions(&paths)),
            want("junction_count"),
            0.0,
        );
        let points: usize = paths.iter().map(|p| p.xy.len()).sum();
        let recorded = want("total_points");
        close(
            "total_points",
            name,
            count(points),
            recorded,
            (recorded * 0.01).max(2.0),
        );
        close(
            "total_length",
            name,
            length(&paths),
            want("total_length"),
            1e-4,
        );
        let (lo, hi) = if paths.is_empty() {
            (0.0, 0.0)
        } else {
            rho_range(&paths)
        };
        close("min_rho", name, lo, want("min_rho"), 1e-6);
        close("max_rho_observed", name, hi, want("max_rho_observed"), 1e-6);
    }
    let invalid = doc["invalid"].as_array().expect("invalid cases");
    assert!(invalid.len() >= 4);
    for case in invalid {
        let name = case["name"].as_str().expect("name");
        let reg: Region = serde_json::from_value(case["region"].clone()).expect("region");
        let expected = case["expected_error_substring"]
            .as_str()
            .expect("substring");
        let msg = message(medial_paths(&reg, 1e-4, None));
        assert!(msg.contains(expected), "{name}: {msg:?} lacks {expected:?}");
    }
}
