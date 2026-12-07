//! Integration tests for `gcodile-dialect`: the shipped `grbl.toml`, every ADR 0013 rule, and the reader against
//! the frozen `checker-adversarial` golden case (recorded with the Python reader) plus synthetic strict, lenient and
//! arc cases.
//!
//! Host-only: reads `tests/golden/` on disk, so it opts out of the `native/clippy.toml` I/O ban (ADR 0014).
#![allow(clippy::disallowed_types, clippy::disallowed_methods)]

use std::fs;
use std::path::Path;

use gcodile_dialect::{
    CHORD_TOL, CommentStyle, Dialect, DialectError, DwellUnit, Program, parse, parse_with_arc_tol,
};
use gcodile_model::ProvenanceFlag;
use serde_json::Value;

const GRBL_TOML: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

fn grbl() -> Dialect {
    Dialect::from_toml_with_id(GRBL_TOML, "grbl").expect("grbl.toml loads")
}

fn golden_dir() -> &'static Path {
    Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../tests/golden"
    ))
}

// ---------------------------------------------------------------- the dialect file

#[test]
fn grbl_toml_loads_with_todays_values() {
    let d = grbl();
    assert_eq!(d.id, "grbl");
    assert_eq!(d.format.decimals, 3);
    assert_eq!(d.format.max_line, 70);
    assert_eq!(d.format.comment, CommentStyle::Paren);
    assert_eq!(d.program.preamble, vec!["G21 G90 G17 G94".to_owned()]);
    assert_eq!(d.program.postamble, vec!["G0 X0 Y0".to_owned()]);
    assert_eq!(d.program.end, "M2");
    assert_eq!(d.program.end_word(), Some(('M', 2.0)));
    assert_eq!(d.dwell.word, "G4 P{t}");
    assert_eq!(d.dwell.unit, DwellUnit::Seconds);
    assert!((d.dwell.in_unit(1.5) - 1.5).abs() < 1e-12);
    assert_eq!(d.spindle.on, "M3 S{rpm}");
    assert_eq!(d.spindle.off, "M5");
    assert!((d.spindle.spin_up_s - 3.0).abs() < 1e-12);
    assert!(d.arcs.expressible);
    assert_eq!(d.strict.g, vec![0.0, 1.0, 4.0, 17.0, 21.0, 90.0, 94.0]);
    assert_eq!(d.strict.m, vec![2.0, 3.0, 5.0]);
    assert_eq!(d.strict.letters, "GMXYZFSP");
    assert_eq!(
        d.lenient.pass_g,
        vec![4.0, 17.0, 94.0, 54.0, 40.0, 49.0, 80.0]
    );
    assert_eq!(d.lenient.ignore_letters, "NT");
    assert_eq!(
        d.provenance.get("spindle.spin_up_s").and_then(|p| p.flag),
        Some(ProvenanceFlag::Estimate)
    );
    assert_eq!(d.provenance.get("dwell.unit").and_then(|p| p.flag), None);
}

/// `grbl.toml` with `old` replaced by `new` (which must be there).
fn with(old: &str, new: &str) -> String {
    assert!(GRBL_TOML.contains(old), "grbl.toml has no {old:?}");
    GRBL_TOML.replacen(old, new, 1)
}

fn refused(text: &str, needle: &str) {
    match Dialect::from_toml(text) {
        Ok(_) => panic!("accepted a dialect that should fail with {needle:?}"),
        Err(e) => {
            let msg = e.to_string();
            assert!(msg.contains(needle), "{msg:?} does not mention {needle:?}");
        }
    }
}

#[test]
fn refuses_text_that_is_not_toml() {
    let err = Dialect::from_toml("schema = ").expect_err("not TOML");
    assert!(matches!(err, DialectError::Toml(_)), "{err:?}");
    assert!(err.to_string().starts_with("dialect: not valid TOML"));
}

