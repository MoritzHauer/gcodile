// Headless runner for the bench comparison (bench/engines/gcarve.py): a spec JSON in, posted G-code files out.
// Written for cnc-gcodile against gcarve-core's public API; it is built only in bench/.cache, next to a local copy of
// gcarve, and nothing of gcarve is ever committed. Units in the spec are mm; gcarve-core works in inches.
//
//     gcarve-bench <spec.json> <out-dir>
//
// spec: {"mode": "vcarve" | "inlay", "contours": [{"points": [[x, y], ...], "closed": bool}],
//        "board": [w, h, t], "vbit": {"diameter", "angle"}, "clear_diameter": mm or null,
//        "depth", "stepdown", "feed", "plunge", "rpm", "safe_z", "retract_z", "glue_gap", "inlay_margin"}
// out-dir/result.json: {"files": [{"path", "tool", "half"}], "warnings": [...], "seconds", "mirror_x"}
use std::path::Path;
use std::time::Instant;

use gcarve_core::cam::{self, enforce_safe_rapids, Material, Op, OpType, Tool, ToolType};
use gcarve_core::geom::{pt, Contour, Node};
use gcarve_core::order::{optimize_order, order_toolpaths};
use gcarve_core::{find_post, post_jobs, Toolpath};
use serde_json::{json, Value};

const MM: f64 = 25.4;

fn num(v: &Value, key: &str) -> f64 {
    v.get(key).and_then(Value::as_f64).unwrap_or_else(|| panic!("spec: missing number {key}"))
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 3 {
        eprintln!("usage: gcarve-bench <spec.json> <out-dir>");
        std::process::exit(2);
    }
    let spec: Value = serde_json::from_str(&std::fs::read_to_string(&args[1]).expect("read spec")).expect("spec JSON");
    let out = Path::new(&args[2]);
    std::fs::create_dir_all(out).expect("out dir");

    let contours: Vec<Contour> = spec["contours"]
        .as_array()
        .expect("contours")
        .iter()
        .map(|c| Contour {
            nodes: c["points"]
                .as_array()
                .expect("points")
                .iter()
                .map(|p| Node::at(pt(p[0].as_f64().unwrap() / MM, p[1].as_f64().unwrap() / MM)))
                .collect(),
            closed: c["closed"].as_bool().unwrap_or(true),
        })
        .collect();
    let board = spec["board"].as_array().expect("board");
    let m = Material {
        kind: "wood".into(),
        w: board[0].as_f64().unwrap() / MM,
        h: board[1].as_f64().unwrap() / MM,
        t: board[2].as_f64().unwrap() / MM,
        safe_z: num(&spec, "safe_z") / MM,
        retract_z: num(&spec, "retract_z") / MM,
        post: "grbl-mm".into(),
        auto_feeds: false,
        ..Default::default()
    };
    let (feed, plunge, stepdown) = (num(&spec, "feed") / MM, num(&spec, "plunge") / MM, num(&spec, "stepdown") / MM);
    let rpm = num(&spec, "rpm") as i32;
    let vbit = Tool {
        name: "vbit".into(),
        kind: ToolType::VBit,
        diameter: num(&spec["vbit"], "diameter") / MM,
        angle: num(&spec["vbit"], "angle"),
        stepdown,
        feed_xy: feed,
        feed_z: plunge,
        rpm,
        flutes: 1,
        ..Default::default()
    };
    let clear = spec.get("clear_diameter").and_then(Value::as_f64).map(|d| Tool {
        name: "flat".into(),
        kind: ToolType::EndMill,
        diameter: d / MM,
        stepdown,
        feed_xy: feed,
        feed_z: plunge,
        rpm,
        flutes: 2,
        ..Default::default()
    });
    let mut tools = vec![vbit.clone()];
    tools.extend(clear.clone());
    let inlay = spec["mode"].as_str() == Some("inlay");
    let op = Op {
        kind: if inlay { OpType::Inlay } else { OpType::VCarve },
        name: "bench".into(),
        tool: 0,
        stepdown,
        flat_depth: num(&spec, "depth") / MM,
        glue_gap: spec.get("glue_gap").and_then(Value::as_f64).unwrap_or(0.0) / MM,
        inlay_margin: spec.get("inlay_margin").and_then(Value::as_f64).unwrap_or(0.0) / MM,
        clear_tool: if clear.is_some() { 1 } else { -1 },
        ..Default::default()
    };

    let t = Instant::now();
    let mut halves: Vec<(&str, Vec<Toolpath>)> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();
    if inlay {
        // generate_inlay keeps the "[female]" / "[male]" names (cam::generate renumbers them), so the two boards
        // can be told apart; the ordering generate would do is applied here per half.
        let r = cam::generate_inlay(&op, &vbit, &contours, &m, clear.as_ref());
        warnings.extend(r.warnings);
        let (mut male, mut female): (Vec<Toolpath>, Vec<Toolpath>) = r.paths.into_iter().partition(|p| p.name.contains("[male]"));
        for half in [&mut female, &mut male] {
            for tp in half.iter_mut() {
                optimize_order(tp, pt(0.0, 0.0));
                enforce_safe_rapids(tp, m.retract_z);
            }
            order_toolpaths(half, pt(0.0, 0.0));
        }
        halves.push(("female", female));
        halves.push(("male", male));
    } else {
        let r = cam::generate(&op, &vbit, &contours, &m, clear.as_ref());
        warnings.extend(r.warnings);
        halves.push(("", r.paths));
    }
    let post = find_post("grbl-mm").expect("grbl-mm post");
    let mut files = Vec::new();
    for (half, paths) in &halves {
        let dir = if half.is_empty() { out.to_path_buf() } else { out.join(half) };
        std::fs::create_dir_all(&dir).expect("half dir");
        let jobs = cam::build_jobs(std::slice::from_ref(&op), &tools, std::slice::from_ref(paths), &m, "bench");
        for o in post_jobs(&jobs, post) {
            let path = dir.join(&o.filename);
            std::fs::write(&path, &o.text).expect("write G-code");
            let tool = if o.filename.contains("flat") { "flat" } else { "vbit" };
            files.push(json!({"path": path.to_string_lossy(), "tool": tool, "half": half}));
        }
    }
    let seconds = t.elapsed().as_secs_f64();
    // the plug is mirrored about the design's centre line
    let (mut x0, mut x1) = (f64::INFINITY, f64::NEG_INFINITY);
    for c in &contours {
        for n in &c.nodes {
            x0 = x0.min(n.p.x);
            x1 = x1.max(n.p.x);
        }
    }
    let res = json!({"files": files, "warnings": warnings, "seconds": seconds, "mirror_x": (x0 + x1) * MM});
    std::fs::write(out.join("result.json"), serde_json::to_string_pretty(&res).unwrap()).expect("write result");
}
