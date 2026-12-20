//! Hand-derived geometry of the DXF reader (no Python twin, so no recorded reference). Fixtures are built inline.

use std::f64::consts::PI;

use gcodile_formats::{DxfFile, read_dxf, read_dxf_bytes};

/// An ASCII DXF with the given header variables and entity bodies (each body starts with its `0` group).
fn dxf(header: &str, entities: &str) -> String {
    let h = if header.is_empty() {
        String::new()
    } else {
        format!("0\nSECTION\n2\nHEADER\n{header}0\nENDSEC\n")
    };
    format!("{h}0\nSECTION\n2\nENTITIES\n{entities}0\nENDSEC\n0\nEOF\n")
}

fn near(a: [f64; 2], b: [f64; 2]) -> bool {
    (a[0] - b[0]).abs() < 1e-9 && (a[1] - b[1]).abs() < 1e-9
}

fn pt(f: &DxfFile, path: usize, i: usize) -> [f64; 2] {
    let p = f.paths[path].path.points[i];
    [p.x, p.y]
}

fn line(layer: &str, a: [f64; 2], b: [f64; 2]) -> String {
    format!(
        "0\nLINE\n8\n{layer}\n10\n{}\n20\n{}\n30\n0\n11\n{}\n21\n{}\n31\n0\n",
        a[0], a[1], b[0], b[1]
    )
}

const SQUARE: [[f64; 2]; 5] = [
    [0.0, 0.0],
    [10.0, 0.0],
    [10.0, 10.0],
    [0.0, 10.0],
    [0.0, 0.0],
];

fn square_lines() -> String {
    SQUARE.windows(2).map(|w| line("CUT", w[0], w[1])).collect()
}

#[test]
fn unit_square_of_lines() {
    let f = read_dxf(&dxf("", &square_lines()));
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    assert_eq!(f.paths.len(), 4); // not joined into a loop
    for (i, p) in f.paths.iter().enumerate() {
        assert_eq!(p.path.points.len(), 2);
        assert!(!p.path.closed);
        assert_eq!(p.path.element, "LINE");
        assert_eq!(p.layer, "CUT");
        assert!(near(pt(&f, i, 0), SQUARE[i]));
        assert!(near(pt(&f, i, 1), SQUARE[i + 1]));
    }
    // no $INSUNITS: mm, said in a note
    assert_eq!(f.mm_per_unit, 1.0);
    assert_eq!(f.notes.len(), 1);
}

#[test]
fn lwpolyline_with_bulge_one_is_a_semicircle() {
    // (0,0) to (2,0), bulge 1: included angle 4 atan 1 = pi, counter-clockwise, centre (1,0), r 1, so it passes
    // (1,-1). Length pi, ceil(pi / 0.1) = 32 segments: 33 points, the middle one is index 16.
    let e = "0\nLWPOLYLINE\n8\nL\n90\n2\n70\n0\n10\n0\n20\n0\n42\n1\n10\n2\n20\n0\n";
    let f = read_dxf(&dxf("", e));
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    let p = &f.paths[0].path;
    assert_eq!(p.points.len(), 33);
    assert!(!p.closed);
    assert!(near(pt(&f, 0, 0), [0.0, 0.0]));
    assert!(near(pt(&f, 0, 16), [1.0, -1.0]));
    assert!(near(pt(&f, 0, 32), [2.0, 0.0]));
}

#[test]
fn negative_bulge_goes_clockwise() {
    let e = "0\nLWPOLYLINE\n90\n2\n70\n0\n10\n0\n20\n0\n42\n-1\n10\n2\n20\n0\n";
    let f = read_dxf(&dxf("", e));
    assert!(near(pt(&f, 0, 16), [1.0, 1.0]));
}

