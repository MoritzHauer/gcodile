//! Runs the zero-WASI component smoke (`gcodile-component-smoke`, WIT world `gcodile:smoke/smoke`) in Wasmtime with
//! an empty linker and measures, per call, the fuel it burns and the peak linear memory it grows to (ADR 0014,
//! roadmap phase 4 step 4). Each call runs in a fresh instance, so its memory is its own.
//!
//!   gcodile-component-host <smoke.component.wasm> <repo root>
//!
//! The cases are the B2 ones of tests/golden/: the medial axis of medial.json's `b2-simplified` shape, and the
//! independent checker on `b2-vcarve-plain/expected.nc.gz`. A few small cases first prove the answers are right.
//!
//! Then the whole jobs (phase 5a): the `build` export on the golden inputs `gcodile-wasm/node/run_jobs.mjs` runs,
//! each twice (the checker on, as recorded, and `check: false`), with no fuel or memory cap and the answer held to the
//! golden with the tiers of run_jobs.mjs (below). Every call is printed against SolidCraft's plugin limits.
//!
//! A host-side measuring tool, never shipped and never built for wasm32: it reads files and the clock, which
//! native/clippy.toml bans for the kernels.
#![allow(clippy::disallowed_methods, clippy::disallowed_types)]

use std::io::Read;
use std::path::Path;
use std::time::Instant;

use serde_json::{Value, json};
use wasmtime::component::{Component, Linker, Val};
use wasmtime::error::Context;
use wasmtime::{Config, Engine, ResourceLimiter, Result, Store, bail, ensure};

/// Tracks the largest linear memory the guest asks for.
#[derive(Default)]
struct Peak {
    bytes: usize,
}

impl ResourceLimiter for Peak {
    fn memory_growing(
        &mut self,
        _current: usize,
        desired: usize,
        _max: Option<usize>,
    ) -> Result<bool> {
        self.bytes = self.bytes.max(desired);
        Ok(true)
    }

    fn table_growing(
        &mut self,
        _current: usize,
        _desired: usize,
        _max: Option<usize>,
    ) -> Result<bool> {
        Ok(true)
    }
}

struct Measured {
    result: Val,
    fuel: u64,
    peak: usize,
    seconds: f64,
}

struct Host {
    engine: Engine,
    component: Component,
    linker: Linker<Peak>,
}

impl Host {
    fn call(&self, name: &str, args: &[Val]) -> Result<Measured> {
        let mut store = Store::new(&self.engine, Peak::default());
        store.limiter(|p| p);
        store.set_fuel(u64::MAX)?;
        let instance = self.linker.instantiate(&mut store, &self.component)?;
        let func = instance
            .get_func(&mut store, name)
            .with_context(|| format!("no export {name}"))?;
        let mut results = [Val::Bool(false)];
        let t0 = Instant::now();
        func.call(&mut store, args, &mut results)?;
        let seconds = t0.elapsed().as_secs_f64();
        let fuel = u64::MAX - store.get_fuel()?;
        let [result] = results;
        Ok(Measured {
            result,
            fuel,
            peak: store.data().bytes,
            seconds,
        })
    }
}

fn ok_value(v: Val) -> Result<Val> {
    match v {
        Val::Result(Ok(Some(inner))) => Ok(*inner),
        Val::Result(Err(Some(e))) => bail!("refused: {e:?}"),
        other => bail!("unexpected answer {other:?}"),
    }
}

fn ok_string(v: Val) -> Result<String> {
    match ok_value(v)? {
        Val::String(s) => Ok(s),
        other => bail!("not a string: {other:?}"),
    }
}

/// (line count, point count, min rho, max rho) of a `list<medial-path>`.
fn medial_summary(v: Val) -> Result<(usize, usize, f64, f64)> {
    let Val::List(paths) = ok_value(v)? else {
        bail!("not a list")
    };
    let (mut points, mut lo, mut hi) = (0, f64::INFINITY, f64::NEG_INFINITY);
    for p in &paths {
        let Val::Record(fields) = p else {
            bail!("not a record")
        };
        for (name, value) in fields {
            match (name.as_str(), value) {
                ("xy", Val::List(xy)) => points += xy.len(),
                ("rho", Val::List(rho)) => {
                    for r in rho {
                        let Val::Float64(r) = r else {
                            bail!("rho not f64")
                        };
                        lo = lo.min(*r);
                        hi = hi.max(*r);
                    }
                }
                _ => {}
            }
        }
    }
    Ok((paths.len(), points, lo, hi))
}

