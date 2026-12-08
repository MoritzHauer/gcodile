#![allow(clippy::disallowed_types, clippy::disallowed_methods)]
//! The writer against hand-checked outputs of `gcodile/post.py` (the full golden corpus is compared byte for byte
//! from Python, `tests/test_native.py`): the number format, the Grbl and a non-Grbl dialect, the spindle words, the
//! air frame, the precision rules, arcs, and what the writer refuses.

use std::collections::BTreeMap;

use gcodile_dialect::Dialect;
use gcodile_model::{
    LaserMotion, LaserSource, LaserSpec, Machine, MachineKind, MillSpec, Move, PostContext,
    SpindleControl, Stock, Tool, ToolType, Toolpath,
};
use gcodile_post::{PostError, PostJob, PostPath, num, post, write_gcode};

const GRBL_TOML: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

fn replaced(pairs: &[(&str, &str)]) -> String {
    let mut text = GRBL_TOML.to_owned();
    for (old, new) in pairs {
        assert!(text.contains(old), "{old:?} not in grbl.toml");
        text = text.replace(old, new);
    }
    text
}

fn grbl() -> Dialect {
    Dialect::from_toml(GRBL_TOML).expect("grbl.toml")
}

/// `tests/test_dialect.py`'s `test-other`: 4 decimals, 64 characters, `;` comments, dwell in ms, M30.
fn other_toml() -> String {
    replaced(&[
        ("id = \"grbl\"", "id = \"test-other\""),
        ("decimals = 3", "decimals = 4"),
        ("max_line = 70", "max_line = 64"),
        ("comment = \"paren\"", "comment = \"semicolon\""),
        ("unit = \"s\"", "unit = \"ms\""),
        ("end = \"M2\"", "end = \"M30\""),
        ("m = [2, 3, 5]", "m = [2, 3, 5, 30]"),
    ])
}

fn other() -> Dialect {
    Dialect::from_toml(&other_toml()).expect("test-other")
}

fn job() -> PostJob<'static> {
    PostJob {
        job_name: "t",
        machine_id: "test-mill",
        material: "mdf",
        size_x: 50.0,
        size_y: 40.0,
        thickness: 6.0,
        zero: "front-left stock corner",
        tool_id: "flat-4mm-2f",
        tool_diameter: 4.0,
        rpm: 18000,
        safe_z: 5.0,
        spindle_by_gcode: false,
        machine_arcs: false,
        air_frame: false,
    }
}

fn mv(x: f64, y: f64, z: f64, feed: Option<f64>) -> Move {
    Move { x, y, z, feed }
}

fn slot() -> Vec<Move> {
    vec![
        mv(10.0, 10.0, 5.0, None),
        mv(10.0, 10.0, -1.0, Some(100.0)),
        mv(20.0, 10.0, -1.0, Some(300.0)),
        mv(20.0, 10.0, 5.0, None),
    ]
}

fn write(
    job: &PostJob<'_>,
    moves: &[Move],
    d: &Dialect,
    precision: Option<i64>,
    arcs: bool,
) -> String {
    let paths = [PostPath {
        label: "cut",
        moves,
    }];
    write_gcode(job, &paths, d, precision, arcs).expect("written")
}

fn lines(text: &str) -> Vec<&str> {
    text.lines().collect()
}

const GRBL_HEAD: &str = "(Job: t)\n\
(Material: mdf, 50 x 40 x 6 mm)\n\
(Tool: flat-4mm-2f, D=4 mm)\n";

// ---------------------------------------------------------------- the number format

