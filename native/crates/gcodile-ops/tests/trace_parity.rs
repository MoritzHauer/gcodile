#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_ops::trace` against the Python engine's `Trace.generate`, on the cases recorded by
//! `scripts/record_ops_fixtures.py` in `tests/fixtures/trace.json`: the one Trace of the golden corpus (the zig-zag of
//! `pocket-and-trace`), and synthetic ones for an open line both ways round, a closed one in every vertex rotation
//! and winding, the nearest-next order with exact ties, strokes as GEOS splits them, pass counts, cutters, feeds and
//! rpm, a degenerate line, and the refusals.
//!
//! Trace takes no offset, so every case is held to the strict tier (`docs/architecture/target/geometry-and-tolerances.md`,
//! ADR 0016), with no exception list:
//! - the golden rule of `tests/test_goldens.py`: the same moves with every coordinate and feed within `GEOM_TOL` =
//!   1e-6 mm, and the same G-code bytes: the Rust toolpath and the Python toolpath posted by `gcodile-post`;
//! - the same tool, rpm, label, feeds, rapid heights and count, every pass level and the final depth;
//! - the structure: the lines (split at rapids) in the same order, each entered at the same end, with the same pass
//!   levels in order; an open line back and forth (each pass starts where the last one ended, at the other end), a
//!   closed one lap after lap (each pass ends where it started), in the same direction; the same move count;
//! - the Hausdorff distance against the Python toolpath (diagnostic) within max(0.02 mm, 0.002 x the tool radius);
//! - checker verdict: the Rust toolpath, posted (precision 3, arcs off) and checked by `gcodile-verify`, gives the
//!   Python checker's findings on the Python toolpath, and so does the Python toolpath posted and checked the same
//!   way.

mod removed_material;