fn read_text(path: &Path) -> Result<String> {
    let bytes = std::fs::read(path).with_context(|| path.display().to_string())?;
    if path.extension().is_some_and(|e| e == "gz") {
        let mut s = String::new();
        flate2::read::GzDecoder::new(&bytes[..]).read_to_string(&mut s)?;
        Ok(s)
    } else {
        Ok(String::from_utf8(bytes)?)
    }
}

fn read_json(path: &Path) -> Result<Value> {
    Ok(serde_json::from_str(&read_text(path)?)?)
}

fn report(what: &str, m: &Measured) {
    println!(
        "{what}: fuel {:.1} M, peak linear memory {:.1} MiB ({} pages), {:.2} s",
        m.fuel as f64 / 1e6,
        m.peak as f64 / (1024.0 * 1024.0),
        m.peak / 65536,
        m.seconds
    );
}

/// SolidCraft's plugin limits (docs/architecture/target/adapters.md): fuel default and ceiling, memory default and ceiling.
const FUEL_DEFAULT: u64 = 10_000_000;
const FUEL_CEILING: u64 = 100_000_000_000;
const MEM_DEFAULT: usize = 64 << 20;
const MEM_CEILING: usize = 128 << 20;

const CELL: f64 = 0.05;
const DEEPEST_TOL: f64 = 1e-5;
const VOLUME_SHARE: f64 = 0.01;
const OFF_CELLS: f64 = 0.1;
const CHECK_VALUE: f64 = 1e-3;
const RUNTIME_SHARE: f64 = 0.01;

/// A whole-job golden case of run_jobs.mjs: its pinned toolpath labels (label, tier) and whether its pockets take the
/// recorded relief from `prepared.json`.
struct JobCase {
    name: &'static str,
    label: &'static str,
    pinned: &'static [(&'static str, &'static str)],
    pockets: bool,
}

const PLAN: &[(&str, &str)] = &[("V carving: floor clearing", "plan"), ("V carving", "plan")];

const JOBS: &[JobCase] = &[
    JobCase {
        name: "heart-profile",
        label: "B1",
        pinned: &[],
        pockets: false,
    },
    JobCase {
        name: "pocket-and-trace",
        label: "pocket+trace",
        pinned: &[("holes pocket with islands", "pocket")],
        pockets: true,
    },
    JobCase {
        name: "star-clear",
        label: "star clear",
        pinned: PLAN,
        pockets: false,
    },
    JobCase {
        name: "b2-vcarve-plain",
        label: "B2-plain",
        pinned: &[],
        pockets: false,
    },
    JobCase {
        name: "b2-vcarve-clear",
        label: "B2-clear",
        pinned: PLAN,
        pockets: false,
    },
];

struct Library {
    machine_toml: String,
    tools_toml: String,
    materials_toml: String,
    dialect_toml: String,
}

/// `common.mjs:close`: an absolute tolerance.
fn close(a: f64, b: f64, tol: f64) -> bool {
    (a - b).abs() <= tol
}

/// `assertPlanFindings`' run time: within `share` of the recorded value.
fn within_share(a: f64, b: f64, share: f64) -> bool {
    (a - b).abs() <= share * b.abs()
}

