//! Optional PyO3 extension module (`_gcodile_native`) exposing `gcodile-model` and native kernels.

use gcodile_model::{
    ALL_FINDING_CODES, DrawingPreview, Finding, JobSpec, LaserSpec, LibraryData, Machine, Material,
    MillSpec, Move, OperationSpec, PathSet, Polygon2D, PostContext, Preset, Provenance, Region,
    Ring2D, Stock, TabsSpec, Tool, Toolpath, ToolpathPreview, VProfile, VerifiedFileSummary,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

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

#[pymodule]
fn _gcodile_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI_VERSION", 1u32)?;
    m.add_function(wrap_pyfunction!(model_roundtrip_json, m)?)?;
    m.add_function(wrap_pyfunction!(all_finding_codes, m)?)?;
    m.add_function(wrap_pyfunction!(simplify, m)?)?;
    Ok(())
}
