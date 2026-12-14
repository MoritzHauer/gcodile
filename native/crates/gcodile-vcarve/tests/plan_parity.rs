#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_vcarve::plan` (V-carving with floor clearing) against the Python engine's `VCarve.plan` on the golden
//! cases `b2-vcarve-clear` and `star-clear` (their `input.json`, `toolpaths.json.gz` and `findings.json`).
//!
//! The strict tier of `op_parity.rs` (every move within `GEOM_TOL`, the same posted bytes) is not reached by any of
//! the four toolpaths: the end mill's cutting shape and the V-bit's inside-corner rings are `gcodile-geom` offsets,
//! which differ from GEOS's by up to a few 1e-4 mm in a vertex (ADR 0016), so every one is a pinned, named
//! exception ([`GEOMETRY_DIFFERS`]). An exception is held to
//! - the same tool, rpm, label and generator findings, and Python's setup-sheet notes word for word (they name the
//!   uncut and the unreachable floor in mm², to 2 decimals);
//! - the carved result, through `gcodile-verify`'s heightmap on the golden corpus's 0.05 mm grid: the same deepest z
//!   within [`DEEPEST_TOL`], the removed volume within [`VOLUME_SHARE`], at most [`OFF_CELLS`] of the cut cells off
//!   by more than ADR 0016's bound max(0.02, 0.002 d);
//! - the checker's verdict on the posted toolpath: the golden findings, values within [`CHECK_VALUE`];
//! - a floor: the V-bit's moves agree with Python's strictly (within `GEOM_TOL`, rapid for rapid) up to at least
//!   [`PREFIX_SHARE`] of the path (measured: walls, cap contour and rows to the inside-corner rings).
//!
//! The test fails when an exception's toolpath matches Python's strictly: take it off the list then.

use gcodile_dialect::{Dialect, parse};
use gcodile_model::{
    Finding, LibraryData, Move, OperationSpec, PostContext, Stock, Toolpath, parse_machine_toml,
    parse_materials_toml, parse_tools_toml,
};
use gcodile_post::post;
use gcodile_vcarve::plan;
use gcodile_verify::heightmap::{blank, simulate};
use gcodile_verify::{CheckOptions, Heightmap, check};
use serde_json::Value;

const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

const GEOM_TOL: f64 = 1e-6;
/// mm: the heightmap grid of the golden corpus's quality metrics.
const CELL: f64 = 0.05;
/// mm: deepest z of the exception and of Python's (measured: equal).
const DEEPEST_TOL: f64 = 1e-5;
/// Share of the removed volume (measured: at most 0.002 %).
const VOLUME_SHARE: f64 = 0.01;
/// Share of the cut cells beyond the shape bound (measured: at most 0.1 %).
const OFF_CELLS: f64 = 0.10;
/// The checker's values (`minutes`, extents) on an exception, ADR 0015's 0.001.
const CHECK_VALUE: f64 = 1e-3;
/// The run time estimate of an exception within this share of Python's (rows in another order: another travel).
const RUNTIME_SHARE: f64 = 0.01;
/// The one checker finding that is not Python's, pinned: (case, label, Rust's value, Python's value) of the deepest
/// V-bit cut per pass. Python's is `check.info.vbit_cut_depth` (star-clear 0.5117 mm, b2-vcarve-clear 0.5077 mm), Rust's passes the limit
/// (`stepdown + ENGAGE_TOL` = 0.52 mm) with 0.5212 and 0.5437 mm and is `check.cut.too_deep`.
const CHECK_FLIPS: [(&str, &str, f64, f64); 2] = [
    ("star-clear", "V carving", 0.521_190_1, 0.511_651_7),
    ("b2-vcarve-clear", "V carving", 0.543_680_7, 0.507_674_6),
];
/// The V-bit's strictly matching prefix, at least this share of its moves.
const PREFIX_SHARE: f64 = 0.5;

/// The golden toolpaths that leave Python's by a geometry-backend difference, as (case, label).
const GEOMETRY_DIFFERS: [(&str, &str); 4] = [
    ("star-clear", "V carving: floor clearing"),
    ("star-clear", "V carving"),
    ("b2-vcarve-clear", "V carving: floor clearing"),
    ("b2-vcarve-clear", "V carving"),
];

fn library() -> LibraryData {
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO).expect("machine");
    let (tools, _) = parse_tools_toml(MILL_TOOLS).expect("tools");
    let (materials, _) = parse_materials_toml(MATERIALS).expect("materials");
    LibraryData {
        machine,
        tools,
        materials,
    }
}