#[test]
fn closed_lwpolyline_drops_the_repeated_start() {
    let e = "0\nLWPOLYLINE\n90\n4\n70\n1\n10\n0\n20\n0\n10\n4\n20\n0\n10\n4\n20\n3\n10\n0\n20\n3\n";
    let f = read_dxf(&dxf("", e));
    let p = &f.paths[0].path;
    assert!(p.closed);
    assert_eq!(p.points.len(), 4);
    assert!(near(pt(&f, 0, 2), [4.0, 3.0]));
}

#[test]
fn closed_lwpolyline_with_a_closing_arc() {
    // (0,0) (2,0) with the last vertex's bulge 1 closing back to (0,0): the arc goes (2,0) -> (0,0)
    // counter-clockwise through (1,1) and does not repeat (0,0)
    let e = "0\nLWPOLYLINE\n90\n2\n70\n1\n10\n0\n20\n0\n10\n2\n20\n0\n42\n1\n";
    let f = read_dxf(&dxf("", e));
    let p = &f.paths[0].path;
    assert!(p.closed);
    // 1 start + 1 straight end + 32 arc segments - the final point
    assert_eq!(p.points.len(), 1 + 1 + 31);
    assert!(near(pt(&f, 0, 1 + 16), [1.0, 1.0]));
}

#[test]
fn circle_points_and_start() {
    // r 10: circumference 62.83 mm, ceil(628.3) = 629 segments, a closed ring of 629 points starting at angle 0
    let e = "0\nCIRCLE\n8\nC\n10\n5\n20\n7\n40\n10\n";
    let f = read_dxf(&dxf("", e));
    let p = &f.paths[0].path;
    assert!(p.closed);
    assert_eq!(p.points.len(), 629);
    assert!(near(pt(&f, 0, 0), [15.0, 7.0]));
    assert_eq!(f.paths[0].path.element, "CIRCLE");
}

#[test]
fn arc_points_and_endpoints() {
    // r 10 from 0 to 90 degrees: length 5 pi = 15.708, ceil(157.08) = 158 segments, 159 points
    let e = "0\nARC\n10\n0\n20\n0\n40\n10\n50\n0\n51\n90\n";
    let f = read_dxf(&dxf("", e));
    let p = &f.paths[0].path;
    assert!(!p.closed);
    assert_eq!(p.points.len(), 159);
    assert!(near(pt(&f, 0, 0), [10.0, 0.0]));
    assert!(near(pt(&f, 0, 158), [0.0, 10.0]));
    // an end angle below the start wraps: 270 -> 90 is the half circle through 0 degrees
    let e = "0\nARC\n10\n0\n20\n0\n40\n10\n50\n270\n51\n90\n";
    let f = read_dxf(&dxf("", e));
    assert!(near(pt(&f, 0, 0), [0.0, -10.0]));
    let n = f.paths[0].path.points.len();
    assert!(near(pt(&f, 0, n - 1), [0.0, 10.0]));
    // pi * 10 = 31.4 mm: 315 segments, so 0 degrees lies between points 157 and 158, 0.05 mm of arc from each
    assert_eq!(n, 316);
    assert!((pt(&f, 0, 157)[0] - 10.0).abs() < 1e-3 && pt(&f, 0, 157)[1] < 0.0);
    assert!((pt(&f, 0, 158)[0] - 10.0).abs() < 1e-3 && pt(&f, 0, 158)[1] > 0.0);
}

const MAJOR: &str = "10\n10\n20\n20\n11\n3\n21\n4\n40\n0.5\n"; // centre (10,20), major (3,4), ratio 0.5

