#![allow(clippy::float_cmp)]
//! `gcodile-plan` against the Python engine, on the cases `scripts/record_plan_fixtures.py` recorded in
//! `tests/fixtures/plan.json`:
//! - `builds`: whole `build_job` runs (the eight plain milling jobs of the golden corpus, one of them with no file,
//!   `notch-inlay-nc` being an inlay pair; and synthetic ones for
//!   `tool_order`, a single file, an air frame, arcs, notes, a shifted zero point and a checker error). The file plan
//!   from the job's toolpaths gives the same files in the same order, with the same names, cutters, rpm and
//!   toolpaths; the setup sheet from the recorded data is the `SETUP.md` the build wrote, byte for byte; the run-time
//!   total is `Built.minutes` exactly (bit for bit), and the tool changes and checker line are Python's;
//! - `sheets`: `report.setup_sheet` on constructed data (machine variants, engines, several checkers, rounding ties,
//!   `:g` forms, non-ASCII text), the same bytes, and the same refusal for a laser machine;
//! - `minutes`: Python's compensated `sum`, `plan.minutes`, `Plan.tool_changes` and `check.checker_names`.

use gcodile_model::Toolpath;
use gcodile_plan::{
    FilePlan, PlanError, SetupSheet, checker_names, file_summaries, format_minutes, plan_files,
    python_sum, setup_sheet, tool_changes, toolpath_previews,
};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/plan.json");

fn doc() -> Value {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-plan-fixture");
    doc
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .expect("array")
        .iter()
        .map(|s| s.as_str().expect("string").to_owned())
        .collect()
}

fn floats(v: &Value) -> Vec<f64> {
    v.as_array()
        .expect("array")
        .iter()
        .map(|x| x.as_f64().expect("number"))
        .collect()
}

fn sheet(v: &Value) -> SetupSheet {
    serde_json::from_value(v.clone()).expect("setup data")
}

#[test]
fn builds_match_python() {
    let doc = doc();
    let builds = doc["builds"].as_array().expect("builds");
    assert_eq!(builds.len(), 12);
    for case in builds {
        let name = case["name"].as_str().expect("name");
        let toolpaths: Vec<Toolpath> = case["toolpaths"]
            .as_array()
            .expect("toolpaths")
            .iter()
            .map(|t| Toolpath {
                tool_id: t["tool_id"].as_str().expect("tool_id").to_owned(),
                rpm: u32::try_from(t["rpm"].as_u64().expect("rpm")).expect("rpm fits"),
                moves: Vec::new(),
                label: String::new(),
                findings: Vec::new(),
            })
            .collect();
        let expected: Vec<FilePlan> = serde_json::from_value(case["files"].clone()).expect("files");
        let files = plan_files(
            case["job_name"].as_str().expect("job_name"),
            &toolpaths,
            &strings(&case["tool_order"]),
        );
        assert_eq!(files, expected, "{name}: file plan");

        let setup = sheet(&case["setup"]);
        assert_eq!(setup.files.len(), files.len(), "{name}: file count");
        for (plan, out) in files.iter().zip(&setup.files) {
            assert_eq!(plan.nc(), out.nc, "{name}: G-code file name");
            assert_eq!(plan.preview(), out.preview, "{name}: preview name");
            assert_eq!(plan.tool_id, out.tool.id, "{name}: cutter");
            assert_eq!(plan.rpm, out.rpm, "{name}: rpm");
        }
        let text = setup_sheet(&setup).expect("a mill");
        assert_eq!(
            text,
            case["setup_text"].as_str().expect("text"),
            "{name}: SETUP.md"
        );

        let minutes: Vec<f64> = setup.files.iter().map(|f| f.minutes).collect();
        let total = case["minutes"].as_f64().expect("minutes");
        assert_eq!(
            python_sum(&minutes).to_bits(),
            total.to_bits(),
            "{name}: Built.minutes"
        );
        let ids: Vec<&str> = files.iter().map(|f| f.tool_id.as_str()).collect();
        assert_eq!(
            tool_changes(&ids) as u64,
            case["tool_changes"].as_u64().expect("tool_changes"),
            "{name}: tool changes"
        );
        let checkers: Vec<&str> = setup.files.iter().map(|f| f.checker.as_str()).collect();
        assert_eq!(
            checker_names(&checkers),
            case["checker"],
            "{name}: checker line"
        );

        let summaries = file_summaries(&setup.files);
        let previews = toolpath_previews(&toolpaths, &files);
        assert_eq!(summaries.len(), files.len(), "{name}: summaries");
        assert_eq!(previews.len(), files.len(), "{name}: previews");
        for ((s, p), (plan, out)) in summaries
            .iter()
            .zip(&previews)
            .zip(files.iter().zip(&setup.files))
        {
            assert_eq!(
                (s.name.as_str(), s.tool_id.as_str()),
                (out.nc.as_str(), plan.tool_id.as_str())
            );
            assert_eq!(
                (s.rpm, s.minutes.to_bits()),
                (out.rpm, out.minutes.to_bits())
            );
            assert_eq!(s.findings, out.findings);
            assert_eq!(p.tool_id, plan.tool_id);
        }
    }
}

#[test]
fn setup_sheets_match_python() {
    let doc = doc();
    let sheets = doc["sheets"].as_array().expect("sheets");
    assert_eq!(sheets.len(), 7);
    for case in sheets {
        let name = case["name"].as_str().expect("name");
        let got = setup_sheet(&sheet(&case["setup"]));
        match case.get("error") {
            Some(err) => {
                let err = err.as_str().expect("error").to_owned();
                assert_eq!(got, Err(PlanError::NotAMill(err)), "{name}: refusal");
            }
            None => assert_eq!(
                got.expect("a mill"),
                case["setup_text"].as_str().expect("text"),
                "{name}: SETUP.md"
            ),
        }
    }
}

#[test]
fn minutes_match_python() {
    let doc = doc();
    let m = &doc["minutes"];
    for case in m["sums"].as_array().expect("sums") {
        let values = floats(&case["values"]);
        let want = case["sum"].as_f64().expect("sum");
        assert_eq!(
            python_sum(&values).to_bits(),
            want.to_bits(),
            "sum of {values:?}"
        );
    }
    for case in m["texts"].as_array().expect("texts") {
        let minutes = case["minutes"].as_f64().expect("minutes");
        assert_eq!(format_minutes(minutes), case["text"], "minutes({minutes})");
    }
    for case in m["tool_changes"].as_array().expect("tool_changes") {
        let tools = strings(&case["tools"]);
        assert_eq!(
            tool_changes(&tools) as u64,
            case["changes"].as_u64().expect("changes"),
            "{tools:?}"
        );
    }
    for case in m["checker_names"].as_array().expect("checker_names") {
        let names = strings(&case["names"]);
        assert_eq!(checker_names(&names), case["text"], "{names:?}");
    }
}
