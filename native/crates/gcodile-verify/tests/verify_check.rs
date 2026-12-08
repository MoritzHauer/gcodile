#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp,
    clippy::too_many_lines
)]
//! The native checker (`gcodile_verify::check`) against the Python checker's recorded findings: all 25 cases of
//! `tests/golden/checker-adversarial` (level, code and text exactly, `value` and the run time within 1e-9), the V-bit
//! engagement of its V-bit cases, every `check.*` code of the registry, and the inputs the checker refuses. The full
//! golden corpus and the seeded differential tests run from Python (`tests/test_verify_parity.py`).

use std::collections::BTreeSet;

use gcodile_dialect::{Dialect, Program, Segment, parse};
use gcodile_model::{
    ALL_FINDING_CODES, Finding, Machine, Severity, SpindleControl, Stock, Tool, parse_machine_toml,
    parse_tools_toml,
};
use gcodile_verify::{CheckOptions, VerifyError, check, estimate_minutes, vbit_engagement};
use serde_json::Value;

const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const LASER: &str = include_str!("../../../../gcodile/data/machines/omtech-max1060.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const CASES: &str = include_str!("../../../../tests/golden/checker-adversarial/cases.json");
const FINDINGS: &str = include_str!("../../../../tests/golden/checker-adversarial/findings.json");

fn grbl() -> Dialect {
    Dialect::from_toml(GRBL).expect("grbl.toml")
}

fn shapeoko() -> Machine {
    parse_machine_toml("shapeoko-3-xxl", SHAPEOKO)
        .expect("shapeoko-3-xxl.toml")
        .0
}

fn tool(id: &str) -> Tool {
    let (tools, _) = parse_tools_toml(MILL_TOOLS).expect("mill.toml");
    tools.get(id).cloned().expect("tool in mill.toml")
}

fn stock(size_x: f64, size_y: f64, thickness: f64) -> Stock {
    Stock {
        size_x,
        size_y,
        thickness,
        material: "wood".to_owned(),
        origin: [0.0, 0.0],
    }
}

/// The case's machine: the profile with `machine_overrides` on its mill section (`dataclasses.replace`).
fn machine_with(overrides: &serde_json::Map<String, Value>) -> Machine {
    let mut m = shapeoko();
    let mill = m.mill.as_mut().expect("a mill");
    for (key, value) in overrides {
        match key.as_str() {
            "arcs" => mill.arcs = value.as_bool().expect("bool"),
            "spindle_control" => {
                mill.spindle_control =
                    SpindleControl::parse(value.as_str().expect("str")).expect("control");
            }
            other => panic!("machine override {other} is not handled by this test"),
        }
    }
    m
}

fn stock_of(v: &Value) -> Stock {
    let f = |k: &str| v[k].as_f64().expect("number");
    Stock {
        size_x: f("size_x"),
        size_y: f("size_y"),
        thickness: f("thickness"),
        material: v["material"].as_str().expect("material").to_owned(),
        origin: [
            v["origin"][0].as_f64().expect("x"),
            v["origin"][1].as_f64().expect("y"),
        ],
    }
}

fn level(v: &str) -> Severity {
    match v {
        "ERROR" => Severity::Error,
        "WARNING" => Severity::Warning,
        "INFO" => Severity::Info,
        other => panic!("unknown level {other}"),
    }
}

struct Case {
    name: String,
    prog: Program,
    machine: Machine,
    stock: Stock,
    tool: Tool,
    preset_material: Option<String>,
    strict_inlay: bool,
    before: Vec<(Program, Tool)>,
    rpm: Option<i64>,
}

fn cases() -> Vec<Case> {
    let d = grbl();
    let doc: Value = serde_json::from_str(CASES).expect("cases.json");
    doc["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .map(|c| {
            let strict = c["strict"].as_bool().expect("strict");
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                prog: parse(c["nc"].as_str().expect("nc"), strict, &d),
                machine: machine_with(c["machine_overrides"].as_object().expect("overrides")),
                stock: stock_of(&c["stock"]),
                tool: tool(c["tool_id"].as_str().expect("tool_id")),
                preset_material: c["preset_material"].as_str().map(str::to_owned),
                strict_inlay: c["strict_inlay"].as_bool().expect("strict_inlay"),
                before: c["before"]
                    .as_array()
                    .expect("before")
                    .iter()
                    .map(|b| {
                        (
                            parse(b["nc"].as_str().expect("nc"), strict, &d),
                            tool(b["tool_id"].as_str().expect("tool_id")),
                        )
                    })
                    .collect(),
                rpm: c["rpm"].as_i64(),
            }
        })
        .collect()
}