#[test]
fn full_ellipse_with_rotated_major_axis() {
    let e = format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{}\n", 2.0 * PI);
    let f = read_dxf(&dxf("", &e));
    let p = &f.paths[0].path;
    assert!(p.closed);
    // major 5, minor 2.5: Ramanujan perimeter pi (3 (a + b) - sqrt ((3a + b) (a + 3b))) = 24.2 mm, 243 segments
    assert!((242..=244).contains(&p.points.len()), "{}", p.points.len());
    assert!(near(pt(&f, 0, 0), [13.0, 24.0])); // centre + major axis end
    // every point is on the ellipse: (u / 5)^2 + (v / 2.5)^2 = 1 along the axes (3,4)/5 and (-4,3)/5
    for q in &p.points {
        let (dx, dy) = (q.x - 10.0, q.y - 20.0);
        let (u, v) = ((3.0 * dx + 4.0 * dy) / 5.0, (-4.0 * dx + 3.0 * dy) / 5.0);
        assert!(((u / 5.0).powi(2) + (v / 2.5).powi(2) - 1.0).abs() < 1e-9);
    }
}

#[test]
fn partial_ellipse_runs_from_the_major_to_the_minor_axis() {
    // parameter 0 to pi / 2: from centre + major (13,24) to centre + minor = (10,20) + 0.5 * (-4,3) = (8,21.5),
    // a quarter of 24.2 mm = 6.05 mm: about 61 segments
    let e = format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{}\n", PI / 2.0);
    let f = read_dxf(&dxf("", &e));
    let p = &f.paths[0].path;
    assert!(!p.closed);
    assert!((61..=63).contains(&p.points.len()), "{}", p.points.len());
    assert!(near(pt(&f, 0, 0), [13.0, 24.0]));
    assert!(near(pt(&f, 0, p.points.len() - 1), [8.0, 21.5]));
}

#[test]
fn inch_units_scale_to_mm() {
    // $INSUNITS 1: a LINE from (0,0) to (1,2) inch is (0,0) to (25.4, 50.8); a circle of r 1 inch has
    // circumference 159.6 mm, 1596 segments
    let e = format!(
        "{}0\nCIRCLE\n10\n0\n20\n0\n40\n1\n",
        line("0", [0.0, 0.0], [1.0, 2.0])
    );
    let f = read_dxf(&dxf("9\n$INSUNITS\n70\n1\n", &e));
    assert!(f.problems.is_empty() && f.notes.is_empty());
    assert_eq!(f.mm_per_unit, 25.4);
    assert!(near(pt(&f, 0, 1), [25.4, 50.8]));
    assert_eq!(f.paths[1].path.points.len(), 1596);
    assert!(near(pt(&f, 1, 0), [25.4, 0.0]));
}

#[test]
fn other_units() {
    for (code, k) in [(2, 304.8), (4, 1.0), (5, 10.0), (6, 1000.0)] {
        let f = read_dxf(&dxf(
            &format!("9\n$INSUNITS\n70\n{code}\n"),
            &line("0", [0.0, 0.0], [1.0, 0.0]),
        ));
        assert!(near(pt(&f, 0, 1), [k, 0.0]), "code {code}");
    }
    let f = read_dxf(&dxf(
        "9\n$INSUNITS\n70\n0\n",
        &line("0", [0.0, 0.0], [1.0, 0.0]),
    ));
    assert_eq!(f.notes.len(), 1);
    let f = read_dxf(&dxf(
        "9\n$INSUNITS\n70\n99\n",
        &line("0", [0.0, 0.0], [1.0, 0.0]),
    ));
    assert_eq!(f.warnings.len(), 1);
}

#[test]
fn mirrored_ocs_circle() {
    // extrusion 0,0,-1: OCS x is WCS -x, so the centre (5,7) lands at (-5,7) and the start point (angle 0) at (-15,7)
    let e = "0\nCIRCLE\n10\n5\n20\n7\n40\n10\n210\n0\n220\n0\n230\n-1\n";
    let f = read_dxf(&dxf("", e));
    assert!(f.problems.is_empty() && f.warnings.is_empty());
    assert_eq!(f.paths[0].path.points.len(), 629);
    assert!(near(pt(&f, 0, 0), [-5.0 - 10.0, 7.0]));
    // a quarter of the way round (angle 90 degrees) is straight above the centre
    assert!(pt(&f, 0, 629 / 4)[0] > -5.5);
}

