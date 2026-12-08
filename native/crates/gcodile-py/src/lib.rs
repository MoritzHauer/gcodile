//! Optional PyO3 extension module (`_gcodile_native`) exposing `gcodile-model` and native kernels.

use gcodile_dialect::Segment;
use gcodile_model::{
    ALL_FINDING_CODES, DrawingPreview, Finding, JobSpec, LaserSpec, LibraryData, Machine, Material,
    MillSpec, Move, OperationSpec, PathSet, Point2, Polygon2D, PostContext, Preset, Provenance,
    Region, Ring2D, Stock, TabsSpec, Tool, ToolType, Toolpath, ToolpathPreview, VProfile,
    VerifiedFileSummary,
};
use gcodile_verify::{CutsView, VerifyError};
use numpy::ndarray::Dimension;
use numpy::{
    Element, IntoPyArray, PyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray,
    PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray,
};
use pyo3::exceptions::{PyMemoryError, PyValueError};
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

/// One medial line for Python: `(xy (n, 2), rho (n,), a, b)`.
type MedialTuple<'py> = (
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray1<f64>>,
    usize,
    usize,
);

/// `(n, 2)` float64 points as a ring.
fn ring2(arr: &PyReadonlyArray2<'_, f64>) -> PyResult<Ring2D> {
    let view = arr.as_array();
    if view.dim().1 != 2 {
        return Err(PyValueError::new_err("a ring must be an (n, 2) array"));
    }
    Ok(Ring2D {
        points: view
            .rows()
            .into_iter()
            .map(|r| Point2::new(r[0], r[1]))
            .collect(),
    })
}

/// Kernel `medial_paths` (`gcodile/medial.py:medial_paths_from_rings`, crate `gcodile-vcarve`): the medial axis
/// lines of the region.
///
/// `polygons` is a list of `(outer, holes)`, each ring an `(n, 2)` float64 array (closed or not), `holes` a list of
/// them. Returns one `(xy, rho, a, b)` per line. A region the diagram cannot hold is a `ValueError` with the Python
/// code's message (an `InputError` in Python). The diagram is built without the GIL.
#[pyfunction]
#[pyo3(signature = (polygons, xy_error, max_rho = None))]
fn medial_paths<'py>(
    py: Python<'py>,
    polygons: Vec<(PyReadonlyArray2<'py, f64>, Vec<PyReadonlyArray2<'py, f64>>)>,
    xy_error: f64,
    max_rho: Option<f64>,
) -> PyResult<Vec<MedialTuple<'py>>> {
    let mut region = Region {
        polygons: Vec::with_capacity(polygons.len()),
    };
    for (outer, holes) in &polygons {
        region.polygons.push(Polygon2D {
            outer: ring2(outer)?,
            holes: holes.iter().map(ring2).collect::<PyResult<_>>()?,
        });
    }
    let paths = py
        .detach(|| gcodile_vcarve::medial_paths(&region, xy_error, max_rho))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    paths
        .into_iter()
        .map(|p| {
            let n = p.xy.len();
            let flat: Vec<f64> = p.xy.into_iter().flatten().collect();
            let xy = flat.into_pyarray(py).reshape([n, 2])?;
            Ok((xy, p.rho.into_pyarray(py), p.a, p.b))
        })
        .collect()
}

fn verify_err(e: VerifyError) -> PyErr {
    match e {
        VerifyError::TooManyPairs => PyMemoryError::new_err(e.to_string()),
        other => PyValueError::new_err(other.to_string()),
    }
}

fn not_contiguous(what: &str) -> PyErr {
    PyValueError::new_err(format!("{what} must be a C-contiguous float64/int64 array"))
}

/// Borrow an array for reading; an array borrowed for writing elsewhere (aliasing) is a `ValueError`, not a panic.
fn readonly<'py, T: Element, D: Dimension>(
    arr: &Bound<'py, PyArray<T, D>>,
    what: &str,
) -> PyResult<PyReadonlyArray<'py, T, D>> {
    arr.try_readonly()
        .map_err(|e| PyValueError::new_err(format!("{what}: {e}")))
}