fn golden(case: &str) -> (Stock, gcodile_model::VCarveSpec, Vec<Toolpath>, Vec<String>) {
    let dir = format!(
        "{}/../../../tests/golden/{case}",
        env!("CARGO_MANIFEST_DIR")
    );
    let input: Value =
        serde_json::from_str(&std::fs::read_to_string(format!("{dir}/input.json")).unwrap())
            .unwrap();
    let stock: Stock = serde_json::from_value(input["stock"].clone()).unwrap();
    let op: OperationSpec = serde_json::from_value(input["operations"][0].clone()).unwrap();
    let OperationSpec::Vcarve(spec) = op else {
        panic!("not a vcarve")
    };
    let file = std::fs::File::open(format!("{dir}/toolpaths.json.gz")).unwrap();
    let doc: Value = serde_json::from_reader(flate2::read::GzDecoder::new(file)).unwrap();
    let tps: Vec<Toolpath> = doc["files"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|f| f["toolpaths"].as_array().unwrap().clone())
        .map(|t| serde_json::from_value(t).unwrap())
        .collect();
    let notes = doc["notes"]
        .as_array()
        .unwrap()
        .iter()
        .map(|n| n.as_str().unwrap().to_owned())
        .collect();
    (stock, spec, tps, notes)
}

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