#[test]
fn numbers_round_ties_to_even_on_the_binary_value() {
    let cases: [(f64, u32, &str); 12] = [
        (0.0625, 3, "0.062"),   // an exact tie: to even
        (0.1875, 3, "0.188"),   // an exact tie: to even (up)
        (0.0635, 3, "0.064"),   // just above the tie in binary
        (0.0005, 3, "0.001"),   // just above the tie in binary
        (2.675, 2, "2.67"),     // just below the tie in binary
        (0.09375, 4, "0.0938"), // an exact tie: to even (up)
        (0.03125, 4, "0.0312"), // an exact tie: to even (down)
        (-0.0, 3, "0"),
        (-0.0004, 3, "0"), // rounds to -0
        (10.0, 3, "10"),
        (1.5, 3, "1.5"), // trailing zeros stripped
        (-12.30001, 3, "-12.3"),
    ];
    for (v, places, want) in cases {
        assert_eq!(num(v, places).expect("formatted"), want, "{v} at {places}");
    }
}

#[test]
fn numbers_need_one_decimal() {
    assert!(num(1.0, 0).is_err());
}

// ---------------------------------------------------------------- Grbl

#[test]
fn grbl_manual_spindle() {
    let text = write(&job(), &slot(), &grbl(), None, false);
    let want = format!(
        "{GRBL_HEAD}(Switch spindle on BY HAND: 18000 rpm)\n\
         (Zero: X0 Y0 = front-left stock corner, Z0 = stock top)\n\
         G21 G90 G17 G94\n\
         G0 Z5\n\
         (cut)\n\
         G0 X10 Y10\n\
         G1 Z-1 F100\n\
         G1 X20 F300\n\
         G0 Z5\n\
         G0 X0 Y0\n\
         M2\n"
    );
    assert_eq!(text, want);
}

#[test]
fn grbl_spindle_by_gcode() {
    let j = PostJob {
        spindle_by_gcode: true,
        ..job()
    };
    let text = write(&j, &slot(), &grbl(), None, false);
    let want = format!(
        "{GRBL_HEAD}(Spindle: 18000 rpm, set by G-code)\n\
         (Zero: X0 Y0 = front-left stock corner, Z0 = stock top)\n\
         G21 G90 G17 G94\n\
         G0 Z5\n\
         M3 S18000\n\
         G4 P3\n\
         (cut)\n\
         G0 X10 Y10\n\
         G1 Z-1 F100\n\
         G1 X20 F300\n\
         G0 Z5\n\
         G0 X0 Y0\n\
         M5\n\
         M2\n"
    );
    assert_eq!(text, want);
}

#[test]
fn precision_applies_to_xyz_only() {
    let moves = [
        mv(10.123_456, 0.0, 5.0, None),
        mv(10.123_456, 0.0, -1.0, Some(123.456_78)),
    ];
    let three = write(&job(), &moves, &grbl(), Some(3), false);
    assert!(three.contains("\nG0 X10.123 Y0\n"), "{three}");
    assert!(three.contains("\nG1 Z-1 F123.457\n"), "{three}");
    let five = write(&job(), &moves, &grbl(), Some(5), false);
    assert!(five.contains("\nG0 X10.12346 Y0\n"), "{five}");
    assert!(five.contains("\nG1 Z-1 F123.457\n"), "{five}"); // F keeps the dialect's 3
    assert!(five.contains("\nG0 Z5\n")); // so does the safe Z
}

#[test]
fn an_axis_is_written_again_when_its_unrounded_value_moved_half_a_unit() {
    let moves = [
        mv(0.0, 0.0, -1.0, Some(100.0)),
        mv(1.0, 0.0, -1.0004, Some(100.0)), // Z within half a unit of 3 decimals: not written
        mv(2.0, 0.0, -1.0006, Some(100.0)), // beyond it: written
        mv(2.0, 0.0, -1.0006, Some(100.0)), // nothing moved: no line
    ];
    let text = write(&job(), &moves, &grbl(), None, false);
    let body: Vec<&str> = lines(&text)
        .into_iter()
        .skip_while(|l| *l != "(cut)")
        .collect();
    assert_eq!(
        body,
        [
            "(cut)",
            "G1 X0 Y0 Z-1 F100",
            "G1 X1",
            "G1 X2 Z-1.001",
            "G0 X0 Y0",
            "M2"
        ]
    );
}