/// Borrow an array for writing; a read-only or otherwise borrowed (aliased) array is a `ValueError`, not a panic.
fn readwrite<'py, T: Element, D: Dimension>(
    arr: &Bound<'py, PyArray<T, D>>,
    what: &str,
) -> PyResult<PyReadwriteArray<'py, T, D>> {
    arr.try_readwrite()
        .map_err(|e| PyValueError::new_err(format!("{what}: {e}")))
}

/// A cutter for the verifier kernels: only the shape fields count.
fn verify_tool(
    tool_type: &str,
    diameter: f64,
    angle: Option<f64>,
    tip_flat: f64,
) -> PyResult<Tool> {
    let tool_type = ToolType::parse(tool_type)
        .ok_or_else(|| PyValueError::new_err(format!("unknown tool type {tool_type:?}")))?;
    Ok(Tool {
        id: String::new(),
        tool_type,
        diameter,
        flutes: 1,
        flute_length: 0.0,
        presets: std::collections::BTreeMap::new(),
        owned: false,
        angle,
        tip_flat,
        shank_diameter: None,
        verify: String::new(),
    })
}

/// G-code line numbers (`np.int64`) as indices; a negative one is an error.
fn line_numbers(line: &PyReadonlyArray1<'_, i64>) -> PyResult<Vec<usize>> {
    line.as_slice()
        .map_err(|_| not_contiguous("line"))?
        .iter()
        .map(|&l| {
            usize::try_from(l)
                .map_err(|_| PyValueError::new_err(format!("negative line number {l}")))
        })
        .collect()
}

/// `(K, 3)` rows of a contiguous float64 array.
fn rows3<'a>(arr: &'a PyReadonlyArray2<'_, f64>, what: &str) -> PyResult<&'a [[f64; 3]]> {
    if arr.as_array().dim().1 != 3 {
        return Err(PyValueError::new_err(format!("{what} must have 3 columns")));
    }
    if !arr.as_array().is_standard_layout() {
        return Err(not_contiguous(what));
    }
    let (rows, rest) = arr
        .as_slice()
        .map_err(|_| not_contiguous(what))?
        .as_chunks::<3>();
    debug_assert!(rest.is_empty());
    Ok(rows)
}

/// Kernel `heightmap` (`gcodile/heightmap.py:_carve`): cut the moves into `heights` (`[iy, ix]`, C-contiguous
/// float64, changed in place). `segments` is `(K, 6)` start and end per move, `lines` their G-code lines. With
/// `track`, returns the deepest cut per pass and its line, else `(0, 0)`. The GIL is released while cutting.
/// A read-only `heights`, or one that shares memory with `segments` or `lines`, is a `ValueError`.
#[pyfunction]
#[pyo3(signature = (heights, extent, segments, lines, tool_type, diameter, angle, tip_flat, res, track))]
#[allow(clippy::too_many_arguments)]
fn heightmap(
    py: Python<'_>,
    heights: &Bound<'_, PyArray2<f64>>,
    extent: (f64, f64, f64, f64),
    segments: &Bound<'_, PyArray2<f64>>,
    lines: &Bound<'_, PyArray1<i64>>,
    tool_type: &str,
    diameter: f64,
    angle: Option<f64>,
    tip_flat: f64,
    res: f64,
    track: bool,
) -> PyResult<(f64, usize)> {
    let mut heights = readwrite(heights, "heights")?;
    let segments = readonly(segments, "segments")?;
    let lines = readonly(lines, "lines")?;
    let tool = verify_tool(tool_type, diameter, angle, tip_flat)?;
    let (ny, nx) = heights.as_array().dim();
    let (k, cols) = segments.as_array().dim();
    if cols != 6 {
        return Err(PyValueError::new_err(
            "segments must be (K, 6): start and end per move",
        ));
    }
    let line = line_numbers(&lines)?;
    if line.len() != k {
        return Err(PyValueError::new_err("segments and lines differ in length"));
    }
    if !segments.as_array().is_standard_layout() {
        return Err(not_contiguous("segments"));
    }
    let flat = segments
        .as_slice()
        .map_err(|_| not_contiguous("segments"))?;
    let (rows, _) = flat.as_chunks::<6>();
    let segs: Vec<Segment> = rows
        .iter()
        .zip(line)
        .map(|(r, line)| Segment {
            start: [r[0], r[1], r[2]],
            end: [r[3], r[4], r[5]],
            rapid: false,
            feed: None,
            line,
        })
        .collect();
    if !heights.as_array().is_standard_layout() {
        return Err(not_contiguous("heights"));
    }
    let h = heights
        .as_slice_mut()
        .map_err(|_| not_contiguous("heights"))?;
    let worst = py
        .detach(|| {
            gcodile_verify::heightmap::carve_into(h, ny, nx, extent, &segs, &tool, res, track)
        })
        .map_err(verify_err)?;
    Ok((worst.depth, worst.line))
}

