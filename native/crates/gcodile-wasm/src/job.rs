//! The whole-job kernels (phase 5a): a job or one operation from its spec to the toolpaths, the posted G-code and the
//! checker's findings, in one call. The operations come from `gcodile-ops` (Profile, Pocket, Trace) and
//! `gcodile-vcarve` (`plan`, which does the floor clearing, and V-engrave), the files from `gcodile-plan`, the writer
//! from `gcodile-post` and the verdict from `gcodile-verify`, as `gcodile/job.py:build_job` runs them. The result is
//! plain data: nothing is written anywhere, no preview is drawn and no sheet is made (`gcodile-plan` and phase 5b
//! have those).
//!
//! Requests carry the model's JSON (`JobSpec`, the operation specs, `Stock`) and the library as TOML text, like the
//! other kernels: `machine_toml` (the profile of `machine_id`), `tools_toml`, `materials_toml` and `dialect_toml`.
//! A refusal is the Python message (status 1), as for the other kernels.

use gcodile_dialect::{Dialect, Program};
use gcodile_model::{
    Finding, JobSpec, LibraryData, OperationSpec, PocketSpec, ProfileSpec, Stock, Tool, Toolpath,
    TraceSpec, VCarveSpec, VEngraveSpec, parse_machine_toml, parse_materials_toml,
    parse_tools_toml,
};
use serde::{Deserialize, Serialize};

use crate::api::{Answer, PostFile, answer, dialect, read, verify_err, write_file};

/// The library as text: the TOML of the machine profile, the tool and material libraries and the dialect.
#[derive(Deserialize)]
struct LibraryText {
    machine_toml: String,
    tools_toml: String,
    materials_toml: String,
    dialect_toml: String,
}

impl LibraryText {
    fn read(&self, machine_id: &str) -> Result<(LibraryData, Dialect), String> {
        let (machine, _) =
            parse_machine_toml(machine_id, &self.machine_toml).map_err(|e| e.to_string())?;
        let (tools, _) = parse_tools_toml(&self.tools_toml).map_err(|e| e.to_string())?;
        let (materials, _) =
            parse_materials_toml(&self.materials_toml).map_err(|e| e.to_string())?;
        let library = LibraryData {
            machine,
            tools,
            materials,
        };
        Ok((library, dialect(&self.dialect_toml)?))
    }
}

const fn yes() -> bool {
    true
}

/// How the files are written and judged.
#[derive(Deserialize)]
struct Options {
    /// Decimals of X, Y and Z (None: the dialect's).
    #[serde(default)]
    precision: Option<i64>,
    /// Run the checker on every file (default). Off, a file has no checker findings and 0 minutes.
    #[serde(default = "yes")]
    check: bool,
}

#[derive(Deserialize)]
struct BuildRequest {
    #[serde(flatten)]
    library: LibraryText,
    #[serde(flatten)]
    options: Options,
    job: JobSpec,
}

/// One tool's file of a job.
#[derive(Serialize)]
struct FileAnswer {
    /// The file name without extension.
    stem: String,
    tool_id: String,
    rpm: u32,
    /// Indices into the answer's `toolpaths`, in cutting order.
    toolpaths: Vec<usize>,
    gcode: String,
    /// What the operations say about their own toolpaths (`Toolpath.findings`); Python's `Output.findings` is these
    /// and `findings` after them.
    generator_findings: Vec<Finding>,
    /// The checker's findings on `gcode`, the earlier files being `before`.
    findings: Vec<Finding>,
    /// The run time estimate (`gcodile-verify`); 0 without moves or with `check` off.
    minutes: f64,
}

#[derive(Serialize)]
struct BuildAnswer {
    name: String,
    /// The job's notes, then those the operations add (a V-carving's floor left uncut).
    notes: Vec<String>,
    toolpaths: Vec<Toolpath>,
    files: Vec<FileAnswer>,
    /// The sum of the files' run times (`Built.minutes`).
    minutes: f64,
    tool_changes: usize,
    /// The checker's name for a setup sheet: `gcodile-verify <version>`, empty with `check` off.
    checker: String,
}