#[test]
fn the_air_frame_goes_around_the_cuts() {
    let j = PostJob {
        air_frame: true,
        ..job()
    };
    let text = write(&j, &slot(), &grbl(), None, false);
    let all = lines(&text);
    assert!(all.iter().all(|l| l.chars().count() <= 70));
    let start = all
        .iter()
        .position(|l| l.starts_with("(AIR FRAME: one pass"))
        .expect("the frame");
    let moves_at = all
        .iter()
        .position(|l| *l == "G0 X10 Y10")
        .expect("frame start");
    assert!(start < moves_at);
    let frame_end = all
        .iter()
        .position(|l| *l == "(AIR FRAME done: the job starts)")
        .expect("frame end");
    assert_eq!(
        all[moves_at..=frame_end],
        [
            "G0 X10 Y10",
            "G0 Z3",
            "G1 X20 F300", // the first cut along the stock, not the plunge's 100
            "G1 Y10",
            "G1 X10",
            "G1 Y10",
            "G0 Z5",
            "G4 P3",
            "(AIR FRAME done: the job starts)"
        ]
    );
    // after the frame every axis and the feed are named again (Z stayed at the safe height)
    assert_eq!(
        all[frame_end + 1..],
        [
            "(cut)",
            "G0 X10 Y10",
            "G1 Z-1 F100",
            "G1 X20 F300",
            "G0 Z5",
            "G0 X0 Y0",
            "M2"
        ]
    );
    // the spindle stays off during the frame when G-code switches it
    let by_gcode = PostJob {
        spindle_by_gcode: true,
        ..j
    };
    let text = write(&by_gcode, &slot(), &grbl(), None, false);
    let m3 = text.find("M3 S18000").expect("M3");
    assert!(text.find("(AIR FRAME done").expect("frame") < m3);
    assert!(text.contains("spindle off [it starts after the frame]")); // parentheses become brackets
}

#[test]
fn no_air_frame_without_cuts() {
    let j = PostJob {
        air_frame: true,
        ..job()
    };
    let rapids = [mv(1.0, 1.0, 5.0, None)];
    let text = write(&j, &rapids, &grbl(), None, false);
    assert!(!text.contains("AIR FRAME"));
}

#[test]
fn long_comments_wrap_to_the_line_limit() {
    let long = format!("a label {}", "long ".repeat(20));
    let moves = slot();
    let paths = [PostPath {
        label: &long,
        moves: &moves,
    }];
    let text = write_gcode(&job(), &paths, &grbl(), None, false).expect("written");
    let labels: Vec<&str> = lines(&text)
        .into_iter()
        .filter(|l| l.starts_with("(a label") || l.starts_with("(long"))
        .collect();
    assert_eq!(
        labels,
        [
            "(a label long long long long long long long long long long long long)",
            "(long long long long long long long long)"
        ]
    );
}

// ---------------------------------------------------------------- another dialect

#[test]
fn a_non_grbl_dialect_writes_its_own_words() {
    let j = PostJob {
        spindle_by_gcode: true,
        ..job()
    };
    let moves = [
        mv(10.123_46, 10.0, 5.0, None),
        mv(10.123_46, 10.0, -0.5, Some(50.0)),
        mv(20.0, 10.0, -0.5, Some(180.0)),
        mv(20.0, 10.0, 5.0, None),
    ];
    let text = write(&j, &moves, &other(), None, false);
    let want = "; Job: t\n\
                ; Material: mdf, 50 x 40 x 6 mm\n\
                ; Tool: flat-4mm-2f, D=4 mm\n\
                ; Spindle: 18000 rpm, set by G-code\n\
                ; Zero: X0 Y0 = front-left stock corner, Z0 = stock top\n\
                G21 G90 G17 G94\n\
                G0 Z5\n\
                M3 S18000\n\
                G4 P3000\n\
                ; cut\n\
                G0 X10.1235 Y10\n\
                G1 Z-0.5 F50\n\
                G1 X20 F180\n\
                G0 Z5\n\
                G0 X0 Y0\n\
                M5\n\
                M30\n";
    assert_eq!(text, want);
    // the air frame waits in ms too
    let framed = PostJob {
        air_frame: true,
        ..j
    };
    let text = write(&framed, &moves, &other(), None, false);
    assert_eq!(text.matches("\nG4 P3000\n").count(), 2);
    assert!(
        lines(&text)
            .iter()
            .all(|l| l.chars().count() <= 64 && !l.starts_with('('))
    );
}

