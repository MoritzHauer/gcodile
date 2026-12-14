#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_ops::profile` against the Python engine's `Profile.generate`, on the cases recorded by
//! `scripts/record_ops_fixtures.py` in `tests/fixtures/profile.json`: the two golden cases that use a profile
//! (`tests/golden/heart-profile`, the "sail frame through cut" of `tests/golden/pocket-and-trace`) and synthetic ones
//! for the other sides, directions, start-point ties, pass counts, tabs, ramps, material and tool, and the refusals.
//!
//! The gates (`docs/architecture/target/geometry-and-tolerances.md`, ADR 0016):
//! - every case: the same tool, rpm, label, feeds, rapid moves, pass depths, final depth, tab height, tab count and
//!   tab positions;
//! - every case, offsets included: the golden rule of `tests/test_goldens.py`, the same moves with every coordinate
//!   and feed within `GEOM_TOL` = 1e-6 mm. ADR 0016 asks only for the diagnostic bound below where the offset
//!   differs from GEOS, but on these cases `gcodile-geom` gives GEOS's offset vertices (to about 1e-12 mm), so the
//!   stricter rule is held;
//! - the toolpath shape (diagnostic): the Hausdorff distance against the Python toolpath and of the offset ring
//!   against GEOS's, within max(0.02 mm, 0.002 x the offset);
//! - G-code text: the Rust toolpath and the Python toolpath, posted by `gcodile-post`, are the same bytes;
//! - checker verdict: the Rust toolpath, posted (precision 3, arcs off) and checked by `gcodile-verify`, gives the
//!   Python checker's findings on the Python toolpath (level, code and text exactly, values within 1e-6), and so does
//!   the Python toolpath posted and checked the same way. `tests/test_verify_parity.py` holds the two checkers to
//!   the same findings; the Python checker on the Rust output needs a Python binding, which this slice has not.

mod removed_material;

use std::collections::BTreeMap;

use gcodile_dialect::{Dialect, parse};
use gcodile_geom::{ArcSteps, BufferStyle, Join, buffer, hausdorff_distance};
use gcodile_model::{
    Finding, LibraryData, Move, Point2, Polygon2D, PostContext, ProfileSide, ProfileSpec, Region,
    Ring2D, Stock, Toolpath, parse_machine_toml, parse_materials_toml, parse_tools_toml,
};
use gcodile_ops::{OpsError, profile};
use gcodile_post::post;
use gcodile_verify::{CheckOptions, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/profile.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");
const HEART_FINDINGS: &str = include_str!("../../../../tests/golden/heart-profile/findings.json");

/// `tests/test_goldens.py`'s `GEOM_TOL`: coordinates, feeds and finding values.
const GEOM_TOL: f64 = 1e-6;

/// ADR 0016's diagnostic bound on the distance to a GEOS result: max(0.02 mm, 0.002 x the offset distance).
fn shape_bound(offset: f64) -> f64 {
    0.02_f64.max(0.002 * offset.abs())
}

fn library() -> LibraryData {
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO).expect("shapeoko-3-xxl.toml");
    let (tools, _) = parse_tools_toml(MILL_TOOLS).expect("mill.toml");
    let (materials, _) = parse_materials_toml(MATERIALS).expect("materials.toml");
    LibraryData {
        machine,
        tools,
        materials,
    }
}

struct Case {
    name: String,
    spec: ProfileSpec,
    stock: Stock,
    expected: Result<(Toolpath, Vec<Point2>, Vec<Finding>), String>,
}

fn cases() -> Vec<Case> {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-ops-profile-fixture");
    let shapes = doc["shapes"].as_object().expect("shapes");
    doc["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .map(|c| {
            assert_eq!(c["machine_id"], "shapeoko-3-xxl");
            let mut op = c["op"].clone();
            let obj = op.as_object_mut().expect("op");
            assert_eq!(obj.remove("kind"), Some(Value::from("profile")));
            if let Some(name) = obj["shape"].as_str() {
                let shape = shapes[name].clone();
                obj.insert("shape".to_owned(), shape);
            }
            let expected = match c.get("error") {
                Some(e) => Err(e.as_str().expect("error text").to_owned()),
                None => Ok((
                    serde_json::from_value(c["toolpath"].clone()).expect("toolpath"),
                    serde_json::from_value(c["ring"].clone()).expect("ring"),
                    serde_json::from_value(c["findings"].clone()).expect("findings"),
                )),
            };
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                spec: serde_json::from_value(op).expect("ProfileSpec"),
                stock: serde_json::from_value(c["stock"].clone()).expect("Stock"),
                expected,
            }
        })
        .collect()
}

