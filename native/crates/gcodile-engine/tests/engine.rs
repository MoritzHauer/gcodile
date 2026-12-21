//! The two transports against the built binary, without Python: `call` (stdin or `--params`, the exit codes) and
//! `serve` (concurrency, progress, cancel, shutdown, EOF). The recorded goldens run in `tests/test_golden_v3_rust.py`.
#![allow(clippy::disallowed_types, clippy::disallowed_methods)]

use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

fn bin() -> Command {
    let mut c = Command::new(env!("CARGO_BIN_EXE_gcodile-engine"));
    c.env(
        "GCODILE_DATA",
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../gcodile/data"),
    );
    c.env("GCODILE_ENGINE_LOG_DIR", scratch("logs"));
    c.env("GCODILE_ENGINE_TEST_METHODS", "1");
    c
}

fn scratch(name: &str) -> PathBuf {
    let dir = std::env::temp_dir()
        .join(format!("gcodile-engine-test-{}", std::process::id()))
        .join(name);
    std::fs::create_dir_all(&dir).expect("scratch folder");
    dir
}

fn rect(x0: f64, y0: f64, x1: f64, y1: f64) -> Value {
    json!([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
}

fn sign() -> Value {
    json!({"format": "gcodile-job", "version": 1, "units": "mm", "name": "sign",
        "stock": {"width": 70, "height": 50, "thickness": 6}, "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
        "options": {"tabs": true, "air_frame": false},
        "operations": [{"kind": "cut_out", "id": "outline", "label": "Outline", "open": false,
                        "outer": rect(8.0, 8.0, 62.0, 42.0), "holes": []},
                       {"kind": "pocket", "id": "frame", "label": "Frame", "depth": 2, "open": false,
                        "outer": rect(15.0, 15.0, 55.0, 32.0), "holes": []}]})
}

struct Run {
    code: i32,
    stdout: String,
    stderr: String,
}

fn call(args: &[&str], stdin: &str) -> Run {
    let mut child = bin()
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn");
    child
        .stdin
        .take()
        .expect("stdin")
        .write_all(stdin.as_bytes())
        .expect("write");
    let out = child.wait_with_output().expect("wait");
    Run {
        code: out.status.code().expect("exit code"),
        stdout: String::from_utf8_lossy(&out.stdout).into_owned(),
        stderr: String::from_utf8_lossy(&out.stderr).into_owned(),
    }
}

fn answer(r: &Run) -> Value {
    assert_eq!(
        r.stdout.lines().count(),
        1,
        "one JSON line on stdout: {}",
        r.stdout
    );
    serde_json::from_str(r.stdout.trim()).expect("JSON")
}

#[test]
fn call_reads_stdin_and_blank_params_are_an_empty_object() {
    let r = call(&["call", "library.list"], "");
    assert_eq!(r.code, 0, "{}", r.stderr);
    assert_eq!(answer(&r)["ok"], true);
    let r = call(&["call", "job.validate"], &sign().to_string());
    assert_eq!(r.code, 0);
    assert_eq!(answer(&r)["ok"], true);
    // as the host kit starts it
    let r = call(&["engine", "call", "engine.hello"], "{\"protocols\": [3]}");
    assert_eq!((r.code, answer(&r)["protocols"].clone()), (0, json!([3])));
}

#[test]
fn call_exit_codes_follow_the_error_model() {
    // refused: a result with ok false
    let mut refused = sign();
    refused["operations"][0]["outer"] = rect(1.0, 8.0, 62.0, 42.0);
    let r = call(&["call", "job.validate"], &refused.to_string());
    assert_eq!(r.code, 1);
    let a = answer(&r);
    assert_eq!(
        (a["ok"].clone(), a["findings"][0]["code"].clone()),
        (json!(false), json!("job.region.off_stock"))
    );
    // bad request: not a job, an unknown method, params that are no JSON (NaN above all), params that are no object
    for (args, input, code) in [
        (vec!["call", "job.validate"], "{\"format\": \"x\"}", -32602),
        (vec!["call", "job.nope"], "{}", -32601),
        (vec!["call", "job.validate"], "{\"a\": NaN}", -32700),
        (vec!["call", "job.validate"], "[1]", -32602),
    ] {
        let r = call(&args, input);
        assert_eq!(
            (r.code, answer(&r)["error"]["code"].clone()),
            (2, json!(code)),
            "{input}"
        );
    }
    // gcode.check on a laser: the caller's mistake (a bad request, as in Python), not an engine fault
    let check = json!({"text": "G21\nG90\n", "machine": "cloudray-mp60", "tool": "flat-4mm-2f",
        "stock": {"width": 10, "height": 10, "thickness": 3}});
    let r = call(&["call", "gcode.check"], &check.to_string());
    assert_eq!(
        (r.code, answer(&r)["error"]["code"].clone()),
        (2, json!(-32602))
    );
    assert!(
        answer(&r)["error"]["message"]
            .as_str()
            .expect("message")
            .contains("is a laser, not a mill")
    );
    // job.package without an out_dir
    let r = call(&["call", "job.package"], &sign().to_string());
    assert_eq!(r.code, 2);
    assert!(
        answer(&r)["error"]["message"]
            .as_str()
            .expect("message")
            .contains("needs an out_dir")
    );
}

#[test]
fn call_writes_progress_lines_to_stderr_and_the_files_to_out() {
    let out = scratch("package");
    let r = call(
        &["call", "job.package", "--out", out.to_str().expect("utf-8")],
        &sign().to_string(),
    );
    assert_eq!(r.code, 0, "{}", r.stderr);
    let steps: Vec<Value> = r
        .stderr
        .lines()
        .map(|l| {
            serde_json::from_str(l.strip_prefix("gcodile-progress ").expect("prefix"))
                .expect("JSON")
        })
        .collect();
    assert!(
        steps.len() >= 4 && steps[0]["step"] == "Reading the drawing",
        "{:?}",
        r.stderr
    );
    let a = answer(&r);
    assert_eq!(a["ok"], true);
    for art in a["artefacts"].as_array().expect("artefacts") {
        assert!(
            out.join(art["name"].as_str().expect("name")).is_file(),
            "{art}"
        );
    }
    let nc = std::fs::read_to_string(out.join("sign.nc")).expect("nc");
    assert!(nc.is_ascii() && nc.contains("G21"));
    let stages = std::fs::read_dir(&out)
        .expect("dir")
        .flatten()
        .filter(|e| {
            e.file_name()
                .to_string_lossy()
                .starts_with(".gcodile-stage-")
        })
        .count();
    assert_eq!(stages, 0);
}

fn session(args: &[&str]) -> (Child, BufReader<std::process::ChildStdout>) {
    let mut child = bin()
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn");
    let out = BufReader::new(child.stdout.take().expect("stdout"));
    (child, out)
}

fn send(child: &mut Child, msg: &Value) {
    let stdin = child.stdin.as_mut().expect("stdin");
    writeln!(stdin, "{msg}").expect("write");
    stdin.flush().expect("flush");
}

fn next(out: &mut BufReader<std::process::ChildStdout>) -> Value {
    let mut line = String::new();
    out.read_line(&mut line).expect("read");
    assert!(!line.is_empty(), "the session ended");
    serde_json::from_str(line.trim()).expect("a JSON message")
}

/// The next answer (a message with an id), the notifications before it collected.
fn answer_of(out: &mut BufReader<std::process::ChildStdout>, notes: &mut Vec<Value>) -> Value {
    loop {
        let m = next(out);
        if m.get("method").is_some() {
            notes.push(m);
        } else {
            return m;
        }
    }
}

fn req(id: Value, method: &str, params: &Value) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
}

#[test]
fn serve_answers_requests_malformed_lines_and_shutdown() {
    let (mut child, mut out) = session(&["serve"]);
    let mut notes = Vec::new();
    send(
        &mut child,
        &req(
            json!(1),
            "engine.hello",
            &json!({"client": {"name": "t", "version": "0"}}),
        ),
    );
    let hello = answer_of(&mut out, &mut notes);
    assert_eq!(
        (hello["id"].clone(), hello["result"]["protocols"].clone()),
        (json!(1), json!([3]))
    );
    send(&mut child, &req(json!("a"), "job.validate", &sign()));
    let v = answer_of(&mut out, &mut notes);
    assert_eq!(
        (v["id"].clone(), v["result"]["ok"].clone()),
        (json!("a"), json!(true))
    );
    assert!(
        notes
            .iter()
            .any(|n| n["method"] == "$/progress" && n["params"]["token"] == "a"),
        "{notes:?}"
    );
    // a line that is no JSON, a float id, a batch, a missing method
    let stdin = child.stdin.as_mut().expect("stdin");
    stdin.write_all(b"not json\n{\"jsonrpc\":\"2.0\",\"id\":1.5,\"method\":\"x\"}\n[1]\n{\"jsonrpc\":\"2.0\",\"id\":9}\n").expect("write");
    stdin.flush().expect("flush");
    let codes: Vec<(Value, Value)> = (0..4)
        .map(|_| {
            let m = next(&mut out);
            (m["id"].clone(), m["error"]["code"].clone())
        })
        .collect();
    assert_eq!(
        codes,
        [
            (Value::Null, json!(-32700)),
            (Value::Null, json!(-32600)),
            (Value::Null, json!(-32600)),
            (json!(9), json!(-32600))
        ]
    );
    send(&mut child, &req(json!(2), "engine.shutdown", &json!({})));
    let bye = answer_of(&mut out, &mut notes);
    assert_eq!(bye["result"]["ok"], true);
    assert!(child.wait().expect("wait").success());
}

/// A string id may hold any character, NUL too (`\u0000`): the session answers it and goes on.
#[test]
fn serve_answers_an_id_with_a_nul_character() {
    let (mut child, mut out) = session(&["serve"]);
    let mut notes = Vec::new();
    send(
        &mut child,
        &req(json!("a\u{0}b"), "library.list", &json!({})),
    );
    let got = answer_of(&mut out, &mut notes);
    assert_eq!(got["id"], json!("a\u{0}b"));
    assert!(got.get("result").is_some(), "{got}");
    send(&mut child, &req(json!(2), "library.list", &json!({})));
    assert_eq!(answer_of(&mut out, &mut notes)["id"], json!(2));
    drop(child.stdin.take());
    assert!(child.wait().expect("wait").success());
}

#[test]
fn serve_runs_requests_at_once_and_cancels_one() {
    let (mut child, mut out) = session(&["serve"]);
    let mut notes = Vec::new();
    send(
        &mut child,
        &req(json!(1), "test.slow", &json!({"seconds": 60})),
    );
    // the same id is refused while it runs
    send(&mut child, &req(json!(1), "library.list", &json!({})));
    let first = answer_of(&mut out, &mut notes);
    assert_eq!(
        (first["id"].clone(), first["error"]["code"].clone()),
        (json!(1), json!(-32600))
    );
    assert!(
        first["error"]["message"]
            .as_str()
            .expect("message")
            .contains("still running")
    );
    // another request is answered while the first runs
    send(
        &mut child,
        &req(
            json!(2),
            "library.get",
            &json!({"kind": "dialect", "id": "grbl"}),
        ),
    );
    let second = answer_of(&mut out, &mut notes);
    assert_eq!(
        (second["id"].clone(), second["result"]["id"].clone()),
        (json!(2), json!("grbl"))
    );
    send(
        &mut child,
        &json!({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 1}}),
    );
    let cancelled = answer_of(&mut out, &mut notes);
    assert_eq!(
        (
            cancelled["id"].clone(),
            cancelled["error"]["code"].clone(),
            cancelled["error"]["message"].clone()
        ),
        (json!(1), json!(-32800), json!("cancelled"))
    );
    // the id may be used again afterwards
    send(&mut child, &req(json!(1), "job.validate", &sign()));
    assert_eq!(answer_of(&mut out, &mut notes)["result"]["ok"], true);
    drop(child.stdin.take());
    assert!(child.wait().expect("wait").success());
}

