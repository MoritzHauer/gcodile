#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_vcarve::carve_lines` and `carve_moves` against the Python engine's V-carving without floor clearing
//! (`VCarve` with `clear_floor` off, and `VEngrave`), on the cases recorded by `scripts/record_ops_fixtures.py` in
//! `tests/fixtures/carve.json`: every such operation of the golden corpus (`b2-vcarve-plain`, both of
//! `sign-vengrave`, and the V-carving of `medial-and-geos-edge`) and synthetic ones for cap contours with and without
//! junctions, a hole, several parts, `reference_z`, stepdowns, a narrow V-engraving, grooves and open lines. The
//! fixture's refusals are `tests/op_parity.rs`'s.
//!
//! Each case gives the two GEOS areas the Python code builds the path from (the simplified outline and the cap
//! region, in GEOS's vertex order; both engines put them in canonical order), so no offset of `gcodile-geom` is involved and every case is held to the strict
//! tier (`docs/architecture/target/geometry-and-tolerances.md`, ADR 0016), with no exception list:
//! - the golden rule of `tests/test_goldens.py`: the same moves with every coordinate and feed within `GEOM_TOL` =
//!   1e-6 mm (so the toolpath Hausdorff distance, ADR 0016's diagnostic, is within sqrt(3) x 1e-6 mm), and the same
//!   G-code bytes: the Rust toolpath and the Python toolpath posted by `gcodile-post`;
//! - the structure: the same move count, rapids (count, heights and places), feeds and pass levels;
//! - checker verdict: the Rust toolpath, posted (precision 3, arcs off) and checked by `gcodile-verify`, gives the
//!   Python checker's findings on the Python toolpath.
//!
//! The expected moves of `b2-vcarve-plain` and `sign-vengrave` are their golden toolpaths, read from
//! `tests/golden/<case>/toolpaths.json.gz`, so the Rust walk is held to the goldens themselves; `medial-and-geos-edge`'s
//! golden keeps no toolpath, so its case, like the synthetic ones, is held to the Python output the recorder stored.
//!
//! `tan` and `hypot` come from the platform's libm, which may differ from CPython's by an ulp (on wasm32, Rust's
//! own libm port): far below `GEOM_TOL`, but a reason the gate is 1e-6 mm and not bit equality. `simplify` keeps the
//! first of the points within `TIE` of the largest error, so such an ulp does not keep another point either.