use gcodile_dialect::{Dialect, parse};
use gcodile_model::{
    Finding, LibraryData, Move, Point2, PostContext, Stock, Toolpath, TraceSpec,
    parse_machine_toml, parse_materials_toml, parse_tools_toml,
};
use gcodile_ops::{OpsError, trace};
use gcodile_post::post;
use gcodile_verify::{CheckOptions, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/trace.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

/// `tests/test_goldens.py`'s `GEOM_TOL`: coordinates, feeds and finding values.
const GEOM_TOL: f64 = 1e-6;

/// ADR 0016's diagnostic bound: max(0.02 mm, 0.002 x the tool radius).
fn shape_bound(radius: f64) -> f64 {
    0.02_f64.max(0.002 * radius.abs())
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
    spec: TraceSpec,
    stock: Stock,
    expected: Result<(Toolpath, Vec<Finding>), String>,
}

fn cases() -> Vec<Case> {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-ops-trace-fixture");
    let shapes = doc["shapes"].as_object().expect("shapes");
    doc["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .map(|c| {
            assert_eq!(c["machine_id"], "shapeoko-3-xxl");
            let mut op = c["op"].clone();
            let obj = op.as_object_mut().expect("op");
            assert_eq!(obj.remove("kind"), Some(Value::from("trace")));
            if let Some(name) = obj["lines"].as_str() {
                let shared = shapes[name].clone();
                obj.insert("lines".to_owned(), shared);
            }
            let expected = match c.get("error") {
                Some(e) => Err(e.as_str().expect("error text").to_owned()),
                None => Ok((
                    serde_json::from_value(c["toolpath"].clone()).expect("toolpath"),
                    serde_json::from_value(c["findings"].clone()).expect("findings"),
                )),
            };
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                spec: serde_json::from_value(op).expect("TraceSpec"),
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

/// The distinct heights of the feed moves, rounded to 1e-9 mm (the pass depths and the stock top).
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

fn rapids(tp: &Toolpath) -> Vec<Move> {
    tp.moves.iter().filter(|m| m.is_rapid()).copied().collect()
}

/// One pass of a line: its height and the XY points it runs through, in order.
struct Pass {
    z: f64,
    pts: Vec<Point2>,
}

/// The lines as the toolpath cuts them: the feed moves between rapids, split into passes at each plunge (a feed
/// move straight down). The plunge from the stock top to the first pass is no pass.
fn lines(tp: &Toolpath) -> Vec<Vec<Pass>> {
    let mut out: Vec<Vec<Pass>> = Vec::new();
    let mut prev: Option<Move> = None;
    for m in &tp.moves {
        if m.is_rapid() {
            prev = Some(*m);
            continue;
        }
        let after_rapid = prev.as_ref().is_none_or(Move::is_rapid);
        if after_rapid {
            out.push(Vec::new());
        }
        let p = prev.expect("a toolpath starts with a rapid");
        let line = out.last_mut().expect("line");
        let down = m.x == p.x && m.y == p.y && m.z < p.z;
        if after_rapid {
            // the plunge to the stock top: no pass
        } else if down {
            line.push(Pass {
                z: m.z,
                pts: vec![Point2::new(m.x, m.y)],
            });
        } else if let Some(pass) = line.last_mut() {
            pass.pts.push(Point2::new(m.x, m.y));
        }
        prev = Some(*m);
    }
    out
}

fn dist(a: Point2, b: Point2) -> f64 {
    (a.x - b.x).hypot(a.y - b.y)
}

/// Twice the signed area of a pass read as a closed polyline: its sign is the cut direction.
fn turn(pts: &[Point2]) -> f64 {
    let n = pts.len();
    (0..n)
        .map(|i| {
            let (a, b) = (pts[i], pts[(i + 1) % n]);
            a.x * b.y - b.x * a.y
        })
        .sum()
}

/// The lines of both toolpaths in the same order, each entered at the same end, with the same passes, back and
/// forth on an open line and lap after lap, in the same direction, on a closed one.
fn assert_same_lines(name: &str, got: &Toolpath, want: &Toolpath, n_passes: usize) {
    let (lg, lw) = (lines(got), lines(want));
    assert_eq!(lg.len(), lw.len(), "{name}: line count");
    for (i, (g, w)) in lg.iter().zip(&lw).enumerate() {
        assert_eq!(g.len(), w.len(), "{name}: line {i} pass count");
        assert_eq!(w.len(), n_passes, "{name}: line {i} pass count");
        for (k, (pg, pw)) in g.iter().zip(w).enumerate() {
            assert!(
                (pg.z - pw.z).abs() <= GEOM_TOL,
                "{name}: line {i} pass {k} level"
            );
            let (sg, eg) = (pg.pts[0], pg.pts[pg.pts.len() - 1]);
            let (sw, ew) = (pw.pts[0], pw.pts[pw.pts.len() - 1]);
            assert!(
                dist(sg, sw) <= GEOM_TOL,
                "{name}: line {i} pass {k} starts at {sg:?}, not {sw:?}"
            );
            assert!(
                dist(eg, ew) <= GEOM_TOL,
                "{name}: line {i} pass {k} ends at {eg:?}, not {ew:?}"
            );
            if turn(&pw.pts).abs() > 1e-3 {
                assert_eq!(
                    turn(&pg.pts) > 0.0,
                    turn(&pw.pts) > 0.0,
                    "{name}: line {i} pass {k} direction"
                );
            }
        }
        // back and forth, or lap after lap: each pass starts where the last ended
        let closed = dist(w[0].pts[0], w[0].pts[w[0].pts.len() - 1]) <= GEOM_TOL;
        for (k, pass) in g.iter().enumerate() {
            let (s, e) = (pass.pts[0], pass.pts[pass.pts.len() - 1]);
            assert_eq!(
                dist(s, e) <= GEOM_TOL,
                closed,
                "{name}: line {i} pass {k} open or closed"
            );
            if k > 0 {
                let before = &g[k - 1].pts;
                assert!(
                    dist(s, before[before.len() - 1]) <= GEOM_TOL,
                    "{name}: line {i} pass {k} lifted"
                );
                if !closed {
                    assert!(
                        dist(s, before[0]) > GEOM_TOL,
                        "{name}: line {i} pass {k} not back"
                    );
                }
            }
        }
    }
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

fn stepdown(case: &Case, lib: &LibraryData) -> f64 {
    let preset = lib.tools[&case.spec.tool]
        .preset(case.stock.resolve_preset(&lib.materials))
        .expect("preset")
        .stepdown;
    case.spec.stepdown.filter(|&x| x != 0.0).unwrap_or(preset)
}

struct Measured {
    exact: f64,
    toolpath: f64,
    moves: usize,
    lines: usize,
    passes: usize,
}

fn measure(case: &Case, lib: &LibraryData) -> Option<Measured> {
    let (got, (want, findings)) = match (trace(&case.spec, &case.stock, lib), &case.expected) {
        (Err(e), Err(msg)) => {
            assert_eq!(&e.to_string(), msg, "{}", case.name);
            return None;
        }
        (Ok(got), Ok((tp, f))) => (got, (tp.clone(), f.clone())),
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

    // the strict tier: every move within GEOM_TOL, and the same G-code bytes
    let exact = same_moves_within(&got, &want).unwrap_or_else(|| {
        panic!(
            "{name}: {} moves, Python {}",
            got.moves.len(),
            want.moves.len()
        )
    });
    assert!(
        exact <= GEOM_TOL,
        "{name}: a move is {exact:e} mm off Python's"
    );
    assert!(
        posted(&got, case, lib) == posted(&want, case, lib),
        "{name}: posted G-code differs"
    );

    // the rapids: their count and heights, and where they go
    let (rg, rw) = (rapids(&got), rapids(&want));
    assert_eq!(rg.len(), rw.len(), "{name}: rapid count");
    for (a, b) in rg.iter().zip(&rw) {
        assert_eq!(a.z, b.z, "{name}: rapid height");
        assert!(
            dist(Point2::new(a.x, a.y), Point2::new(b.x, b.y)) <= GEOM_TOL,
            "{name}: rapid {a:?} != {b:?}"
        );
    }

    // every pass level is cut, and the deepest is the depth
    let n = (case.spec.depth / stepdown(case, lib) - 1e-9).ceil() as usize;
    assert!(n >= 1, "{name}: no passes");
    let (hg, hw) = (feed_heights(&got), feed_heights(&want));
    assert_eq!(hg, hw, "{name}: pass levels");
    assert_eq!(
        hg.first().copied(),
        Some((-case.spec.depth * 1e9).round() as i64),
        "{name}: final depth"
    );
    for i in 1..=n {
        let level = -case.spec.depth * i as f64 / n as f64;
        assert!(
            hg.contains(&((level * 1e9).round() as i64)),
            "{name}: pass {i}/{n} at {level} missing"
        );
    }

    // the lines in the same order, entered at the same end, back and forth or lap after lap
    assert_same_lines(name, &got, &want, n);
    assert_eq!(got.moves.len(), want.moves.len(), "{name}: move count");

    // checker verdict: the Python checker's findings on the Python toolpath
    assert_findings(name, &findings_of(&want, case, lib), &findings);
    assert_findings(name, &findings_of(&got, case, lib), &findings);

    Some(Measured {
        exact,
        toolpath: toolpath_hausdorff(&got, &want),
        moves: got.moves.len(),
        lines: lines(&want).len(),
        passes: n,
    })
}

#[test]
fn trace_matches_the_python_engine() {
    let lib = library();
    let cases = cases();
    assert_eq!(cases.len(), 25);
    let mut failed = Vec::new();
    for case in &cases {
        let Some(m) = measure(case, &lib) else {
            continue;
        };
        println!(
            "{:20} moves {:4}  lines {:2}  passes {}  same moves within {:.1e}  toolpath Hausdorff {:.2e} mm",
            case.name, m.moves, m.lines, m.passes, m.exact, m.toolpath
        );
        if m.toolpath > shape_bound(lib.tools[&case.spec.tool].radius()) {
            failed.push(case.name.clone());
        }
    }
    assert!(failed.is_empty(), "outside the gates: {failed:?}");
}

#[test]
fn drawing_order_and_direction_give_one_toolpath() {
    // Trace's start and order are canonical: neither a closed line's first vertex and winding, nor the order and
    // direction of the lines, matter
    let lib = library();
    let cases = cases();
    let run = |n: &str| {
        let c = cases.iter().find(|c| c.name == n).expect(n);
        trace(&c.spec, &c.stock, &lib).expect(n)
    };
    let rects: Vec<Toolpath> = cases
        .iter()
        .filter(|c| c.name.starts_with("rect-r"))
        .map(|c| trace(&c.spec, &c.stock, &lib).expect("rect"))
        .collect();
    assert_eq!(rects.len(), 8);
    for r in &rects[1..] {
        assert_eq!(r, &rects[0]);
    }
    // a line drawn the other way densifies from its other end: the same points within rounding
    for (a, b) in [("open", "open-reversed"), ("strokes", "strokes-reordered")] {
        let d = same_moves_within(&run(a), &run(b));
        assert!(d.is_some_and(|d| d <= 1e-12), "{a} and {b}: {d:?}");
    }
}

#[test]
fn refusals() {
    let lib = library();
    let case = cases()
        .into_iter()
        .find(|c| c.name == "single-pass")
        .expect("single pass");
    let mut laser = lib.clone();
    laser.machine.mill = None;
    let mut spec = case.spec.clone();
    spec.tool = "nope".to_owned();
    assert!(matches!(
        trace(&spec, &case.stock, &laser),
        Err(OpsError::Input(_))
    ));
    assert!(matches!(
        trace(&spec, &case.stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut stock = case.stock.clone();
    stock.material = "unobtainium".to_owned();
    assert!(matches!(
        trace(&case.spec, &stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut nan = case.spec.clone();
    nan.stepdown = Some(f64::NAN);
    assert!(matches!(
        trace(&nan, &case.stock, &lib),
        Err(OpsError::Input(_))
    ));
    let mut bad = case.spec.clone();
    bad.lines.lines[0][0].x = f64::NAN;
    assert!(matches!(
        trace(&bad, &case.stock, &lib),
        Err(OpsError::Geom(_))
    ));
}

/// The removed-material gate (ADR 0016) on every trace case: the Python and the Rust toolpath against the
/// flat-cutter ideal surface of `removed_material`; Rust no worse than Python on every metric.
#[test]
fn removed_material_no_worse_than_python() {
    use removed_material::{Ideal, measure, row, violations, worst_bite};
    let lib = library();
    let mut bad = Vec::new();
    for case in cases() {
        let Ok((want, _)) = &case.expected else {
            continue;
        };
        let got = trace(&case.spec, &case.stock, &lib).expect("rust toolpath");
        let tool = &lib.tools[&case.spec.tool];
        let ideal = Ideal::Trace {
            lines: &case.spec.lines.lines,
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