/// run_jobs.mjs:assertFindings (values within `value_tol`) and, with `runtime_share`, assertPlanFindings' looser run time.
fn compare_findings(
    got: &Value,
    want: &Value,
    value_tol: f64,
    runtime_share: Option<f64>,
    what: &str,
) -> Result<()> {
    let (got, want) = (
        got.as_array().context("findings")?,
        want.as_array().context("want findings")?,
    );
    ensure!(
        got.len() == want.len(),
        "{what}: {} findings, recorded {}",
        got.len(),
        want.len()
    );
    let minutes = |f: &Value| -> Option<f64> {
        let t = f["text"].as_str()?.strip_prefix("Estimated run time ")?;
        t.split_whitespace().next()?.parse().ok()
    };
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        ensure!(
            g["level"] == w["level"] && g["code"] == w["code"],
            "{what} #{i}: {} {} != {} {}",
            g["level"],
            g["code"],
            w["level"],
            w["code"]
        );
        if let (Some(share), "check.info.runtime") =
            (runtime_share, w["code"].as_str().unwrap_or(""))
        {
            let (a, b) = (
                minutes(g).context("run time")?,
                minutes(w).context("run time")?,
            );
            ensure!(within_share(a, b, share), "{what}: run time {a} != {b}");
            continue;
        }
        ensure!(
            g["text"] == w["text"],
            "{what} #{i}: {} != {}",
            g["text"],
            w["text"]
        );
        match (g["value"].as_f64(), w["value"].as_f64()) {
            (None, None) => {}
            (Some(a), Some(b)) => ensure!(close(a, b, value_tol), "{what} #{i}: value {a} != {b}"),
            _ => bail!("{what} #{i}: value {} != {}", g["value"], w["value"]),
        }
    }
    ensure!(
        runtime_share.is_none() || got.iter().all(|f| f["code"] != "check.cut.too_deep"),
        "{what}: check.cut.too_deep"
    );
    Ok(())
}

/// The request of one case: the recorded `input.json` and the library as TOML text.
fn job_request(
    golden: &Path,
    lib: &Library,
    case: &JobCase,
    check: bool,
) -> Result<(Value, Value)> {
    let dir = golden.join(case.name);
    let mut job = read_json(&dir.join("input.json"))?;
    if case.pockets {
        // `prepare_pockets` (shapely) is Python's: the recorded relief is part of the pocket specs
        for p in read_json(&dir.join("prepared.json"))?["pockets"]
            .as_array()
            .context("pockets")?
        {
            let index = usize::try_from(p["index"].as_u64().context("index")?)?;
            ensure!(
                job["operations"][index]["label"] == p["label"],
                "{}: prepared {}",
                case.name,
                p["label"]
            );
            job["operations"][index]["clearance"] = p["clearance"].clone();
        }
    }
    let mut req = json!({
        "job": job,
        "machine_toml": lib.machine_toml,
        "tools_toml": lib.tools_toml,
        "materials_toml": lib.materials_toml,
        "dialect_toml": lib.dialect_toml,
    });
    if !check {
        req["check"] = json!(false);
    }
    Ok((req, job))
}