#[test]
fn refuses_wrong_keys_schema_id_and_title() {
    refused(
        &format!("extra = 1\n{GRBL_TOML}"),
        "dialect: unknown key \"extra\"",
    );
    refused(&with("schema = 1\n", ""), "dialect: missing key \"schema\"");
    refused(&with("schema = 1", "schema = 2"), "schema must be 1");
    refused(
        &with("schema = 1", "schema = \"1\""),
        "schema must be a whole number",
    );
    refused(
        &with("id = \"grbl\"", "id = \"Grbl\""),
        "id must be lower-case",
    );
    refused(
        &with("id = \"grbl\"", "id = \"-grbl\""),
        "id must be lower-case",
    );
    refused(&with("id = \"grbl\"", "id = 1"), "id must be text");
    let err = Dialect::from_toml_with_id(GRBL_TOML, "fluidnc").expect_err("id mismatch");
    assert!(err.to_string().contains("does not match the file name"));
    refused(
        &with(
            "title = \"Grbl 1.1",
            "title = \"  \"\nold_title = \"Grbl 1.1",
        ),
        "dialect: unknown key \"old_title\"",
    );
    let blank_title = GRBL_TOML
        .lines()
        .map(|l| {
            if l.starts_with("title = ") {
                "title = \"   \""
            } else {
                l
            }
        })
        .collect::<Vec<_>>()
        .join("\n");
    refused(&blank_title, "title must not be empty");
    refused(
        &with("[arcs]", "[arcs]\nwhat = 1"),
        "[arcs]: unknown key \"what\"",
    );
    refused(
        &with("expressible = true", "expressible = 1"),
        "arcs.expressible must be true or false",
    );
    refused(
        &with("[format]", "[formats]\n[format]"),
        "dialect: unknown key \"formats\"",
    );
}

#[test]
fn refuses_format_rules() {
    refused(
        &with("decimals = 3", "decimals = 0"),
        "format.decimals must be from 1 to 8",
    );
    refused(
        &with("decimals = 3", "decimals = 9"),
        "format.decimals must be from 1 to 8",
    );
    refused(
        &with("decimals = 3", "decimals = 3.0"),
        "format.decimals must be a whole number",
    );
    refused(
        &with("max_line = 70", "max_line = 71"),
        "format.max_line must be at most 70",
    );
    refused(
        &with("max_line = 70", "max_line = 63"),
        "must be at least 64",
    );
    // without arcs the floor is the longest G1 line
    let no_arcs = with("expressible = true", "expressible = false");
    assert!(Dialect::from_toml(&no_arcs.replacen("max_line = 70", "max_line = 48", 1)).is_ok());
    refused(
        &no_arcs.replacen("max_line = 70", "max_line = 47", 1),
        "must be at least 48",
    );
    refused(
        &with("comment = \"paren\"", "comment = \"hash\""),
        "format.comment must be",
    );
    refused(
        &with("[format]", "[format]\nwidth = 1"),
        "[format]: unknown key \"width\"",
    );
}

#[test]
fn refuses_program_rules() {
    let pre = "preamble = [\"G21 G90 G17 G94\"]";
    refused(
        &with(pre, "preamble = [\"G90 G17\"]"),
        "program.preamble must set G21",
    );
    refused(
        &with(pre, "preamble = [\"G21 G17\"]"),
        "program.preamble must set G90",
    );
    refused(
        &with(pre, "preamble = [\"G21 G90 X0\"]"),
        "program.preamble must not move",
    );
    refused(
        &with(pre, "preamble = [\"G21 G90\", \"G0 Z5\"]"),
        "program.preamble must not move",
    );
    refused(
        &with(pre, "preamble = \"G21 G90\""),
        "program.preamble must be a list of lines",
    );
    refused(
        &with(pre, "preamble = [\"G21 G90 \u{e9}\"]"),
        "program.preamble[0] must be one non-empty line",
    );
    refused(
        &with(pre, "preamble = [\"G21\\nG90\"]"),
        "program.preamble[0] must be one non-empty line",
    );
    refused(
        &with(pre, "preamble = [\"G21 G90\", \"  \"]"),
        "program.preamble[1] must be one non-empty line",
    );
    refused(
        &with("postamble = [\"G0 X0 Y0\"]", "postamble = [1]"),
        "program.postamble[0] must be text",
    );
    refused(
        &with("end = \"M2\"", "end = \"M30\""),
        "program.end must be one M word of read.strict.m",
    );
    refused(
        &with("end = \"M2\"", "end = \"M2 M5\""),
        "program.end must be one M word",
    );
    refused(
        &with("end = \"M2\"", "end = \"G0\""),
        "program.end must be one M word",
    );
    refused(
        &with("end = \"M2\"", "end = \"M2 X\""),
        "program.end must be one M word",
    );
    // a lower-case end word is read as the reader reads it: upper-cased
    assert!(Dialect::from_toml(&with("end = \"M2\"", "end = \"m2\"")).is_ok());
}

