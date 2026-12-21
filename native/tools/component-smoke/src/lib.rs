//! Zero-WASI Component Model smoke guest (ADR 0014, roadmap phase 4 step 4): `gcodile-verify`'s `check` and
//! `gcodile-vcarve`'s `medial_paths` and `gcodile-wasm`'s whole-job `build` behind the WIT world `gcodile:smoke/smoke`
//! (`wit/smoke.wit`).
//!
//! The core module is built for `wasm32-unknown-unknown` (never `wasm32-wasip2`), checked for zero imports and then
//! wrapped with `wasm-tools component new`. `native/tools/component-host` runs it and measures memory and fuel.

#[cfg(target_arch = "wasm32")]
mod random;

use gcodile_dialect::Dialect;
use gcodile_model::{Finding, Machine, Preset, Region, Stock, Tool};
use serde::{Deserialize, Serialize};

wit_bindgen::generate!({
    world: "smoke",
    path: "wit",
});

#[derive(Deserialize)]
struct CheckRequest {
    text: String,
    strict: bool,
    dialect_toml: String,
    machine: Machine,
    stock: Stock,
    #[serde(default)]
    tool: Option<Tool>,
    #[serde(default)]
    preset: Option<Preset>,
    #[serde(default)]
    strict_inlay: bool,
    /// Files run earlier on the same stock, with their cutters.
    #[serde(default)]
    before: Vec<Before>,
    #[serde(default)]
    faced: f64,
    #[serde(default)]
    rpm: Option<i64>,
}

#[derive(Deserialize)]
struct Before {
    text: String,
    tool: Tool,
}

#[derive(Serialize)]
struct CheckAnswer {
    findings: Vec<Finding>,
}

fn check(request: &str) -> Result<String, String> {
    let r: CheckRequest =
        serde_json::from_str(request).map_err(|e| format!("invalid request: {e}"))?;
    let d = Dialect::from_toml(&r.dialect_toml).map_err(|e| e.to_string())?;
    let prog = gcodile_dialect::parse(&r.text, r.strict, &d);
    let earlier: Vec<(gcodile_dialect::Program, &Tool)> = r
        .before
        .iter()
        .map(|b| (gcodile_dialect::parse(&b.text, r.strict, &d), &b.tool))
        .collect();
    let before: Vec<(&gcodile_dialect::Program, &Tool)> =
        earlier.iter().map(|(p, t)| (p, *t)).collect();
    let opts = gcodile_verify::CheckOptions {
        tool: r.tool.as_ref(),
        preset: r.preset.as_ref(),
        strict_inlay: r.strict_inlay,
        before: &before,
        faced: r.faced,
        rpm: r.rpm,
    };
    let findings =
        gcodile_verify::check(&prog, &r.machine, &r.stock, &d, &opts).map_err(|e| e.to_string())?;
    serde_json::to_string(&CheckAnswer { findings }).map_err(|e| e.to_string())
}

fn medial_paths(
    region: &str,
    xy_error: f64,
    max_rho: Option<f64>,
) -> Result<Vec<MedialPath>, String> {
    let region: Region =
        serde_json::from_str(region).map_err(|e| format!("invalid region: {e}"))?;
    let paths =
        gcodile_vcarve::medial_paths(&region, xy_error, max_rho).map_err(|e| e.to_string())?;
    paths
        .into_iter()
        .map(|p| {
            let id = |v: usize| u32::try_from(v).map_err(|_| "junction id out of range".to_owned());
            Ok(MedialPath {
                xy: p.xy.into_iter().map(|[x, y]| (x, y)).collect(),
                rho: p.rho,
                a: id(p.a)?,
                b: id(p.b)?,
            })
        })
        .collect()
}

struct Smoke;

impl Guest for Smoke {
    fn check(request: String) -> Result<String, String> {
        check(&request)
    }

    fn build(request: String) -> Result<String, String> {
        gcodile_wasm::job::build(&request)
    }

    fn medial_paths(
        region: String,
        xy_error: f64,
        max_rho: Option<f64>,
    ) -> Result<Vec<MedialPath>, String> {
        medial_paths(&region, xy_error, max_rho)
    }
}

export!(Smoke);