/// Kernel `sweep_engagement` (`gcodile/sweep.py:engagement`): the deepest bite of the moves, its G-code line and
/// the surface afterwards (a new array; `before` stays as it is). The move arrays are read in place; the GIL is
/// released while sweeping.
#[pyfunction]
#[pyo3(signature = (a, b, r, inv_t, line, before, x0, y0, cell, limit, batch = 64))]
#[allow(clippy::too_many_arguments)]
fn sweep_engagement<'py>(
    py: Python<'py>,
    a: &Bound<'py, PyArray2<f64>>,
    b: &Bound<'py, PyArray2<f64>>,
    r: &Bound<'py, PyArray1<f64>>,
    inv_t: &Bound<'py, PyArray1<f64>>,
    line: &Bound<'py, PyArray1<i64>>,
    before: &Bound<'py, PyArray2<f64>>,
    x0: f64,
    y0: f64,
    cell: f64,
    limit: f64,
    batch: usize,
) -> PyResult<(f64, usize, Bound<'py, PyArray2<f64>>)> {
    let (a, b) = (readonly(a, "a")?, readonly(b, "b")?);
    let (r, inv_t) = (readonly(r, "r")?, readonly(inv_t, "inv_t")?);
    let before = readonly(before, "before")?;
    let line = line_numbers(&readonly(line, "line")?)?;
    let cuts = CutsView::new(
        rows3(&a, "a")?,
        rows3(&b, "b")?,
        r.as_slice().map_err(|_| not_contiguous("r"))?,
        inv_t.as_slice().map_err(|_| not_contiguous("inv_t"))?,
        &line,
    )
    .map_err(verify_err)?;
    let (ny, nx) = before.as_array().dim();
    if !before.as_array().is_standard_layout() {
        return Err(not_contiguous("before"));
    }
    let mut h = before
        .as_slice()
        .map_err(|_| not_contiguous("before"))?
        .to_vec();
    let worst = py
        .detach(|| {
            gcodile_verify::sweep::engagement(cuts, &mut h, nx, ny, x0, y0, cell, limit, batch)
        })
        .map_err(verify_err)?;
    let after = h.into_pyarray(py).reshape([ny, nx])?;
    Ok((worst.depth, worst.line, after))
}

/// Kernel `sweep_surface` (`gcodile/sweep.py:surface`): heights `[j, i]` at the cell centres of the grid, 0 where
/// nothing cuts. Raises `MemoryError` like the Python scan when the work list grows too long.
#[pyfunction]
#[pyo3(signature = (a, b, r, inv_t, line, x0, y0, cell, nx, ny))]
#[allow(clippy::too_many_arguments)]
fn sweep_surface<'py>(
    py: Python<'py>,
    a: &Bound<'py, PyArray2<f64>>,
    b: &Bound<'py, PyArray2<f64>>,
    r: &Bound<'py, PyArray1<f64>>,
    inv_t: &Bound<'py, PyArray1<f64>>,
    line: &Bound<'py, PyArray1<i64>>,
    x0: f64,
    y0: f64,
    cell: f64,
    nx: usize,
    ny: usize,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (a, b) = (readonly(a, "a")?, readonly(b, "b")?);
    let (r, inv_t) = (readonly(r, "r")?, readonly(inv_t, "inv_t")?);
    let line = line_numbers(&readonly(line, "line")?)?;
    let cuts = CutsView::new(
        rows3(&a, "a")?,
        rows3(&b, "b")?,
        r.as_slice().map_err(|_| not_contiguous("r"))?,
        inv_t.as_slice().map_err(|_| not_contiguous("inv_t"))?,
        &line,
    )
    .map_err(verify_err)?;
    let h = py
        .detach(|| gcodile_verify::sweep::surface(cuts, x0, y0, cell, nx, ny))
        .map_err(verify_err)?;
    h.into_pyarray(py).reshape([ny, nx])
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

