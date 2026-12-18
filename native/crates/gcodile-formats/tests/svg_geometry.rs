//! `read_svg` on small documents whose geometry is worked out by hand (document 100 x 50 mm, viewBox `0 0 100 50`,
//! so 1 user unit is 1 mm and Y flips as `y' = 50 - y`, unless a test says otherwise).

use std::f64::consts::PI;

use gcodile_formats::{CUT, SubPath, SvgFile, read_frame, read_svg};

const TOL: f64 = 1e-9;

fn doc(body: &str) -> String {
    format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">{body}</svg>"#
    )
}

fn cut(body: &str) -> SvgFile {
    read_svg(&doc(body), CUT)
}

fn pts(s: &SubPath) -> Vec<(f64, f64)> {
    s.points.iter().map(|p| (p.x, p.y)).collect()
}

fn assert_pt(got: (f64, f64), want: (f64, f64)) {
    assert!(
        (got.0 - want.0).abs() < TOL && (got.1 - want.1).abs() < TOL,
        "point {got:?} != {want:?}"
    );
}

#[test]
fn document_size_and_clean_file() {
    let f = cut("");
    assert_eq!((f.width, f.height), (100.0, 50.0));
    assert!(f.problems.is_empty() && f.warnings.is_empty() && f.notes.is_empty());
    assert_eq!(f.cut_color, "#ff0000");
}