/// An operation's toolpaths in cutting order and the notes it adds (`gcodile/job.py:toolpaths_of`).
fn generate(
    op: &OperationSpec,
    stock: &Stock,
    library: &LibraryData,
) -> Result<(Vec<Toolpath>, Vec<String>), String> {
    let one = |r: Result<Toolpath, String>| r.map(|tp| (vec![tp], Vec::new()));
    match op {
        OperationSpec::Profile(s) => {
            one(gcodile_ops::profile(s, stock, library).map_err(|e| e.to_string()))
        }
        OperationSpec::Pocket(s) => {
            one(gcodile_ops::pocket(s, stock, library).map_err(|e| e.to_string()))
        }
        OperationSpec::Trace(s) => {
            one(gcodile_ops::trace(s, stock, library).map_err(|e| e.to_string()))
        }
        OperationSpec::Vengrave(s) => {
            one(gcodile_vcarve::vengrave(s, stock, library).map_err(|e| e.to_string()))
        }
        OperationSpec::Vcarve(s) => {
            let p = gcodile_vcarve::plan(s, stock, library).map_err(|e| e.to_string())?;
            Ok((p.toolpaths, p.notes))
        }
    }
}

fn tool_of<'a>(library: &'a LibraryData, id: &str) -> Result<&'a Tool, String> {
    library.tools.get(id).ok_or_else(|| {
        let lib = library
            .machine
            .as_mill()
            .map_or_else(|_| String::new(), |m| m.tools.clone());
        format!("unknown tool '{id}' (see gcodile/data/tools/{lib}.toml)")
    })
}

/// `gcodile/job.py:build_job` without its previews, simulation and sheet: operations, one file per tool, the posted
/// G-code and the checker on each file after the earlier ones.
fn build_job(
    job: &JobSpec,
    library: &LibraryData,
    d: &Dialect,
    options: &Options,
) -> Result<BuildAnswer, String> {
    library.machine.as_mill().map_err(|e| e.to_string())?;
    let mut toolpaths: Vec<Toolpath> = Vec::new();
    let mut notes = job.notes.clone();
    for op in &job.operations {
        let (tps, added) = generate(op, &job.stock, library)?;
        toolpaths.extend(tps);
        notes.extend(added);
    }

    let plan = gcodile_plan::plan_files(&job.name, &toolpaths, &job.tool_order);
    let mut files: Vec<FileAnswer> = Vec::new();
    let mut programs: Vec<(Program, &Tool)> = Vec::new();
    for file in &plan {
        let tool = tool_of(library, &file.tool_id)?;
        let paths: Vec<gcodile_post::PostPath<'_>> = file
            .toolpaths
            .iter()
            .map(|&i| gcodile_post::PostPath {
                label: &toolpaths[i].label,
                moves: &toolpaths[i].moves,
            })
            .collect();
        let gcode = write_file(
            &PostFile {
                job_name: &job.name,
                machine: &library.machine,
                stock: &job.stock,
                tool,
                rpm: i64::from(file.rpm),
                air_frame: job.air_frame,
            },
            &paths,
            d,
            options.precision,
            job.arcs,
        )?;
        let program = gcodile_dialect::parse(&gcode, false, d);
        let (findings, minutes) = if options.check {
            let before: Vec<(&Program, &Tool)> = programs.iter().map(|(p, t)| (p, *t)).collect();
            let opts = gcodile_verify::CheckOptions {
                tool: Some(tool),
                preset: tool
                    .presets
                    .get(job.stock.resolve_preset(&library.materials)),
                strict_inlay: false,
                before: &before,
                faced: 0.0,
                rpm: Some(i64::from(file.rpm)),
            };
            let findings = gcodile_verify::check(&program, &library.machine, &job.stock, d, &opts)
                .map_err(verify_err)?;
            let minutes = if program.segments.is_empty() {
                0.0
            } else {
                gcodile_verify::estimate_minutes(&program, &library.machine).map_err(verify_err)?
            };
            (findings, minutes)
        } else {
            (Vec::new(), 0.0)
        };
        files.push(FileAnswer {
            stem: file.stem.clone(),
            tool_id: file.tool_id.clone(),
            rpm: file.rpm,
            toolpaths: file.toolpaths.clone(),
            gcode,
            generator_findings: file
                .toolpaths
                .iter()
                .flat_map(|&i| toolpaths[i].findings.iter().cloned())
                .collect(),
            findings,
            minutes,
        });
        programs.push((program, tool));
    }
    let minutes: Vec<f64> = files.iter().map(|f| f.minutes).collect();
    let tool_ids: Vec<&str> = files.iter().map(|f| f.tool_id.as_str()).collect();
    Ok(BuildAnswer {
        name: job.name.clone(),
        notes,
        toolpaths,
        minutes: gcodile_plan::python_sum(&minutes),
        tool_changes: gcodile_plan::tool_changes(&tool_ids),
        checker: if options.check {
            format!("gcodile-verify {}", gcodile_verify::VERSION)
        } else {
            String::new()
        },
        files,
    })
}