/// A small model record from its `schemas.to_dict` JSON (ADR 0014: JSON only for small records).
fn record<T: serde::de::DeserializeOwned>(json: &str, what: &str) -> PyResult<T> {
    serde_json::from_str(json)
        .map_err(|e| PyValueError::new_err(format!("{what}: invalid JSON: {e}")))
}

/// The moves of a parsed file from its arrays: `segments` `(K, 6)` start and end, `lines` `(K,)`, and for the file
/// being checked `rapid` `(K,)` and `feed` `(K,)` (NaN = no feed).
fn segments_of(
    segments: &Bound<'_, PyArray2<f64>>,
    lines: &Bound<'_, PyArray1<i64>>,
    rapid: Option<&Bound<'_, PyArray1<bool>>>,
    feed: Option<&Bound<'_, PyArray1<f64>>>,
) -> PyResult<Vec<Segment>> {
    let segments = readonly(segments, "segments")?;
    let line = line_numbers(&readonly(lines, "lines")?)?;
    let (k, cols) = segments.as_array().dim();
    if cols != 6 {
        return Err(PyValueError::new_err(
            "segments must be (K, 6): start and end per move",
        ));
    }
    if line.len() != k {
        return Err(PyValueError::new_err("segments and lines differ in length"));
    }
    if !segments.as_array().is_standard_layout() {
        return Err(not_contiguous("segments"));
    }
    let rapid = rapid.map(|r| readonly(r, "rapid")).transpose()?;
    let rapid = rapid
        .as_ref()
        .map(|r| r.as_slice().map_err(|_| not_contiguous("rapid")))
        .transpose()?;
    let feed = feed.map(|f| readonly(f, "feed")).transpose()?;
    let feed = feed
        .as_ref()
        .map(|f| f.as_slice().map_err(|_| not_contiguous("feed")))
        .transpose()?;
    if rapid.is_some_and(|r| r.len() != k) || feed.is_some_and(|f| f.len() != k) {
        return Err(PyValueError::new_err(
            "segments, rapid and feed differ in length",
        ));
    }
    let flat = segments
        .as_slice()
        .map_err(|_| not_contiguous("segments"))?;
    let (rows, _) = flat.as_chunks::<6>();
    Ok(rows
        .iter()
        .zip(line)
        .enumerate()
        .map(|(i, (r, line))| Segment {
            start: [r[0], r[1], r[2]],
            end: [r[3], r[4], r[5]],
            rapid: rapid.is_some_and(|v| v[i]),
            feed: feed.map(|v| v[i]).filter(|f| !f.is_nan()),
            line,
        })
        .collect())
}

/// One finding as `(level, text, code, value)`, the fields of `problems.Finding`.
type FindingTuple = (String, String, String, Option<f64>);

/// Kernel `check` (`gcodile/check.py:check`, crate `gcodile-verify`): the findings of a parsed file, the independent
/// second checker of ADR 0015.
///
/// Keyword-only. The program comes as arrays (`segments` `(K, 6)` float64 start and end per move, `lines` int64,
/// `rapid` bool, `feed` float64 with NaN for no feed) and its plain fields; machine, stock, tool and preset as their
/// `schemas.to_dict` JSON; the dialect as its TOML text (read and checked once per text, then kept). `before` is a
/// list of `(segments, lines, tool_json)` of the files run earlier on the same stock. The checker runs without the
/// GIL. A machine that is not a mill is a `ValueError` (the caller raises `InputError` before).
type BeforeEntry<'py> = (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i64>>, String);

