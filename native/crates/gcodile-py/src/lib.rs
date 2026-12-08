//! Optional PyO3 extension module (`_gcodile_native`) exposing `gcodile-model` and native kernels.

use gcodile_model::{
    ALL_FINDING_CODES, DrawingPreview, Finding, JobSpec, LaserSpec, LibraryData, Machine, Material,
    MillSpec, Move, OperationSpec, PathSet, Polygon2D, PostContext, Preset, Provenance, Region,
    Ring2D, Stock, TabsSpec, Tool, Toolpath, ToolpathPreview, VProfile, VerifiedFileSummary,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock, PoisonError};

fn roundtrip_as<T>(json_str: &str) -> PyResult<String>
where
    T: serde::Serialize + serde::de::DeserializeOwned,
{
    let value: T = serde_json::from_str(json_str)
        .map_err(|e| PyValueError::new_err(format!("invalid JSON: {e}")))?;
    serde_json::to_string(&value)
        .map_err(|e| PyValueError::new_err(format!("serialization error: {e}")))
}

/// Round-trip one operation kind: `model.schema.json` and Python's `to_dict()` carry `"kind"` on every
/// `*Spec`, while in Rust the tag lives on `OperationSpec`, so go through it and check the variant.
fn roundtrip_operation(json_str: &str, kind: &str) -> PyResult<String> {
    let op: OperationSpec = serde_json::from_str(json_str)
        .map_err(|e| PyValueError::new_err(format!("invalid JSON: {e}")))?;
    let actual = match &op {
        OperationSpec::Profile(_) => "ProfileSpec",
        OperationSpec::Pocket(_) => "PocketSpec",
        OperationSpec::Trace(_) => "TraceSpec",
        OperationSpec::Vcarve(_) => "VCarveSpec",
        OperationSpec::Vengrave(_) => "VEngraveSpec",
    };
    if actual != kind {
        return Err(PyValueError::new_err(format!(
            "kind mismatch: expected a {kind}, got a {actual}"
        )));
    }
    serde_json::to_string(&op)
        .map_err(|e| PyValueError::new_err(format!("serialization error: {e}")))
}

/// Deserialize and re-serialize a `gcodile-model` JSON payload (defaults to `JobSpec`).
#[pyfunction]
#[pyo3(signature = (json_str, kind = "JobSpec"))]
fn model_roundtrip_json(json_str: &str, kind: &str) -> PyResult<String> {
    match kind {
        "JobSpec" => roundtrip_as::<JobSpec>(json_str),
        "OperationSpec" => roundtrip_as::<OperationSpec>(json_str),
        "ProfileSpec" | "PocketSpec" | "TraceSpec" | "VCarveSpec" | "VEngraveSpec" => {
            roundtrip_operation(json_str, kind)
        }
        "TabsSpec" => roundtrip_as::<TabsSpec>(json_str),
        "Ring2D" => roundtrip_as::<Ring2D>(json_str),
        "Polygon2D" => roundtrip_as::<Polygon2D>(json_str),
        "Region" => roundtrip_as::<Region>(json_str),
        "PathSet" => roundtrip_as::<PathSet>(json_str),
        "Provenance" => roundtrip_as::<Provenance>(json_str),
        "MillSpec" => roundtrip_as::<MillSpec>(json_str),
        "LaserSpec" => roundtrip_as::<LaserSpec>(json_str),
        "Machine" => roundtrip_as::<Machine>(json_str),
        "Material" => roundtrip_as::<Material>(json_str),
        "Stock" | "StockData" => roundtrip_as::<Stock>(json_str),
        "Preset" => roundtrip_as::<Preset>(json_str),
        "Tool" => roundtrip_as::<Tool>(json_str),
        "Move" => roundtrip_as::<Move>(json_str),
        "Finding" => roundtrip_as::<Finding>(json_str),
        "Toolpath" => roundtrip_as::<Toolpath>(json_str),
        "PostContext" => roundtrip_as::<PostContext>(json_str),
        "LibraryData" => roundtrip_as::<LibraryData>(json_str),
        "VProfile" => roundtrip_as::<VProfile>(json_str),
        "VerifiedFileSummary" => roundtrip_as::<VerifiedFileSummary>(json_str),
        "DrawingPreview" => roundtrip_as::<DrawingPreview>(json_str),
        "ToolpathPreview" => roundtrip_as::<ToolpathPreview>(json_str),
        other => Err(PyValueError::new_err(format!(
            "unknown model kind: {other}"
        ))),
    }
}