/// `{job: JobSpec, machine_toml, tools_toml, materials_toml, dialect_toml, precision?, check?}` -> `{name, notes,
/// toolpaths: [{tool_id, rpm, moves, label, findings}], files: [{stem, tool_id, rpm, toolpaths, gcode,
/// generator_findings, findings, minutes}], minutes, tool_changes, checker}`: the whole job, as `build_job` runs it
/// up to the checked files. `job.machine_id` names the profile in `machine_toml`. A pocket's `clearance` (the relief
/// `prepare_pockets` derives from later cuts) is part of its spec; nothing derives it here.
///
/// # Errors
/// An invalid request, library or dialect, a machine that is not a mill, what an operation refuses (the Python
/// message), and what the writer and the checker refuse.
pub fn build(req: &str) -> Answer {
    let r: BuildRequest = read(req)?;
    let (library, d) = r.library.read(&r.job.machine_id)?;
    answer(&build_job(&r.job, &library, &d, &r.options)?)
}

/// One operation's request: its spec without the `kind`, on a stock of a machine, as a one-operation job.
#[derive(Deserialize)]
struct OpRequest<S> {
    #[serde(flatten)]
    library: LibraryText,
    #[serde(flatten)]
    options: Options,
    machine_id: String,
    stock: Stock,
    spec: S,
    /// The job's name, so the file's (default `op`).
    #[serde(default = "op_name")]
    name: String,
}

fn op_name() -> String {
    "op".to_owned()
}

fn one_op<S: for<'de> Deserialize<'de>>(req: &str, wrap: fn(S) -> OperationSpec) -> Answer {
    let r: OpRequest<S> = read(req)?;
    let (library, d) = r.library.read(&r.machine_id)?;
    let job = JobSpec {
        name: r.name,
        machine_id: r.machine_id,
        stock: r.stock,
        operations: vec![wrap(r.spec)],
        notes: Vec::new(),
        air_frame: false,
        arcs: false,
        tool_order: Vec::new(),
    };
    answer(&build_job(&job, &library, &d, &r.options)?)
}

/// `{machine_id, machine_toml, tools_toml, materials_toml, dialect_toml, stock, spec: ProfileSpec, name?,
/// precision?, check?}` -> [`build`]'s answer for a job of this one profile (`gcodile-ops` `profile`).
///
/// # Errors
/// As [`build`].
pub fn profile(req: &str) -> Answer {
    one_op::<ProfileSpec>(req, OperationSpec::Profile)
}

/// As [`profile`], for a `PocketSpec` (`gcodile-ops` `pocket`).
///
/// # Errors
/// As [`build`].
pub fn pocket(req: &str) -> Answer {
    one_op::<PocketSpec>(req, OperationSpec::Pocket)
}

/// As [`profile`], for a `TraceSpec` (`gcodile-ops` `trace`).
///
/// # Errors
/// As [`build`].
pub fn trace(req: &str) -> Answer {
    one_op::<TraceSpec>(req, OperationSpec::Trace)
}