fn run(case: &Case) -> Vec<Finding> {
    let before: Vec<(&Program, &Tool)> = case.before.iter().map(|(p, t)| (p, t)).collect();
    let preset = case
        .preset_material
        .as_deref()
        .and_then(|m| case.tool.presets.get(m));
    let opts = CheckOptions {
        tool: Some(&case.tool),
        preset,
        strict_inlay: case.strict_inlay,
        before: &before,
        faced: 0.0,
        rpm: case.rpm,
    };
    check(&case.prog, &case.machine, &case.stock, &grbl(), &opts).expect("checked")
}

#[test]
fn adversarial_goldens_match_the_python_checker() {
    let recorded: Value = serde_json::from_str(FINDINGS).expect("findings.json");
    let cases = cases();
    assert_eq!(cases.len(), 25, "the adversarial set has 25 cases");
    for case in &cases {
        let want = &recorded["cases"][&case.name];
        let got = run(case);
        let expected = want["findings"].as_array().expect("findings");
        let texts = |fs: &[Finding]| fs.iter().map(|f| f.text.clone()).collect::<Vec<_>>();
        assert_eq!(
            got.len(),
            expected.len(),
            "{}: {:#?}\nwant {expected:#?}",
            case.name,
            texts(&got)
        );
        for (g, w) in got.iter().zip(expected) {
            assert_eq!(
                g.level,
                level(w["level"].as_str().expect("level")),
                "{}: {}",
                case.name,
                g.text
            );
            assert_eq!(
                g.code,
                w["code"].as_str().expect("code"),
                "{}: {}",
                case.name,
                g.text
            );
            assert_eq!(g.text, w["text"].as_str().expect("text"), "{}", case.name);
            if let Some(v) = w["value"].as_f64() {
                let gv = g.value.expect("a value");
                assert!(
                    (gv - v).abs() <= 1e-9,
                    "{}: {} value {gv} != {v}",
                    case.name,
                    g.code
                );
            } else {
                assert_eq!(
                    g.value, None,
                    "{}: {} has a value, the recorded finding none",
                    case.name, g.code
                );
            }
        }
        if !case.prog.segments.is_empty() {
            let minutes = estimate_minutes(&case.prog, &case.machine).expect("a mill");
            let want_min = want["minutes"].as_f64().expect("minutes");
            assert!(
                (minutes - want_min).abs() <= 1e-9,
                "{}: {minutes} min != {want_min}",
                case.name
            );
        }
    }
}

#[test]
fn vbit_engagement_matches_the_recorded_worst_bite() {
    let recorded: Value = serde_json::from_str(FINDINGS).expect("findings.json");
    let mut seen = 0;
    for case in cases() {
        let Some(preset) = case
            .preset_material
            .as_deref()
            .and_then(|m| case.tool.presets.get(m))
        else {
            continue;
        };
        let has_cut = case.prog.segments.iter().any(|s| !s.rapid);
        if !(case.tool.angle.is_some() && has_cut) {
            continue;
        }
        let before: Vec<(&Program, &Tool)> = case.before.iter().map(|(p, t)| (p, t)).collect();
        let (doc, line) = vbit_engagement(
            &case.prog,
            &case.stock,
            &case.tool,
            preset.stepdown + 0.02,
            &before,
        )
        .expect("swept");
        let want = &recorded["cases"][&case.name];
        let bite = want["worst_bite"].as_f64().expect("worst_bite");
        assert!((doc - bite).abs() <= 1e-9, "{}: {doc} != {bite}", case.name);
        assert_eq!(
            u64::try_from(line).ok(),
            want["doc_line"].as_u64(),
            "{}",
            case.name
        );
        seen += 1;
    }
    assert!(seen >= 4, "the V-bit cases ran ({seen})");
}

