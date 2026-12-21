//! The engine family: `engine.hello` (versions and capabilities) and `engine.shutdown` (`gcodile/engine/hello.py`).
//!
//! `capabilities` lists only what this engine runs: the five milling kinds without `drill`, the job documents 1 to 3,
//! no `pair` and no `settings` document, and the dialects of the data folder. It keeps the old handshake keys
//! (`format`, `reads`, `progress`, `vbits`) so a host that reads them keeps working; `settings` (the version of
//! `gcodile settings`) is left out because this engine has no such command.

use gcodile_model::{ToolType, VProfile};
use gcodile_protocol::{BadRequest, Context, MethodError, PROTOCOL, Params};
use serde_json::{Value, json};

use crate::data::Data;
use crate::job::doc::{FORMAT, JOB_VERSIONS};

const OPS: &str = include_str!("../../data/ops.json");
/// The job.json versions `gcodile package` reads; `documents.job` adds 3 (as in Python).
const READS: [u32; 2] = [1, 2];
pub const ENGINE: &str = env!("CARGO_PKG_VERSION");
/// What `capabilities.geometry` says: the pure-Rust geometry crate (ADR 0016).
pub const GEOMETRY: &str = "gcodile-geom";

/// The kinds of `capabilities.ops`.
#[must_use]
pub fn ops() -> Value {
    serde_json::from_str(OPS).expect("data/ops.json is JSON")
}

fn vbits(d: &Data) -> Vec<Value> {
    let mut seen: Vec<String> = Vec::new();
    let mut out = Vec::new();
    for mid in d.machine_ids() {
        let Ok((machine, _)) = d.machine(&mid) else {
            continue;
        };
        let Some(mill) = machine.mill.as_ref() else {
            continue;
        };
        let Ok((tools, _, order)) = d.tools(&mill.tools) else {
            continue;
        };
        for id in order {
            let Some(t) = tools.get(&id).filter(|t| t.tool_type == ToolType::Vbit) else {
                continue;
            };
            if seen.contains(&id) {
                continue;
            }
            if let Ok(p) = VProfile::from_tool(t) {
                seen.push(id.clone());
                out.push(json!({"id": id, "angle": t.angle, "flutes": t.flutes, "tip": t.tip_flat,
                    "diameter": t.diameter, "usable_depth": gcodile_model::round_to(p.usable_depth(), 3)}));
            }
        }
    }
    out
}

/// The `engine.hello` result.
#[must_use]
pub fn hello_object(d: &Data, protocols: &[i64]) -> Value {
    json!({"protocol": "gcodile", "protocols": protocols, "engine": ENGINE,
        "format": FORMAT, "reads": READS, "progress": true, "vbits": vbits(d),
        "documents": {"job": JOB_VERSIONS},
        "capabilities": {"ops": ops(), "dialects": d.dialect_ids(), "previews": [], "geometry": GEOMETRY,
            "session": true, "cancel": true, "transports": ["stdio"]}})
}

/// `engine.hello {"client"?, "protocols"?}`.
///
/// # Errors
/// A bad request for a `client` that is no object, `protocols` that are no integers, or no common version.
pub fn hello(params: &Params, _ctx: &Context, d: &Data) -> Result<String, MethodError> {
    let p: Value =
        serde_json::from_str(&params.text()).map_err(|e| BadRequest::new(e.to_string()))?;
    if p.get("client").is_some_and(|c| !c.is_object()) {
        return Err(BadRequest::new("engine.hello: client must be an object, e.g. {\"name\": \"...\", \"version\": \"...\"}").into());
    }
    let wanted: Vec<i64> = match p.get("protocols") {
        None => vec![i64::from(PROTOCOL)],
        Some(Value::Array(a)) => {
            let ints: Option<Vec<i64>> = a
                .iter()
                .map(|v| if v.is_boolean() { None } else { v.as_i64() })
                .collect();
            ints.ok_or_else(|| BadRequest::new("engine.hello: protocols must be a list of protocol versions (integers), e.g. [3]"))?
        }
        Some(_) => {
            return Err(BadRequest::new(
                "engine.hello: protocols must be a list of protocol versions (integers), e.g. [3]",
            )
            .into());
        }
    };
    if !wanted.contains(&i64::from(PROTOCOL)) {
        let mut sorted = wanted.clone();
        sorted.sort_unstable();
        sorted.dedup();
        let list = format!(
            "[{}]",
            sorted
                .iter()
                .map(i64::to_string)
                .collect::<Vec<_>>()
                .join(", ")
        );
        return Err(BadRequest::new(format!(
            "engine.hello: no common protocol version: the client speaks {list}, this engine speaks [{PROTOCOL}]. Update gcodile or the host's add-on."
        ))
        .into());
    }
    Ok(hello_object(d, &[i64::from(PROTOCOL)]).to_string())
}

/// `engine.shutdown`: ends a session (the transport stops reading after it). In one-shot it does nothing.
///
/// # Errors
/// Never.
pub fn shutdown(_params: &Params, _ctx: &Context) -> Result<String, MethodError> {
    Ok("{\"ok\":true}".to_owned())
}