use gcodile_dialect::{Dialect, parse};
use gcodile_model::{
    Finding, LibraryData, Move, PostContext, Region, Stock, Toolpath, VProfile, parse_machine_toml,
    parse_materials_toml, parse_tools_toml,
};
use gcodile_post::post;
use gcodile_vcarve::{carve_lines, carve_moves};
use gcodile_verify::{CheckOptions, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/carve.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

/// `tests/test_goldens.py`'s `GEOM_TOL`: coordinates, feeds and finding values.
const GEOM_TOL: f64 = 1e-6;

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

fn doc() -> Value {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-vcarve-carve-fixture");
    doc
}

struct Case {
    name: String,
    stock: Stock,
    tool: String,
    label: String,
    rpm: u32,
    max_depth: f64,
    reference_z: f64,
    stepdown: f64,
    feed: f64,
    plunge: f64,
    safe_z: f64,
    simplified: bool,
    simple: Region,
    cap: Region,
    moves: Vec<Move>,
    findings: Vec<Finding>,
}

fn num(v: &Value) -> f64 {
    v.as_f64().expect("number")
}

/// The moves of the toolpath labelled `label` in golden case `golden`'s `tests/golden/<golden>/toolpaths.json.gz`.
fn golden_moves(golden: &str, label: &str) -> Vec<Move> {
    let path = format!(
        "{}/../../../tests/golden/{golden}/toolpaths.json.gz",
        env!("CARGO_MANIFEST_DIR")
    );
    let file = std::fs::File::open(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    let doc: Value =
        serde_json::from_reader(flate2::read::GzDecoder::new(file)).expect("golden toolpaths JSON");
    let mut found = doc["files"]
        .as_array()
        .expect("files")
        .iter()
        .flat_map(|f| f["toolpaths"].as_array().expect("toolpaths"))
        .filter(|t| t["label"] == label);
    let tp = found.next().expect("the golden toolpath");
    assert!(found.next().is_none(), "{golden}: two toolpaths {label}");
    serde_json::from_value(tp["moves"].clone()).expect("golden moves")
}

fn cases() -> Vec<Case> {
    doc()["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .filter(|c| c.get("error").is_none()) // a refusal: `op_parity.rs`
        .map(|c| {
            assert_eq!(c["machine_id"], "shapeoko-3-xxl");
            let label = c["label"].as_str().expect("label");
            let moves = match c["golden"].as_str() {
                Some(golden) => golden_moves(golden, label),
                None => c["moves"]
                    .as_array()
                    .expect("moves")
                    .iter()
                    .map(|m| Move {
                        x: num(&m[0]),
                        y: num(&m[1]),
                        z: num(&m[2]),
                        feed: m[3].as_f64(),
                    })
                    .collect(),
            };
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                stock: serde_json::from_value(c["stock"].clone()).expect("Stock"),
                tool: c["tool"].as_str().expect("tool").to_owned(),
                label: label.to_owned(),
                rpm: u32::try_from(c["rpm"].as_u64().expect("rpm")).expect("rpm"),
                max_depth: num(&c["max_depth"]),
                reference_z: num(&c["reference_z"]),
                stepdown: num(&c["stepdown"]),
                feed: num(&c["feed"]),
                plunge: num(&c["plunge"]),
                safe_z: num(&c["safe_z"]),
                simplified: c["simplified"].as_bool().expect("simplified"),
                simple: serde_json::from_value(c["simple"].clone()).expect("simple Region"),
                cap: serde_json::from_value(c["cap"].clone()).expect("cap Region"),
                moves,
                findings: serde_json::from_value(c["findings"].clone()).expect("findings"),
            }
        })
        .collect()
}

/// The largest coordinate or feed difference when both move lists have the same moves, rapid for rapid.
fn same_moves_within(a: &[Move], b: &[Move]) -> Option<f64> {
    if a.len() != b.len() {
        return None;
    }
    let mut worst: f64 = 0.0;
    for (m, n) in a.iter().zip(b) {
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

/// The first move where the two lists part, for the failure message.
fn first_divergence(a: &[Move], b: &[Move]) -> String {
    let k = a
        .iter()
        .zip(b)
        .position(|(m, n)| {
            m.feed.is_some() != n.feed.is_some()
                || (m.x - n.x).abs() > GEOM_TOL
                || (m.y - n.y).abs() > GEOM_TOL
                || (m.z - n.z).abs() > GEOM_TOL
        })
        .unwrap_or(a.len().min(b.len()));
    format!(
        "move {k}: {:?} != {:?} ({} moves, Python {})",
        a.get(k),
        b.get(k),
        a.len(),
        b.len()
    )
}

/// The distinct heights of the feed moves, rounded to 1e-9 mm.
fn feed_heights(moves: &[Move]) -> Vec<i64> {
    let mut z: Vec<i64> = moves
        .iter()
        .filter(|m| !m.is_rapid())
        .map(|m| (m.z * 1e9).round() as i64)
        .collect();
    z.sort_unstable();
    z.dedup();
    z
}

fn toolpath(case: &Case, moves: Vec<Move>) -> Toolpath {
    Toolpath {
        tool_id: case.tool.clone(),
        rpm: case.rpm,
        moves,
        label: case.label.clone(),
        findings: Vec::new(),
    }
}

/// The toolpath alone in one file, as the golden corpus posts it: precision 3, arcs off.
fn posted(tp: &Toolpath, case: &Case, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: case.name.clone(),
        machine: lib.machine.clone(),
        stock: case.stock.clone(),
        tool: lib.tools[&case.tool].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

fn findings_of(tp: &Toolpath, case: &Case, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let tool = lib.tools[&case.tool].clone();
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

#[test]
fn carving_matches_the_python_engine() {
    let lib = library();
    let cases = cases();
    assert_eq!(cases.len(), 18);
    for case in &cases {
        let name = case.name.as_str();
        let profile = VProfile::from_tool(&lib.tools[&case.tool]).expect("V-bit");
        let lines = carve_lines(
            &case.simple,
            case.simplified,
            &case.cap,
            &profile,
            case.max_depth,
            case.reference_z,
        )
        .unwrap_or_else(|e| panic!("{name}: {e}"));
        let moves = carve_moves(
            &lines,
            case.safe_z,
            case.feed,
            case.plunge,
            case.stepdown,
            profile.tan(),
        )
        .expect("moves");

        // the strict tier: every move within GEOM_TOL, and the same G-code bytes
        let exact = same_moves_within(&moves, &case.moves)
            .unwrap_or_else(|| panic!("{name}: {}", first_divergence(&moves, &case.moves)));
        assert!(
            exact <= GEOM_TOL,
            "{name}: a move is {exact:e} mm off Python's: {}",
            first_divergence(&moves, &case.moves)
        );
        let (got, want) = (toolpath(case, moves), toolpath(case, case.moves.clone()));
        assert!(
            posted(&got, case, &lib) == posted(&want, case, &lib),
            "{name}: posted G-code differs"
        );

        // the structure: rapids, feeds and pass levels, the deepest at the depth
        let rapids =
            |m: &[Move]| -> Vec<Move> { m.iter().filter(|m| m.is_rapid()).copied().collect() };
        let (rg, rw) = (rapids(&got.moves), rapids(&want.moves));
        assert_eq!(rg.len(), rw.len(), "{name}: rapid count");
        for (a, b) in rg.iter().zip(&rw) {
            assert_eq!(a.z, b.z, "{name}: rapid height");
            assert!(
                (a.x - b.x).abs() <= GEOM_TOL && (a.y - b.y).abs() <= GEOM_TOL,
                "{name}: rapid {a:?} != {b:?}"
            );
        }
        assert_eq!(
            feed_heights(&got.moves),
            feed_heights(&want.moves),
            "{name}: pass levels"
        );
        let deepest = got.moves.iter().map(|m| m.z).fold(f64::INFINITY, f64::min);
        assert!(
            deepest >= -case.max_depth - GEOM_TOL,
            "{name}: below max_depth"
        );

        // checker verdict: the Python checker's findings on the Python toolpath
        assert_findings(name, &findings_of(&want, case, &lib), &case.findings);
        assert_findings(name, &findings_of(&got, case, &lib), &case.findings);
        println!(
            "{name:55} moves {:6}  lines {:5}  same moves within {exact:.1e}",
            got.moves.len(),
            lines.len()
        );
    }
}