/// run_jobs.mjs's parity, per file: the files and tools as recorded; a file of strict toolpaths is the recorded
/// G-code byte for byte with the recorded findings and run time; a pinned file has the recorded findings (the
/// carved result against the recorded file for a V carving; run time within 1 %). The toolpath-by-toolpath move
/// comparison stays in run_jobs.mjs and the Rust parity tests.
fn check_job_answer(
    dir: &Path,
    lib: &Library,
    case: &JobCase,
    job: &Value,
    got: &Value,
) -> Result<Vec<String>> {
    let doc = read_json(&dir.join("toolpaths.json.gz"))?;
    // plan() notes of a pinned toolpath word for word; the job's own notes come first (run_jobs.mjs)
    let mut want_notes: Vec<Value> = job["notes"].as_array().cloned().unwrap_or_default();
    want_notes.extend(doc["notes"].as_array().cloned().unwrap_or_default());
    ensure!(
        got["notes"].as_array().cloned().unwrap_or_default() == want_notes,
        "{}: notes {} != {}",
        case.name,
        got["notes"],
        Value::Array(want_notes)
    );
    let recorded = read_json(&dir.join("findings.json"))?;
    let files = got["files"].as_array().context("files")?;
    let want_files = doc["files"].as_array().context("recorded files")?;
    ensure!(
        files.len() == want_files.len(),
        "{}: {} files, recorded {}",
        case.name,
        files.len(),
        want_files.len()
    );
    let tool_lib = gcodile_model::parse_tools_toml(&lib.tools_toml)?.0;
    let mut notes = Vec::new();
    for (file, entry) in files.iter().zip(want_files) {
        let nc = entry["nc_file"].as_str().context("nc_file")?;
        let want = &recorded["files"][nc];
        let where_ = format!("{}/{nc}", case.name);
        ensure!(
            file["tool_id"] == entry["tool_id"] && file["rpm"] == entry["toolpaths"][0]["rpm"],
            "{where_}: tool or rpm"
        );
        ensure!(
            file["toolpaths"].as_array().map(Vec::len)
                == entry["toolpaths"].as_array().map(Vec::len),
            "{where_}: toolpath count"
        );
        let tier_of = |l: &str| case.pinned.iter().find(|(p, _)| *p == l).map(|(_, t)| *t);
        let tiers: Vec<Option<&str>> = entry["toolpaths"]
            .as_array()
            .context("toolpaths")?
            .iter()
            .map(|t| tier_of(t["label"].as_str().unwrap_or("")))
            .collect();
        let text = read_text(&dir.join(nc))?;
        let gcode = file["gcode"].as_str().context("gcode")?;
        if tiers.iter().all(Option::is_none) {
            ensure!(
                gcode == text,
                "{where_}: the posted G-code differs from the recorded bytes ({} != {} characters)",
                gcode.len(),
                text.len()
            );
            compare_findings(&file["findings"], &want["findings"], 1e-6, None, &where_)?;
            ensure!(
                close(
                    file["minutes"].as_f64().context("minutes")?,
                    want["minutes"].as_f64().context("want")?,
                    1e-6
                ),
                "{where_}: minutes"
            );
            notes.push(format!("{nc}: G-code byte-identical"));
        } else if tiers.iter().all(|t| *t == Some("plan")) {
            let tool = tool_lib
                .get(entry["tool_id"].as_str().context("tool_id")?)
                .context("tool")?;
            let req = json!({
                "a": gcode, "b": text, "dialect_toml": lib.dialect_toml,
                "stock": entry["stock"], "tool": tool, "cell": CELL,
            });
            let c: Value = serde_json::from_str(
                &gcodile_wasm::job::carved_diff(&req.to_string())
                    .map_err(|e| wasmtime::format_err!("{e}"))?,
            )?;
            let f = |k: &str, i: usize| c[k][i].as_f64().unwrap_or(f64::NAN);
            let volume = (f("removed", 0) - f("removed", 1)).abs() / f("removed", 1);
            let (cut, off) = (
                c["cut"].as_f64().unwrap_or(0.0),
                c["off"].as_f64().unwrap_or(0.0),
            );
            ensure!(
                (f("deepest", 0) - f("deepest", 1)).abs() <= DEEPEST_TOL,
                "{where_}: deepest z"
            );
            ensure!(volume <= VOLUME_SHARE, "{where_}: removed volume {volume}");
            ensure!(off <= OFF_CELLS * cut, "{where_}: {off} of {cut} cells off");
            compare_findings(
                &file["findings"],
                &want["findings"],
                CHECK_VALUE,
                Some(RUNTIME_SHARE),
                &where_,
            )?;
            notes.push(format!(
                "{nc}: carved volume {:.4} %, {off} of {cut} cells off",
                100.0 * volume
            ));
        } else {
            // run_jobs.mjs: the checker's verdict as recorded, values within 1e-6, the run time within CHECK_VALUE
            compare_findings(&file["findings"], &want["findings"], 1e-6, None, &where_)?;
            ensure!(
                close(
                    file["minutes"].as_f64().context("minutes")?,
                    want["minutes"].as_f64().context("want")?,
                    CHECK_VALUE
                ),
                "{where_}: minutes"
            );
            notes.push(format!("{nc}: pocket exception, findings as recorded"));
        }
    }
    Ok(notes)
}

fn within(ok: bool) -> &'static str {
    if ok { "yes" } else { "NO" }
}