#[test]
fn no_spin_up_dwell_when_the_controller_waits_by_itself() {
    let toml = other_toml().replace("spin_up_s = 3", "spin_up_s = 0");
    let d = Dialect::from_toml(&toml).expect("spin_up_s = 0");
    let j = PostJob {
        spindle_by_gcode: true,
        ..job()
    };
    let text = write(&j, &slot(), &d, None, false);
    assert!(text.contains("\nG0 Z5\nM3 S18000\n; cut\n"), "{text}");
    assert!(!text.contains("G4"));
}

// ---------------------------------------------------------------- arcs

/// A plunge, then 15 cuts a 120th of a half turn apart on a circle of radius 10 around 0 0, counter-clockwise.
fn arc_moves() -> Vec<Move> {
    let mut moves = vec![mv(10.0, 0.0, 5.0, None), mv(10.0, 0.0, -1.0, Some(100.0))];
    for k in 1..=15 {
        let a = f64::from(k) * std::f64::consts::PI / 120.0;
        moves.push(mv(10.0 * a.cos(), 10.0 * a.sin(), -1.0, Some(200.0)));
    }
    let end = moves[moves.len() - 1];
    moves.push(mv(end.x, end.y, 5.0, None));
    moves
}

#[test]
fn arcs_on_write_one_g3() {
    let j = PostJob {
        machine_arcs: true,
        ..job()
    };
    let text = write(&j, &arc_moves(), &grbl(), None, true);
    let body: Vec<&str> = lines(&text)
        .into_iter()
        .skip_while(|l| *l != "(cut)")
        .collect();
    assert_eq!(
        body,
        [
            "(cut)",
            "G0 X10 Y0",
            "G1 Z-1 F100",
            "G3 X9.239 Y3.827 I-10 J0 F200",
            "G0 Z5",
            "G0 X0 Y0",
            "M2"
        ]
    );
    // arcs off: every move a line
    let lines_only = write(&j, &arc_moves(), &grbl(), None, false);
    assert_eq!(lines_only.matches("\nG1 ").count(), 16);
    assert!(!lines_only.contains("G3"));
}

// ---------------------------------------------------------------- refusals

fn refused(
    job: &PostJob<'_>,
    moves: &[Move],
    d: &Dialect,
    precision: Option<i64>,
    arcs: bool,
) -> String {
    let paths = [PostPath {
        label: "cut",
        moves,
    }];
    match write_gcode(job, &paths, d, precision, arcs) {
        Err(PostError::Input(msg)) => msg,
        got => panic!("expected an input error, got {got:?}"),
    }
}

#[test]
fn a_precision_below_one_is_refused() {
    assert_eq!(
        refused(&job(), &slot(), &grbl(), Some(0), false),
        "G-code precision: 0 decimals, at least 1 are needed"
    );
    assert!(refused(&job(), &slot(), &grbl(), Some(101), false).contains("at most 100"));
}

#[test]
fn a_move_line_over_the_limit_is_refused() {
    let moves = [mv(10.123_456_789, 20.123_456_789, 5.0, None)];
    let msg = refused(&job(), &moves, &grbl(), Some(60), false);
    // 5 header comments, the preamble, G0 Z<safe>, the label: the move is line 9
    assert!(msg.starts_with("G-code line 9 is "), "{msg}");
    assert!(
        msg.contains(" characters long, the grbl dialect allows 70: 'G0 X10.1234567"),
        "{msg}"
    );
}