/// Return all registered `(canonical_code, legacy_alias)` finding-code pairs.
#[pyfunction]
fn all_finding_codes() -> Vec<(&'static str, &'static str)> {
    ALL_FINDING_CODES.to_vec()
}

type Point = (f64, f64, f64);
/// One segment as `gcode.Segment`'s fields: (start, end, rapid, feed, line).
type SegmentTuple = (Point, Point, bool, Option<f64>, usize);
/// `gcode.Program`'s fields in order: (segments, problems, notes, seen, spindle, lengths).
type ProgramTuple = (
    Vec<SegmentTuple>,
    Vec<String>,
    Vec<String>,
    Vec<String>,
    Vec<f64>,
    Vec<usize>,
);

/// The most distinct dialect texts kept read; a few ship, so more means a caller passing ever new texts.
const DIALECT_CACHE_MAX: usize = 16;

/// Dialects already read and checked, by their TOML text. Lives here, in the leaf crate, so `gcodile-dialect`
/// stays free of state (and of `Mutex`, for wasm32).
static DIALECTS: OnceLock<Mutex<HashMap<String, Arc<gcodile_dialect::Dialect>>>> = OnceLock::new();

/// The dialect of a TOML text, read and checked once per text. A text that fails is not kept.
fn cached_dialect(toml_text: &str) -> Result<Arc<gcodile_dialect::Dialect>, String> {
    let cache = DIALECTS.get_or_init(|| Mutex::new(HashMap::new()));
    // a poisoned lock only means another reader panicked; the map itself is whole
    if let Some(d) = cache
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(toml_text)
    {
        return Ok(Arc::clone(d));
    }
    let dialect =
        Arc::new(gcodile_dialect::Dialect::from_toml(toml_text).map_err(|e| e.to_string())?);
    let mut map = cache.lock().unwrap_or_else(PoisonError::into_inner);
    if map.len() >= DIALECT_CACHE_MAX {
        map.clear();
    }
    map.insert(toml_text.to_owned(), Arc::clone(&dialect));
    Ok(dialect)
}

/// Kernel `parse`: read G-code like `gcodile.gcode.parse` (`gcodile-dialect`), with the dialect given as its TOML
/// text (read and checked once per text, then kept). Returns plain tuples and lists that `gcode._from_native`
/// turns into a `Program`. The GIL is released while reading.
#[pyfunction]
#[pyo3(signature = (text, strict, dialect_toml))]
fn parse(
    py: Python<'_>,
    text: String,
    strict: bool,
    dialect_toml: String,
) -> PyResult<ProgramTuple> {
    let read = py.detach(move || -> Result<ProgramTuple, String> {
        let dialect = cached_dialect(&dialect_toml)?;
        let prog = gcodile_dialect::parse(&text, strict, &dialect);
        let point = |p: [f64; 3]| (p[0], p[1], p[2]);
        let segments = prog
            .segments
            .into_iter()
            .map(|s| (point(s.start), point(s.end), s.rapid, s.feed, s.line))
            .collect();
        Ok((
            segments,
            prog.problems,
            prog.notes,
            prog.seen.into_iter().collect(),
            prog.spindle,
            prog.lengths,
        ))
    });
    read.map_err(PyValueError::new_err)
}