/// Every golden whole job through `build`, checker on and off, measured with no cap.
fn whole_jobs(host: &Host, golden: &Path, data: &Path) -> Result<()> {
    let lib = Library {
        machine_toml: read_text(&data.join("machines/shapeoko-3-xxl.toml"))?,
        tools_toml: read_text(&data.join("tools/mill.toml"))?,
        materials_toml: read_text(&data.join("tools/materials.toml"))?,
        dialect_toml: read_text(&data.join("dialects/grbl.toml"))?,
    };
    println!(
        "whole-job build, no fuel or memory cap; SolidCraft default {} M / {} G fuel, {} / {} MiB memory",
        FUEL_DEFAULT / 1_000_000,
        FUEL_CEILING / 1_000_000_000,
        MEM_DEFAULT >> 20,
        MEM_CEILING >> 20
    );
    println!(
        "| case | checker | fuel (M) | peak MiB | seconds | files | <= default | <= ceiling | parity |"
    );
    println!("|---|---|---:|---:|---:|---:|---|---|---|");
    for case in JOBS {
        let dir = golden.join(case.name);
        let mut on_gcode: Vec<String> = Vec::new();
        for check in [true, false] {
            let (req, job) = job_request(golden, &lib, case, check)?;
            let m = host.call("build", &[Val::String(req.to_string())])?;
            let got: Value = serde_json::from_str(&ok_string(m.result.clone())?)?;
            let files = got["files"].as_array().context("files")?;
            let parity = if check {
                on_gcode = files
                    .iter()
                    .map(|f| f["gcode"].as_str().unwrap_or("").to_owned())
                    .collect();
                check_job_answer(&dir, &lib, case, &job, &got)?.join("; ")
            } else {
                // checker off: the same files and G-code as the checked run, no checker findings
                ensure!(
                    files.len() == on_gcode.len()
                        && files
                            .iter()
                            .zip(&on_gcode)
                            .all(|(f, g)| f["gcode"] == g.as_str())
                        && files
                            .iter()
                            .all(|f| f["findings"].as_array().is_some_and(Vec::is_empty)),
                    "{}: the unchecked run differs from the checked one",
                    case.name
                );
                "same G-code as the checked run, no findings".to_owned()
            };
            println!(
                "| {} ({}) | {} | {:.1} | {:.1} | {:.2} | {} | {} | {} | {parity} |",
                case.name,
                case.label,
                if check { "on" } else { "off" },
                m.fuel as f64 / 1e6,
                m.peak as f64 / (1024.0 * 1024.0),
                m.seconds,
                files.len(),
                within(m.fuel <= FUEL_DEFAULT && m.peak <= MEM_DEFAULT),
                within(m.fuel <= FUEL_CEILING && m.peak <= MEM_CEILING),
            );
        }
    }
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    ensure!(
        args.len() == 3 || (args.len() == 4 && args[3] == "--no-jobs"),
        "usage: gcodile-component-host <smoke.component.wasm> <repo root> [--no-jobs]"
    );
    let root = Path::new(&args[2]);
    let golden = root.join("tests/golden");
    let data = root.join("gcodile/data");

    let mut config = Config::new();
    config.consume_fuel(true);
    let engine = Engine::new(&config)?;
    let component = Component::from_file(&engine, &args[1])?;
    // an empty linker: the component imports nothing, or instantiation fails
    let linker = Linker::new(&engine);
    let host = Host {
        engine,
        component,
        linker,
    };

    // the medial axis: every medial.json shape, counts against the recorded ones; b2-simplified measured
    let medial = read_json(&golden.join("medial-and-geos-edge/medial.json"))?;
    for e in medial["valid"].as_array().context("valid")? {
        let args = [
            Val::String(e["region"].to_string()),
            Val::Float64(e["xy_error"].as_f64().context("xy_error")?),
            Val::Option(e["max_rho"].as_f64().map(|r| Box::new(Val::Float64(r)))),
        ];
        let m = host.call("medial-paths", &args)?;
        let name = e["name"].as_str().unwrap_or("?");
        let (lines, points, lo, hi) = medial_summary(m.result.clone())?;
        ensure!(
            lines as u64 == e["path_count"].as_u64().unwrap_or(0),
            "{name}: {lines} lines"
        );
        let want = e["total_points"].as_f64().unwrap_or(0.0);
        ensure!(
            (points as f64 - want).abs() <= 2f64.max(0.01 * want),
            "{name}: {points} points"
        );
        ensure!(
            (lo - e["min_rho"].as_f64().unwrap_or(0.0)).abs() <= 1e-6,
            "{name}: min rho {lo}"
        );
        ensure!(
            (hi - e["max_rho_observed"].as_f64().unwrap_or(0.0)).abs() <= 1e-6,
            "{name}: max rho {hi}"
        );
        if name == "b2-simplified" {
            report(
                &format!("medial-paths b2-simplified ({lines} lines, {points} points)"),
                &m,
            );
        }
    }
    let bad = host.call(
        "medial-paths",
        &[
            Val::String("{}".into()),
            Val::Float64(1e-4),
            Val::Option(None),
        ],
    )?;
    ensure!(
        matches!(bad.result, Val::Result(Err(_))),
        "a bad region is not refused"
    );

    // the checker on the B2 V-carve, against its recorded findings
    let case = golden.join("b2-vcarve-plain");
    let doc = read_json(&case.join("toolpaths.json.gz"))?;
    let entry = &doc["files"][0];
    let nc = entry["nc_file"].as_str().context("nc_file")?;
    let want = &read_json(&case.join("findings.json"))?["files"][nc];
    let spec = read_json(&case.join("input.json"))?;
    let machine_id = spec["machine_id"].as_str().context("machine_id")?;
    let (machine, _) = gcodile_model::parse_machine_toml(
        machine_id,
        &read_text(&data.join(format!("machines/{machine_id}.toml")))?,
    )?;
    let (tools, _) = gcodile_model::parse_tools_toml(&read_text(&data.join("tools/mill.toml"))?)?;
    let tool = tools
        .get(entry["tool_id"].as_str().context("tool_id")?)
        .context("tool")?;
    let material = want["preset_material"]
        .as_str()
        .context("preset_material")?;
    let request = json!({
        "text": read_text(&case.join(nc))?,
        "strict": false,
        "dialect_toml": read_text(&data.join("dialects/grbl.toml"))?,
        "machine": machine,
        "stock": entry["stock"],
        "tool": tool,
        "preset": tool.presets.get(material),
        "faced": want["faced"],
        "rpm": entry["toolpaths"][0]["rpm"],
    });
    let m = host.call("check", &[Val::String(request.to_string())])?;
    let got: Value = serde_json::from_str(&ok_string(m.result.clone())?)?;
    let (got, want) = (
        got["findings"].as_array().context("findings")?,
        want["findings"].as_array().context("want")?,
    );
    ensure!(
        got.len() == want.len(),
        "check: {} findings, recorded {}",
        got.len(),
        want.len()
    );
    for (g, w) in got.iter().zip(want) {
        ensure!(
            g["code"] == w["code"] && g["level"] == w["level"] && g["text"] == w["text"],
            "check: {g} != {w}"
        );
    }
    report(
        &format!("check b2-vcarve-plain/{nc} ({} findings)", got.len()),
        &m,
    );
    // the checker on the V-bit file of B2-clear, with the end mill's file as `before`
    let case = golden.join("b2-vcarve-clear");
    let doc = read_json(&case.join("toolpaths.json.gz"))?;
    let (first, entry) = (&doc["files"][0], &doc["files"][1]);
    let nc = entry["nc_file"].as_str().context("nc_file")?;
    let want = &read_json(&case.join("findings.json"))?["files"][nc];
    let tool = tools
        .get(entry["tool_id"].as_str().context("tool_id")?)
        .context("tool")?;
    let first_tool = tools
        .get(first["tool_id"].as_str().context("tool_id")?)
        .context("tool")?;
    let material = want["preset_material"]
        .as_str()
        .context("preset_material")?;
    let request = json!({
        "text": read_text(&case.join(nc))?,
        "strict": false,
        "dialect_toml": read_text(&data.join("dialects/grbl.toml"))?,
        "machine": machine,
        "stock": entry["stock"],
        "tool": tool,
        "preset": tool.presets.get(material),
        "before": [{
            "text": read_text(&case.join(first["nc_file"].as_str().context("nc_file")?))?,
            "tool": first_tool,
        }],
        "faced": want["faced"],
        "rpm": entry["toolpaths"][0]["rpm"],
    });
    let m = host.call("check", &[Val::String(request.to_string())])?;
    let got: Value = serde_json::from_str(&ok_string(m.result.clone())?)?;
    let (got, want) = (
        got["findings"].as_array().context("findings")?,
        want["findings"].as_array().context("want")?,
    );
    ensure!(
        got.len() == want.len(),
        "check b2-vcarve-clear: {} findings, recorded {}",
        got.len(),
        want.len()
    );
    for (g, w) in got.iter().zip(want) {
        ensure!(
            g["code"] == w["code"] && g["level"] == w["level"] && g["text"] == w["text"],
            "check b2-vcarve-clear: {g} != {w}"
        );
    }
    report(
        &format!(
            "check b2-vcarve-clear/{nc} with before ({} findings)",
            got.len()
        ),
        &m,
    );
    println!("component smoke ok: no imports, answers match the goldens");
    if args.iter().any(|a| a == "--no-jobs") {
        return Ok(());
    }
    whole_jobs(&host, &golden, &data)?;
    println!("whole jobs ok: every answer holds run_jobs.mjs's parity");
    Ok(())
}
