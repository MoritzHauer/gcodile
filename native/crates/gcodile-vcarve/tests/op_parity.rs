#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_vcarve::vcarve` and `vengrave` against the Python engine's `VCarve.generate` (without floor clearing) and
//! `VEngrave.generate`, from their specs, on every case of `tests/fixtures/carve.json` (`scripts/record_ops_fixtures.py`):
//! the golden ones, and synthetic ones for open lines, thin strokes, an empty carving, a floor too small to clear, the
//! V-engraving's region of shapes and grooves, and every refusal.
//!
//! The operation computes everything itself (slice 2b): the cap region, the V-engraving's region, the simplified
//! outline, the open-path and thin-stroke warnings and the widest place of a refused V-engraving. The fixture's GEOS
//! results are held against `gcodile-geom`'s on GEOS's region. The gates (`docs/architecture/target/
//! geometry-and-tolerances.md`, ADR 0016):
//! - a refusal: the same finding code and message;
//! - every toolpath: the same tool, rpm, label and generator findings (level, code, text; values within `GEOM_TOL`),
//!   and the checker's verdict: the Rust toolpath, posted (precision 3, arcs off) and checked by `gcodile-verify`,
//!   gives the Python checker's findings on the Python toolpath;
//! - every toolpath: the strict tier, as `carve_parity.rs`: every move within `GEOM_TOL` and the same G-code bytes,
//!   and the pass levels; the cap region `gcodile-geom` gives is GEOS's vertex for vertex (canonical order, within
//!   `GEOM_TOL`). The exception ADR 0016 allows for an offset vertex: the V-engravings whose outline is simplified
//!   on a region `gcodile-geom`'s union and groove offset give other vertices than GEOS's ([`REGION_DIFFERS`]),
//!   held to the strict tier on GEOS's region instead, and on their own region to the carved result: the same
//!   deepest z, the removed volume within 1 % and few cells off by more than ADR 0016's shape bound;
//! - on GEOS's region: the simplified outline GEOS's (canonical order, within `GEOM_TOL`), the thin-stroke warning
//!   Python's, the widest place within `GEOM_TOL`;
//! - the V-engraving's region (`vengrave_region`): GEOS's part and hole count, its area within 1e-6 mm², its
//!   Hausdorff distance within the bound of the groove's half width;
//! - the strokes `_thin` measures (`thin_missed`, through `opened`): GEOS's part and hole count, the area within
//!   1e-6 mm².