#[test]
fn mirrored_ocs_arc_runs_the_other_way() {
    // OCS arc 0..90 degrees from (10,0) to (0,10) becomes (-10,0) to (0,10)
    let e = "0\nARC\n10\n0\n20\n0\n40\n10\n50\n0\n51\n90\n230\n-1\n";
    let f = read_dxf(&dxf("", e));
    let n = f.paths[0].path.points.len();
    assert!(near(pt(&f, 0, 0), [-10.0, 0.0]));
    assert!(near(pt(&f, 0, n - 1), [0.0, 10.0]));
}

#[test]
fn other_extrusion_is_skipped_with_a_warning() {
    let e = "0\nCIRCLE\n10\n0\n20\n0\n40\n1\n210\n1\n220\n0\n230\n0\n";
    let f = read_dxf(&dxf("", e));
    assert!(f.paths.is_empty());
    assert_eq!(f.warnings.len(), 1);
    assert!(f.warnings[0].contains("1 CIRCLE"), "{:?}", f.warnings);
}

#[test]
fn old_style_polyline_with_bulge() {
    // POLYLINE closed (flag 1) of (0,0) (2,0) (2,2): VERTEX records, then SEQEND; the first vertex has bulge 0
    let v = |x: f64, y: f64, b: f64| format!("0\nVERTEX\n10\n{x}\n20\n{y}\n42\n{b}\n");
    let e = format!(
        "0\nPOLYLINE\n8\nP\n66\n1\n70\n1\n{}{}{}0\nSEQEND\n",
        v(0.0, 0.0, 0.0),
        v(2.0, 0.0, 0.0),
        v(2.0, 2.0, 0.0)
    );
    let f = read_dxf(&dxf("", &e));
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    let p = &f.paths[0];
    assert_eq!((p.path.points.len(), p.path.closed), (3, true));
    assert_eq!(p.layer, "P");
    // an open one with a bulge of 1 on its first vertex is a semicircle again
    let e = format!(
        "0\nPOLYLINE\n70\n0\n{}{}0\nSEQEND\n",
        v(0.0, 0.0, 1.0),
        v(2.0, 0.0, 0.0)
    );
    let f = read_dxf(&dxf("", &e));
    assert_eq!(f.paths[0].path.points.len(), 33);
    assert!(near(pt(&f, 0, 16), [1.0, -1.0]));
}

#[test]
fn layer_and_colour() {
    let tables = "0\nSECTION\n2\nTABLES\n0\nTABLE\n2\nLAYER\n0\nLAYER\n2\nCUT\n70\n0\n62\n1\n6\nCONTINUOUS\n0\nENDTAB\n0\nENDSEC\n";
    let e = format!(
        "{}{}0\nLINE\n8\nOTHER\n62\n5\n10\n0\n20\n0\n11\n1\n21\n0\n",
        line("CUT", [0.0, 0.0], [1.0, 0.0]),
        line("NONE", [0.0, 0.0], [1.0, 0.0])
    );
    let f = read_dxf(&format!("{tables}{}", dxf("", &e)));
    assert_eq!(f.paths[0].aci, Some(1)); // from the layer
    assert_eq!(f.paths[1].aci, None);
    assert_eq!(
        (f.paths[2].layer.as_str(), f.paths[2].aci),
        ("OTHER", Some(5))
    ); // its own colour
}

#[test]
fn unsupported_entities_are_counted() {
    let e = format!(
        "{}0\nSPLINE\n8\n0\n0\nSPLINE\n0\nINSERT\n2\nB\n0\nTEXT\n1\nhi\n0\nMTEXT\n0\nHATCH\n0\nDIMENSION\n0\nINSERT\n",
        line("0", [0.0, 0.0], [1.0, 0.0])
    );
    let f = read_dxf(&dxf("", &e));
    assert_eq!(f.paths.len(), 1);
    assert!(f.problems.is_empty());
    assert_eq!(f.warnings.len(), 6, "{:?}", f.warnings);
    assert!(f.warnings.iter().any(|w| w.starts_with("2 SPLINE")));
    assert!(f.warnings.iter().any(|w| w.starts_with("2 INSERT")));
    assert!(f.warnings.iter().any(|w| w.starts_with("1 TEXT")));
}