#[pyfunction]
#[pyo3(signature = (
    *, segments, lines, rapid, feed, problems, seen, spindle, lengths, machine_json, stock_json, tool_json,
    preset_json, dialect_toml, strict_inlay, before, faced, rpm
))]
#[allow(clippy::too_many_arguments)] // keyword-only: the fields of Program and the arguments of check.check
fn check<'py>(
    py: Python<'py>,
    segments: &Bound<'py, PyArray2<f64>>,
    lines: &Bound<'py, PyArray1<i64>>,
    rapid: &Bound<'py, PyArray1<bool>>,
    feed: &Bound<'py, PyArray1<f64>>,
    problems: Vec<String>,
    seen: Vec<String>,
    spindle: Vec<f64>,
    lengths: Vec<usize>,
    machine_json: &str,
    stock_json: &str,
    tool_json: Option<&str>,
    preset_json: Option<&str>,
    dialect_toml: String,
    strict_inlay: bool,
    before: Vec<BeforeEntry<'py>>,
    faced: f64,
    rpm: Option<i64>,
) -> PyResult<Vec<FindingTuple>> {
    let prog = gcodile_dialect::Program {
        segments: segments_of(segments, lines, Some(rapid), Some(feed))?,
        problems,
        notes: Vec::new(),
        seen: seen.into_iter().collect(),
        spindle,
        lengths,
    };
    let machine: Machine = record(machine_json, "machine_json")?;
    let stock: Stock = record(stock_json, "stock_json")?;
    let tool: Option<Tool> = tool_json.map(|j| record(j, "tool_json")).transpose()?;
    let preset: Option<Preset> = preset_json.map(|j| record(j, "preset_json")).transpose()?;
    let mut earlier: Vec<(gcodile_dialect::Program, Tool)> = Vec::with_capacity(before.len());
    for (segs, lines, tool_json) in &before {
        let program = gcodile_dialect::Program {
            segments: segments_of(segs, lines, None, None)?,
            ..gcodile_dialect::Program::default()
        };
        earlier.push((program, record(tool_json, "before tool_json")?));
    }
    // Rust errors only while the GIL is released; the PyErr is built after it is back
    let findings = py.detach(|| -> Result<Vec<Finding>, VerifyError> {
        let dialect = cached_dialect(&dialect_toml).map_err(VerifyError::InvalidInput)?;
        let before: Vec<(&gcodile_dialect::Program, &Tool)> =
            earlier.iter().map(|(p, t)| (p, t)).collect();
        let opts = gcodile_verify::CheckOptions {
            tool: tool.as_ref(),
            preset: preset.as_ref(),
            strict_inlay,
            before: &before,
            faced,
            rpm,
        };
        gcodile_verify::check(&prog, &machine, &stock, &dialect, &opts)
    });
    Ok(findings
        .map_err(verify_err)?
        .into_iter()
        .map(|f| (f.level.to_string(), f.text, f.code, f.value))
        .collect())
}

#[pymodule]
fn _gcodile_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI_VERSION", 1u32)?;
    m.add("VERIFY_VERSION", gcodile_verify::VERSION)?;
    m.add_function(wrap_pyfunction!(check, m)?)?;
    m.add_function(wrap_pyfunction!(model_roundtrip_json, m)?)?;
    m.add_function(wrap_pyfunction!(all_finding_codes, m)?)?;
    m.add_function(wrap_pyfunction!(parse, m)?)?;
    m.add_function(wrap_pyfunction!(post, m)?)?;
    m.add_function(wrap_pyfunction!(simplify, m)?)?;
    m.add_function(wrap_pyfunction!(medial_paths, m)?)?;
    m.add_function(wrap_pyfunction!(heightmap, m)?)?;
    m.add_function(wrap_pyfunction!(sweep_engagement, m)?)?;
    m.add_function(wrap_pyfunction!(sweep_surface, m)?)?;
    Ok(())
}