use gcodile_dialect::{Dialect, parse};
use gcodile_geom::{area, contains_point, distance_to_boundary, hausdorff_distance};
use gcodile_model::{
    Finding, LibraryData, Move, OperationSpec, PathSet, Point2, PostContext, Region, Stock,
    Toolpath, VCarveSpec, VProfile, parse_machine_toml, parse_materials_toml, parse_tools_toml,
};
use gcodile_post::post;
use gcodile_vcarve::{
    OpError, Widest, canonical, cap_region, simplify_outline, thin_missed, thin_strokes, vcarve,
    vengrave, vengrave_region, widest,
};
use gcodile_verify::heightmap::simulate;
use gcodile_verify::{CheckOptions, Heightmap, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/carve.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

/// `tests/test_goldens.py`'s `GEOM_TOL`: coordinates, feeds and finding values.
const GEOM_TOL: f64 = 1e-6;
/// The cases whose thin strokes (`thin_missed`) leave GEOS's: a groove exactly as wide as the flat tip, where the
/// inward offset by the tip's radius collapses the groove to a line and `gcodile-geom` keeps other slivers of it than
/// GEOS (an offset vertex is the first divergence; the region before it is GEOS's within 3e-13 mm²). Python refuses
/// this groove before it measures thin strokes. Held to a bound instead: at most [`THIN_SPECKS`] mm² apart.
const THIN_DIFFERS: [&str; 1] = ["vengrave-narrow-groove"];
/// mm²: how far the thin strokes of a [`THIN_DIFFERS`] case may lie apart in area.
const THIN_SPECKS: f64 = 0.01;
/// mm: the heightmap grid of the golden corpus's quality metrics (`tests/test_goldens.py`, `cell=0.05`).
const CELL: f64 = 0.05;
/// The physical gate of a [`REGION_DIFFERS`] case: its own toolpath and Python's, each cut into the stock on the
/// [`CELL`] grid by `gcodile-verify`, reach the same deepest z within this (mm; measured: equal) ...
const DEEPEST_TOL: f64 = 1e-5;
/// ... remove the same volume within this share (ADR 0016 has no volume rule; measured: at most 0.112 %,
/// groove-engrave) ...
const VOLUME_SHARE: f64 = 0.01;
/// ... and leave at most this share of the cells either cuts more than [`shape_bound`] of the cell's depth apart
/// (measured: at most 6.84 %, vengrave-mixed; the worst cell 0.094 mm).
const OFF_CELLS: f64 = 0.10;

/// The V-engravings whose simplified outline, and so whose toolpath, leaves Python's: the outline is built on the
/// V-engraving's region, a `gcodile-geom` union and groove offset that is GEOS's within ADR 0016's bound
/// ([`vengrave_regions_match_geos`]) but not vertex for vertex, and the simplification takes other points of other
/// vertices (an offset vertex is the first divergence: on GEOS's region, `simplify_outline` gives GEOS's outline,
/// [`simplified_outlines_match_geos`]). Held to the operation's own findings, and to the strict tier on GEOS's
/// region ([`on_geos_region`]) and, on their own region, to the carved result ([`DEEPEST_TOL`], [`VOLUME_SHARE`],
/// [`OFF_CELLS`]). `vengrave-zigzag-stepdown` left the list when `vengrave_region` took GEOS's ring start for lines
/// that cross (the simplification keeps a ring's first two points).
const REGION_DIFFERS: [&str; 4] = [
    "sign-vengrave: letters",
    "sign-vengrave: border",
    "groove-engrave",
    "vengrave-mixed",
];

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

fn golden_path(golden: &str, file: &str) -> String {
    format!(
        "{}/../../../tests/golden/{golden}/{file}",
        env!("CARGO_MANIFEST_DIR")
    )
}

/// The operation labelled `label` of golden case `golden`'s `input.json`.
fn golden_op(golden: &str, label: &str) -> OperationSpec {
    let path = golden_path(golden, "input.json");
    let text = std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    let doc: Value = serde_json::from_str(&text).expect("golden input JSON");
    let mut found = doc["operations"]
        .as_array()
        .expect("operations")
        .iter()
        .filter(|o| o["label"] == label);
    let op = found.next().expect("the golden operation").clone();
    assert!(found.next().is_none(), "{golden}: two operations {label}");
    serde_json::from_value(op).expect("OperationSpec")
}

/// The moves of the toolpath labelled `label` in golden case `golden`'s `toolpaths.json.gz`.
fn golden_moves(golden: &str, label: &str) -> Vec<Move> {
    let path = golden_path(golden, "toolpaths.json.gz");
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

fn num(v: &Value) -> f64 {
    v.as_f64().expect("number")
}

struct Expected {
    tool: String,
    rpm: u32,
    moves: Vec<Move>,
    op_findings: Vec<Finding>,
    findings: Vec<Finding>,
}

/// What Python computed with GEOS for the operation's region: the simplified outline, the thin-stroke warning and the
/// widest place of a refused V-engraving.
struct Recorded {
    simple: Region,
    simplified: bool,
    thin: Option<Finding>,
    widest: Option<Widest>,
}

struct Case {
    name: String,
    label: String,
    stock: Stock,
    op: OperationSpec,
    /// what the fixture holds of the operation's GEOS inputs, with the Python areas around them
    geos: Option<Recorded>,
    cap: Option<Region>,
    region: Option<Region>,
    missed: Option<(f64, usize, usize)>,
    max_depth: f64,
    reference_z: f64,
    expected: Result<Expected, (String, String)>,
}

fn region_of(v: &Value) -> Option<Region> {
    (!v.is_null()).then(|| serde_json::from_value(v.clone()).expect("Region"))
}

fn cases() -> Vec<Case> {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-vcarve-carve-fixture");
    doc["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .map(|c| {
            assert_eq!(c["machine_id"], "shapeoko-3-xxl");
            let label = c["label"].as_str().expect("label").to_owned();
            let op = match c["op_from"].as_str() {
                Some(golden) => golden_op(golden, &label),
                None => serde_json::from_value(c["op"].clone()).expect("OperationSpec"),
            };
            let geos = c.get("simple").map(|simple| Recorded {
                simple: serde_json::from_value(simple.clone()).expect("simple Region"),
                simplified: c["simplified"].as_bool().expect("simplified"),
                thin: serde_json::from_value(c["thin"].clone()).expect("thin finding"),
                widest: c["widest"].as_array().map(|w| Widest {
                    width: num(&w[0]),
                    x: num(&w[1]),
                    y: num(&w[2]),
                }),
            });
            let expected = match c.get("error") {
                Some(e) => Err((
                    e["code"].as_str().expect("code").to_owned(),
                    e["text"].as_str().expect("text").to_owned(),
                )),
                None => Ok(Expected {
                    tool: c["tool"].as_str().expect("tool").to_owned(),
                    rpm: u32::try_from(c["rpm"].as_u64().expect("rpm")).expect("rpm"),
                    moves: match c["golden"].as_str() {
                        Some(golden) => golden_moves(golden, &label),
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
                    },
                    op_findings: serde_json::from_value(c["op_findings"].clone())
                        .expect("op findings"),
                    findings: serde_json::from_value(c["findings"].clone()).expect("findings"),
                }),
            };
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                label,
                stock: serde_json::from_value(c["stock"].clone()).expect("Stock"),
                op,
                geos,
                cap: c.get("cap").and_then(region_of),
                region: c.get("region").and_then(region_of),
                missed: c.get("missed").and_then(|m| {
                    (!m.is_null()).then(|| {
                        (
                            num(&m["area"]),
                            m["parts"].as_u64().expect("parts") as usize,
                            m["holes"].as_u64().expect("holes") as usize,
                        )
                    })
                }),
                max_depth: c.get("max_depth").map_or(f64::NAN, num),
                reference_z: c.get("reference_z").map_or(f64::NAN, num),
                expected,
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

/// The largest distance between two regions' vertices in canonical order, `None` when their rings or point counts
/// differ.
fn same_vertices_within(a: &Region, b: &Region) -> Option<f64> {
    let (a, b) = (canonical(a), canonical(b));
    if a.polygons.len() != b.polygons.len() {
        return None;
    }
    let mut worst: f64 = 0.0;
    for (p, q) in a.polygons.iter().zip(&b.polygons) {
        if p.holes.len() != q.holes.len() {
            return None;
        }
        for (r, s) in core::iter::once(&p.outer)
            .chain(&p.holes)
            .zip(core::iter::once(&q.outer).chain(&q.holes))
        {
            if r.points.len() != s.points.len() {
                return None;
            }
            for (u, v) in r.points.iter().zip(&s.points) {
                worst = worst.max((u.x - v.x).abs().max((u.y - v.y).abs()));
            }
        }
    }
    Some(worst)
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

/// The toolpath alone in one file, as the golden corpus posts it: precision 3, arcs off.
fn posted(tp: &Toolpath, case: &Case, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: case.name.clone(),
        machine: lib.machine.clone(),
        stock: case.stock.clone(),
        tool: lib.tools[&tp.tool_id].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

fn findings_of(tp: &Toolpath, case: &Case, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let tool = lib.tools[&tp.tool_id].clone();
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

fn run(case: &Case, lib: &LibraryData) -> Result<Toolpath, OpError> {
    match &case.op {
        OperationSpec::Vcarve(spec) => vcarve(spec, &case.stock, lib),
        OperationSpec::Vengrave(spec) => vengrave(spec, &case.stock, lib),
        other => panic!("{}: not a V-carving: {other:?}", case.name),
    }
}

/// Whether GEOS's widest place `w` is as wide a place of `region` as the one `widest` gives: its centre inside a part,
/// `w.width / 2` from that part's boundary, within `GEOM_TOL`. Two places can tie: the two ends of a rectangle's
/// bisector segment in GEOS's exact inscribed circle of a convex quadrilateral (`vengrave-too-wide` has one), and
/// the last bit of `atan2`, `sin` and `cos` decides which comes first; that bit can differ with the C library (an FMA
/// variant chosen at run time, Rust's own libm on wasm32). `gcodile-geom` takes GEOS's first of equals and its
/// `tests/geos_ports.rs` holds it to GEOS's on glibc; here the other one passes too. The thin-stroke warning has no such
/// exposure: it names a stroke at its interior point and gives only the circle's width.
fn tie_partner(region: &Region, w: Widest) -> bool {
    let c = Point2::new(w.x, w.y);
    region.polygons.iter().any(|p| {
        contains_point(p, c) && (2.0 * distance_to_boundary(p, c) - w.width).abs() <= GEOM_TOL
    })
}

/// Python's refusal `text` with its widest place `w` replaced by the tie partner `widest` gives on the operation's
/// own region ([`tie_partner`]); Python's text when that is no partner.
fn partner_text(case: &Case, text: &str, w: Widest) -> String {
    let OperationSpec::Vengrave(spec) = &case.op else {
        return text.to_owned();
    };
    let region = vengrave_region(spec).expect("region");
    match widest(&region) {
        Some(got) if (got.width - w.width).abs() <= GEOM_TOL && tie_partner(&region, w) => text
            .replace(
                &format!(" near X{:.1} Y{:.1};", w.x, w.y),
                &format!(" near X{:.1} Y{:.1};", got.x, got.y),
            ),
        _ => text.to_owned(),
    }
}

/// The V-engraving of a [`REGION_DIFFERS`] case carved on GEOS's region (the fixture's `region`), as
/// `VEngrave.generate` does: `VCarve(region, tool, depth, 0, stepdown, feed, plunge, rpm, label, clear_floor=False)`.
fn on_geos_region(case: &Case, lib: &LibraryData) -> Toolpath {
    let OperationSpec::Vengrave(spec) = &case.op else {
        panic!("{}: not a V-engraving", case.name)
    };
    let carving = VCarveSpec {
        region: case.region.clone().expect("GEOS's region"),
        open_lines: PathSet { lines: vec![] },
        tool: spec.tool.clone(),
        max_depth: case.max_depth,
        reference_z: 0.0,
        stepdown: spec.stepdown,
        feed: spec.feed,
        plunge: spec.plunge,
        rpm: spec.rpm,
        label: spec.label.clone(),
        clearing: vec![],
        ridge: 0.05, // vcarve.py:RIDGE
        clear_floor: false,
    };
    vcarve(&carving, &case.stock, lib).unwrap_or_else(|e| panic!("{}: {e:?}", case.name))
}

/// The heightmap of the toolpath posted alone (precision 3, arcs off) and cut into the case's stock.
fn carved(tp: &Toolpath, case: &Case, lib: &LibraryData) -> Heightmap {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let prog = parse(&posted(tp, case, lib), false, &dialect);
    simulate(&prog, &case.stock, &lib.tools[&tp.tool_id], CELL).expect("simulated")
}

/// How far two heightmaps on one grid lie apart: the deepest z of each, the removed volume of each (mm³), and the
/// cells either cuts with the cells of those whose |dz| exceeds [`shape_bound`] of the cell's depth.
struct Carved {
    deepest: (f64, f64),
    removed: (f64, f64),
    cut: usize,
    off: usize,
    worst: f64,
}

fn compare(got: &Heightmap, want: &Heightmap, blank: &Heightmap) -> Carved {
    assert_eq!(
        (got.nx, got.ny, got.extent),
        (want.nx, want.ny, want.extent)
    );
    let min = |h: &Heightmap| {
        h.heights
            .iter()
            .zip(&blank.heights)
            .filter(|(_, b)| **b == 0.0)
            .fold(f64::INFINITY, |m, (z, _)| m.min(*z))
    };
    let removed = |h: &Heightmap| {
        h.heights
            .iter()
            .zip(&blank.heights)
            .map(|(z, b)| b - z)
            .sum::<f64>()
            * CELL
            * CELL
    };
    let (mut cut, mut off, mut worst) = (0, 0, 0.0_f64);
    for ((g, w), b) in got.heights.iter().zip(&want.heights).zip(&blank.heights) {
        if g < b || w < b {
            cut += 1;
            let dz = (g - w).abs();
            worst = worst.max(dz);
            if dz > shape_bound(g.min(*w)) {
                off += 1;
            }
        }
    }
    Carved {
        deepest: (min(got), min(want)),
        removed: (removed(got), removed(want)),
        cut,
        off,
        worst,
    }
}

fn profile_of(case: &Case, lib: &LibraryData) -> VProfile {
    let tool = match &case.op {
        OperationSpec::Vcarve(s) => &s.tool,
        OperationSpec::Vengrave(s) => &s.tool,
        _ => unreachable!(),
    };
    VProfile::from_tool(&lib.tools[tool]).expect("V-bit")
}

#[test]
fn operations_match_the_python_engine() {
    let lib = library();
    let cases = cases();
    assert_eq!(cases.len(), 31);
    let mut strict = 0;
    for case in &cases {
        let name = case.name.as_str();
        let got = run(case, &lib);
        let want = match &case.expected {
            Err((code, text)) => {
                let (got_code, got_text) = match got {
                    Err(OpError::Input { code, message }) => (code, message),
                    Err(OpError::UnknownName(message)) => ("INPUT".to_owned(), message),
                    other => panic!("{name}: {other:?}, Python refuses with {text}"),
                };
                let want_text = match &case.geos {
                    Some(Recorded {
                        widest: Some(w), ..
                    }) if got_text != *text => partner_text(case, text, *w),
                    _ => text.clone(),
                };
                assert_eq!((&got_code, &got_text), (code, &want_text), "{name}");
                println!("{name:55} refused: {code}");
                continue;
            }
            Ok(want) => want,
        };
        let got = got.unwrap_or_else(|e| panic!("{name}: {e:?}"));
        assert_eq!(
            (&got.tool_id, got.rpm, &got.label),
            (&want.tool, want.rpm, &case.label),
            "{name}"
        );
        assert_findings(name, &got.findings, &want.op_findings);
        let want_tp = Toolpath {
            tool_id: want.tool.clone(),
            rpm: want.rpm,
            moves: want.moves.clone(),
            label: case.label.clone(),
            findings: Vec::new(),
        };

        // the cap region gcodile-geom gives, against GEOS's
        let profile = profile_of(case, &lib);
        let region = match &case.op {
            OperationSpec::Vcarve(s) => s.region.clone(),
            OperationSpec::Vengrave(s) => vengrave_region(s).expect("region"),
            _ => unreachable!(),
        };
        let py_cap = case.cap.as_ref().expect("cap");
        let cap = cap_region(&region, &profile, case.max_depth, case.reference_z).expect("cap");
        let cap_off = same_vertices_within(&cap, py_cap);
        assert!(
            cap_off.is_some_and(|d| d <= GEOM_TOL),
            "{name}: the cap leaves GEOS's ({cap_off:?})"
        );

        // the strict tier; a REGION_DIFFERS case on GEOS's region, carved as `VEngrave.generate` carves it
        let got = if REGION_DIFFERS.contains(&name) {
            assert!(
                same_moves_within(&got.moves, &want.moves).is_none_or(|d| d > GEOM_TOL),
                "{name}: Python's moves now; take the case off REGION_DIFFERS"
            );
            let blank = gcodile_verify::heightmap::blank(
                &case.stock,
                CELL,
                lib.tools[&got.tool_id].diameter + 2.0,
            )
            .expect("blank");
            let c = compare(
                &carved(&got, case, &lib),
                &carved(&want_tp, case, &lib),
                &blank,
            );
            let share = c.off as f64 / c.cut as f64;
            let volume = (c.removed.0 - c.removed.1).abs() / c.removed.1;
            assert!(
                (c.deepest.0 - c.deepest.1).abs() <= DEEPEST_TOL,
                "{name}: deepest z {} mm, Python {} mm",
                c.deepest.0,
                c.deepest.1
            );
            assert!(
                volume <= VOLUME_SHARE,
                "{name}: removes {} mm3, Python {} mm3",
                c.removed.0,
                c.removed.1
            );
            assert!(
                share <= OFF_CELLS,
                "{name}: {} of {} cut cells off Python's by more than the shape bound",
                c.off,
                c.cut
            );
            println!(
                "{name:55} carved: volume {:.3} % off, {:.2} % of {} cells off, worst {:.3} mm",
                100.0 * volume,
                100.0 * share,
                c.cut,
                c.worst
            );
            on_geos_region(case, &lib)
        } else {
            got
        };
        let exact = same_moves_within(&got.moves, &want.moves).unwrap_or_else(|| {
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
            posted(&got, case, &lib) == posted(&want_tp, case, &lib),
            "{name}: posted G-code differs"
        );
        assert_eq!(
            feed_heights(&got.moves),
            feed_heights(&want.moves),
            "{name}: pass levels"
        );
        strict += 1;
        assert_findings(name, &findings_of(&got, case, &lib), &want.findings);
        println!(
            "{name:55} moves {:6}  same moves within {exact:.1e}  cap within {:.1e}",
            got.moves.len(),
            cap_off.unwrap_or(0.0)
        );
    }
    assert_eq!(strict, cases.iter().filter(|c| c.expected.is_ok()).count());
}

#[test]
fn vengrave_regions_match_geos() {
    for case in cases() {
        let (OperationSpec::Vengrave(spec), Some(py)) = (&case.op, &case.region) else {
            continue;
        };
        let got = vengrave_region(spec).expect("region");
        let counts = |r: &Region| {
            (
                r.polygons.len(),
                r.polygons.iter().map(|p| p.holes.len()).sum::<usize>(),
            )
        };
        assert_eq!(counts(&got), counts(py), "{}: parts and holes", case.name);
        let da = (area(&got) - area(py)).abs();
        let h = hausdorff_distance(&got, py);
        let bound = shape_bound(spec.width.unwrap_or(0.0) / 2.0);
        println!(
            "{:55} area off {da:.1e} mm², Hausdorff {h:.1e} mm",
            case.name
        );
        assert!(
            da <= 1e-6,
            "{}: area {} != {}",
            case.name,
            area(&got),
            area(py)
        );
        assert!(h <= bound, "{}: Hausdorff {h:e}", case.name);
    }
}

#[test]
fn thin_strokes_match_geos() {
    let lib = library();
    let mut seen = 0;
    for case in cases() {
        let Some((py_area, parts, holes)) = case.missed else {
            continue;
        };
        let profile = profile_of(&case, &lib);
        let region = match &case.op {
            OperationSpec::Vcarve(s) => s.region.clone(),
            OperationSpec::Vengrave(s) => vengrave_region(s).expect("region"),
            _ => unreachable!(),
        };
        let got = thin_missed(&region, &profile, case.reference_z)
            .expect("missed")
            .expect("the tip enters with a width");
        let got_holes: usize = got.polygons.iter().map(|p| p.holes.len()).sum();
        println!(
            "{:55} strokes {:4} / {parts:4}  area {:.6} / {py_area:.6}",
            case.name,
            got.polygons.len(),
            area(&got)
        );
        let same = (got.polygons.len(), got_holes) == (parts, holes)
            && (area(&got) - py_area).abs() <= 1e-6;
        if THIN_DIFFERS.contains(&case.name.as_str()) {
            assert!(
                !same,
                "{}: GEOS's strokes now; take the case off THIN_DIFFERS",
                case.name
            );
            assert!(
                (area(&got) - py_area).abs() <= THIN_SPECKS,
                "{}: area",
                case.name
            );
        } else {
            assert_eq!(
                (got.polygons.len(), got_holes),
                (parts, holes),
                "{}",
                case.name
            );
            assert!((area(&got) - py_area).abs() <= 1e-6, "{}: area", case.name);
        }
        seen += 1;
    }
    assert!(seen > 0);
}

/// On GEOS's region (the operation's own for a V-carving, the fixture's for a V-engraving), what Python computes with
/// GEOS comes out of `gcodile-geom`'s ports as GEOS gives it: the simplified outline (canonical order, within
/// `GEOM_TOL`: its shrink and cut are `gcodile-geom` offsets and booleans), the thin-stroke warning and the widest
/// place of a refused V-engraving.
#[test]
fn simplified_outlines_match_geos() {
    let lib = library();
    let mut seen = 0;
    for case in cases() {
        let Some(rec) = &case.geos else { continue };
        let region = match (&case.op, &case.region) {
            (OperationSpec::Vcarve(s), _) => s.region.clone(),
            (OperationSpec::Vengrave(_), Some(py)) => py.clone(),
            _ => panic!("{}: a V-engraving without its region", case.name),
        };
        let (got, simplified) = simplify_outline(&region, None).expect("outline");
        assert_eq!(simplified, rec.simplified, "{}: simplified", case.name);
        if !simplified {
            assert!(
                got == region,
                "{}: the region comes back as it is",
                case.name
            );
        }
        let off = same_vertices_within(&got, &rec.simple);
        println!(
            "{:55} simplified {simplified:5}  vertices within {off:?}",
            case.name
        );
        assert!(
            off.is_some_and(|d| d <= GEOM_TOL),
            "{}: the outline leaves GEOS's ({off:?})",
            case.name
        );

        let label = match &case.op {
            OperationSpec::Vcarve(s) => &s.label,
            OperationSpec::Vengrave(s) => &s.label,
            _ => unreachable!(),
        };
        let thin = thin_strokes(&region, &profile_of(&case, &lib), case.reference_z, label)
            .expect("thin strokes");
        assert_findings(&case.name, thin.as_slice(), rec.thin.as_slice());
        if let Some(w) = rec.widest {
            let got = widest(&region).expect("a widest place");
            assert!(
                (got.width - w.width).abs() <= GEOM_TOL
                    && ((got.x - w.x).abs() <= GEOM_TOL && (got.y - w.y).abs() <= GEOM_TOL
                        || tie_partner(&region, w)),
                "{}: widest {got:?} != {w:?}",
                case.name
            );
        }
        seen += 1;
    }
    assert!(seen > 0);
}