/// Kernel `simplify` (`gcodile/vcarve.py:simplify`): the ascending indices of the moves that stay.
///
/// `moves` is an iterable of `(x, y, z, feed)` per move, `feed` `None` for a rapid; the caller keeps its own move
/// objects and picks them by index, so nothing is rebuilt on the way back. The kernel runs without the GIL.
#[pyfunction]
fn simplify(py: Python<'_>, moves: &Bound<'_, PyAny>, tan: f64, tol: f64) -> PyResult<Vec<usize>> {
    let mut parsed: Vec<Move> = Vec::with_capacity(moves.len().unwrap_or(0));
    for item in moves.try_iter()? {
        let (x, y, z, feed): (f64, f64, f64, Option<f64>) = item?.extract()?;
        parsed.push(Move { x, y, z, feed });
    }
    py.detach(|| gcodile_vcarve::simplify_indices(&parsed, tan, tol))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

/// Kernel `post` (`gcodile/post.py:to_gcode`, crate `gcodile-post`): the G-code text of one tool's file.
///
/// Keyword-only. The job's fields come flat (`size` = stock x, y, thickness; `zero` = `StockData.zero`), the dialect
/// as its TOML text (read and checked once per text, then kept), and `toolpaths` as an iterable of
/// `(label, moves)`, where `moves` is an iterable of objects with the attributes `x`, `y`, `z` and `feed` (`None`
/// for a rapid), such as `gcodile.toolpath.Move`: they are read here, so the caller builds nothing per move.
/// `precision` `None` = the dialect's decimals. Whatever the writer refuses is a `ValueError` with its message (an
/// `InputError` in Python). The writer runs without the GIL.
#[pyfunction]
#[pyo3(signature = (
    *, job_name, machine_id, material, size, zero, tool_id, tool_diameter, rpm, safe_z, spindle_by_gcode,
    machine_arcs, air_frame, toolpaths, dialect_toml, precision, arcs
))]
#[allow(clippy::too_many_arguments)] // keyword-only: the flat fields of PostContext the writer reads
fn post(
    py: Python<'_>,
    job_name: String,
    machine_id: String,
    material: String,
    size: (f64, f64, f64),
    zero: String,
    tool_id: String,
    tool_diameter: f64,
    rpm: i64,
    safe_z: f64,
    spindle_by_gcode: bool,
    machine_arcs: bool,
    air_frame: bool,
    toolpaths: &Bound<'_, PyAny>,
    dialect_toml: String,
    precision: Option<i64>,
    arcs: bool,
) -> PyResult<String> {
    let (x, y, z, feed) = (
        pyo3::intern!(py, "x"),
        pyo3::intern!(py, "y"),
        pyo3::intern!(py, "z"),
        pyo3::intern!(py, "feed"),
    );
    let mut paths: Vec<(String, Vec<Move>)> = Vec::new();
    for item in toolpaths.try_iter()? {
        let (label, moves): (String, Bound<'_, PyAny>) = item?.extract()?;
        let mut parsed: Vec<Move> = Vec::with_capacity(moves.len().unwrap_or(0));
        for m in moves.try_iter()? {
            let m = m?;
            parsed.push(Move {
                x: m.getattr(x)?.extract()?,
                y: m.getattr(y)?.extract()?,
                z: m.getattr(z)?.extract()?,
                feed: m.getattr(feed)?.extract()?,
            });
        }
        paths.push((label, parsed));
    }
    let written = py.detach(|| -> Result<String, String> {
        let dialect = cached_dialect(&dialect_toml)?;
        let job = gcodile_post::PostJob {
            job_name: &job_name,
            machine_id: &machine_id,
            material: &material,
            size_x: size.0,
            size_y: size.1,
            thickness: size.2,
            zero: &zero,
            tool_id: &tool_id,
            tool_diameter,
            rpm,
            safe_z,
            spindle_by_gcode,
            machine_arcs,
            air_frame,
        };
        let refs: Vec<gcodile_post::PostPath<'_>> = paths
            .iter()
            .map(|(label, moves)| gcodile_post::PostPath { label, moves })
            .collect();
        gcodile_post::write_gcode(&job, &refs, &dialect, precision, arcs).map_err(|e| e.to_string())
    });
    written.map_err(PyValueError::new_err)
}

#[pymodule]
fn _gcodile_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI_VERSION", 1u32)?;
    m.add_function(wrap_pyfunction!(model_roundtrip_json, m)?)?;
    m.add_function(wrap_pyfunction!(all_finding_codes, m)?)?;
    m.add_function(wrap_pyfunction!(parse, m)?)?;
    m.add_function(wrap_pyfunction!(simplify, m)?)?;
    m.add_function(wrap_pyfunction!(post, m)?)?;
    Ok(())
}