#[test]
fn binary_dxf_is_refused() {
    let mut b = b"AutoCAD Binary DXF\r\n\x1a\x00".to_vec();
    b.extend_from_slice(&[0, 1, 2, 3]);
    let f = read_dxf_bytes(&b);
    assert!(f.paths.is_empty());
    assert_eq!(f.problems.len(), 1);
    assert!(f.problems[0].contains("binary DXF"));
    assert_eq!(read_dxf("AutoCAD Binary DXF\n").problems.len(), 1);
}

#[test]
fn malformed_input_becomes_problems() {
    let f = read_dxf(
        "zz\n0\n0\nSECTION\n2\nENTITIES\n0\nLINE\n10\nabc\n20\n0\n11\n1\n21\n0\n0\nENDSEC\n",
    );
    assert!(f.paths.is_empty());
    assert!(f.problems.iter().any(|p| p.contains("group code 'zz'")));
    assert!(
        f.problems
            .iter()
            .any(|p| p.contains("'abc' is not a number"))
    );
    let f = read_dxf("");
    assert_eq!(f.problems, ["no ENTITIES section"]);
    let f = read_dxf(&dxf("", "0\nLINE\n10\nnan\n20\n0\n11\n1\n21\n0\n"));
    assert_eq!(f.problems.len(), 1);
}

#[test]
fn truncation_never_panics() {
    let e = [
        square_lines(),
        "0\nLWPOLYLINE\n90\n2\n70\n1\n10\n0\n20\n0\n42\n1\n10\n2\n20\n0\n".to_owned(),
        "0\nCIRCLE\n10\n5\n20\n7\n40\n1\n210\n0\n220\n0\n230\n-1\n0\nARC\n10\n0\n20\n0\n40\n3\n50\n10\n51\n80\n".to_owned(),
        format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{}\n", 2.0 * PI),
        "0\nPOLYLINE\n70\n1\n0\nVERTEX\n10\n0\n20\n0\n42\n1\n0\nVERTEX\n10\n2\n20\n0\n0\nSEQEND\n0\nSPLINE\n".to_owned(),
    ]
    .concat();
    let text = dxf("9\n$INSUNITS\n70\n1\n", &e);
    let bytes = text.as_bytes();
    assert!(read_dxf(&text).problems.is_empty());
    for n in 0..=bytes.len() {
        let _ = read_dxf_bytes(&bytes[..n]);
    }
}

// Regression tests for the round-1 review of #19.

#[test]
fn colour_of_i32_min_does_not_panic() {
    let e = "0\nLINE\n8\nL\n62\n-2147483648\n10\n0\n20\n0\n11\n1\n21\n0\n";
    let f = read_dxf(&dxf("", e));
    assert_eq!(f.paths.len(), 1);
    assert_eq!(f.paths[0].aci, None);
}

#[test]
fn byblock_does_not_take_the_layer_colour() {
    let tables = "0\nSECTION\n2\nTABLES\n0\nTABLE\n2\nLAYER\n0\nLAYER\n2\nCUT\n70\n0\n62\n1\n6\nCONTINUOUS\n0\nENDTAB\n0\nENDSEC\n";
    let e = "0\nLINE\n8\nCUT\n62\n0\n10\n0\n20\n0\n11\n1\n21\n0\n\
             0\nLINE\n8\nCUT\n62\n256\n10\n0\n20\n0\n11\n1\n21\n0\n";
    let f = read_dxf(&format!("{tables}{}", dxf("", e)));
    assert_eq!(f.paths[0].aci, None); // BYBLOCK
    assert_eq!(f.paths[1].aci, Some(1)); // BYLAYER
}