#[test]
fn preamble_comments_do_not_count_and_g20_g91_are_refused() {
    let pre = "preamble = [\"G21 G90 G17 G94\"]";
    // words inside a comment neither set G21/G90 nor move nor switch units
    refused(
        &with(pre, "preamble = [\"(G21 G90)\"]"),
        "program.preamble must set G21",
    );
    refused(
        &with(pre, "preamble = [\"G21 ; G90\"]"),
        "program.preamble must set G90",
    );
    let commented = Dialect::from_toml(&with(pre, "preamble = [\"G21 G90 (X0 G20) ; G91 Y5\"]"))
        .expect("comments in the preamble are not words");
    assert_eq!(
        commented.program.preamble,
        vec!["G21 G90 (X0 G20) ; G91 Y5".to_owned()]
    );
    refused(
        &with(pre, "preamble = [\"G21 G90 G20\"]"),
        "program.preamble must not set G20 (inches)",
    );
    refused(
        &with(pre, "preamble = [\"G21 G90\", \"g91\"]"),
        "program.preamble must not set G91 (relative moves)",
    );
}

#[test]
fn refuses_ascii_control_characters_in_written_words() {
    let pre = "preamble = [\"G21 G90 G17 G94\"]";
    // \v, \f and \x1c-\x1e are line breaks to the reader (Python `str.splitlines`)
    for esc in [
        "\\u000b", "\\f", "\\u001c", "\\u001d", "\\u001e", "\\u007f", "\\r",
    ] {
        refused(
            &with(pre, &format!("preamble = [\"G21 G90{esc}G17\"]")),
            "program.preamble[0] must be one non-empty line",
        );
    }
    refused(
        &with("off = \"M5\"", "off = \"M5\\u000c\""),
        "spindle.off must be one non-empty line",
    );
    refused(
        &with("word = \"G4 P{t}\"", "word = \"G4\\u000bP{t}\""),
        "dwell.word must be one non-empty line",
    );
    // a tab is not a line break: allowed
    assert!(Dialect::from_toml(&with(pre, "preamble = [\"G21\\tG90\"]")).is_ok());
}

#[test]
fn refuses_dwell_and_spindle_rules() {
    refused(
        &with("unit = \"s\"", "unit = \"min\""),
        "dwell.unit must be \"s\" or \"ms\"",
    );
    refused(
        &with("word = \"G4 P{t}\"", "word = \"G4 P1\""),
        "dwell.word must hold {t}",
    );
    let ms = Dialect::from_toml(&with("unit = \"s\"", "unit = \"ms\"")).expect("ms is a unit");
    assert!((ms.dwell.in_unit(1.5) - 1500.0).abs() < 1e-9);
    refused(
        &with("on = \"M3 S{rpm}\"", "on = \"M3 S18000\""),
        "spindle.on must hold {rpm}",
    );
    refused(
        &with("spin_up_s = 3", "spin_up_s = -1"),
        "spindle.spin_up_s must be 0 or more",
    );
    refused(
        &with("spin_up_s = 3", "spin_up_s = \"3\""),
        "spindle.spin_up_s must be a number",
    );
    refused(
        &with("spin_up_s = 3", "spin_up_s = nan"),
        "spindle.spin_up_s must be a number",
    );
    refused(
        &with("spin_up_s = 3", "spin_up_s = inf"),
        "spindle.spin_up_s must be a number",
    );
    refused(
        &with("off = \"M5\"", "off = \"\""),
        "spindle.off must be one non-empty line",
    );
}