fn posted(tp: &Toolpath, stock: &Stock, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: "t".to_owned(),
        machine: lib.machine.clone(),
        stock: stock.clone(),
        tool: lib.tools[&tp.tool_id].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

fn carved(tp: &Toolpath, stock: &Stock, lib: &LibraryData) -> Heightmap {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let prog = parse(&posted(tp, stock, lib), false, &dialect);
    simulate(&prog, stock, &lib.tools[&tp.tool_id], CELL).expect("simulated")
}

fn findings_of(tp: &Toolpath, stock: &Stock, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let tool = lib.tools[&tp.tool_id].clone();
    let prog = parse(&posted(tp, stock, lib), false, &dialect);
    let preset = tool.presets.get(stock.resolve_preset(&lib.materials));
    let opts = CheckOptions {
        tool: Some(&tool),
        preset,
        strict_inlay: false,
        before: &[],
        faced: 0.0,
        rpm: Some(i64::from(tp.rpm)),
    };
    check(&prog, &lib.machine, stock, &dialect, &opts).expect("checked")
}

/// The golden checker findings of the file cut with `tool_id`.
fn golden_findings(case: &str, tool_id: &str) -> Vec<Finding> {
    let dir = format!(
        "{}/../../../tests/golden/{case}",
        env!("CARGO_MANIFEST_DIR")
    );
    let doc: Value = serde_json::from_str(
        &std::fs::read_to_string(format!("{dir}/findings.json")).expect("findings"),
    )
    .expect("findings JSON");
    let file = doc["files"]
        .as_object()
        .expect("files")
        .values()
        .find(|f| f["tool_id"] == tool_id)
        .expect("the tool's file");
    serde_json::from_value(file["findings"].clone()).expect("findings")
}

/// Leading moves that agree with `want` within `GEOM_TOL`, rapid for rapid.
fn strict_prefix(got: &[Move], want: &[Move]) -> usize {
    got.iter()
        .zip(want)
        .take_while(|(m, n)| {
            m.feed.is_some() == n.feed.is_some()
                && (m.x - n.x)
                    .abs()
                    .max((m.y - n.y).abs())
                    .max((m.z - n.z).abs())
                    <= GEOM_TOL
        })
        .count()
}

#[test]
fn floor_clearing_matches_the_python_engine() {
    let lib = library();
    for case in ["star-clear", "b2-vcarve-clear"] {
        let (stock, spec, want, notes) = golden(case);
        let got = plan(&spec, &stock, &lib).expect("plan");
        assert_eq!(got.notes, notes, "{case}: notes");
        assert_eq!(got.toolpaths.len(), want.len(), "{case}: toolpaths");
        for (g, w) in got.toolpaths.iter().zip(&want) {
            let name = format!("{case}: {}", w.label);
            assert_eq!(
                (&g.tool_id, g.rpm, &g.label),
                (&w.tool_id, w.rpm, &w.label),
                "{name}"
            );
            assert_eq!(g.findings, w.findings, "{name}: generator findings");
            let strict = same_moves_within(&g.moves, &w.moves).is_some_and(|d| d <= GEOM_TOL);
            assert_eq!(
                strict,
                !GEOMETRY_DIFFERS.contains(&(case, w.label.as_str())),
                "{name}: strict {strict}; fix GEOMETRY_DIFFERS"
            );
            if strict {
                assert_eq!(
                    posted(g, &stock, &lib),
                    posted(w, &stock, &lib),
                    "{name}: bytes"
                );
            }
            let prefix = strict_prefix(&g.moves, &w.moves);
            if w.label == "V carving" {
                assert!(
                    prefix as f64 >= PREFIX_SHARE * w.moves.len() as f64,
                    "{name}: only {prefix} of {} moves match",
                    w.moves.len()
                );
            }
            let b = blank(&stock, CELL, lib.tools[&g.tool_id].diameter + 2.0).expect("blank");
            let (hg, hw) = (carved(g, &stock, &lib), carved(w, &stock, &lib));
            let min = |h: &Heightmap| {
                h.heights
                    .iter()
                    .zip(&b.heights)
                    .filter(|(_, c)| **c == 0.0)
                    .fold(f64::INFINITY, |m, (z, _)| m.min(*z))
            };
            let (mut cut, mut off, mut worst) = (0_usize, 0_usize, 0.0_f64);
            let (mut vg, mut vw) = (0.0, 0.0);
            for ((a, c), bb) in hg.heights.iter().zip(&hw.heights).zip(&b.heights) {
                vg += bb - a;
                vw += bb - c;
                if a < bb || c < bb {
                    cut += 1;
                    let dz = (a - c).abs();
                    worst = worst.max(dz);
                    if dz > 0.02_f64.max(0.002 * a.min(*c).abs()) {
                        off += 1;
                    }
                }
            }
            let volume = (vg - vw).abs() / vw;
            println!(
                "{name:45} moves {:6} / {:6}  strict prefix {prefix:6}  volume {:.4} %  cells off {off} of {cut}  worst {worst:.3} mm",
                g.moves.len(),
                w.moves.len(),
                100.0 * volume
            );
            assert!(
                (min(&hg) - min(&hw)).abs() <= DEEPEST_TOL,
                "{name}: deepest z"
            );
            assert!(volume <= VOLUME_SHARE, "{name}: volume {volume}");
            assert!(
                off as f64 <= OFF_CELLS * cut as f64,
                "{name}: {off} of {cut} cells off"
            );
            let (fg, fw) = (
                findings_of(g, &stock, &lib),
                golden_findings(case, &w.tool_id),
            );
            assert_eq!(fg.len(), fw.len(), "{name}: findings {fg:?} != {fw:?}");
            let flip = CHECK_FLIPS
                .iter()
                .find(|f| (f.0, f.1) == (case, w.label.as_str()));
            for (x, y) in fg.iter().zip(&fw) {
                if let Some(&(_, _, rust, python)) = flip
                    && y.code == "check.info.vbit_cut_depth"
                {
                    assert_eq!(
                        x.code, "check.cut.too_deep",
                        "{name}: the flip is gone; take it off CHECK_FLIPS"
                    );
                    let (p, q) = (x.value.expect("value"), y.value.expect("value"));
                    assert!(
                        (p - rust).abs() <= 1e-4 && (q - python).abs() <= 1e-4,
                        "{name}: {p} / {q}"
                    );
                    println!("{name:45} checker: {p:.4} mm per pass (over 0.52), Python {q:.4} mm");
                    continue;
                }
                if y.code == "check.info.runtime" {
                    // another row order is another travel: the estimate within RUNTIME_SHARE
                    let minutes = |f: &Finding| -> f64 {
                        f.text
                            .strip_prefix("Estimated run time ")
                            .and_then(|t| t.split(' ').next())
                            .and_then(|t| t.parse().ok())
                            .expect("minutes")
                    };
                    let (p, q) = (minutes(x), minutes(y));
                    assert_eq!((x.level, &x.code), (y.level, &y.code), "{name}");
                    assert!(
                        (p - q).abs() <= RUNTIME_SHARE * q,
                        "{name}: {p} min, Python {q} min"
                    );
                    continue;
                }
                assert_eq!(
                    (x.level, &x.code, &x.text),
                    (y.level, &y.code, &y.text),
                    "{name}"
                );
                match (x.value, y.value) {
                    (None, None) => {}
                    (Some(p), Some(q)) => assert!(
                        (p - q).abs() <= CHECK_VALUE,
                        "{name}: {} {p} != {q}",
                        x.code
                    ),
                    _ => panic!("{name}: {} value", x.code),
                }
            }
        }
    }
}
