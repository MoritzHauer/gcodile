//! `gcode.check`: the independent checker on any G-code text (`gcodile/engine/gcode_methods.py`, gcodile-verify).
//!
//! `gcode.simulate` is not offered: it needs the removal heightmap and its picture inside the method family, which
//! this slice leaves out.

use gcodile_model::{Severity, Stock};
use gcodile_protocol::{
    BadRequest, Context, MethodError, Params, ResultBuilder, ResultFinding, input_digest,
};
use serde_json::Value;

use crate::data::{Data, DataError};

const DEFAULT_CODE: &str = "check.gcode.unchecked";
const ENGINE: &str = env!("CARGO_PKG_VERSION");

fn num(v: &Value) -> Option<f64> {
    v.as_f64().filter(|x| x.is_finite())
}

/// `gcode.check {text, machine, tool, stock: {width, height, thickness}, material?, origin?}`.
///
/// # Errors
/// A bad request for params of the wrong shape or an unknown machine or tool; a fault when the checker fails.
pub fn check(params: &Params, ctx: &Context, d: &Data) -> Result<String, MethodError> {
    let verb = "check";
    let p: Value =
        serde_json::from_str(&params.text()).map_err(|e| BadRequest::new(e.to_string()))?;
    let (text, mid, tid) = (p.get("text"), p.get("machine"), p.get("tool"));
    for (name, v) in [("text", text), ("machine", mid), ("tool", tid)] {
        match v.and_then(Value::as_str) {
            Some(s) if name == "text" || !s.is_empty() => {}
            _ => {
                return Err(
                    BadRequest::new(format!("gcode.{verb}: {name} must be given as text")).into(),
                );
            }
        }
    }
    let (text, mid, tid) = (
        text.and_then(Value::as_str).unwrap_or(""),
        mid.and_then(Value::as_str).unwrap_or(""),
        tid.and_then(Value::as_str).unwrap_or(""),
    );
    let st = p.get("stock").and_then(Value::as_object);
    let dims: Option<Vec<f64>> = st.and_then(|s| {
        ["width", "height", "thickness"]
            .iter()
            .map(|k| s.get(*k).and_then(num).filter(|x| *x > 0.0))
            .collect()
    });
    let Some(dims) = dims else {
        return Err(BadRequest::new(format!("gcode.{verb}: stock must be {{\"width\", \"height\", \"thickness\"}} in mm, each above 0")).into());
    };
    let origin: Option<Vec<f64>> = match p.get("origin") {
        None => Some(vec![0.0, 0.0]),
        Some(Value::Array(a)) if a.len() == 2 => a.iter().map(num).collect(),
        Some(_) => None,
    };
    let Some(origin) = origin else {
        return Err(BadRequest::new(format!(
            "gcode.{verb}: origin must be [x, y] in mm (where the file's X0 Y0 lies on the stock)"
        ))
        .into());
    };
    let material = match p.get("material") {
        None => "wood".to_owned(),
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        Some(_) => {
            return Err(BadRequest::new(format!(
                "gcode.{verb}: material must be text, e.g. \"wood\" or a material id"
            ))
            .into());
        }
    };
    let stock = Stock {
        size_x: dims[0],
        size_y: dims[1],
        thickness: dims[2],
        material,
        origin: [origin[0], origin[1]],
    };
    ctx.tell("Checking the G-code", Some(tid));
    let run = || -> Result<(Vec<gcodile_model::Finding>, f64), DataError> {
        let (machine, _) = d.machine(mid)?;
        let mill = machine
            .as_mill()
            // a laser named where a mill is needed is the caller's mistake, as in Python (InputError)
            .map_err(|e| DataError::Unknown(e.to_string()))?
            .clone();
        let (tools, _, _) = d.tools(&mill.tools)?;
        let Some(tool) = tools.get(tid) else {
            return Err(DataError::Unknown(format!(
                "unknown tool '{tid}' (see tools/{}.toml)",
                mill.tools
            )));
        };
        let (materials, _, _) = d.materials()?;
        let dialect = d.dialect(&mill.dialect)?;
        let prog = gcodile_dialect::parse(text, false, &dialect);
        let opts = gcodile_verify::CheckOptions {
            tool: Some(tool),
            preset: tool.presets.get(stock.resolve_preset(&materials)),
            strict_inlay: false,
            before: &[],
            faced: 0.0,
            rpm: None,
        };
        let findings = gcodile_verify::check(&prog, &machine, &stock, &dialect, &opts)
            .map_err(|e| DataError::Broken(e.to_string()))?;
        let minutes = if prog.segments.is_empty() {
            0.0
        } else {
            gcodile_verify::estimate_minutes(&prog, &machine)
                .map_err(|e| DataError::Broken(e.to_string()))?
        };
        Ok((findings, minutes))
    };
    let (findings, minutes) = match run() {
        Ok(v) => v,
        Err(DataError::Unknown(m)) => return Err(input_error_for(verb, &m)),
        Err(DataError::Broken(m)) => return Err(MethodError::Fault(m)),
    };
    let ok = !findings.iter().any(|f| f.level == Severity::Error);
    let out: Vec<ResultFinding> = findings
        .iter()
        .map(|f| ResultFinding::from_model(f, DEFAULT_CODE))
        .collect();
    Ok(ResultBuilder::new(ok, &out)
        .minutes(Some(gcodile_model::round_to(minutes, 2)))
        .input_digest(&input_digest(params))
        .engine(ENGINE)
        .extra(
            "checker",
            &format!("gcodile-verify {}", gcodile_verify::VERSION),
        )
        .build())
}

fn input_error_for(verb: &str, m: &str) -> MethodError {
    BadRequest::new(format!("gcode.{verb}: {m}"))
        .with_findings(vec![ResultFinding::new("error", "job.input", m)])
        .into()
}
