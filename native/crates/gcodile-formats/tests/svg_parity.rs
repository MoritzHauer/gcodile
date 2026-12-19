#![allow(clippy::disallowed_types, clippy::disallowed_methods)] // a host-only test reads the recorded fixture
//! `gcodile-formats` against the Python reader (`gcodile/formats/svg.py`, `gcodile/drawing.py`), on the cases
//! `scripts/record_formats_fixtures.py` records into `tests/fixtures/formats.json`: every SVG of `tests/fixtures/`,
//! some motif icons, and synthetic documents (units, viewBox forms, every path command, arcs, rects, circles,
//! transforms, styles, colours, unsupported elements and bad input). The same subpaths (points within 1e-9 mm,
//! closed flags, element names), fills, lines, white fills, texts, and the same findings, line for line.
//!
//! The fixture needs Python, which cannot run on every host: while `formats.json` is absent the test says so and
//! passes without comparing (record it with `scripts/record_formats_fixtures.py` and commit it).
//! The text of an XML syntax error is the parser's own, so only its prefix is compared.

use std::cell::RefCell;
use std::path::PathBuf;

use gcodile_formats::{SubPath, SvgFile, read_frame, read_svg};
use serde_json::Value;

const TOL: f64 = 1e-9;

fn fixture() -> Option<Value> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/formats.json");
    let Ok(text) = std::fs::read_to_string(&path) else {
        eprintln!(
            "SKIPPED: {} is absent. Record the Python reference with `python scripts/record_formats_fixtures.py` \
             (needs the dev venv) and commit it; until then the Rust reader is not held to Python's output.",
            path.display()
        );
        return None;
    };
    let doc: Value = serde_json::from_str(&text).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-formats-fixture");
    Some(doc)
}

fn f(v: &Value) -> f64 {
    v.as_f64().expect("number")
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .expect("array")
        .iter()
        .map(|s| s.as_str().expect("string").to_owned())
        .collect()
}

thread_local! {
    static MISMATCHES: RefCell<Vec<String>> = const { RefCell::new(Vec::new()) };
}

/// Records a numeric mismatch instead of stopping, so one run lists every difference.
fn near(got: f64, want: f64, what: &str) {
    if (got - want).abs() > TOL {
        MISMATCHES.with(|m| {
            m.borrow_mut()
                .push(format!("{what}: {got} differs from Python's {want}"));
        });
    }
}

/// Runs `check` on every case; a structural assert failing stops that case only. Reports all mismatches together.
fn run_cases(cases: &[Value], mut one: impl FnMut(&Value)) {
    let mut failures = Vec::new();
    for case in cases {
        let name = case["name"].as_str().unwrap().to_owned();
        MISMATCHES.with(|m| m.borrow_mut().clear());
        if let Err(e) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| one(case))) {
            let msg = e
                .downcast_ref::<String>()
                .cloned()
                .or_else(|| e.downcast_ref::<&str>().map(|s| (*s).to_owned()))
                .unwrap_or_default();
            failures.push(format!("{name}: {msg}"));
        }
        MISMATCHES.with(|m| {
            let m = m.borrow();
            failures.extend(m.iter().take(3).map(|x| format!("{name}: {x}")));
            if m.len() > 3 {
                failures.push(format!("{name}: ... and {} more mismatches", m.len() - 3));
            }
        });
    }
    assert!(
        failures.is_empty(),
        "{} mismatches:\n{}",
        failures.len(),
        failures.join("\n")
    );
}

fn check_subpath(got: &SubPath, want: &Value, what: &str) {
    let pts = want["points"].as_array().expect("points");
    assert_eq!(got.points.len(), pts.len(), "{what}: point count");
    for (i, (g, w)) in got.points.iter().zip(pts).enumerate() {
        near(g.x, f(&w[0]), &format!("{what} point {i} x"));
        near(g.y, f(&w[1]), &format!("{what} point {i} y"));
    }
    assert_eq!(
        got.closed,
        want["closed"].as_bool().unwrap(),
        "{what}: closed"
    );
    assert_eq!(
        got.element,
        want["where"].as_str().unwrap(),
        "{what}: element"
    );
}

fn check_subpaths(got: &[SubPath], want: &Value, what: &str) {
    let want = want.as_array().expect("subpaths");
    assert_eq!(got.len(), want.len(), "{what}: subpath count");
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        check_subpath(g, w, &format!("{what}[{i}]"));
    }
}

