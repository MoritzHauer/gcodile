//! Reading the job document of protocol v3 (versions 1, 2 and 3) (`gcodile/engine/jobdoc.py`).
//!
//! Versions 1 and 2 are read as `gcodile package` reads them (ADR 0006). Version 3 adds `dialect`, an operation `id`
//! (the `shape_id` of findings), `segments` (lines, arcs and cubics, flattened to within `tolerance` and closed within
//! `close`) and a `cutter` per operation. A v3 reader ignores keys it does not know and refuses an operation kind it
//! does not know with a finding. Not a job document at all is a bad request.

use gcodile_protocol::{BadRequest, ResultFinding};
use serde_json::{Map, Value};

use super::segments::{self, Point};

pub const FORMAT: &str = "gcodile-job";
pub const JOB_VERSIONS: [u32; 3] = [1, 2, 3];
/// What version 3 runs in Python; the Rust engine refuses `drill` (see `tojob`) but reads it.
const V3_KINDS: [&str; 6] = [
    "cut_out", "cut_hole", "pocket", "engrave", "vcarve", "drill",
];
const MILL_KINDS: [&str; 5] = ["cut_out", "cut_hole", "pocket", "engrave", "vcarve"];

/// A refusal of the drawing or the job, with the request's operation it is about (`package.Problem`).
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Problem {
    pub text: String,
    pub label: String,
    /// Its canonical finding code.
    pub code: String,
    /// The index of the operation it is about, in the request's `operations` (or the read ones, before `reindex`).
    pub op: Option<usize>,
    /// The sentence without the Inkscape extension's words, when `text` has them.
    pub neutral: String,
}

impl Problem {
    #[must_use]
    pub fn new(text: impl Into<String>, label: &str, code: &str, op: Option<usize>) -> Self {
        Self {
            text: text.into(),
            label: label.to_owned(),
            code: code.to_owned(),
            op,
            neutral: String::new(),
        }
    }

    #[must_use]
    pub fn neutral(mut self, text: impl Into<String>) -> Self {
        self.neutral = text.into();
        self
    }

    /// The sentence of a v3 finding: no host UI.
    #[must_use]
    pub fn v3_text(&self) -> &str {
        if self.neutral.is_empty() {
            &self.text
        } else {
            &self.neutral
        }
    }
}

/// One operation as read.
#[derive(Debug, Clone, Default)]
pub struct OpData {
    pub kind: String,
    pub id: Option<String>,
    pub label: String,
    pub cutter: Option<String>,
    pub depth: Option<f64>,
    pub open: bool,
    pub outer: Vec<Point>,
    pub holes: Vec<Vec<Point>>,
    pub lines: Vec<Vec<Point>>,
    pub rings: Vec<Vec<Point>>,
    pub bit: String,
    pub clear: bool,
    /// Whether the geometry keys are read (a kind refused by `to_job` has none).
    pub shaped: bool,
}

/// The raw `id` and `label` of a request's operation, for `shape_id` lookups.
#[derive(Debug, Clone, Default)]
pub struct ReqOp {
    pub id: Option<String>,
    pub label: Option<String>,
}

/// A read job document.
#[derive(Debug, Clone)]
pub struct JobDoc {
    /// The request's params as they came (the digest is of this).
    pub params: Value,
    /// `input_digest` of the request's params.
    pub digest: String,
    pub version: u32,
    pub name: String,
    pub stock: [f64; 3],
    pub machine: String,
    pub cutter: String,
    pub dialect: Option<String>,
    pub tabs: bool,
    pub air_frame: bool,
    pub ops: Vec<OpData>,
    /// `ops[k]` is request operation `index[k]`.
    pub index: Vec<usize>,
    pub req_ops: Vec<ReqOp>,
    pub problems: Vec<Problem>,
}

fn bad(text: impl Into<String>) -> BadRequest {
    let text = text.into();
    BadRequest::new(text.clone()).with_findings(vec![ResultFinding::new(
        "error",
        "job.document",
        text,
    )])
}

