//! The GEOS ports (`src/geos/`) against shapely's GEOS 3.14.1, vertex for vertex and bit for bit, on the polygons
//! `scripts/record_geos_ports.py` records in `tests/fixtures/geos_ports.json.gz`: every polygon of the golden corpus and
//! of `gcodile-vcarve`'s parity fixture, and a seeded random corpus.
#![allow(clippy::float_cmp)]

use gcodile_geom::{
    contains_point, covers, distance_to_boundary, interior_point, is_valid,
    maximum_inscribed_circle, ring_distance, topology_preserving_simplify,
};
use gcodile_model::{Point2, Polygon2D, Ring2D};
use serde_json::Value;

const FIXTURE: &[u8] = include_bytes!("fixtures/geos_ports.json.gz");

fn fixture() -> Value {
    serde_json::from_reader(flate2::read::GzDecoder::new(FIXTURE)).expect("fixture")
}

fn polygons(fx: &Value) -> Vec<(String, Polygon2D)> {
    fx["polygons"]
        .as_array()
        .expect("polygons")
        .iter()
        .map(|p| {
            (
                p["name"].as_str().expect("name").to_owned(),
                serde_json::from_value(p["poly"].clone()).expect("polygon"),
            )
        })
        .collect()
}

#[test]
fn topology_preserving_simplifier_matches_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let cases = fx["tps"].as_array().expect("tps");
    let mut failed = Vec::new();
    for case in cases {
        let (name, poly) =
            &polys[usize::try_from(case["poly"].as_u64().expect("index")).expect("index")];
        let tol = case["tol"].as_f64().expect("tol");
        let want: Option<Polygon2D> = serde_json::from_value(case["want"].clone()).expect("want");
        let got = topology_preserving_simplify(poly, tol);
        if got != want {
            failed.push(format!(
                "{name} at {tol}: {} points, GEOS {}",
                got.as_ref().map_or(0, |p| p.outer.points.len()),
                want.as_ref().map_or(0, |p| p.outer.points.len())
            ));
        }
    }
    assert!(
        failed.is_empty(),
        "{} of {} differ:\n{}",
        failed.len(),
        cases.len(),
        failed.join("\n")
    );
    println!("{} simplifications, all vertex for vertex", cases.len());
}

#[test]
fn is_valid_matches_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let want = fx["valid"].as_array().expect("valid");
    let mut failed = Vec::new();
    for ((name, poly), want) in polys.iter().zip(want) {
        let want = want.as_bool().expect("bool");
        if is_valid(poly) != want {
            failed.push(format!("{name}: GEOS says valid = {want}"));
        }
    }
    let mut simplified = 0;
    for case in fx["tps"].as_array().expect("tps") {
        let Some(checks) = case.get("checks") else {
            continue;
        };
        let s: Polygon2D = serde_json::from_value(case["want"].clone()).expect("want");
        let want = checks["valid"].as_bool().expect("bool");
        if is_valid(&s) != want {
            failed.push(format!(
                "simplified {} at {}: GEOS says valid = {want}",
                case["poly"], case["tol"]
            ));
        }
        simplified += 1;
    }
    assert!(
        failed.is_empty(),
        "{} differ:\n{}",
        failed.len(),
        failed.join("\n")
    );
    println!(
        "{} polygons and {simplified} simplifications, all as GEOS judges them",
        polys.len()
    );
}

/// What `simplify_outline` asks about a polygon and its simplification, as `_checks` in the recorder lists it.
/// `covers` is held to GEOS only where both polygons are valid, as `simplify_outline` asks it: on an invalid polygon
/// `RelateNG`'s answer depends on how it happens to node the rings.
/// Where `covers`, decided on GEOS's primitives rather than ported, answers otherwise than GEOS's `RelateNG`. In
/// `stroke-13-2` two vertices one ulp apart end a spike, the simplified outline ends it at the second of them, and
/// the outline's edge enters the spike for less than the rounding of a midpoint: `RelateNG` sees the sliver of
/// the stroke outside the outline, `covers` does not. `vcarve.simplify_outline` asks `covers` only of a polygon
/// grown by 1e-9, far above such a sliver.
const COVERS_DIVERGES: &[&str] = &["stroke-13-2 at 0.01: covered"];

