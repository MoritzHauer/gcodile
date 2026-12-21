//! Building a job's files in a folder: operations to toolpaths, one posted `.nc` per tool, the checker's verdict, the
//! previews, the parts SVG (`gcodile/job.py:build_job`, on the Rust core). The setup sheet is written by the caller,
//! once it knows whether the files passed.

use std::fs;
use std::path::Path;

use gcodile_dialect::{Dialect, Program};
use gcodile_model::{
    Finding, JobSpec, LibraryData, OperationSpec, Stock, Tool, ToolType, Toolpath,
};
use gcodile_protocol::{Cancelled, Context};
use gcodile_render::{HeightGrid, RenderOptions, shaded_png, toolpath_png};
use gcodile_verify::heightmap::simulate_files;

use super::tojob::Made;

/// A G-code file of the job with what the checker said of it.
pub struct OutFile {
    pub stem: String,
    pub tool: Tool,
    pub rpm: u32,
    pub minutes: f64,
    /// The operations' own findings on the file's toolpaths, then the checker's.
    pub findings: Vec<Finding>,
    pub checker: String,
}

impl OutFile {
    #[must_use]
    pub fn nc(&self) -> String {
        format!("{}.nc", self.stem)
    }

    #[must_use]
    pub fn preview(&self) -> String {
        format!("{}.png", self.stem)
    }
}

/// A built job.
pub struct Built {
    pub outputs: Vec<OutFile>,
    pub notes: Vec<String>,
    pub minutes: f64,
    /// `<name>_milled.png` was written.
    pub milled: bool,
}

/// Why a build stopped.
pub enum Stop {
    Cancelled,
    /// An operation or the writer refuses the design (Python's `InputError` in `build_job`).
    Refused(String),
    /// A bug or a broken install.
    Fault(String),
}

impl From<Cancelled> for Stop {
    fn from(_: Cancelled) -> Self {
        Self::Cancelled
    }
}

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

fn label_of(op: &OperationSpec) -> (&str, &str) {
    match op {
        OperationSpec::Profile(s) => (&s.label, &s.tool),
        OperationSpec::Pocket(s) => (&s.label, &s.tool),
        OperationSpec::Trace(s) => (&s.label, &s.tool),
        OperationSpec::Vcarve(s) => (&s.label, &s.tool),
        OperationSpec::Vengrave(s) => (&s.label, &s.tool),
    }
}

fn write(dir: &Path, name: &str, bytes: &[u8]) -> Result<(), Stop> {
    fs::write(dir.join(name), bytes).map_err(|e| Stop::Fault(format!("cannot write {name}: {e}")))
}

fn tool_of<'a>(library: &'a LibraryData, id: &str) -> Result<&'a Tool, Stop> {
    library
        .tools
        .get(id)
        .ok_or_else(|| Stop::Refused(format!("unknown tool '{id}'")))
}

/// The parts SVG: the cut-outs on the stock, Y flipped (`report.write_svg`).
fn parts_svg(parts: &[gcodile_model::Polygon2D], stock: &Stock) -> String {
    let [ox, oy] = stock.origin;
    let mut paths = Vec::new();
    for poly in parts {
        let pts: Vec<String> = poly
            .outer
            .points
            .iter()
            .chain(poly.outer.points.first())
            .map(|p| format!("{:.3},{:.3}", p.x + ox, stock.size_y - p.y - oy))
            .collect();
        paths.push(format!(
            "  <path d=\"M {} Z\" style=\"fill:none;stroke:#000;stroke-width:0.3\"/>",
            pts.join(" L ")
        ));
    }
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"{}mm\" \
         height=\"{}mm\" viewBox=\"0 0 {} {}\">\n{}\n</svg>\n",
        py_float(stock.size_x),
        py_float(stock.size_y),
        py_float(stock.size_x),
        py_float(stock.size_y),
        paths.join("\n")
    )
}

/// Python's `str(float)` for the plain numbers a stock has.
fn py_float(v: f64) -> String {
    format!("{v:?}")
}