#[test]
fn serve_cancels_running_requests_at_eof_and_leaves_nothing_of_the_job() {
    let dir = scratch("eof");
    let (mut child, mut out) = session(&["serve", "--out", dir.to_str().expect("utf-8")]);
    let mut gone = sign();
    gone["name"] = json!("gone");
    std::fs::write(dir.join("gone.nc"), "stale").expect("a file of an earlier run");
    let mut p = req(json!(1), "job.package", &gone);
    p["out_dir"] = json!(dir.to_str().expect("utf-8"));
    send(&mut child, &p);
    send(
        &mut child,
        &req(json!(2), "test.slow", &json!({"seconds": 60})),
    );
    // wait for the slow request's progress notification: it runs, and EOF now cancels everything that runs
    loop {
        let m = next(&mut out);
        if m["method"] == "$/progress" && m["params"]["token"] == 2 {
            break;
        }
    }
    drop(child.stdin.take());
    let start = Instant::now();
    let mut rest = String::new();
    out.read_to_string(&mut rest).expect("read");
    assert!(child.wait().expect("wait").success());
    assert!(start.elapsed() < Duration::from_secs(60));
    let names: Vec<String> = std::fs::read_dir(&dir)
        .expect("dir")
        .flatten()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    assert!(
        names.iter().all(|n| !n.starts_with("gone"))
            && names.iter().all(|n| !n.starts_with(".gcodile-stage-")),
        "{names:?}"
    );
}