#[test]
fn predicates_match_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let valid = fx["valid"].as_array().expect("valid");
    let mut failed = Vec::new();
    let (mut count, mut covers_count) = (0, 0);
    for case in fx["tps"].as_array().expect("tps") {
        let Some(checks) = case.get("checks") else {
            continue;
        };
        count += 1;
        let (name, p) =
            &polys[usize::try_from(case["poly"].as_u64().expect("index")).expect("index")];
        let s: Polygon2D = serde_json::from_value(case["want"].clone()).expect("want");
        let own: Vec<Point2> = std::iter::once(&p.outer)
            .chain(&p.holes)
            .flat_map(|r| r.points.iter().chain(r.points.first()).copied())
            .collect();
        let inside: Vec<Point2> = own
            .iter()
            .copied()
            .filter(|&q| contains_point(&s, q))
            .collect();
        let reach = inside
            .iter()
            .map(|&q| distance_to_boundary(&s, q))
            .fold(None, |m: Option<f64>, d| Some(m.map_or(d, |m| m.max(d))));
        let far = own
            .iter()
            .map(|&q| distance_to_boundary(&s, q))
            .fold(f64::NEG_INFINITY, f64::max);
        let holes: Vec<Vec<f64>> = p
            .holes
            .iter()
            .map(|h| s.holes.iter().map(|sh| ring_distance(sh, h)).collect())
            .collect();
        let filled = |r: &Ring2D| Polygon2D {
            outer: r.clone(),
            holes: vec![],
        };
        let hole_covers: Vec<Vec<u64>> = p
            .holes
            .iter()
            .map(|h| {
                (0..s.holes.len())
                    .filter(|&i| covers(&filled(&s.holes[i]), &filled(h)))
                    .map(|i| i as u64)
                    .collect()
            })
            .collect();
        let both_valid = valid
            [usize::try_from(case["poly"].as_u64().expect("index")).expect("index")]
        .as_bool()
        .expect("bool")
            && checks["valid"].as_bool().expect("bool");
        covers_count += usize::from(both_valid);
        let mut got = serde_json::json!({
            "valid": checks["valid"],
            "inside": inside.len(),
            "reach": reach,
            "far": far,
            "covers": covers(p, &s),
            "covered": covers(&s, p),
            "holes": holes,
            "hole_covers": hole_covers,
        });
        if !both_valid {
            for k in ["covers", "covered", "hole_covers"] {
                got[k] = checks[k].clone();
            }
        }
        if &got != checks {
            let diff: Vec<&str> = [
                "inside",
                "reach",
                "far",
                "covers",
                "covered",
                "holes",
                "hole_covers",
            ]
            .into_iter()
            .filter(|k| got[k] != checks[k])
            .collect();
            failed.push(format!("{name} at {}: {}", case["tol"], diff.join(", ")));
        }
    }
    // the known divergences, each still there
    for known in COVERS_DIVERGES {
        assert!(
            failed.iter().any(|f| f == known),
            "{known} now agrees: drop it from COVERS_DIVERGES"
        );
    }
    failed.retain(|f| !COVERS_DIVERGES.contains(&f.as_str()));
    assert!(
        failed.is_empty(),
        "{} of {count} differ:\n{}",
        failed.len(),
        failed.join("\n")
    );
    println!(
        "{count} simplifications ({covers_count} with both polygons valid), every predicate as GEOS decides it"
    );
}

#[test]
fn covers_matches_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let cases = fx["covers"].as_array().expect("covers");
    let mut failed = Vec::new();
    for case in cases {
        let (name, a) = &polys[usize::try_from(case["a"].as_u64().expect("index")).expect("index")];
        let b: Polygon2D = serde_json::from_value(case["b"].clone()).expect("b");
        let (want_covers, want_covered) = (case["covers"].as_bool(), case["covered"].as_bool());
        if Some(covers(a, &b)) != want_covers || Some(covers(&b, a)) != want_covered {
            failed.push(format!(
                "{name}: GEOS says covers {want_covers:?}, covered {want_covered:?}"
            ));
        }
    }
    assert!(
        failed.is_empty(),
        "{} of {} differ:\n{}",
        failed.len(),
        cases.len(),
        failed.join("\n")
    );
    println!(
        "{} polygon pairs, covers both ways as GEOS decides it",
        cases.len()
    );
}