/// Build the job's files into `dir`: `<stem>.nc` and `<stem>.png` per tool, `<name>_milled.png` and, for a job with
/// cut-outs, `<name>.svg`.
///
/// # Errors
/// [`Stop::Cancelled`] when the request is cancelled between two steps, [`Stop::Refused`] for what an operation or the
/// writer refuses, [`Stop::Fault`] for a file that cannot be written or a checker that fails.
pub fn build(made: &Made, dialect: &Dialect, dir: &Path, ctx: &Context) -> Result<Built, Stop> {
    let cancel = &ctx.cancel;
    let JobSpec {
        name,
        stock,
        tool_order,
        air_frame,
        arcs,
        ..
    } = &made.spec;
    let library = &made.loaded.library;
    let tell = |step: &str, cutter: Option<&str>| -> Result<(), Stop> {
        ctx.tell(step, cutter);
        cancel.check()?;
        Ok(())
    };
    let mut toolpaths: Vec<Toolpath> = Vec::new();
    let mut notes = made.spec.notes.clone();
    let derived = super::pockets::prepare_pockets(&made.spec, library).map_err(Stop::Refused)?;
    cancel.check()?;
    for op in &derived {
        let (label, tool) = label_of(op);
        tell(&format!("Planning the cutter's path: {label}"), Some(tool))?;
        let (tps, added) = generate(op, stock, library).map_err(Stop::Refused)?;
        toolpaths.extend(tps);
        notes.extend(added);
    }
    let files = gcodile_plan::plan_files(name, &toolpaths, tool_order);
    let mut programs: Vec<(Program, &Tool)> = Vec::new();
    let mut texts: Vec<String> = Vec::new();
    for (n, file) in files.iter().enumerate() {
        tell(
            &format!("Writing file {} of {}", n + 1, files.len()),
            Some(&file.tool_id),
        )?;
        let tool = tool_of(library, &file.tool_id)?;
        let paths: Vec<gcodile_post::PostPath<'_>> = file
            .toolpaths
            .iter()
            .map(|&i| gcodile_post::PostPath {
                label: &toolpaths[i].label,
                moves: &toolpaths[i].moves,
            })
            .collect();
        let mill = library
            .machine
            .as_mill()
            .map_err(|e| Stop::Refused(e.to_string()))?;
        let zero = stock.zero();
        let job = gcodile_post::PostJob {
            job_name: name,
            machine_id: &library.machine.id,
            material: &stock.material,
            size_x: stock.size_x,
            size_y: stock.size_y,
            thickness: stock.thickness,
            zero: &zero,
            tool_id: &tool.id,
            tool_diameter: tool.diameter,
            rpm: i64::from(file.rpm),
            safe_z: mill.safe_z,
            spindle_by_gcode: mill.spindle_control == gcodile_model::SpindleControl::Gcode,
            machine_arcs: mill.arcs,
            air_frame: *air_frame,
        };
        let text = gcodile_post::write_gcode(&job, &paths, dialect, None, *arcs)
            .map_err(|e| Stop::Refused(e.to_string()))?;
        write(dir, &file.nc(), text.as_bytes())?;
        programs.push((gcodile_dialect::parse(&text, false, dialect), tool));
        texts.push(text);
    }
    let mut milled = false;
    let mut steps = Vec::new();
    if !programs.is_empty() {
        tell("Simulating the board", None)?;
        let refs: Vec<(&Program, &Tool)> = programs.iter().map(|(p, t)| (p, *t)).collect();
        let (s, _, _) =
            simulate_files(&refs, stock, None).map_err(|e| Stop::Fault(e.to_string()))?;
        steps = s;
    }
    let mut outputs = Vec::new();
    for (n, file) in files.iter().enumerate() {
        let (prog, tool) = &programs[n];
        tell(
            &format!("Checking file {} of {}", n + 1, files.len()),
            Some(&tool.id),
        )?;
        let before: Vec<(&Program, &Tool)> = programs[..n].iter().map(|(p, t)| (p, *t)).collect();
        let opts = gcodile_verify::CheckOptions {
            tool: Some(tool),
            preset: tool.presets.get(stock.resolve_preset(&library.materials)),
            strict_inlay: false,
            before: &before,
            faced: 0.0,
            rpm: Some(i64::from(file.rpm)),
        };
        let mut findings: Vec<Finding> = file
            .toolpaths
            .iter()
            .flat_map(|&i| toolpaths[i].findings.iter().cloned())
            .collect();
        findings.extend(
            gcodile_verify::check(prog, &library.machine, stock, dialect, &opts)
                .map_err(|e| Stop::Fault(e.to_string()))?,
        );
        cancel.check()?;
        let minutes = if prog.segments.is_empty() {
            0.0
        } else {
            gcodile_verify::estimate_minutes(prog, &library.machine)
                .map_err(|e| Stop::Fault(e.to_string()))?
        };
        let moves: Vec<gcodile_model::Move> = file
            .toolpaths
            .iter()
            .flat_map(|&i| toolpaths[i].moves.iter().copied())
            .collect();
        let png = toolpath_png(stock, &moves, &RenderOptions::default())
            .map_err(|e| Stop::Fault(e.to_string()))?;
        write(dir, &file.preview(), &png)?;
        outputs.push(OutFile {
            stem: file.stem.clone(),
            tool: (*tool).clone(),
            rpm: file.rpm,
            minutes,
            findings,
            checker: format!("gcodile-verify {}", gcodile_verify::VERSION),
        });
    }
    if let Some(last) = steps.last() {
        tell("Rendering the milled board", None)?;
        let grid = HeightGrid {
            heights: &last.heights,
            nx: last.nx,
            ny: last.ny,
            extent: last.extent,
        };
        let png =
            shaded_png(&grid, stock.thickness, 900).map_err(|e| Stop::Fault(e.to_string()))?;
        write(dir, &format!("{name}_milled.png"), &png)?;
        milled = true;
    }
    if !made.parts.is_empty() {
        write(
            dir,
            &format!("{name}.svg"),
            parts_svg(&made.parts, stock).as_bytes(),
        )?;
    }
    let minute_list: Vec<f64> = outputs.iter().map(|o| o.minutes).collect();
    let minutes = gcodile_plan::python_sum(&minute_list);
    Ok(Built {
        outputs,
        notes,
        minutes,
        milled,
    })
}

#[must_use]
pub fn is_vbit(tool: &Tool) -> bool {
    tool.tool_type == ToolType::Vbit
}