#[test]
fn arcs_need_the_profile_and_the_dialect() {
    let msg = refused(&job(), &arc_moves(), &grbl(), None, true);
    assert_eq!(
        msg,
        "arc output: the profile of test-mill does not say that its controller runs G2/G3 (arcs = true)"
    );
    let flat = Dialect::from_toml(&replaced(&[("expressible = true", "expressible = false")]))
        .expect("no arcs");
    let j = PostJob {
        machine_arcs: true,
        ..job()
    };
    assert_eq!(
        refused(&j, &arc_moves(), &flat, None, true),
        "arc output: the dialect grbl of test-mill cannot write G2/G3 (arcs.expressible = false)"
    );
    // arcs off: the same dialect writes lines
    assert!(write(&j, &arc_moves(), &flat, None, false).contains("G1 "));
}

#[test]
fn the_dialect_decimals_must_be_one_to_a_hundred() {
    for decimals in [0, 101] {
        let mut d = grbl();
        d.format.decimals = decimals;
        assert_eq!(
            refused(&job(), &slot(), &d, Some(3), false),
            format!("the dialect grbl writes {decimals} decimals, 1 to 100 are needed")
        );
    }
}

// ---------------------------------------------------------------- post() from the domain model

fn mill_machine(dialect: &str) -> Machine {
    Machine {
        id: "test-mill".to_owned(),
        title: "Test mill".to_owned(),
        kind: MachineKind::Mill,
        controller: "grbl".to_owned(),
        software: "-".to_owned(),
        work_area: vec![400.0, 400.0, 75.0],
        docs: String::new(),
        mill: Some(MillSpec {
            tools: "mill".to_owned(),
            clamp_area: vec![0.0, 0.0, 400.0, 400.0],
            spindle: "router".to_owned(),
            spindle_rpm: [10000, 30000],
            spindle_control: SpindleControl::Gcode,
            collets: vec![6.35],
            max_feed: 5000.0,
            rapid_feed: 5000.0,
            max_spoilboard_cut: 1.0,
            safe_z: 5.0,
            rapid_feed_z: None,
            acceleration: None,
            z_acceleration: None,
            junction_deviation: None,
            arcs: true,
            dialect: dialect.to_owned(),
        }),
        laser: None,
    }
}

fn tool(id: &str) -> Tool {
    Tool {
        id: id.to_owned(),
        tool_type: ToolType::Flat,
        diameter: 4.0,
        flutes: 2,
        flute_length: 12.0,
        presets: BTreeMap::new(),
        owned: false,
        angle: None,
        tip_flat: 0.0,
        shank_diameter: None,
        verify: String::new(),
    }
}

fn ctx() -> PostContext {
    PostContext {
        job_name: "t".to_owned(),
        machine: mill_machine("grbl"),
        stock: Stock {
            size_x: 50.0,
            size_y: 40.0,
            thickness: 6.0,
            material: "mdf".to_owned(),
            origin: [2.5, 1.25],
        },
        tool: tool("flat-4mm-2f"),
        air_frame: true,
        arcs: true,
        precision: 3,
    }
}

fn toolpath(tool_id: &str, label: &str, moves: Vec<Move>) -> Toolpath {
    Toolpath {
        tool_id: tool_id.to_owned(),
        rpm: 18000,
        moves,
        label: label.to_owned(),
        findings: Vec::new(),
    }
}

#[test]
fn post_writes_what_write_gcode_writes() {
    let c = ctx();
    let tps = [
        toolpath("flat-4mm-2f", "slot", slot()),
        toolpath("flat-4mm-2f", "arc", arc_moves()),
    ];
    let text = post(&c, &tps, &grbl()).expect("posted");
    let zero = c.stock.zero();
    assert!(
        zero.contains("2.5 mm right of and 1.25 mm behind"),
        "{zero}"
    );
    let j = PostJob {
        zero: &zero,
        spindle_by_gcode: true,
        machine_arcs: true,
        air_frame: true,
        ..job()
    };
    let paths = [
        PostPath {
            label: "slot",
            moves: &tps[0].moves,
        },
        PostPath {
            label: "arc",
            moves: &tps[1].moves,
        },
    ];
    let want = write_gcode(&j, &paths, &grbl(), Some(3), true).expect("written");
    assert_eq!(text, want);
    // what the context switched on shows up in the text
    assert!(text.contains("(AIR FRAME done: the job starts)"));
    assert!(text.contains("\nM3 S18000\n"));
    assert!(text.contains("\nG3 X"), "{text}");
}