#[test]
fn tiny_bulges_are_straight_segments() {
    for (bulge, dy) in [("1e-16", "0"), ("1e-310", "0"), ("1e-16", "3")] {
        let e =
            format!("0\nLWPOLYLINE\n90\n2\n70\n0\n10\n0\n20\n0\n42\n{bulge}\n10\n10\n20\n{dy}\n");
        let f = read_dxf(&dxf("", &e));
        assert!(f.problems.is_empty(), "{:?}", f.problems);
        let p = &f.paths[0].path;
        assert_eq!(p.points.len(), 2, "bulge {bulge}");
        assert!(p.points.iter().all(|q| q.x.is_finite() && q.y.is_finite()));
        assert!(near(pt(&f, 0, 1), [10.0, dy.parse().unwrap()]));
    }
}

#[test]
fn full_ellipse_with_2pi_written_to_few_digits() {
    for end in [
        "6.283185",
        "6.2831853",
        "6.28318531",
        "6.2831853072",
        "6.283185307179586",
    ] {
        let e = format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{end}\n");
        let f = read_dxf(&dxf("", &e));
        let p = &f.paths[0].path;
        assert!(p.closed, "42 = {end}");
        assert!(
            (242..=244).contains(&p.points.len()),
            "42 = {end}: {}",
            p.points.len()
        );
    }
}

#[test]
fn a_tiny_partial_ellipse_stays_tiny() {
    let e = format!("0\nELLIPSE\n{MAJOR}41\n1.0\n42\n1.0001\n");
    let f = read_dxf(&dxf("", &e));
    let p = &f.paths[0].path;
    assert!(!p.closed);
    assert_eq!(p.points.len(), 5); // the shared minimum of 4 segments
}

#[test]
fn trailing_blank_lines_after_eof_are_ignored() {
    let text = format!("{}\n\n", dxf("", &line("0", [0.0, 0.0], [1.0, 0.0])));
    let f = read_dxf(&text);
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    assert_eq!(f.paths.len(), 1);
    // EOF without ENDSEC is no unsupported entity
    let f = read_dxf(&format!(
        "0\nSECTION\n2\nENTITIES\n{}0\nEOF\n\n",
        line("0", [0.0, 0.0], [1.0, 0.0])
    ));
    assert!(
        f.problems.is_empty() && f.warnings.is_empty(),
        "{:?} {:?}",
        f.problems,
        f.warnings
    );
}

#[test]
fn coordinates_that_overflow_after_scaling_are_a_problem() {
    let e = "0\nLINE\n8\nL\n10\n1e308\n20\n0\n11\n1\n21\n0\n";
    let f = read_dxf(&dxf("9\n$INSUNITS\n70\n1\n", e)); // inches: 25.4 x 1e308 is not finite
    assert!(f.paths.is_empty());
    assert_eq!(f.problems.len(), 1, "{:?}", f.problems);
}

