//! The setup sheet of a plain job (`SETUP.md`, `gcodile/report.py`'s `setup_sheet`): its data, and its text byte for
//! byte.
//!
//! [`SetupSheet`] and the types it holds live here for now; they move into `gcodile-model` once protocol v3 freezes
//! their wire shape.

use gcodile_model::{Finding, Machine, Severity, SpindleControl, Stock, Tool, format_g};
use serde::{Deserialize, Serialize};

use crate::PlanError;
use crate::minutes::checker_names;

/// One G-code file as the setup sheet lists it (`job.Output`, by name instead of path).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SetupFile {
    /// The G-code file's name.
    pub nc: String,
    pub tool: Tool,
    pub rpm: u32,
    /// Run time in minutes (ESTIMATE), from the checker's estimate.
    pub minutes: f64,
    /// The preview image's name.
    pub preview: String,
    /// The operations' own findings on the file's toolpaths, then the checker's.
    #[serde(default)]
    pub findings: Vec<Finding>,
    /// The checker that judged the file (`check.checked`, ADR 0015); `""` when none ran.
    #[serde(default)]
    pub checker: String,
}

/// What the simulated stock after all files shows (`milled.Milled`, the parts the setup sheet prints).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MilledSummary {
    /// The figure's file name.
    pub figure: String,
    #[serde(default)]
    pub findings: Vec<Finding>,
    #[serde(default)]
    pub features: Vec<MissedFeature>,
}

/// A design feature and how much of it no cutter reaches (`milled.Feature`'s `label` and `missed`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MissedFeature {
    pub label: String,
    /// mm² not reached.
    pub missed: f64,
}

/// The engines that drew a V-carving (ADR 0016, `medial.backends()`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Engines {
    pub geometry: String,
    pub voronoi: String,
}

/// Everything a plain job's setup sheet says.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SetupSheet {
    /// The job's name.
    pub name: String,
    pub machine: Machine,
    pub stock: Stock,
    #[serde(default)]
    pub air_frame: bool,
    #[serde(default)]
    pub arcs: bool,
    /// The job's notes, then those its operations added.
    #[serde(default)]
    pub notes: Vec<String>,
    /// Set when the job has a V-carving or V-engraving.
    #[serde(default)]
    pub engines: Option<Engines>,
    #[serde(default)]
    pub files: Vec<SetupFile>,
    /// `None` when the files have no moves to simulate.
    #[serde(default)]
    pub milled: Option<MilledSummary>,
}