#[test]
fn interior_point_matches_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let point = |v: &Value| {
        v.as_array()
            .map(|a| Point2::new(a[0].as_f64().expect("x"), a[1].as_f64().expect("y")))
    };
    let mut failed = Vec::new();
    for ((name, poly), want) in polys
        .iter()
        .zip(fx["interior"].as_array().expect("interior"))
    {
        if interior_point(std::slice::from_ref(poly)) != point(want) {
            failed.push(format!("{name}: GEOS {want}"));
        }
    }
    let pairs = fx["interior_pairs"].as_array().expect("interior_pairs");
    for (i, want) in pairs.iter().enumerate() {
        if interior_point(&[polys[i].1.clone(), polys[i + 1].1.clone()]) != point(want) {
            failed.push(format!(
                "{} and {}: GEOS {want}",
                polys[i].0,
                polys[i + 1].0
            ));
        }
    }
    assert!(
        failed.is_empty(),
        "{} differ:\n{}",
        failed.len(),
        failed.join("\n")
    );
    println!(
        "{} polygons and {} pairs, every interior point as GEOS places it",
        polys.len(),
        pairs.len()
    );
}

/// Whether GEOS's centre `c` (radius point `r`) is as good a centre as the port's of the same `length`: inside the
/// polygon, `length` from its boundary and from `r`, within 1e-6 mm. Where two candidates tie (the two ends of a
/// rectangle's bisector segment in `ExactMaxInscribedCircle`'s convex-quadrilateral method, or two equal cells), the
/// last bit of `atan2`, `sin` and `cos` decides which comes first, and that bit can differ with the C library (an
/// FMA variant chosen at run time, Rust's own libm on wasm32, another platform's). The port takes GEOS's first of
/// equals. On Linux with glibc, where shapely's GEOS was recorded (and CI runs), the test holds it to GEOS's centre
/// and accepts no partner: changing the tie rule (`>` for `>=` in the quadrilateral or the cell search) fails dozens
/// of cases. Elsewhere it accepts the other one, at the same length to the bit ([`LIBM_TIES`]).
const LIBM_TIES: bool = !cfg!(all(target_os = "linux", target_env = "gnu"));

fn tie_partner(poly: &Polygon2D, c: &[f64], r: &[f64], length: f64) -> bool {
    let c = Point2::new(c[0], c[1]);
    contains_point(poly, c)
        && (distance_to_boundary(poly, c) - length).abs() <= 1e-6
        && ((r[0] - c.x).hypot(r[1] - c.y) - length).abs() <= 1e-6
}

#[test]
fn maximum_inscribed_circle_matches_geos() {
    let fx = fixture();
    let polys = polygons(&fx);
    let tolerances = [Some(0.005), None];
    let mut failed = Vec::new();
    let mut count = 0;
    let mut partners = 0;
    for ((name, poly), wants) in polys.iter().zip(fx["mic"].as_array().expect("mic")) {
        for (tol, want) in tolerances
            .iter()
            .zip(wants.as_array().expect("two tolerances"))
        {
            count += 1;
            let got = maximum_inscribed_circle(poly, *tol).map(|(c, r)| {
                let (dx, dy) = (r.x - c.x, r.y - c.y);
                (
                    vec![vec![c.x, c.y], vec![r.x, r.y]],
                    (dx * dx + dy * dy).sqrt(),
                )
            });
            let want = want.as_object().map(|w| {
                let line: Vec<Vec<f64>> = serde_json::from_value(w["line"].clone()).expect("line");
                (line, w["length"].as_f64().expect("length"))
            });
            if got == want {
                continue;
            }
            if let (Some((g, length)), Some((w, want_length))) = (&got, &want)
                && LIBM_TIES
                && length == want_length
                && tie_partner(poly, &w[0], &w[1], *want_length)
            {
                partners += 1;
                println!(
                    "{name} at {tol:?}: GEOS's centre {:?}, its tie partner {:?}",
                    w[0], g[0]
                );
                continue;
            }
            failed.push(format!("{name} at {tol:?}: GEOS {want:?}, port {got:?}"));
        }
    }
    assert!(
        failed.is_empty(),
        "{} differ:\n{}",
        failed.len(),
        failed.join("\n")
    );
    println!(
        "{count} inscribed circles as GEOS finds them, {partners} of them at the tie partner of GEOS's centre"
    );
}