#[test]
fn rect_corners_flip_y() {
    // (10,5) (30,5) (30,15) (10,15) in the document, Y up: 50 - y
    let f =
        cut(r##"<rect id="r" x="10" y="5" width="20" height="10" stroke="#ff0000" fill="none"/>"##);
    assert_eq!(f.cuts.len(), 1);
    let s = &f.cuts[0];
    assert!(s.closed);
    assert_eq!(s.element, "<rect id=r>");
    let want = [(10.0, 45.0), (30.0, 45.0), (30.0, 35.0), (10.0, 35.0)];
    assert_eq!(s.points.len(), 4);
    for (g, w) in pts(s).into_iter().zip(want) {
        assert_pt(g, w);
    }
    // a 1 mm stroke is wider than a hairline: the note says so, with the width to two places
    assert_eq!(
        f.notes,
        ["cut stroke 1.00 mm wide in <rect id=r>: some drivers only cut hairlines (<= 0.1 mm)"]
    );
}

#[test]
fn circle_has_628_points_on_the_circle() {
    // n = max(16, trunc(2 pi 10 / 0.1)) = trunc(628.318...) = 628; the first point is at angle 0 -> (60, 25) in the
    // document -> (60, 25) Y up; point 157 is at angle pi/2: (50, 35) -> (50, 15)
    let f = cut(
        r##"<circle cx="50" cy="25" r="10" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let s = &f.cuts[0];
    assert!(s.closed && s.points.len() == 628);
    assert_pt(pts(s)[0], (60.0, 25.0));
    assert_pt(pts(s)[157], (50.0, 15.0));
    for (x, y) in pts(s) {
        assert!(((x - 50.0).hypot(y - 25.0) - 10.0).abs() < TOL);
    }
    assert!(f.notes.is_empty());
}

#[test]
fn ellipse_and_small_circle_minimum() {
    // r = 1: trunc(2 pi / 0.1) = 62 points; r = 0.2: trunc(12.56) = 12 -> at least 16
    let f = cut(
        r##"<circle cx="10" cy="10" r="1" stroke="#ff0000" stroke-width=".1"/><circle cx="20" cy="10" r="0.2" stroke="#ff0000" stroke-width=".1"/>"##,
    );
    assert_eq!(f.cuts[0].points.len(), 62);
    assert_eq!(f.cuts[1].points.len(), 16);
    // rx = 4, ry = 2: n = trunc(2 pi 4 / 0.1) = 251; the point at i = 0 is (cx + rx, cy)
    let e = cut(r##"<ellipse cx="50" cy="25" rx="4" ry="2" stroke="#ff0000" stroke-width=".1"/>"##);
    assert_eq!(e.cuts[0].points.len(), 251);
    assert_pt(pts(&e.cuts[0])[0], (54.0, 25.0));
}

#[test]
fn transform_chain_on_a_group() {
    // scale(2) first on the point, then translate(10,0): (5,5) -> (10,10) -> (20,10) -> Y up (20,40);
    // the path is a triangle (0,0) (5,0) (5,5): (10,50) (20,50) (20,40)
    let f = cut(
        r##"<g transform="translate(10,0) scale(2)"><path d="M 0 0 L 5 0 L 5 5 Z" stroke="#ff0000" stroke-width="0.05" fill="none"/></g>"##,
    );
    let s = &f.cuts[0];
    assert!(s.closed);
    let want = [(10.0, 50.0), (20.0, 50.0), (20.0, 40.0)];
    assert_eq!(s.points.len(), 3);
    for (g, w) in pts(s).into_iter().zip(want) {
        assert_pt(g, w);
    }
    // stroke 0.05 user units * scale 2 = 0.1 mm: a hairline, no note
    assert!(f.notes.is_empty());
}

#[test]
fn rotate_about_a_point_and_matrix() {
    // rotate(90, 10, 10): (20,10) -> (10, 20); document Y 20 -> 30
    let f = cut(
        r##"<line x1="20" y1="10" x2="20" y2="10.5" transform="rotate(90,10,10)" stroke="#ff0000" stroke-width="0.1"/>"##,
    );
    let p = pts(&f.cuts[0]);
    assert_pt(p[0], (10.0, 30.0));
    // (20,10.5) -> (10 - 0.5, 20) = (9.5, 20) -> (9.5, 30)
    assert_pt(p[1], (9.5, 30.0));
    // matrix(a b c d e f): x' = a x + c y + e, y' = b x + d y + f
    let g = cut(
        r##"<line x1="1" y1="2" x2="3" y2="2" transform="matrix(1 0 0 2 5 1)" stroke="#ff0000" stroke-width="0.1"/>"##,
    );
    // (1,2) -> (1 + 5, 4 + 1) = (6,5) -> (6,45); (3,2) -> (8,5) -> (8,45)
    let p = pts(&g.cuts[0]);
    assert_pt(p[0], (6.0, 45.0));
    assert_pt(p[1], (8.0, 45.0));
}

#[test]
fn cubic_is_flattened_in_300_steps() {
    // control polygon (0,0) (0,10) (10,10) (10,0): 10 + 10 + 10 = 30 mm, step 0.1 -> 300 segments, 301 points;
    // the middle point (t = 0.5) is (0.375 * 0 + 0.375 * 10 + ..., ...) = (5, 7.5) -> (5, 42.5)
    let f = cut(
        r##"<path d="M0 0 C 0 10 10 10 10 0" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let s = &f.cuts[0];
    assert!(!s.closed);
    assert_eq!(s.points.len(), 301);
    assert_pt(pts(s)[0], (0.0, 50.0));
    assert_pt(pts(s)[150], (5.0, 42.5));
    assert_pt(pts(s)[300], (10.0, 50.0));
}

#[test]
fn quadratic_is_raised_to_a_cubic() {
    // Q control (5,10) from (0,0) to (10,0): cubic controls (10/3, 20/3) and (20/3, 20/3), polygon length
    // sqrt(500/9) + 10/3 + sqrt(500/9) = 18.2406 -> ceil(182.406) = 183 segments, 184 points. At t = 1/3 (point 61)
    // the quadratic (10 t, 20 t (1 - t)) is (10/3, 40/9) -> Y up (10/3, 50 - 40/9)
    let f =
        cut(r##"<path d="M0 0 Q 5 10 10 0" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##);
    let s = &f.cuts[0];
    assert_eq!(s.points.len(), 184);
    assert_pt(pts(s)[61], (10.0 / 3.0, 50.0 - 40.0 / 9.0));
    assert_pt(pts(s)[183], (10.0, 50.0));
}

#[test]
fn smooth_commands_reflect_the_control_point() {
    // S after C: the first control is the reflection of C's second control about the current point
    // (0,0) C (0,10)(10,10)(10,0) S (20,-10)(20,0): the reflected control is (10,-10); the second curve's middle is
    // 0.125*(10,0) + 0.375*(10,-10) + 0.375*(20,-10) + 0.125*(20,0) = (15, -7.5) -> Y up 57.5
    let f = cut(
        r##"<path d="M0 0 C 0 10 10 10 10 0 S 20 -10 20 0" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let p = pts(&f.cuts[0]);
    // polygon of the second curve: (10,0) (10,-10) (20,-10) (20,0): 30 mm -> 300 segments after the first 300
    assert_eq!(p.len(), 601);
    assert_pt(p[450], (15.0, 57.5));
}

#[test]
fn arc_quarter_circle() {
    // M 10 0 A 10 10 0 0 1 0 10: centre (0,0), from angle 0 to pi/2; n = trunc(pi/2 * 10 / 0.1) = 157
    let f = cut(
        r##"<path d="M 10 0 A 10 10 0 0 1 0 10" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let p = pts(&f.cuts[0]);
    assert_eq!(p.len(), 158);
    assert_pt(p[0], (10.0, 50.0));
    assert_pt(p[157], (0.0, 40.0)); // the end is set to the exact end point
    for (x, y) in &p {
        assert!((x.hypot(y - 50.0) - 10.0).abs() < TOL);
    }
    // the point at i = 79: angle (pi/2) * 79 / 157
    let a = PI / 2.0 * 79.0 / 157.0;
    assert_pt(p[79], (10.0 * a.cos(), 50.0 - 10.0 * a.sin()));
}

#[test]
fn arc_large_flag_takes_the_long_way() {
    // the same end points with large = 1, sweep = 1: the centre is (10, 10), the arc runs 3/4 around
    let f = cut(
        r##"<path d="M 10 0 A 10 10 0 1 1 0 10" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let p = pts(&f.cuts[0]);
    // 3/4 turn: trunc(1.5 pi * 10 / 0.1) = 471 points after the start
    assert_eq!(p.len(), 472);
    for (x, y) in &p[1..p.len() - 1] {
        assert!(
            ((x - 10.0).hypot(y - 40.0) - 10.0).abs() < TOL,
            "({x}, {y})"
        );
    }
}

#[test]
fn relative_commands_h_v_and_implicit_lineto() {
    // m 10 10, then pairs are relative line-tos: (10,10) (20,10) (20,20); h -5 -> (15,20); v -5 -> (15,15); z
    let f = cut(
        r##"<path d="m 10 10 10 0 0 10 h -5 v -5 z" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let s = &f.cuts[0];
    assert!(s.closed);
    let want = [
        (10.0, 40.0),
        (20.0, 40.0),
        (20.0, 30.0),
        (15.0, 30.0),
        (15.0, 35.0),
    ];
    assert_eq!(s.points.len(), want.len());
    for (g, w) in pts(s).into_iter().zip(want) {
        assert_pt(g, w);
    }
}

#[test]
fn open_path_that_ends_on_its_start_is_closed() {
    // the last point is 0.04 mm from the first: closed, and the sub-micron gap rule only trims an exact repeat
    let f = cut(
        r##"<path d="M 10 10 L 20 10 L 20 20 L 10.04 10" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    assert!(f.cuts[0].closed);
    assert_eq!(f.cuts[0].points.len(), 4);
    // an exact repeat is dropped
    let g = cut(
        r##"<path d="M 10 10 L 20 10 L 20 20 L 10 10" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    assert!(g.cuts[0].closed);
    assert_eq!(g.cuts[0].points.len(), 3);
}

#[test]
fn rounded_rect_has_four_corner_arcs_of_twelve_points() {
    let f = cut(
        r##"<rect x="10" y="10" width="20" height="10" rx="2" stroke="#ff0000" stroke-width="0.1" fill="none"/>"##,
    );
    let s = &f.cuts[0];
    assert!(s.closed && s.points.len() == 48);
    // first point: centre (28, 12), angle -90 deg -> (28, 10) -> Y up (28, 40)
    assert_pt(pts(s)[0], (28.0, 40.0));
    // the 12th point ends the arc at angle 0: (30, 12) -> (30, 38)
    assert_pt(pts(s)[11], (30.0, 38.0));
    // rx alone also rounds the y corners; a radius over half the height is clamped to 5
    let g = cut(
        r##"<rect x="10" y="10" width="20" height="10" rx="9" stroke="#ff0000" stroke-width="0.1"/>"##,
    );
    let top = pts(&g.cuts[0]);
    // rx = min(9, 10) = 9 and ry (taken from rx) = min(9, 5) = 5: first corner centre (21, 15), angle -90 -> (21, 10)
    assert_pt(top[0], (21.0, 40.0));
}

#[test]
fn polyline_and_polygon() {
    let f = cut(
        r##"<polygon points="10,10 20,10 20,20" stroke="#ff0000" stroke-width="0.1"/><polyline points="1,1 2,2 3,1" stroke="#ff0000" stroke-width="0.1"/>"##,
    );
    assert_eq!(f.cuts.len(), 2);
    assert!(f.cuts[0].closed && !f.cuts[1].closed);
    assert_pt(pts(&f.cuts[1])[1], (2.0, 48.0));
}

#[test]
fn units_and_viewbox_scale() {
    // 200 x 100 mm for a 100 x 50 viewBox: factor 2; the rect (10,10)-(20,20) -> (20,20)-(40,40) -> Y up 100 - y
    let f = read_svg(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="200mm" height="100mm" viewBox="0 0 100 50"><rect x="10" y="10" width="10" height="10" stroke="#ff0000" stroke-width="0.05" fill="none"/></svg>"##,
        CUT,
    );
    assert_eq!((f.width, f.height), (200.0, 100.0));
    assert_pt(pts(&f.cuts[0])[0], (20.0, 80.0));
    assert_pt(pts(&f.cuts[0])[2], (40.0, 60.0));
    // 2in x 1in without a viewBox: the document is 50.8 x 25.4 mm and 1 user unit is 25.4/96 mm
    let g = read_svg(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="2in" height="1in"><line x1="0" y1="0" x2="96" y2="0" stroke="#ff0000" stroke-width="0.1"/></svg>"##,
        CUT,
    );
    assert_eq!((g.width, g.height), (50.8, 25.4));
    assert_pt(pts(&g.cuts[0])[1], (25.4, 25.4));
    // a unit on a shape's own length becomes user units (px) first: 1cm = 10mm = 10 * 96 / 25.4 = 37.795... units,
    // and this document has 1 unit = 1 mm
    let h = cut(r##"<line x1="1cm" y1="0" x2="2cm" y2="0" stroke="#ff0000" stroke-width="0.1"/>"##);
    assert_pt(pts(&h.cuts[0])[0], (960.0 / 25.4, 50.0));
    assert_pt(pts(&h.cuts[0])[1], (1920.0 / 25.4, 50.0));
}

#[test]
fn px_and_missing_size_warn() {
    let f = read_svg(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"/>"##,
        CUT,
    );
    assert_eq!(
        f.warnings,
        ["document size in no units: the scale depends on the importer's DPI (72 vs 96). Use mm."]
    );
    let g = read_svg(
        r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>"##,
        CUT,
    );
    assert!(g.warnings[0].starts_with("document size in no units"));
    // no width: 10 viewBox units are 10 px = 2.6458 mm
    assert!((g.width - 10.0 * 25.4 / 96.0).abs() < TOL);
}

#[test]
fn colours_and_styles_route_shapes() {
    let f = cut(
        r##"<g style="stroke:#0000ff;stroke-width:2"><rect id="a" x="0" y="0" width="5" height="5" style="fill:red"/>
        <rect id="b" x="10" y="0" width="5" height="5" fill="#fff" stroke="none"/>
        <polyline id="c" points="0,0 5,5" fill="#00ff00"/></g>
        <path id="d" d="M 0 0 L 9 9" style="stroke:RED;fill:none"/>"##,
    );
    // the red stroke is the cut colour; a, b and c are not
    assert_eq!(f.cuts.len(), 1);
    assert_eq!(f.cuts[0].element, "<path id=d>");
    // a: red fill, blue stroke 2 wide; b: white fill = a knockout, no stroke; c: polyline fill ignored, blue line
    assert_eq!(f.fills.len(), 1);
    assert_eq!(f.fills[0].color, "#ff0000");
    assert_eq!(
        (f.white, f.knockouts.len(), f.knockouts[0].fills_before),
        (1, 1, 1)
    );
    let colours: Vec<_> = f
        .lines
        .iter()
        .map(|l| (l.color.as_str(), l.width))
        .collect();
    assert_eq!(colours, [("#0000ff", 2.0), ("#0000ff", 2.0)]);
    assert_eq!(f.lines[0].path.element, "<rect id=a>");
}

#[test]
fn cut_shape_with_fill_warns() {
    let f = cut(
        r##"<rect id="x" x="0" y="0" width="5" height="5" stroke="#ff0000" stroke-width="0.1" fill="#00ff00"/>"##,
    );
    assert_eq!(
        f.warnings,
        ["cut shape <rect id=x> also has a fill (#00ff00): it may be engraved as well"]
    );
}

#[test]
fn custom_cut_colour() {
    let svg = doc(r##"<path d="M 0 0 L 9 9" stroke="#0044AA" stroke-width="0.1"/>"##);
    assert!(read_svg(&svg, CUT).cuts.is_empty());
    let f = read_svg(&svg, "#0044aa");
    assert_eq!(f.cuts.len(), 1);
    assert_eq!(read_svg(&svg, "#0044AA").cut_color, "#0044aa");
}

#[test]
fn findings_for_what_is_not_read() {
    let f = cut(
        r##"<defs><clipPath id="c"/></defs><style>.a{}</style><text x="10" y="20" font-size="4">hi</text>
        <use href="#x"/><image href="a.png"/><foreignObject/>
        <g display="none"><rect width="1" height="1"/></g>"##,
    );
    assert_eq!(
        f.warnings,
        [
            "CSS <style> rules are not read here: colours set by classes are not checked",
            "<text> element: convert text to paths (fonts differ between machines)",
            "<use> clone: some importers drop clones, and this reader does not follow them; unlink it",
            "hidden <g>: most laser software still cuts or engraves it",
            // the hidden state is inherited, so the child warns as well
            "hidden <rect>: most laser software still cuts or engraves it",
            // the clipPath is inside <defs>, which the walk skips: the final scan finds it
            "clipPath/mask used: vectors are NOT clipped by laser software, hidden parts get burned",
        ]
    );
    assert_eq!(
        f.notes,
        [
            "embedded raster image: engraved as an image; check it on its own",
            "<foreignObject> ignored"
        ]
    );
    // the text is 4 px high: 4 user units = 4 mm here, anchored at (10, 20) -> Y up (10, 30)
    assert_eq!(f.texts.len(), 1);
    assert_pt((f.texts[0].x, f.texts[0].y), (10.0, 30.0));
    assert!((f.texts[0].size - 4.0).abs() < TOL);
}

#[test]
fn clip_path_outside_the_walk_still_warns_once() {
    // a clipPath on the root's own level is skipped by the walk and warned there; one in <defs> by the final scan
    let f = cut(r##"<defs><mask id="m"/></defs>"##);
    assert_eq!(f.warnings.len(), 1);
    let g = cut(r##"<clipPath id="c"/><defs><mask id="m"/></defs>"##);
    assert_eq!(g.warnings.len(), 1);
}

#[test]
fn problems_for_bad_input() {
    let f = cut(r##"<path d="M0,0 X3"/>"##);
    assert_eq!(
        f.problems,
        ["path data not understood (missing numbers): 'M0,0 X3'"]
    );
    let g = cut(r##"<g transform="skewZ(3)"><rect width="1" height="1"/></g>"##);
    assert_eq!(g.problems, ["transform skewZ(3) not understood"]);
    let h = read_svg("<svg", CUT);
    assert_eq!((h.width, h.height), (0.0, 0.0));
    assert!(h.problems[0].starts_with("invalid SVG/XML: "));
    // a number after Z loops forever in Python; here it is a problem
    let z = cut(r##"<path d="M0 0 L1 1 Z 5"/>"##);
    assert_eq!(z.problems.len(), 1);
}

#[test]
fn partial_path_before_an_error_is_kept() {
    // L 5 5 is read before the missing numbers stop the path
    let f = cut(r##"<path d="M 0 0 L 5 5 L 7" stroke="#ff0000" stroke-width="0.1"/>"##);
    assert_eq!(f.problems.len(), 1);
    assert_eq!(f.cuts[0].points.len(), 2);
}

#[test]
fn drawing_frame_attributes() {
    let svg = r##"<svg xmlns="http://www.w3.org/2000/svg" xmlns:gcodile="https://github.com/MoritzHauer/cnc-gcodile" gcodile:origin="-10 12.5" gcodile:size="120 70"/>"##;
    let fr = read_frame(svg).unwrap();
    assert_eq!(fr.origin, Some([-10.0, 12.5]));
    assert_eq!(fr.size, Some([120.0, 70.0]));
    // the data- attribute is the fallback for the origin
    let d = read_frame(r##"<svg xmlns="http://www.w3.org/2000/svg" data-gcodile-origin="1 2"/>"##)
        .unwrap();
    assert_eq!((d.origin, d.size), (Some([1.0, 2.0]), None));
    // the other gcodile namespace (the Inkscape extension's) is not the drawing's
    let e = read_frame(r##"<svg xmlns="http://www.w3.org/2000/svg" xmlns:gcodile="https://github.com/MoritzHauer/cnc-gcodile/inkscape" gcodile:origin="1 2"/>"##).unwrap();
    assert_eq!(e.origin, None);
    assert!(read_frame("<html/>").is_err());
    assert!(read_frame("nope").is_err());
}

#[test]
fn bytes_with_invalid_utf8_are_replaced() {
    let mut bytes =
        doc(r##"<rect width="1" height="1" stroke="#ff0000" stroke-width="0.1"/><!-- "##)
            .into_bytes();
    bytes.push(0xff);
    bytes.extend_from_slice(b" --></svg>");
    let f = gcodile_formats::read_svg_bytes(&bytes, CUT);
    assert!(f.problems.is_empty(), "{:?}", f.problems);
    assert_eq!(f.cuts.len(), 1);
}