/// Python's `repr` of a JSON value, for messages.
fn py_repr(v: &Value) -> String {
    match v {
        Value::Null => "None".to_owned(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::String(s) => format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'")),
        Value::Number(n) => n.to_string(),
        Value::Array(a) => format!("[{}]", a.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Value::Object(o) => format!(
            "{{{}}}",
            o.iter()
                .map(|(k, v)| format!("{}: {}", py_repr(&Value::String(k.clone())), py_repr(v)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

fn is_num(v: &Value) -> bool {
    v.as_f64().is_some_and(f64::is_finite) && !v.is_boolean()
}

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Number,
    Bool,
    Str,
    Dict,
    List,
}

/// `_need`: the member `key` of `obj` when it is there and of `kind`; `optional`: `None` when it is not.
fn need<'a>(
    obj: &'a Map<String, Value>,
    key: &str,
    kind: Kind,
    whence: &str,
    optional: bool,
) -> Result<Option<&'a Value>, BadRequest> {
    let Some(v) = obj.get(key) else {
        return if optional {
            Ok(None)
        } else {
            Err(bad(format!("{whence} has no '{key}'")))
        };
    };
    match kind {
        Kind::Number if !is_num(v) => Err(bad(format!("{whence} '{key}' must be a number"))),
        Kind::Bool if !v.is_boolean() => {
            Err(bad(format!("{whence} '{key}' must be true or false")))
        }
        Kind::Str if !v.is_string() => Err(bad(format!("{whence} '{key}' has the wrong type"))),
        Kind::Dict if !v.is_object() => Err(bad(format!("{whence} '{key}' has the wrong type"))),
        Kind::List if !v.is_array() => Err(bad(format!("{whence} '{key}' has the wrong type"))),
        _ => Ok(Some(v)),
    }
}

fn points(v: &Value, whence: &str) -> Result<Vec<Point>, BadRequest> {
    let err = || bad(format!("{whence} must be a list of points [x, y]"));
    v.as_array()
        .ok_or_else(err)?
        .iter()
        .map(|p| match p.as_array().map(Vec::as_slice) {
            Some([x, y]) if is_num(x) && is_num(y) => {
                Ok([x.as_f64().unwrap_or(0.0), y.as_f64().unwrap_or(0.0)])
            }
            _ => Err(err()),
        })
        .collect()
}

fn ring_list(v: &Value, whence: &str) -> Result<Vec<Vec<Point>>, BadRequest> {
    let items = v
        .as_array()
        .ok_or_else(|| bad(format!("{whence} must be a list of point lists")))?;
    items
        .iter()
        .enumerate()
        .map(|(k, r)| points(r, &format!("{whence} {k}")))
        .collect()
}

/// `_legacy_geometry`: the v1/v2 keys an operation of `kind` needs, read.
fn legacy_geometry(
    op: &Map<String, Value>,
    kind: &str,
    whence: &str,
    out: &mut OpData,
) -> Result<(), BadRequest> {
    let empty = Value::Array(Vec::new());
    out.open = op.get("open").is_some_and(truthy);
    match kind {
        "engrave" => {
            out.lines = ring_list(
                op.get("lines").unwrap_or(&empty),
                &format!("{whence} 'lines'"),
            )?;
            out.shaped = true;
        }
        "vcarve" => {
            out.rings = ring_list(
                op.get("rings").unwrap_or(&empty),
                &format!("{whence} 'rings'"),
            )?;
            out.shaped = true;
        }
        k if MILL_KINDS.contains(&k) => {
            out.shaped = true;
            if out.open {
                return Ok(());
            }
            let Some(outer) = op.get("outer") else {
                return Err(bad(format!("{whence} has no 'outer'")));
            };
            out.outer = points(outer, &format!("{whence} 'outer'"))?;
            out.holes = ring_list(
                op.get("holes").unwrap_or(&empty),
                &format!("{whence} 'holes'"),
            )?;
        }
        _ => {}
    }
    Ok(())
}

/// Python truthiness of a JSON value.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|x| x != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn positive(
    obj: &Map<String, Value>,
    key: &str,
    whence: &str,
    default: f64,
) -> Result<f64, BadRequest> {
    match need(obj, key, Kind::Number, whence, true)? {
        None => Ok(default),
        Some(v) => {
            let x = v.as_f64().unwrap_or(0.0);
            if x <= 0.0 {
                Err(bad(format!("{whence} '{key}' must be above 0 mm")))
            } else {
                Ok(x)
            }
        }
    }
}

/// `package._name`: a file-name stem from the job's name.
#[must_use]
pub fn clean_name(text: &str) -> String {
    let mut out = String::new();
    let mut gap = false;
    for c in text.chars() {
        if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
            if gap {
                out.push('-');
            }
            gap = false;
            out.push(c);
        } else {
            gap = true;
        }
    }
    // a trailing gap adds nothing; leading and trailing "-" are stripped
    let out = out.trim_matches('-').to_owned();
    if out.is_empty() {
        "router".to_owned()
    } else {
        out
    }
}

/// The job document `params` read, or a bad request when it is not one this engine reads.
///
/// # Errors
/// [`BadRequest`] with a `job.document` finding.
pub fn read(params: &Value) -> Result<JobDoc, BadRequest> {
    let Some(obj) = params.as_object() else {
        return Err(bad("the params must be a job document (a JSON object)"));
    };
    if obj.get("format").and_then(Value::as_str) != Some(FORMAT) {
        return Err(bad(format!(
            "not a {FORMAT} document (format {})",
            py_repr(obj.get("format").unwrap_or(&Value::Null))
        )));
    }
    let version_v = obj.get("version").unwrap_or(&Value::Null);
    let version = version_v
        .as_f64()
        .filter(|v| !version_v.is_boolean() && JOB_VERSIONS.iter().any(|j| f64::from(*j) == *v))
        .map(|v| v as u32);
    let Some(version) = version else {
        return Err(bad(format!(
            "job version {} is not one this engine reads ({})",
            py_repr(version_v),
            JOB_VERSIONS.map(|v| v.to_string()).join(", ")
        )));
    };
    if obj.get("units").and_then(Value::as_str) != Some("mm") {
        return Err(bad("units must be mm"));
    }
    let stock = need(obj, "stock", Kind::Dict, "the job", false)?
        .and_then(Value::as_object)
        .expect("a dict");
    let mut size = [0.0; 3];
    for (i, key) in ["width", "height", "thickness"].iter().enumerate() {
        size[i] = need(stock, key, Kind::Number, "the stock", false)?
            .and_then(Value::as_f64)
            .unwrap_or(0.0);
    }
    let machine = need(obj, "machine", Kind::Str, "the job", false)?
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let req_ops = need(obj, "operations", Kind::List, "the job", false)?
        .and_then(Value::as_array)
        .expect("a list");
    let mut raw: Vec<&Map<String, Value>> = Vec::new();
    for (i, op) in req_ops.iter().enumerate() {
        let Some(o) = op.as_object() else {
            return Err(bad(format!("operation {i} must be an object")));
        };
        need(o, "kind", Kind::Str, &format!("operation {i}"), false)?;
        if o.get("depth").is_some_and(|d| !d.is_null()) {
            need(o, "depth", Kind::Number, &format!("operation {i}"), false)?;
        }
        raw.push(o);
    }
    need(obj, "name", Kind::Str, "the job", true)?;
    need(obj, "options", Kind::Dict, "the job", true)?;
    let req: Vec<ReqOp> = raw
        .iter()
        .map(|o| ReqOp {
            id: o.get("id").and_then(Value::as_str).map(str::to_owned),
            label: o.get("label").and_then(Value::as_str).map(str::to_owned),
        })
        .collect();
    let opts = obj.get("options").and_then(Value::as_object);
    let name = clean_name(obj.get("name").and_then(Value::as_str).unwrap_or("router"));
    let mut doc = JobDoc {
        params: params.clone(),
        digest: String::new(),
        version,
        name,
        stock: size,
        machine,
        cutter: String::new(),
        dialect: None,
        tabs: true,
        air_frame: false,
        ops: Vec::new(),
        index: Vec::new(),
        req_ops: req,
        problems: Vec::new(),
    };
    if let Some(o) = opts {
        doc.tabs = o.get("tabs").is_none_or(truthy);
        doc.air_frame = o.get("air_frame").is_some_and(truthy);
    }
    if version == 1 || version == 2 {
        doc.cutter = need(obj, "cutter", Kind::Str, "the job", false)?
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        for (i, o) in raw.iter().enumerate() {
            let kind = o.get("kind").and_then(Value::as_str).unwrap_or("");
            let id = o.get("id").and_then(Value::as_str).map(str::to_owned);
            let mut op = OpData {
                kind: kind.to_owned(),
                label: o
                    .get("label")
                    .filter(|v| truthy(v))
                    .and_then(Value::as_str)
                    .map(str::to_owned)
                    .or_else(|| id.clone())
                    .unwrap_or_default(),
                id,
                depth: o.get("depth").and_then(Value::as_f64),
                clear: o.get("clear").is_none_or(truthy),
                bit: o
                    .get("bit")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned(),
                ..OpData::default()
            };
            legacy_geometry(o, kind, &format!("operation {i}"), &mut op)?;
            doc.ops.push(op);
            doc.index.push(i);
        }
        return Ok(doc);
    }
    read_v3(obj, &raw, &mut doc)?;
    Ok(doc)
}

fn read_v3(
    obj: &Map<String, Value>,
    raw: &[&Map<String, Value>],
    doc: &mut JobDoc,
) -> Result<(), BadRequest> {
    let cutter = need(obj, "cutter", Kind::Str, "the job", true)?
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    doc.cutter.clone_from(&cutter);
    doc.dialect = need(obj, "dialect", Kind::Str, "the job", true)?
        .and_then(Value::as_str)
        .map(str::to_owned);
    if let Some(opts) = obj.get("options").and_then(Value::as_object) {
        for key in ["tabs", "air_frame"] {
            need(opts, key, Kind::Bool, "the options", true)?;
        }
    }
    let tol = positive(obj, "tolerance", "the job", segments::TOLERANCE)?;
    let close = positive(obj, "close", "the job", segments::CLOSE)?;
    for (i, op) in raw.iter().enumerate() {
        let whence = format!("operation {i}");
        let kind = op
            .get("kind")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let sid = match op.get("id") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.clone()),
            Some(_) => return Err(bad(format!("{whence} 'id' must be a string"))),
        };
        let label = need(op, "label", Kind::Str, &whence, true)?
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .or_else(|| sid.clone().filter(|s| !s.is_empty()))
            .unwrap_or_default();
        let mut out = OpData {
            kind: kind.clone(),
            id: sid,
            label: label.clone(),
            clear: true,
            ..OpData::default()
        };
        if !V3_KINDS.contains(&kind.as_str()) {
            doc.ops.push(out);
            doc.index.push(i);
            continue;
        }
        let own = need(op, "cutter", Kind::Str, &whence, true)?
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty());
        if let Some(c) = own {
            out.cutter = Some(c.to_owned());
        } else if cutter.is_empty() {
            return Err(bad(format!(
                "{whence} names no cutter, and the job has none"
            )));
        }
        out.depth = need(op, "depth", Kind::Number, &whence, true)?.and_then(Value::as_f64);
        if kind == "drill" {
            points(
                op.get("points").unwrap_or(&Value::Array(Vec::new())),
                &format!("{whence} 'points'"),
            )?;
            need(op, "through", Kind::Bool, &whence, true)?;
            if let Some(p) = op.get("peck")
                && !p.is_null()
                && !is_num(p)
            {
                return Err(bad(format!("{whence} 'peck' must be a number or null")));
            }
            doc.ops.push(out);
            doc.index.push(i);
            continue;
        }
        if kind == "vcarve" {
            out.bit = need(op, "bit", Kind::Str, &whence, true)?
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned();
            out.clear = match need(op, "clear", Kind::Bool, &whence, true)? {
                Some(v) => v.as_bool().unwrap_or(true),
                None => true,
            };
        }
        if let Some(segs) = op.get("segments") {
            let found = segments::rings(
                segs,
                positive(op, "tolerance", &whence, tol)?,
                positive(op, "close", &whence, close)?,
            )
            .map_err(|e| bad(format!("{whence}: {}", e.0)))?;
            if !shape(&mut out, &kind, &found, &label, i, doc) {
                continue;
            }
        } else {
            legacy_geometry(op, &kind, &whence, &mut out)?;
        }
        out.shaped = true;
        doc.ops.push(out);
        doc.index.push(i);
    }
    Ok(())
}