#[test]
fn mirrored_ellipse_runs_clockwise() {
    // ELLIPSE centre and major axis are in WCS, so extrusion 0,0,-1 leaves them; only the parameter now runs
    // counter-clockwise about -Z, so the minor axis is normal x major = (0,0,-1) x (3,4) = (4,-3), times 0.5.
    // Parameter 0 to pi / 2: from centre + major (13,24) to centre + minor = (10,20) + (2,-1.5) = (12,18.5).
    let e = format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{}\n230\n-1\n", PI / 2.0);
    let f = read_dxf(&dxf("", &e));
    assert!(f.problems.is_empty() && f.warnings.is_empty());
    let n = f.paths[0].path.points.len();
    assert!((61..=63).contains(&n), "{n}");
    assert!(near(pt(&f, 0, 0), [13.0, 24.0]));
    assert!(near(pt(&f, 0, n - 1), [12.0, 18.5]));
    // the path turns clockwise: from the start the points move towards (4,-3), not (-4,3)
    let q = pt(&f, 0, 1);
    assert!(4.0 * (q[0] - 13.0) - 3.0 * (q[1] - 24.0) > 0.0);
    // the full mirrored ellipse lies on the same curve: (u / 5)^2 + (v / 2.5)^2 = 1
    let e = format!("0\nELLIPSE\n{MAJOR}41\n0\n42\n{}\n230\n-1\n", 2.0 * PI);
    let f = read_dxf(&dxf("", &e));
    let p = &f.paths[0].path;
    assert!(p.closed);
    assert!(near(pt(&f, 0, 0), [13.0, 24.0]));
    let quarter = pt(&f, 0, p.points.len() / 4);
    assert!(quarter[1] < 20.0, "{quarter:?}"); // a quarter turn ends below the centre, at (12,18.5)
    for q in &p.points {
        let (dx, dy) = (q.x - 10.0, q.y - 20.0);
        let (u, v) = ((3.0 * dx + 4.0 * dy) / 5.0, (-4.0 * dx + 3.0 * dy) / 5.0);
        assert!(((u / 5.0).powi(2) + (v / 2.5).powi(2) - 1.0).abs() < 1e-9);
    }
}

#[test]
fn polyline_3d_and_meshes_are_skipped_with_a_warning() {
    // flags 8 (3D polyline), 16 (3D polygon mesh) and 64 (polyface mesh): not read flat, each counted; their VERTEX
    // records and SEQEND are consumed, so they show up neither as paths nor as unsupported VERTEX entities
    let v = |x: f64, y: f64, z: f64| format!("0\nVERTEX\n10\n{x}\n20\n{y}\n30\n{z}\n");
    let poly = |flags: i32| {
        format!(
            "0\nPOLYLINE\n66\n1\n70\n{flags}\n{}{}{}0\nSEQEND\n",
            v(0.0, 0.0, 0.0),
            v(2.0, 0.0, 5.0),
            v(2.0, 2.0, 1.0)
        )
    };
    let e = format!(
        "{}{}{}{}{}",
        poly(8),
        poly(9),
        poly(16),
        poly(64),
        line("0", [0.0, 0.0], [1.0, 0.0])
    );
    let f = read_dxf(&dxf("", &e));
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    assert_eq!(f.paths.len(), 1);
    assert_eq!(f.paths[0].path.element, "LINE");
    assert_eq!(
        f.warnings,
        vec!["4 POLYLINE skipped (3D polyline or mesh)".to_owned()]
    );
}

#[test]
fn paper_space_entities_are_not_read() {
    // group 67 = 1 puts an entity in Paper Space (a title block, a border); 67 = 0 is Model Space, like no 67 at all
    let paper = "0\nLINE\n67\n1\n10\n0\n20\n0\n11\n100\n21\n0\n\
                 0\nTEXT\n67\n1\n1\nTitle\n\
                 0\nPOLYLINE\n67\n1\n70\n1\n0\nVERTEX\n67\n1\n10\n0\n20\n0\n0\nVERTEX\n67\n1\n10\n5\n20\n0\n0\nSEQEND\n67\n1\n";
    let model = "0\nCIRCLE\n67\n0\n10\n0\n20\n0\n40\n1\n";
    let e = format!("{paper}{model}{}", line("CUT", [0.0, 0.0], [1.0, 0.0]));
    let f = read_dxf(&dxf("", &e));
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    assert_eq!(f.paths.len(), 2);
    assert_eq!(f.paths[0].path.element, "CIRCLE");
    assert_eq!(f.paths[1].layer, "CUT");
    // one line for all of them, the unsupported TEXT in Paper Space included
    assert_eq!(
        f.warnings,
        vec!["3 entities in paper space not read".to_owned()]
    );
}