#[test]
fn refuses_read_rules() {
    let g = "g = [0, 1, 4, 17, 21, 90, 94]";
    refused(
        &with(g, "g = [0, 1, 2, 4, 17, 21, 90, 94]"),
        "read.strict.g must not hold G2",
    );
    refused(
        &with(g, "g = [0, 1, 3, 4, 17, 21, 90, 94]"),
        "read.strict.g must not hold G3",
    );
    refused(
        &with(g, "g = [0, \"1\"]"),
        "read.strict.g[1] must be a number",
    );
    refused(
        &with(g, "g = [0, nan]"),
        "read.strict.g[1] must be a number",
    );
    refused(&with(g, "g = 0"), "read.strict.g must be a list of numbers");
    refused(
        &with("letters = \"GMXYZFSP\"", "letters = \"GMXYZFSPI\""),
        "read.strict.letters must not hold I",
    );
    refused(
        &with("letters = \"GMXYZFSP\"", "letters = \"GMXYZFSPJ\""),
        "read.strict.letters must not hold J",
    );
    refused(
        &with("letters = \"GMXYZFSP\"", "letters = \"gmxyz\""),
        "read.strict.letters must be upper-case",
    );
    refused(
        &with("ignore_letters = \"NT\"", "ignore_letters = \"NTX\""),
        "read.lenient.ignore_letters must not hold X",
    );
    for c in "GMXYZIJKRFSP".chars() {
        refused(
            &with(
                "ignore_letters = \"NT\"",
                &format!("ignore_letters = \"N{c}\""),
            ),
            &format!("must not hold {c}"),
        );
    }
    refused(
        &with("m = [2, 3, 5]", "m = [3, 5]"),
        "program.end must be one M word of read.strict.m",
    );
    refused(
        &with("[read.lenient]", "[read.loose]\n[read.lenient]"),
        "[read]: unknown key \"loose\"",
    );
    refused(
        &with("ignore_letters = \"NT\"\n", ""),
        "[read.lenient]: missing key \"ignore_letters\"",
    );
}

#[test]
fn refuses_bad_provenance() {
    let p = "\"dwell.unit\" = { note = \"Grbl 1.1 reads the P of G4 as seconds\" }";
    refused(
        &with(p, "\"dwell.unit\" = { note = \"x\", flag = \"MAYBE\" }"),
        "provenance.dwell.unit.flag must be",
    );
    refused(
        &with(p, "\"dwell.unit\" = { note = \"x\", source = \"y\" }"),
        "provenance.dwell.unit has unknown key",
    );
    refused(
        &with(p, "\"dwell.unit\" = 3"),
        "provenance.dwell.unit must be a table or a string",
    );
    refused(
        &with(p, "\"dwell.unit\" = { note = 3 }"),
        "provenance.dwell.unit.note must be text",
    );
    let plain =
        Dialect::from_toml(&with(p, "\"dwell.unit\" = \"seconds\"")).expect("a string entry");
    assert_eq!(
        plain.provenance.get("dwell.unit").map(|e| e.note.as_str()),
        Some("seconds")
    );
}

// ---------------------------------------------------------------- the reader against the golden case

fn read_json(path: &Path) -> Value {
    let text = fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap_or_else(|e| panic!("{}: {e}", path.display()))
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .map(|a| {
            a.iter()
                .filter_map(|s| s.as_str().map(str::to_owned))
                .collect()
        })
        .unwrap_or_default()
}

fn floats(v: &Value) -> Vec<f64> {
    v.as_array()
        .map(|a| a.iter().filter_map(Value::as_f64).collect())
        .unwrap_or_default()
}

/// Bounds of `Program.points()`, as `scripts/record_goldens.py` (`summarize_program`) writes them.
fn bounds(prog: &Program) -> Option<([f64; 3], [f64; 3])> {
    let pts = prog.points();
    let first = *pts.first()?;
    let (mut lo, mut hi) = (first, first);
    for p in &pts {
        for ((l, h), v) in lo.iter_mut().zip(hi.iter_mut()).zip(p) {
            *l = l.min(*v);
            *h = h.max(*v);
        }
    }
    Some((lo, hi))
}

/// Arc points go through sin/cos; allow the last bits of a libm that differs from the one numpy used.
fn close(a: f64, b: f64) -> bool {
    a == b || (a - b).abs() <= 1e-9
}