/// Put the flattened rings into `out` as the kind reads them; false (with the refusal) when they cannot be.
fn shape(
    out: &mut OpData,
    kind: &str,
    found: &[(Vec<Point>, bool)],
    label: &str,
    i: usize,
    doc: &mut JobDoc,
) -> bool {
    if found.is_empty() {
        doc.problems.push(Problem::new(
            "The shape is empty.",
            label,
            "job.region.empty",
            Some(i),
        ));
        return false;
    }
    if kind == "engrave" {
        out.lines = found
            .iter()
            .map(|(pts, closed)| {
                let mut p = pts.clone();
                if *closed {
                    p.push(pts[0]);
                }
                p
            })
            .collect();
        return true;
    }
    if kind == "vcarve" {
        out.open = !found.iter().all(|r| r.1);
        out.rings = found.iter().map(|r| r.0.clone()).collect();
        return true;
    }
    let region = segments::region_of(found).expect("rings");
    if region.separate {
        doc.problems.push(Problem::new(
            "It holds several separate shapes. Give each its own operation.",
            label,
            "job.region.separate",
            Some(i),
        ));
        return false;
    }
    out.open = region.open;
    out.outer = region.outer;
    out.holes = region.holes;
    true
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn names_become_file_stems() {
        assert_eq!(clean_name("my sign #1"), "my-sign-1");
        assert_eq!(clean_name("  -x_y- "), "x_y");
        assert_eq!(clean_name("///"), "router");
        assert_eq!(clean_name("ok-1"), "ok-1");
    }

    fn job(version: Value) -> Value {
        json!({"format": "gcodile-job", "version": version, "units": "mm", "name": "t",
            "stock": {"width": 10, "height": 10, "thickness": 3}, "cutter": "c", "machine": "m",
            "operations": [{"kind": "engrave", "depth": 1, "lines": [[[1, 1], [5, 5]]]}]})
    }

    #[test]
    fn a_document_of_another_version_or_format_is_a_bad_request() {
        for bad in [json!(4), json!(true), json!("3"), json!(null)] {
            let e = read(&job(bad)).expect_err("refused");
            assert!(
                e.message.contains("is not one this engine reads (1, 2, 3)"),
                "{}",
                e.message
            );
            assert_eq!(e.findings[0].code, "job.document");
        }
        let mut j = job(json!(1));
        j["format"] = json!("other");
        assert_eq!(
            read(&j).expect_err("format").message,
            "not a gcodile-job document (format 'other')"
        );
        j = job(json!(1));
        j["units"] = json!("in");
        assert_eq!(read(&j).expect_err("units").message, "units must be mm");
        j = job(json!(1));
        j["operations"][0]["depth"] = json!("deep");
        assert_eq!(
            read(&j).expect_err("depth").message,
            "operation 0 'depth' must be a number"
        );
    }

    #[test]
    fn version_3_reads_segments_ids_and_a_cutter_per_operation() {
        let mut j = job(json!(3));
        j["cutter"] = json!("");
        j["operations"] = json!([
            {"kind": "engrave", "id": "a", "cutter": "c1", "depth": 1, "segments": [[{"to": [1, 1]}, {"to": [5, 5]}]]},
            {"kind": "pocket", "id": "b", "depth": 1, "segments": [[{"to": [1, 1]}, {"to": [5, 1]}, {"to": [5, 5]}, {"to": [1, 1]}]]},
            {"kind": "laser_cut", "id": "c"}
        ]);
        let e = read(&j).expect_err("operation 1 has no cutter");
        assert_eq!(
            e.message,
            "operation 1 names no cutter, and the job has none"
        );
        j["operations"][1]["cutter"] = json!("c1");
        let doc = read(&j).expect("a v3 job");
        assert_eq!(doc.ops.len(), 3);
        assert_eq!(doc.ops[0].lines, vec![vec![[1.0, 1.0], [5.0, 5.0]]]);
        assert_eq!((doc.ops[1].outer.len(), doc.ops[1].open), (3, false));
        assert!(!doc.ops[2].shaped && doc.ops[2].kind == "laser_cut");
        // two separate shapes in one pocket are a refusal that names the operation
        j["operations"][1]["segments"] = json!([
            [{"to": [1, 1]}, {"to": [2, 1]}, {"to": [2, 2]}, {"to": [1, 1]}],
            [{"to": [8, 8]}, {"to": [9, 8]}, {"to": [9, 9]}, {"to": [8, 8]}]
        ]);
        let doc = read(&j).expect("read");
        assert_eq!(
            (doc.problems[0].code.as_str(), doc.problems[0].op),
            ("job.region.separate", Some(1))
        );
        assert_eq!(doc.index, vec![0, 2]);
    }
}
