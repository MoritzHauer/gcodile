//! Runs the zero-WASI component smoke (`gcodile-component-smoke`, WIT world `gcodile:smoke/smoke`) in Wasmtime with
//! an empty linker and measures, per call, the fuel it burns and the peak linear memory it grows to (ADR 0014,
//! roadmap phase 4 step 4). Each call runs in a fresh instance, so its memory is its own.
//!
//!   gcodile-component-host <smoke.component.wasm> <repo root>
//!
//! The cases are the B2 ones of tests/golden/: the medial axis of medial.json's `b2-simplified` shape, and the
//! independent checker on `b2-vcarve-plain/expected.nc.gz`. A few small cases first prove the answers are right.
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

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    ensure!(
        args.len() == 3,
        "usage: gcodile-component-host <smoke.component.wasm> <repo root>"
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
    println!("component smoke ok: no imports, answers match the goldens");
    Ok(())
}