#[test]
fn reads_every_checker_adversarial_case_like_python() {
    let dir = golden_dir().join("checker-adversarial");
    let cases = read_json(&dir.join("cases.json"));
    let parsed = read_json(&dir.join("parsed.json"));
    let d = grbl();
    let list = cases["cases"].as_array().expect("cases.json has cases");
    assert_eq!(list.len(), 25, "the frozen corpus has 25 sub-cases");
    for case in list {
        let name = case["name"].as_str().expect("a name");
        let nc = case["nc"].as_str().expect("G-code");
        let strict = case["strict"].as_bool().expect("strict");
        let want = &parsed["cases"][name];
        assert!(want.is_object(), "{name}: not in parsed.json");
        let prog = parse(nc, strict, &d);
        let rapid = prog.segments.iter().filter(|s| s.rapid).count();
        let count = |key: &str| want[key].as_u64().and_then(|n| usize::try_from(n).ok());
        assert_eq!(want["strict"].as_bool(), Some(strict), "{name}");
        assert_eq!(
            Some(prog.segments.len()),
            count("segment_count"),
            "{name}: segments"
        );
        assert_eq!(Some(rapid), count("rapid_count"), "{name}: rapids");
        assert_eq!(
            Some(prog.segments.len() - rapid),
            count("cut_count"),
            "{name}: cuts"
        );
        assert_eq!(
            prog.seen.iter().cloned().collect::<Vec<_>>(),
            strings(&want["seen"]),
            "{name}: seen"
        );
        assert_eq!(prog.spindle, floats(&want["spindle"]), "{name}: spindle");
        assert_eq!(
            Some(prog.lengths.len()),
            count("line_count"),
            "{name}: line count"
        );
        assert_eq!(
            Some(prog.lengths.iter().copied().max().unwrap_or(0)),
            count("max_line_length"),
            "{name}"
        );
        let lengths: Vec<usize> = floats(&want["lengths"])
            .iter()
            .map(|&n| n as usize)
            .collect();
        assert_eq!(prog.lengths, lengths, "{name}: lengths");
        assert_eq!(
            prog.problems,
            strings(&want["problems"]),
            "{name}: problems"
        );
        assert_eq!(prog.notes, strings(&want["notes"]), "{name}: notes");
        match bounds(&prog) {
            None => assert!(want["bounds"].is_null(), "{name}: bounds"),
            Some((lo, hi)) => {
                let (wlo, whi) = (
                    floats(&want["bounds"]["min"]),
                    floats(&want["bounds"]["max"]),
                );
                assert_eq!((wlo.len(), whi.len()), (3, 3), "{name}: bounds");
                let same =
                    |got: &[f64; 3], want: &[f64]| got.iter().zip(want).all(|(a, b)| close(*a, *b));
                assert!(
                    same(&lo, &wlo) && same(&hi, &whi),
                    "{name}: bounds {lo:?} {hi:?}"
                );
            }
        }
    }
}

// ---------------------------------------------------------------- synthetic cases

#[test]
fn strict_accepts_a_clean_file() {
    let nc = "(header)\nG21 G90 G17 G94\nG0 Z5\nM3 S18000\nG4 P3\nG0 X10 Y10\nG1 Z-0.5 F50\nG1 X20 F180\nG0 Z5\nM5\nM2\n";
    let prog = parse(nc, true, &grbl());
    assert!(prog.problems.is_empty(), "{:?}", prog.problems);
    assert_eq!(prog.spindle, vec![18000.0]);
    assert_eq!(prog.segments.len(), 5);
}

#[test]
fn strict_problems() {
    let d = grbl();
    let prog = parse(
        "G0 X1\nG21 G90\nG2 X1 Y1 I1 J0\nP2\nT1\n%\nM30\nM2\nG0 Z5\n",
        true,
        &d,
    );
    let want = [
        "line 1: move before G21 and G90 are set: 'G0 X1'",
        "line 1: move before G21 (mm) is set",
        "line 3: G2 is not allowed: 'G2 X1 Y1 I1 J0'",
        "line 3: word I1 is not allowed: 'G2 X1 Y1 I1 J0'",
        "line 3: word J0 is not allowed: 'G2 X1 Y1 I1 J0'",
        "line 4: P is only allowed with G4: 'P2'",
        "line 5: word T1 is not allowed: 'T1'",
        "line 6: not allowed here: '%'",
        "line 7: M30 is not allowed: 'M30'",
        "line 9: command after the program end (M2): 'G0 Z5'",
    ];
    assert_eq!(prog.problems, want);
    // the lenient reading notes the lone P; T is an ignore letter of the dialect: no note
    assert_eq!(prog.notes, ["line 4: word P2 ignored"]);
    let short = parse("G21 G90\nG0 Z5\n", true, &d);
    assert_eq!(
        short.problems,
        ["the file does not end with M2: it may be cut short"]
    );
    // the quoted line is the raw line, stripped, at most 40 characters
    let prog = parse(
        "G21 G90 G5 (a comment that is clearly longer than forty characters)\nM2\n",
        true,
        &d,
    );
    assert_eq!(
        prog.problems,
        [
            "line 1: G5 is not allowed: 'G21 G90 G5 (a comment that is clearly lo'",
            "line 1: G5 is not supported by the checker",
        ]
    );
}