#[test]
fn an_unknown_tool_is_a_bad_request_with_a_finding() {
    let r = call(
        &["call", "gcode.check"],
        "{\"text\": \"G21\", \"machine\": \"shapeoko-3-xxl\", \"tool\": \"nope\", \"stock\": {\"width\": 1, \"height\": 1, \"thickness\": 1}}",
    );
    assert_eq!(r.code, 2);
    assert_eq!(
        answer(&r)["error"]["data"]["findings"][0]["code"],
        "job.input"
    );
}

#[test]
fn a_fault_and_a_refusal_come_out_as_the_error_model_says() {
    let r = call(&["call", "test.fault"], "");
    assert_eq!(r.code, 3);
    let e = &answer(&r)["error"];
    assert_eq!(e["code"], -32603);
    let log = e["data"]["log"].as_str().expect("a log path");
    assert!(
        std::fs::read_to_string(log)
            .expect("the log")
            .contains("a deliberate fault for the tests")
    );
    assert!(
        e["data"]["trace_id"]
            .as_str()
            .is_some_and(|t| t.len() == 16)
    );
    let r = call(&["call", "test.refuse"], "");
    assert_eq!((r.code, answer(&r)["ok"].clone()), (1, json!(false)));
    // not registered without the variable
    let mut c = bin();
    c.env_remove("GCODILE_ENGINE_TEST_METHODS")
        .args(["call", "test.fault"]);
    let out = c.stdin(Stdio::null()).output().expect("run");
    assert_eq!(out.status.code(), Some(2));
}