/// Small files for the codes no adversarial case reaches: (G-code, stock, tool, findings code that must appear).
fn extra_cases() -> Vec<(&'static str, Stock, &'static str, &'static str)> {
    let s = || stock(100.0, 100.0, 6.0);
    vec![
        ("G21 G90\n", s(), "flat-4mm-2f", "check.gcode.no_moves"),
        (
            "G21 G90\nG0 Z5\nG0 X900 Y10\nG0 X10\n",
            s(),
            "flat-4mm-2f",
            "check.bounds.work_area",
        ),
        (
            "G21 G90\nG0 Z5\nG1 X10 Y10 Z-1 F300\nG0 Z5\n",
            stock(900.0, 100.0, 6.0),
            "flat-4mm-2f",
            "check.bounds.clamp_area",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X101 Y50\nG1 Z-1 F300\nG1 Y60 F500\nG0 Z5\n",
            s(),
            "flat-4mm-2f",
            "check.bounds.stock_edge",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1\nG1 X20\nG0 Z5\n",
            s(),
            "flat-4mm-2f",
            "check.feed.missing",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F1500\nG0 Z5\n",
            s(),
            "flat-4mm-2f",
            "check.feed.above_preset",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG1 Z2 F300\n",
            s(),
            "flat-4mm-2f",
            "check.end.below_safe_z",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
            s(),
            "flat-4mm-2f",
            "check.info.cut_depth",
        ),
        (
            "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-0.3 F50\nG1 X20 F180\nG0 Z5\n",
            s(),
            "v-30deg-1f",
            "check.info.vbit_cut_depth",
        ),
    ]
}

#[test]
fn every_check_code_is_emitted() {
    let d = grbl();
    let mut emitted: BTreeSet<String> = BTreeSet::new();
    for case in &cases() {
        emitted.extend(run(case).into_iter().map(|f| f.code));
    }
    for (nc, st, tool_id, code) in extra_cases() {
        let t = tool(tool_id);
        let prog = parse(nc, false, &d);
        let opts = CheckOptions {
            tool: Some(&t),
            preset: t.presets.get("wood"),
            ..CheckOptions::default()
        };
        let found = check(&prog, &shapeoko(), &st, &d, &opts).expect("checked");
        assert!(
            found.iter().any(|f| f.code == code),
            "{code} missing for {nc:?}: {found:#?}"
        );
        emitted.extend(found.into_iter().map(|f| f.code));
    }
    let all: BTreeSet<String> = ALL_FINDING_CODES
        .iter()
        .map(|(c, _)| (*c).to_owned())
        .filter(|c| c.starts_with("check."))
        .collect();
    let missing: Vec<_> = all.difference(&emitted).collect();
    assert!(missing.is_empty(), "never emitted: {missing:?}");
}

#[test]
fn values_are_set_on_the_depth_and_floor_findings() {
    let d = grbl();
    let t = tool("flat-4mm-2f");
    let prog = parse(
        "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
        false,
        &d,
    );
    let opts = CheckOptions {
        tool: Some(&t),
        preset: t.presets.get("wood"),
        ..CheckOptions::default()
    };
    let found = check(&prog, &shapeoko(), &stock(100.0, 100.0, 6.0), &d, &opts).expect("checked");
    let depth = found
        .iter()
        .find(|f| f.code == "check.info.cut_depth")
        .expect("cut depth");
    assert_eq!(depth.value, Some(1.0));
    assert_eq!(
        depth.text,
        "Deepest cut per pass 1.00 mm (recommended max 4 mm)"
    );
    assert!(
        found
            .iter()
            .filter(|f| !f.code.starts_with("check.info.cut_depth"))
            .all(|f| f.value.is_none()),
        "{found:#?}"
    );
}