/// The text of `SETUP.md`, byte for byte as `report.setup_sheet` writes it.
///
/// # Errors
/// [`PlanError::NotAMill`] for a machine without a mill section.
pub fn setup_sheet(sheet: &SetupSheet) -> Result<String, PlanError> {
    let m = &sheet.machine;
    let mill = m
        .mill
        .as_ref()
        .ok_or_else(|| PlanError::NotAMill(format!("{} is a {}, not a mill", m.id, m.kind)))?;
    let st = &sheet.stock;
    let errors = sheet
        .files
        .iter()
        .flat_map(|f| &f.findings)
        .any(|f| f.level == Severity::Error);
    let accel = if mill.acceleration.is_some_and(|a| a != 0.0) {
        "with acceleration"
    } else {
        "ignores acceleration, expect longer"
    };
    let status = if errors {
        "DO NOT RUN - see errors below"
    } else {
        "all checks passed"
    };
    let mut lines: Vec<String> = vec![
        format!("# Setup sheet: {}", sheet.name),
        String::new(),
        "_Generated - do not edit by hand. Change `job.py` and rebuild._".into(),
        String::new(),
        format!("**Status:** {status}"),
        String::new(),
        format!("**Machine:** {} (`{}`)", m.title, m.id),
    ];
    if let Some(e) = &sheet.engines {
        lines.push(String::new());
        lines.push(format!(
            "**Engines:** geometry {}, Voronoi {}",
            e.geometry, e.voronoi
        ));
    }
    let checker = checker_names(
        &sheet
            .files
            .iter()
            .map(|f| f.checker.as_str())
            .collect::<Vec<_>>(),
    );
    if !checker.is_empty() {
        lines.push(String::new());
        lines.push(format!("**Checked by:** `{checker}`"));
    }
    lines.extend([
        String::new(),
        "## Stock".into(),
        format!(
            "- {}, **{} x {} mm**, thickness **{} mm** (measure it!)",
            st.material,
            format_g(st.size_x),
            format_g(st.size_y),
            format_g(st.thickness)
        ),
        "- Clamp outside the toolpath (see the preview)".into(),
        String::new(),
        "## Zero point".into(),
    ]);
    if st.origin == [0.0, 0.0] {
        lines.push("- **X0 Y0 = front-left corner** of the stock".into());
    } else {
        lines.push(format!(
            "- **X0 Y0 = front-left corner of the cut's outer edge** (where the cutter reaches furthest left and \
             front), not of the stock: {} mm right of and {} mm behind the stock's front-left corner when the part \
             sits in the middle of the stock",
            format_g(st.origin[0]),
            format_g(st.origin[1])
        ));
        lines.push(
            "- No move goes below X0 or Y0: the cutter's edge just touches X0 and Y0 at its furthest left and front"
                .into(),
        );
    }
    lines.extend([
        "- **Z0 = top surface** of the stock (touch off with a sheet of paper)".into(),
        String::new(),
    ]);
    if sheet.air_frame {
        lines.extend([
            "## Air frame".into(),
            "- Every file first traces the outer bound of its cuts **3 mm above the stock** (nothing is cut), then \
             waits **3 s** before the job starts."
                .into(),
            "- Watch that the frame stays on the stock and clear of the clamps. If it does not: **press stop** \
             during the frame or the 3 s wait."
                .into(),
            String::new(),
        ]);
    }
    if sheet.arcs {
        lines.extend([
            "## Arcs".into(),
            "- Runs of short cuts that lie on an arc are written as **G2/G3** (within 0.002 mm of the lines). \
             Not yet tried on this machine: watch the first arcs and stop if the controller reports an error."
                .into(),
            String::new(),
        ]);
    }
    let spindle = if mill.spindle_control == SpindleControl::Gcode {
        "(set by the G-code)"
    } else {
        "(**set by hand**)"
    };
    for (i, o) in sheet.files.iter().enumerate() {
        let n = i + 1;
        lines.extend([
            format!("## File {n}: `{}`", o.nc),
            format!(
                "- Tool: **{}** (D {} mm, {} flutes, {})",
                o.tool.id,
                format_g(o.tool.diameter),
                o.tool.flutes,
                o.tool.tool_type
            ),
            format!("- Spindle: **{} rpm** {spindle}", o.rpm),
            format!(
                "- Estimated run time: **{:.1} min** (ESTIMATE, {accel})",
                o.minutes
            ),
            format!("- Preview: `{}`", o.preview),
            String::new(),
            "Checks:".into(),
            String::new(),
        ]);
        lines.extend(o.findings.iter().map(|f| format!("- {f}")));
        lines.push(String::new());
        if n > 1 {
            lines.extend([
                "> Tool change: insert the new tool, **set Z zero again**, keep X/Y.".into(),
                String::new(),
            ]);
        }
    }
    if let Some(milled) = &sheet.milled {
        lines.extend([
            "## Milled result".into(),
            format!(
                "Simulated stock after all files: `{}` (left: top view, design cut lines in blue, red where no \
                 cutter reaches; right: 3D view).",
                milled.figure
            ),
            String::new(),
        ]);
        lines.extend(milled.findings.iter().map(|f| format!("- {f}")));
        lines.extend(
            milled
                .features
                .iter()
                .filter(|f| f.missed >= 1.0)
                .map(|f| format!("- {}: {:.0} mm² not reached", f.label, f.missed)),
        );
        lines.push(String::new());
    }
    if !sheet.notes.is_empty() {
        lines.push("## Notes".into());
        lines.extend(sheet.notes.iter().map(|t| format!("- {t}")));
        lines.push(String::new());
    }
    lines.extend([
        "## At the machine".into(),
        if m.docs.is_empty() {
            "No machine notes yet.".into()
        } else {
            format!("Procedure and troubleshooting: `{}`.", m.docs)
        },
        String::new(),
        "**First run of a new file:** set Z zero 10 mm above the stock and run it as an air cut, then zero Z again."
            .into(),
        String::new(),
    ]);
    Ok(lines.join("\n"))
}