#[test]
fn lenient_problems_and_notes() {
    let d = grbl();
    let nc = "%\nN10 G21 G90 G54 (setup)\nG55\nX1\nG0 X1 A5 ; rotary\nG1 X2 R3 F100\nG1 X3 ?\nG91\nG1 X1 Y1\nG20\nM3 S1000\nT2 M6\n";
    let prog = parse(nc, false, &d);
    assert_eq!(
        prog.problems,
        [
            "line 3: G55 is not supported by the checker",
            "line 4: move without G0/G1",
            "line 6: arcs with R are not supported",
            "line 7: not understood: 'G1 X3 ?'",
        ]
    );
    assert_eq!(prog.notes, ["line 5: word A5 ignored"]);
    let seen: Vec<&str> = prog.seen.iter().map(String::as_str).collect();
    assert_eq!(
        seen,
        [
            "G0", "G1", "G20", "G21", "G54", "G55", "G90", "G91", "M3", "M6"
        ]
    );
    assert_eq!(prog.spindle, vec![1000.0]);
    // X1 without a motion mode moves nothing; G91 makes X1 Y1 relative to X3
    let ends: Vec<[f64; 3]> = prog.segments.iter().map(|s| s.end).collect();
    assert_eq!(
        ends,
        [
            [1.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
            [3.0, 0.0, 0.0],
            [4.0, 1.0, 0.0]
        ]
    );
    assert_eq!(prog.segments[0].feed, None);
    assert!(prog.segments[0].rapid);
    assert_eq!(prog.segments[1].feed, Some(100.0));
    assert_eq!(prog.segments[3].line, 9);
    assert_eq!(prog.lengths, [1, 23, 3, 2, 17, 13, 7, 3, 8, 3, 8, 5]);
    let first = parse("G0 X1\n", false, &d);
    assert_eq!(first.problems, ["line 1: move before G21 (mm) is set"]);
}

#[test]
fn lines_like_python_splitlines() {
    let prog = parse(
        "G21 G90\r\nG0 X1\rG0 X2\u{2028}G0 X3 (\u{e9}t\u{e9})\n\n",
        false,
        &grbl(),
    );
    assert_eq!(prog.lengths, [7, 5, 5, 11, 0]);
    assert_eq!(prog.segments.len(), 3);
    assert!(prog.problems.is_empty(), "{:?}", prog.problems);
}

#[test]
fn arcs_stay_within_the_chord_tolerance() {
    let d = grbl();
    // a full circle of radius 10 around (10, 0), clockwise, Z down by 1 along it
    let nc = "G21 G90\nG0 X0 Y0 Z0\nG2 X0 Y0 Z-1 I10 J0 F300\n";
    let prog = parse(nc, false, &d);
    let arc: Vec<_> = prog.segments.iter().filter(|s| s.line == 3).collect();
    assert!(arc.len() > 50, "{} pieces", arc.len());
    assert_eq!(arc.last().map(|s| s.end), Some([0.0, 0.0, -1.0]));
    for s in &arc {
        let mid = [(s.start[0] + s.end[0]) / 2.0, (s.start[1] + s.end[1]) / 2.0];
        let r_mid = (mid[0] - 10.0).hypot(mid[1]);
        assert!(
            r_mid >= 10.0 - CHORD_TOL - 1e-9,
            "chord {s:?} sags {}",
            10.0 - r_mid
        );
        assert!(!s.rapid);
        assert_eq!(s.feed, Some(300.0));
    }
    // the extremes are samples: the arc reaches X20 and Y-10, Y10
    let xs: Vec<f64> = arc.iter().map(|s| s.end[0]).collect();
    let ys: Vec<f64> = arc.iter().map(|s| s.end[1]).collect();
    assert!(xs.iter().any(|&x| (x - 20.0).abs() < 1e-12));
    assert!(ys.iter().any(|&y| (y - 10.0).abs() < 1e-12));
    assert!(ys.iter().any(|&y| (y + 10.0).abs() < 1e-12));
    // a coarser tolerance gives fewer pieces; at least two always
    let coarse = parse_with_arc_tol(nc, false, &d, 0.5);
    assert!(coarse.segments.len() < prog.segments.len());
    // a half circle smaller than the tolerance: the minimum of two pieces, split at its extreme (Y-0.001)
    let tiny = parse("G21 G90\nG0 X0 Y0\nG3 X0.002 Y0 I0.001 J0\n", false, &d);
    let pieces: Vec<_> = tiny.segments.iter().filter(|s| s.line == 3).collect();
    assert_eq!(pieces.len(), 2);
    assert!((pieces[0].end[1] + 0.001).abs() < 1e-15, "{:?}", pieces[0]);
}