#[test]
fn post_uses_the_context_precision() {
    let c = PostContext {
        precision: 5,
        arcs: false,
        air_frame: false,
        ..ctx()
    };
    let moves = vec![
        mv(10.123_456, 0.0, 5.0, None),
        mv(10.123_456, 0.0, -1.0, Some(100.0)),
    ];
    let tps = [toolpath("flat-4mm-2f", "cut", moves)];
    let text = post(&c, &tps, &grbl()).expect("posted");
    assert!(text.contains("\nG0 X10.12346 Y0\n"), "{text}");
}

fn post_refused(c: &PostContext, tps: &[Toolpath], d: &Dialect) -> PostError {
    match post(c, tps, d) {
        Err(e) => e,
        Ok(text) => panic!("expected a refusal, got {text}"),
    }
}

#[test]
fn post_refuses_no_toolpath_and_several_tools() {
    let one_per_tool = "one G-code file per tool (tool changes are manual)";
    assert_eq!(
        post_refused(&ctx(), &[], &grbl()),
        PostError::Value(one_per_tool.to_owned())
    );
    let mixed = [
        toolpath("flat-4mm-2f", "a", slot()),
        toolpath("flat-2mm-2f", "b", slot()),
    ];
    assert_eq!(
        post_refused(&ctx(), &mixed, &grbl()),
        PostError::Value(one_per_tool.to_owned())
    );
}

#[test]
fn post_refuses_toolpaths_of_another_tool_than_the_context() {
    let tps = [toolpath("flat-2mm-2f", "a", slot())];
    assert_eq!(
        post_refused(&ctx(), &tps, &grbl()),
        PostError::Value(
            "the toolpaths are for tool flat-2mm-2f, the post context names tool flat-4mm-2f"
                .to_owned()
        )
    );
}

#[test]
fn post_refuses_a_machine_that_is_no_mill() {
    let c = PostContext {
        machine: Machine {
            kind: MachineKind::Laser,
            mill: None,
            laser: Some(LaserSpec {
                source: LaserSource::Diode,
                power_w: 10.0,
                motion: LaserMotion::Gantry,
                autofocus: false,
                handoff: "svg".to_owned(),
            }),
            ..mill_machine("grbl")
        },
        ..ctx()
    };
    let tps = [toolpath("flat-4mm-2f", "a", slot())];
    assert_eq!(
        post_refused(&c, &tps, &grbl()),
        PostError::Input("test-mill is a laser, not a mill".to_owned())
    );
}

#[test]
fn post_refuses_a_dialect_other_than_the_profiles() {
    let c = PostContext {
        machine: mill_machine("test-other"),
        ..ctx()
    };
    let tps = [toolpath("flat-4mm-2f", "a", slot())];
    assert_eq!(
        post_refused(&c, &tps, &grbl()),
        PostError::Input(
            "the dialect grbl is not the one the profile of test-mill names (test-other)"
                .to_owned()
        )
    );
}

#[test]
fn post_passes_on_what_write_gcode_refuses() {
    // the profile's arcs = false with the context's arcs on
    let mut machine = mill_machine("grbl");
    if let Some(m) = machine.mill.as_mut() {
        m.arcs = false;
    }
    let c = PostContext { machine, ..ctx() };
    let tps = [toolpath("flat-4mm-2f", "a", arc_moves())];
    let want = "arc output: the profile of test-mill does not say that its controller runs G2/G3 \
                (arcs = true)";
    assert_eq!(
        post_refused(&c, &tps, &grbl()),
        PostError::Input(want.to_owned())
    );
    // a precision of 0 from the context
    let c = PostContext {
        precision: 0,
        ..ctx()
    };
    assert_eq!(
        post_refused(&c, &tps, &grbl()),
        PostError::Input("G-code precision: 0 decimals, at least 1 are needed".to_owned())
    );
}