/// As [`profile`], for a `VCarveSpec` (`gcodile-vcarve` `plan`: floor clearing with the `clearing` end mills, the
/// V-bit last; the answer's `notes` name the floor left uncut).
///
/// # Errors
/// As [`build`].
pub fn vcarve(req: &str) -> Answer {
    one_op::<VCarveSpec>(req, OperationSpec::Vcarve)
}

/// As [`profile`], for a `VEngraveSpec` (`gcodile-vcarve` `vengrave`).
///
/// # Errors
/// As [`build`].
pub fn vengrave(req: &str) -> Answer {
    one_op::<VEngraveSpec>(req, OperationSpec::Vengrave)
}

/// Both carved surfaces of two files on one stock, compared as `gcodile-vcarve`'s parity tests hold an exception to
/// Python's toolpath (`tests/plan_parity.rs`, `tests/op_parity.rs`).
#[derive(Deserialize)]
struct CarvedRequest {
    a: String,
    b: String,
    dialect_toml: String,
    stock: Stock,
    tool: Tool,
    /// The grid, mm (the golden corpus's metrics use 0.05).
    cell: f64,
}

#[derive(Serialize)]
struct CarvedAnswer {
    /// The deepest z of each, over the cells the blank has at 0 (not the margin).
    deepest: [f64; 2],
    /// The material each removes, mm3.
    removed: [f64; 2],
    /// Cells either cuts into, and of them those more than `max(0.02, 0.002 x |shallower z|)` mm apart.
    cut: usize,
    off: usize,
    worst: f64,
}