fn check(got: &SvgFile, want: &Value, name: &str) {
    near(got.width, f(&want["width"]), &format!("{name}: width"));
    near(got.height, f(&want["height"]), &format!("{name}: height"));
    assert_eq!(
        got.cut_color,
        want["cut_color"].as_str().unwrap(),
        "{name}: cut colour"
    );
    check_subpaths(&got.cuts, &want["cuts"], &format!("{name}: cuts"));

    let fills = want["fills"].as_array().unwrap();
    assert_eq!(got.fills.len(), fills.len(), "{name}: fill count");
    for (i, (g, w)) in got.fills.iter().zip(fills).enumerate() {
        assert_eq!(
            g.color,
            w["color"].as_str().unwrap(),
            "{name}: fill {i} colour"
        );
        check_subpaths(&g.subpaths, &w["subpaths"], &format!("{name}: fill {i}"));
    }
    let lines = want["lines"].as_array().unwrap();
    assert_eq!(got.lines.len(), lines.len(), "{name}: line count");
    for (i, (g, w)) in got.lines.iter().zip(lines).enumerate() {
        assert_eq!(
            g.color,
            w["color"].as_str().unwrap(),
            "{name}: line {i} colour"
        );
        near(g.width, f(&w["width"]), &format!("{name}: line {i} width"));
        check_subpath(&g.path, &w["path"], &format!("{name}: line {i}"));
    }
    let knockouts = want["knockouts"].as_array().unwrap();
    assert_eq!(
        got.knockouts.len(),
        knockouts.len(),
        "{name}: knockout count"
    );
    for (i, (g, w)) in got.knockouts.iter().zip(knockouts).enumerate() {
        assert_eq!(
            g.fills_before as u64,
            w["fills_before"].as_u64().unwrap(),
            "{name}: knockout {i}"
        );
        check_subpaths(
            &g.subpaths,
            &w["subpaths"],
            &format!("{name}: knockout {i}"),
        );
    }
    assert_eq!(
        got.white as u64,
        want["white"].as_u64().unwrap(),
        "{name}: white"
    );
    let texts = want["texts"].as_array().unwrap();
    assert_eq!(got.texts.len(), texts.len(), "{name}: text count");
    for (g, w) in got.texts.iter().zip(texts) {
        near(g.size, f(&w["size"]), &format!("{name}: text size"));
        near(g.x, f(&w["x"]), &format!("{name}: text x"));
        near(g.y, f(&w["y"]), &format!("{name}: text y"));
    }

    assert_eq!(got.warnings, strings(&want["warnings"]), "{name}: warnings");
    assert_eq!(got.notes, strings(&want["notes"]), "{name}: notes");
    let problems = strings(&want["problems"]);
    if name == "invalid-xml" {
        assert!(
            got.problems[0].starts_with("invalid SVG/XML: "),
            "{name}: problems"
        );
        assert!(problems[0].starts_with("invalid SVG/XML: "));
        assert_eq!(got.problems.len(), 1);
    } else {
        assert_eq!(got.problems, problems, "{name}: problems");
    }
}

#[test]
fn svg_matches_python() {
    let Some(doc) = fixture() else { return };
    let cases = doc["svg"].as_array().expect("svg cases");
    assert!(cases.len() > 40, "{} cases", cases.len());
    run_cases(cases, |case| {
        let name = case["name"].as_str().unwrap();
        let got = read_svg(
            case["text"].as_str().unwrap(),
            case["cut_color"].as_str().unwrap(),
        );
        check(&got, &case["expected"], name);
    });
}

#[test]
fn frame_matches_python() {
    let Some(doc) = fixture() else { return };
    let cases = doc["frame"].as_array().expect("frame cases");
    assert!(!cases.is_empty());
    run_cases(cases, |case| {
        let name = case["name"].as_str().unwrap();
        let frame = read_frame(case["text"].as_str().unwrap()).expect(name);
        // Python's `origin` answers the fallback when the file names none
        let fallback = &case["fallback"];
        let got = frame.origin.unwrap_or([f(&fallback[0]), f(&fallback[1])]);
        let want = &case["origin"];
        near(got[0], f(&want[0]), &format!("{name}: origin x"));
        near(got[1], f(&want[1]), &format!("{name}: origin y"));
    });
}

/// Needs no recording: the repo's own SVG fixtures and motif icons read without a problem and with shapes in them.
#[test]
fn repo_svgs_read_without_problems() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let mut seen = 0;
    for dir in ["tests/fixtures", "gcodile/data/tools/icons"] {
        let mut stack = vec![root.join(dir)];
        while let Some(d) = stack.pop() {
            for entry in std::fs::read_dir(&d)
                .expect("dir")
                .map(|e| e.expect("entry").path())
            {
                if entry.is_dir() {
                    stack.push(entry);
                } else if entry.extension().is_some_and(|e| e == "svg") {
                    let bytes = std::fs::read(&entry).expect("svg");
                    let f = gcodile_formats::read_svg_bytes(&bytes, "#ff0000");
                    assert!(
                        f.problems.is_empty(),
                        "{}: {:?}",
                        entry.display(),
                        f.problems
                    );
                    assert!(f.width > 0.0 && f.height > 0.0, "{}", entry.display());
                    let shapes = f.cuts.len() + f.fills.len() + f.lines.len() + f.knockouts.len();
                    assert!(
                        shapes > 0 || !f.texts.is_empty(),
                        "{} has no shapes",
                        entry.display()
                    );
                    seen += 1;
                }
            }
        }
    }
    assert!(seen > 50, "{seen} files");
}