fn xyz(m: &Move) -> [f64; 3] {
    [m.x, m.y, m.z]
}

/// The largest distance from a point of `pts` to the polyline `line` (3D).
fn to_polyline(pts: &[[f64; 3]], line: &[[f64; 3]]) -> f64 {
    let mut worst: f64 = 0.0;
    for p in pts {
        let mut best = f64::INFINITY;
        for w in line.windows(2) {
            let (a, b) = (w[0], w[1]);
            let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
            let ap = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
            let den = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
            let t = if den > 0.0 {
                ((ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / den).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let d = [ap[0] - t * ab[0], ap[1] - t * ab[1], ap[2] - t * ab[2]];
            best = best.min((d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt());
        }
        if line.len() == 1 {
            let a = line[0];
            best = ((p[0] - a[0]).powi(2) + (p[1] - a[1]).powi(2) + (p[2] - a[2]).powi(2)).sqrt();
        }
        worst = worst.max(best);
    }
    worst
}

/// The symmetric Hausdorff distance between two toolpaths read as 3D polylines.
fn toolpath_hausdorff(a: &Toolpath, b: &Toolpath) -> f64 {
    let pa: Vec<[f64; 3]> = a.moves.iter().map(xyz).collect();
    let pb: Vec<[f64; 3]> = b.moves.iter().map(xyz).collect();
    to_polyline(&pa, &pb).max(to_polyline(&pb, &pa))
}

/// The largest coordinate or feed difference when both toolpaths have the same moves, rapid for rapid.
fn same_moves_within(a: &Toolpath, b: &Toolpath) -> Option<f64> {
    if a.moves.len() != b.moves.len() {
        return None;
    }
    let mut worst: f64 = 0.0;
    for (m, n) in a.moves.iter().zip(&b.moves) {
        match (m.feed, n.feed) {
            (None, None) => {}
            (Some(f), Some(g)) => worst = worst.max((f - g).abs()),
            _ => return None,
        }
        worst = worst.max(
            (m.x - n.x)
                .abs()
                .max((m.y - n.y).abs())
                .max((m.z - n.z).abs()),
        );
    }
    Some(worst)
}

/// The distinct heights of the feed moves, rounded to 1e-9 mm (the pass depths, ramp heights aside, and the tab top).
fn feed_heights(tp: &Toolpath) -> Vec<i64> {
    let mut z: Vec<i64> = tp
        .moves
        .iter()
        .filter(|m| !m.is_rapid())
        .map(|m| (m.z * 1e9).round() as i64)
        .collect();
    z.sort_unstable();
    z.dedup();
    z
}

/// The feeds used, rounded to 1e-6 mm/min.
fn feeds(tp: &Toolpath) -> Vec<i64> {
    let mut f: Vec<i64> = tp
        .moves
        .iter()
        .filter_map(|m| m.feed)
        .map(|f| (f * 1e6).round() as i64)
        .collect();
    f.sort_unstable();
    f.dedup();
    f
}

/// The rapid moves and where the feed moves start and end: everything but the cut itself.
fn rapids(tp: &Toolpath) -> Vec<Move> {
    tp.moves.iter().filter(|m| m.is_rapid()).copied().collect()
}

/// The XY centre of each tab in the last pass: runs of feed moves at the tab top after the deepest move.
fn last_pass_tabs(tp: &Toolpath, tab_top: f64) -> Vec<Point2> {
    let deepest = tp.moves.iter().map(|m| m.z).fold(f64::INFINITY, f64::min);
    let first_deep = tp
        .moves
        .iter()
        .position(|m| (m.z - deepest).abs() < 1e-9)
        .expect("a deepest move");
    let mut tabs = Vec::new();
    let mut run: Vec<Point2> = Vec::new();
    for m in &tp.moves[first_deep..] {
        if !m.is_rapid() && (m.z - tab_top).abs() < 1e-9 {
            run.push(Point2::new(m.x, m.y));
        } else if !run.is_empty() {
            let (a, b) = (run[0], run[run.len() - 1]);
            tabs.push(Point2::new(
                f64::midpoint(a.x, b.x),
                f64::midpoint(a.y, b.y),
            ));
            run.clear();
        }
    }
    tabs
}

/// The toolpath alone in one file, as the golden corpus posts it: precision 3, arcs off.
fn posted(tp: &Toolpath, case: &Case, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: case.name.clone(),
        machine: lib.machine.clone(),
        stock: case.stock.clone(),
        tool: lib.tools[&case.spec.tool].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

fn findings_of(tp: &Toolpath, case: &Case, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let tool = lib.tools[&case.spec.tool].clone();
    let prog = parse(&posted(tp, case, lib), false, &dialect);
    let preset = tool.presets.get(case.stock.resolve_preset(&lib.materials));
    let opts = CheckOptions {
        tool: Some(&tool),
        preset,
        strict_inlay: false,
        before: &[],
        faced: 0.0,
        rpm: Some(i64::from(tp.rpm)),
    };
    check(&prog, &lib.machine, &case.stock, &dialect, &opts).expect("checked")
}

fn assert_findings(case: &str, got: &[Finding], want: &[Finding]) {
    assert_eq!(
        got.len(),
        want.len(),
        "{case}: findings {got:?} != {want:?}"
    );
    for (g, w) in got.iter().zip(want) {
        assert_eq!(
            (g.level, &g.code, &g.text),
            (w.level, &w.code, &w.text),
            "{case}"
        );
        match (g.value, w.value) {
            (None, None) => {}
            (Some(a), Some(b)) => assert!(
                (a - b).abs() <= GEOM_TOL,
                "{case}: {} value {a} != {b}",
                g.code
            ),
            _ => panic!("{case}: {} value {:?} != {:?}", g.code, g.value, w.value),
        }
    }
}

/// One line per case of what was measured, for the report (`cargo test -- --nocapture`).
struct Measured {
    name: String,
    exact: Option<f64>,
    toolpath: f64,
    ring: f64,
    moves: (usize, usize),
}

fn measure(case: &Case, lib: &LibraryData) -> Option<Measured> {
    let (got, (want, ring, findings)) =
        match (profile(&case.spec, &case.stock, lib), &case.expected) {
            (Err(e), Err(msg)) => {
                assert_eq!(&e.to_string(), msg, "{}", case.name);
                return None;
            }
            (Ok(got), Ok(expected)) => (got, expected.clone()),
            (Ok(_), Err(msg)) => panic!("{}: expected the refusal {msg:?}", case.name),
            (Err(e), Ok(_)) => panic!("{}: refused: {e}", case.name),
        };
    let name = case.name.as_str();
    assert_eq!(
        (&got.tool_id, got.rpm, &got.label),
        (&want.tool_id, want.rpm, &want.label),
        "{name}"
    );
    assert!(got.findings.is_empty(), "{name}");
    assert_eq!(feeds(&got), feeds(&want), "{name}: feeds");

    // the rapids: safe Z, retract, the lift at the end; the entry within the shape bound
    let offset = match case.spec.side {
        ProfileSide::Outside | ProfileSide::Inside => lib.tools[&case.spec.tool].radius(),
        ProfileSide::On => 0.0,
    };
    let bound = shape_bound(offset);
    let (rg, rw) = (rapids(&got), rapids(&want));
    assert_eq!(rg.len(), rw.len(), "{name}: rapid count");
    for (a, b) in rg.iter().zip(&rw) {
        assert_eq!(a.z, b.z, "{name}: rapid height");
        assert!(
            (a.x - b.x).hypot(a.y - b.y) <= bound,
            "{name}: rapid {a:?} != {b:?}"
        );
    }

    // pass depths, the final depth (overcut included) and the tab top, exactly
    assert_eq!(
        feed_heights(&got).first(),
        feed_heights(&want).first(),
        "{name}: final depth"
    );
    // every pass level is cut, in both toolpaths: a missing one fails by itself
    let n = (case.spec.depth / or(case.spec.stepdown, lib, case) - 1e-9).ceil() as usize;
    assert!(n >= 1, "{name}: no passes");
    let (hg, hw) = (feed_heights(&got), feed_heights(&want));
    for i in 1..=n {
        let level = -(case.spec.depth * i as f64 / n as f64);
        let key = (level * 1e9).round() as i64;
        assert!(
            hw.contains(&key),
            "{name}: pass {i}/{n} at {level} missing in Python's toolpath"
        );
        assert!(hg.contains(&key), "{name}: pass {i}/{n} at {level} missing");
    }
    if let Some(t) = case.spec.tabs {
        let top = -case.stock.thickness + t.height;
        let key = (top * 1e9).round() as i64;
        assert_eq!(
            feed_heights(&got).contains(&key),
            feed_heights(&want).contains(&key),
            "{name}: tab top"
        );
        let (tg, tw) = (last_pass_tabs(&got, top), last_pass_tabs(&want, top));
        assert_eq!(tg.len(), tw.len(), "{name}: tabs in the last pass");
        assert_eq!(tw.len(), t.count as usize, "{name}: tab count");
        for (a, b) in tg.iter().zip(&tw) {
            // a tab's ends snap to the 0.5 mm densified points, so its centre moves by up to one step
            assert!(
                (a.x - b.x).hypot(a.y - b.y) <= 0.5 + bound,
                "{name}: tab {a:?} != {b:?}"
            );
        }
    }

    // G-code text: the same bytes as the Python toolpath posted by the same writer
    assert!(
        posted(&got, case, lib) == posted(&want, case, lib),
        "{name}: posted G-code differs"
    );

    // checker verdict: the Python checker's findings on the Python toolpath
    assert_findings(name, &findings_of(&want, case, lib), &findings);
    assert_findings(name, &findings_of(&got, case, lib), &findings);

    // the offset ring against GEOS's
    let ring_d = if offset == 0.0 {
        0.0
    } else {
        let style = BufferStyle {
            join: Join::Round,
            arc: ArcSteps::QuadSegs(16),
        };
        let region = Region {
            polygons: vec![case.spec.shape.clone()],
        };
        let d = if case.spec.side == ProfileSide::Inside {
            -offset
        } else {
            offset
        };
        let ours = buffer(&region, d, &style).expect("buffer");
        let geos = Region {
            polygons: vec![Polygon2D {
                outer: Ring2D { points: ring },
                holes: vec![],
            }],
        };
        let outer_only = Region {
            polygons: vec![Polygon2D {
                outer: ours.polygons[0].outer.clone(),
                holes: vec![],
            }],
        };
        hausdorff_distance(&outer_only, &geos)
    };
    Some(Measured {
        name: name.to_owned(),
        exact: same_moves_within(&got, &want),
        toolpath: toolpath_hausdorff(&got, &want),
        ring: ring_d,
        moves: (got.moves.len(), want.moves.len()),
    })
}

fn or(v: Option<f64>, lib: &LibraryData, case: &Case) -> f64 {
    let preset = lib.tools[&case.spec.tool]
        .preset(case.stock.resolve_preset(&lib.materials))
        .expect("preset")
        .stepdown;
    v.filter(|&x| x != 0.0).unwrap_or(preset)
}

#[test]
fn profile_matches_the_python_engine() {
    let lib = library();
    let cases = cases();
    assert_eq!(cases.len(), 25);
    let mut seen = BTreeMap::new();
    for case in &cases {
        let Some(m) = measure(case, &lib) else {
            continue;
        };
        println!(
            "{:28} moves {:5} / {:5}  same moves within {:>10}  toolpath Hausdorff {:.2e} mm  ring Hausdorff {:.2e} mm",
            m.name,
            m.moves.0,
            m.moves.1,
            m.exact
                .map_or_else(|| "-".to_owned(), |d| format!("{d:.1e}")),
            m.toolpath,
            m.ring
        );
        seen.insert(m.name.clone(), m);
    }
    for case in &cases {
        let Some(m) = seen.get(&case.name) else {
            continue;
        };
        // measured: every case, offsets included, meets the golden rule, so it is held to it, not only to the bound
        let d = m.exact.unwrap_or(f64::INFINITY);
        assert!(d <= GEOM_TOL, "{}: {d} mm from Python", case.name);
        let bound = shape_bound(lib.tools[&case.spec.tool].radius());
        assert!(
            m.ring <= bound,
            "{}: offset ring {} mm from GEOS",
            case.name,
            m.ring
        );
        assert!(
            m.toolpath <= bound,
            "{}: toolpath {} mm from Python",
            case.name,
            m.toolpath
        );
    }
}

#[test]
fn heart_golden_findings_are_the_recorded_ones() {
    // the heart's recorded checker findings in the golden corpus are the ones this fixture holds
    let lib = library();
    let doc: Value = serde_json::from_str(HEART_FINDINGS).expect("findings.json");
    let golden: Vec<Finding> =
        serde_json::from_value(doc["files"]["expected.nc.gz"]["findings"].clone())
            .expect("findings");
    let case = cases()
        .into_iter()
        .find(|c| c.name == "heart-profile")
        .expect("heart");
    let got = profile(&case.spec, &case.stock, &lib).expect("heart profile");
    assert_findings("heart golden", &findings_of(&got, &case, &lib), &golden);
}

#[test]
fn refusals() {
    let lib = library();
    let case = cases()
        .into_iter()
        .find(|c| c.name == "square-on-conventional")
        .expect("square");
    let mut laser = lib.clone();
    laser.machine.mill = None;
    let mut spec = case.spec.clone();
    spec.tool = "nope".to_owned();
    assert!(matches!(
        profile(&spec, &case.stock, &laser),
        Err(OpsError::Input(_))
    ));
    assert!(matches!(
        profile(&spec, &case.stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut stock = case.stock.clone();
    stock.material = "unobtainium".to_owned();
    assert!(matches!(
        profile(&case.spec, &stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut nan = case.spec.clone();
    nan.shape.outer.points[0].x = f64::NAN;
    nan.side = ProfileSide::Outside;
    assert!(matches!(
        profile(&nan, &case.stock, &lib),
        Err(OpsError::Geom(_))
    ));
}

/// Whether a run of points keeps within 0.01 mm of the chord from its first to its last point.
fn straight(run: &[Point2]) -> bool {
    let (a, b) = (run[0], run[run.len() - 1]);
    let len = (b.x - a.x).hypot(b.y - a.y);
    len > 0.0
        && run
            .iter()
            .all(|p| ((p.x - a.x) * (b.y - a.y) - (p.y - a.y) * (b.x - a.x)).abs() / len <= 0.01)
}

/// The middle, along the path, of each run of feed moves at the tab top in the last pass, and whether that tab is
/// straight (`last_pass_tabs` takes the chord's middle, which is off the contour where a tab spans a corner). A run
/// that the lap's start or end cuts short has no known middle: each of its points stands as an unjudged centre.
fn tab_middles(tp: &Toolpath, tab_top: f64) -> Vec<(Point2, bool)> {
    let deepest = tp.moves.iter().map(|m| m.z).fold(f64::INFINITY, f64::min);
    let first_deep = tp
        .moves
        .iter()
        .position(|m| (m.z - deepest).abs() < 1e-9)
        .expect("a deepest move");
    let deep = |z: f64| z < tab_top - 1e-9;
    let mut out = Vec::new();
    let mut run: Vec<Point2> = Vec::new();
    let mut bracketed = false; // the move before the run was deeper than the tab top
    let mut prev_deep = false;
    let close =
        |run: &mut Vec<Point2>, bracketed: bool, ends_deep: bool, out: &mut Vec<(Point2, bool)>| {
            if run.is_empty() {
                return;
            }
            if bracketed && ends_deep {
                let len: f64 = run
                    .windows(2)
                    .map(|w| (w[1].x - w[0].x).hypot(w[1].y - w[0].y))
                    .sum();
                let mut left = len / 2.0;
                let mut mid = run[0];
                for w in run.windows(2) {
                    let d = (w[1].x - w[0].x).hypot(w[1].y - w[0].y);
                    if left <= d && d > 0.0 {
                        let t = left / d;
                        mid = Point2::new(
                            w[0].x + t * (w[1].x - w[0].x),
                            w[0].y + t * (w[1].y - w[0].y),
                        );
                        break;
                    }
                    left -= d;
                }
                out.push((mid, straight(run)));
            } else {
                out.extend(run.iter().map(|&p| (p, false)));
            }
            run.clear();
        };
    for m in &tp.moves[first_deep..] {
        if !m.is_rapid() && (m.z - tab_top).abs() < 1e-9 {
            if run.is_empty() {
                bracketed = prev_deep;
            }
            run.push(Point2::new(m.x, m.y));
        } else {
            close(&mut run, bracketed, deep(m.z), &mut out);
        }
        prev_deep = deep(m.z);
    }
    close(&mut run, bracketed, false, &mut out);
    out
}

/// The removed-material gate (ADR 0016) on every profile case, B1 (`heart-profile`) included: the Python and the Rust
/// toolpath against the flat-cutter ideal surface of `removed_material`; Rust no worse than Python on every metric.
#[test]
fn removed_material_no_worse_than_python() {
    use removed_material::{Ideal, Tabs, measure, row, violations, worst_bite};
    let lib = library();
    let mut bad = Vec::new();
    for case in cases() {
        let Ok((want, _, _)) = &case.expected else {
            continue;
        };
        if !case.spec.shape.holes.is_empty() {
            // the contour is the outer ring's: the holes take no part in it, and the ideal here has no model of them
            println!("{:44} not judged: the part has holes", case.name);
            continue;
        }
        let got = profile(&case.spec, &case.stock, &lib).expect("rust toolpath");
        let tool = &lib.tools[&case.spec.tool];
        let tabs = case.spec.tabs.as_ref().map(|t| {
            let top = -case.stock.thickness + t.height;
            Tabs {
                centres: tab_middles(want, top),
                width: t.width,
                top,
            }
        });
        let side = match case.spec.side {
            ProfileSide::Outside => "outside",
            ProfileSide::Inside => "inside",
            ProfileSide::On => "on",
        };
        let ideal = Ideal::Profile {
            ring: &case.spec.shape.outer.points,
            side,
            tabs,
        };
        let bites = (
            worst_bite(&findings_of(want, &case, &lib)),
            worst_bite(&findings_of(&got, &case, &lib)),
        );
        match measure(&ideal, tool, case.spec.depth, want, &got, bites) {
            Ok((p, r, cell)) => {
                println!("{}", row(&case.name, cell, &p, &r));
                bad.extend(
                    violations(&p, &r)
                        .into_iter()
                        .map(|v| format!("{}: {v}", case.name)),
                );
            }
            Err(e) => println!("{:44} not judged: {e}", case.name),
        }
    }
    assert!(bad.is_empty(), "removed material got worse: {bad:#?}");
}

/// The gate has teeth: B1's Rust toolpath cut 1 mm too shallow is worse than Python on the floor, and it says so.
#[test]
fn removed_material_gate_catches_a_shallow_cut() {
    use removed_material::{Ideal, measure, violations};
    let lib = library();
    let case = cases()
        .into_iter()
        .find(|c| c.name == "heart-profile")
        .expect("B1 case");
    let Ok((want, _, _)) = &case.expected else {
        panic!("heart-profile is not a refusal");
    };
    let mut shallow = profile(&case.spec, &case.stock, &lib).expect("rust toolpath");
    for m in &mut shallow.moves {
        if !m.is_rapid() {
            m.z += 1.0;
        }
    }
    let ideal = Ideal::Profile {
        ring: &case.spec.shape.outer.points,
        side: "outside",
        tabs: None,
    };
    let tool = &lib.tools[&case.spec.tool];
    let (p, r, _) =
        measure(&ideal, tool, case.spec.depth, want, &shallow, (None, None)).expect("measured");
    let bad = violations(&p, &r);
    assert!(
        bad.iter().any(|v| v.starts_with("floor_uncut_mm2")),
        "{bad:?}"
    );
}