/// `{a, b, dialect_toml, stock, tool, cell}` -> `{deepest: [a, b], removed: [a, b], cut, off, worst}`: file `a` and
/// file `b` (G-code text) cut into fresh stock with `tool` on a `cell` grid (`gcodile-verify` `heightmap::simulate`)
/// and compared cell by cell; `off` counts the cells whose depths differ by more than ADR 0016's shape bound
/// max(0.02 mm, 0.002 x the shallower z).
///
/// # Errors
/// An invalid request or dialect, a cutter without a kernel, a bad `cell`.
#[allow(clippy::cast_precision_loss)]
pub fn carved_diff(req: &str) -> Answer {
    let r: CarvedRequest = read(req)?;
    let d = dialect(&r.dialect_toml)?;
    let blank = gcodile_verify::heightmap::blank(&r.stock, r.cell, r.tool.diameter + 2.0)
        .map_err(verify_err)?;
    let carve = |text: &str| -> Result<gcodile_verify::Heightmap, String> {
        let prog = gcodile_dialect::parse(text, false, &d);
        gcodile_verify::heightmap::simulate(&prog, &r.stock, &r.tool, r.cell).map_err(verify_err)
    };
    let (a, b) = (carve(&r.a)?, carve(&r.b)?);
    if (a.nx, a.ny, a.extent) != (b.nx, b.ny, b.extent) {
        return Err("the two files' grids differ".to_owned());
    }
    let deepest = |h: &gcodile_verify::Heightmap| {
        h.heights
            .iter()
            .zip(&blank.heights)
            .filter(|(_, c)| **c == 0.0)
            .fold(f64::INFINITY, |m, (z, _)| m.min(*z))
    };
    let removed = |h: &gcodile_verify::Heightmap| {
        h.heights
            .iter()
            .zip(&blank.heights)
            .map(|(z, c)| c - z)
            .sum::<f64>()
            * r.cell
            * r.cell
    };
    let (mut cut, mut off, mut worst) = (0_usize, 0_usize, 0.0_f64);
    for ((x, y), c) in a.heights.iter().zip(&b.heights).zip(&blank.heights) {
        if x < c || y < c {
            cut += 1;
            let dz = (x - y).abs();
            worst = worst.max(dz);
            if dz > 0.02_f64.max(0.002 * x.min(*y).abs()) {
                off += 1;
            }
        }
    }
    answer(&CarvedAnswer {
        deepest: [deepest(&a), deepest(&b)],
        removed: [removed(&a), removed(&b)],
        cut,
        off,
        worst,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");
    const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
    const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
    const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");

    fn request(extra: serde_json::Value) -> String {
        let mut v = serde_json::json!({
            "machine_toml": SHAPEOKO, "tools_toml": MILL_TOOLS, "materials_toml": MATERIALS,
            "dialect_toml": GRBL, "machine_id": "shapeoko-3-xxl",
            "stock": {"size_x": 100.0, "size_y": 100.0, "thickness": 6.0, "material": "multiplex",
                      "origin": [0.0, 0.0]},
        });
        v.as_object_mut()
            .expect("object")
            .extend(extra.as_object().expect("object").clone());
        v.to_string()
    }

    fn square(side: f64) -> serde_json::Value {
        serde_json::json!({"outer": {"points": [[20.0, 20.0], [20.0 + side, 20.0],
            [20.0 + side, 20.0 + side], [20.0, 20.0 + side]]}, "holes": []})
    }

    #[test]
    fn a_profile_is_built_posted_and_checked() {
        let spec = serde_json::json!({"shape": square(30.0), "tool": "flat-4mm-2f", "depth": 6.8});
        let v: serde_json::Value = serde_json::from_str(
            &profile(&request(serde_json::json!({"spec": spec, "name": "sq"}))).expect("built"),
        )
        .expect("JSON");
        assert_eq!(v["name"], "sq");
        assert_eq!(v["files"].as_array().map(Vec::len), Some(1));
        let file = &v["files"][0];
        assert_eq!(file["stem"], "sq");
        assert!(
            file["gcode"]
                .as_str()
                .expect("gcode")
                .starts_with("(Job: sq)\n")
        );
        assert!(file["minutes"].as_f64().expect("minutes") > 0.0);
        assert!(!file["findings"].as_array().expect("findings").is_empty());
        assert_eq!(
            v["checker"],
            format!("gcodile-verify {}", gcodile_verify::VERSION)
        );
        assert_eq!(v["toolpaths"].as_array().map(Vec::len), Some(1));
    }

    #[test]
    fn check_off_skips_the_checker_and_a_refusal_is_a_message() {
        let spec = serde_json::json!({"shape": square(30.0), "tool": "flat-4mm-2f", "depth": 6.8});
        let v: serde_json::Value = serde_json::from_str(
            &profile(&request(serde_json::json!({"spec": spec, "check": false}))).expect("built"),
        )
        .expect("JSON");
        assert_eq!(v["files"][0]["findings"], serde_json::json!([]));
        assert_eq!(v["checker"], "");
        let bad = serde_json::json!({"shape": square(30.0), "tool": "nope", "depth": 3.0});
        let e = profile(&request(serde_json::json!({"spec": bad}))).expect_err("unknown tool");
        assert!(e.starts_with("unknown tool 'nope'"), "{e}");
    }

    #[test]
    fn a_job_makes_one_file_per_tool_and_keeps_its_notes() {
        let job = serde_json::json!({
            "name": "j", "machine_id": "shapeoko-3-xxl", "stock": {"size_x": 100.0, "size_y": 100.0,
                "thickness": 6.0, "material": "multiplex", "origin": [0.0, 0.0]},
            "operations": [
                {"kind": "pocket", "shape": {"polygons": [square(30.0)]}, "tool": "flat-4mm-2f", "depth": 2.0},
                {"kind": "trace", "lines": {"lines": [[[10.0, 10.0], [90.0, 10.0]]]},
                 "tool": "flat-2mm-2f", "depth": 1.0},
            ],
            "notes": ["n"],
        });
        let v: serde_json::Value =
            serde_json::from_str(&build(&request(serde_json::json!({"job": job}))).expect("built"))
                .expect("JSON");
        let stems: Vec<&str> = v["files"]
            .as_array()
            .expect("files")
            .iter()
            .filter_map(|f| f["stem"].as_str())
            .collect();
        assert_eq!(stems, ["j_1_flat-4mm-2f", "j_2_flat-2mm-2f"]);
        assert_eq!(v["tool_changes"], 1);
        assert_eq!(v["notes"], serde_json::json!(["n"]));
    }
}