#[test]
fn estimate_minutes_without_acceleration_is_distance_over_feed() {
    let mut m = shapeoko();
    m.mill.as_mut().expect("mill").acceleration = None;
    let seg = |start: [f64; 3], end: [f64; 3], rapid: bool, feed: Option<f64>| Segment {
        start,
        end,
        rapid,
        feed,
        line: 1,
    };
    // 5 mm down at 600 mm/min, 60 mm at 600 mm/min, a still move (left out), 5 mm up at rapid_feed_z (1000 mm/min)
    let prog = Program {
        segments: vec![
            seg([0.0, 0.0, 5.0], [0.0, 0.0, 0.0], false, Some(600.0)),
            seg([0.0, 0.0, 0.0], [60.0, 0.0, 0.0], false, Some(600.0)),
            seg([60.0, 0.0, 0.0], [60.0, 0.0, 0.0], false, Some(600.0)),
            seg([60.0, 0.0, 0.0], [60.0, 0.0, 5.0], true, None),
        ],
        ..Program::default()
    };
    let minutes = estimate_minutes(&prog, &m).expect("a mill");
    let want = 5.0 / 600.0 + 60.0 / 600.0 + 5.0 / 1000.0;
    assert!((minutes - want).abs() < 1e-12, "{minutes} != {want}");
    assert_eq!(estimate_minutes(&Program::default(), &m), Ok(0.0));
    // with acceleration a move takes longer than at full speed
    let with = estimate_minutes(&prog, &shapeoko()).expect("a mill");
    assert!(with > minutes, "{with} <= {minutes}");
}

#[test]
fn a_laser_is_refused() {
    let laser = parse_machine_toml("omtech-max1060", LASER)
        .expect("laser")
        .0;
    let prog = parse("G21 G90\nG0 Z5\n", false, &grbl());
    let err = check(
        &prog,
        &laser,
        &stock(100.0, 100.0, 6.0),
        &grbl(),
        &CheckOptions::default(),
    );
    assert_eq!(
        err,
        Err(VerifyError::NotAMill(
            "omtech-max1060 is not a mill; laser checks are not implemented yet".to_owned()
        ))
    );
    assert!(matches!(
        estimate_minutes(&prog, &laser),
        Err(VerifyError::NotAMill(_))
    ));
}

#[test]
fn a_short_work_or_clamp_area_is_invalid_input() {
    let d = grbl();
    let prog = parse("G21 G90\nG0 Z5\nG0 X10\n", false, &d);
    let mut m = shapeoko();
    m.work_area = vec![820.0];
    let err = check(
        &prog,
        &m,
        &stock(100.0, 100.0, 6.0),
        &d,
        &CheckOptions::default(),
    );
    assert!(matches!(err, Err(VerifyError::InvalidInput(_))), "{err:?}");
    let mut m = shapeoko();
    m.mill.as_mut().expect("mill").clamp_area = vec![880.0, 880.0];
    let err = check(
        &prog,
        &m,
        &stock(100.0, 100.0, 6.0),
        &d,
        &CheckOptions::default(),
    );
    assert!(matches!(err, Err(VerifyError::InvalidInput(_))), "{err:?}");
}

#[test]
fn strict_inlay_turns_warnings_into_errors() {
    let d = grbl();
    let t = tool("flat-4mm-2f");
    let prog = parse(
        "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F1500\nG0 Z5\n",
        false,
        &d,
    );
    let level_of = |strict_inlay: bool| {
        let opts = CheckOptions {
            tool: Some(&t),
            preset: t.presets.get("wood"),
            strict_inlay,
            ..CheckOptions::default()
        };
        check(&prog, &shapeoko(), &stock(100.0, 100.0, 6.0), &d, &opts)
            .expect("checked")
            .into_iter()
            .find(|f| f.code == "check.feed.above_preset")
            .expect("above preset")
            .level
    };
    assert_eq!(level_of(false), Severity::Warning);
    assert_eq!(level_of(true), Severity::Error);
}

#[test]
fn a_manual_rpm_outside_the_range_is_an_error() {
    let d = grbl();
    let prog = parse("G21 G90\nG0 Z5\nG0 X10\n", false, &d);
    let opts = CheckOptions {
        rpm: Some(30_000),
        ..CheckOptions::default()
    };
    let found = check(&prog, &shapeoko(), &stock(100.0, 100.0, 6.0), &d, &opts).expect("checked");
    let f = found
        .iter()
        .find(|f| f.code == "check.spindle.out_of_range")
        .expect("out of range");
    assert_eq!(f.text, "30000 rpm outside the spindle range 4000..25000");
}
