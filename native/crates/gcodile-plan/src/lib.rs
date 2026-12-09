//! Pure-data job orchestration, the Rust twin of the data part of `gcodile/job.py`'s `build_job` and
//! `gcodile/report.py`'s `setup_sheet` (phase 5a).
//!
//! A core crate (ADR 0014) of the build services (layer 2): no I/O, no threads, no clock, no geometry,
//! WebAssembly-clean. Its public API speaks `gcodile-model` types plus the plain inputs of the setup sheet defined
//! here. It never reaches `gcodile-verify` (ADR 0015, `scripts/check_rust_layers.py`): each file's findings and run
//! time come in as data, from whichever checker the caller ran. Writing the files is `gcodile-engine`'s (phase 5b).
//!
//! Slice scope (phase 5a):
//! - [`plan_files`]: one `.nc` file per tool, in `tool_order` then first-use order, with Python's file names;
//! - [`python_sum`], [`tool_changes`], [`format_minutes`], [`checker_names`]: the run-time total of a job, the cutter
//!   swaps, the plan's minute text and the checker line, as Python computes them;
//! - [`setup_sheet`]: the text of a plain job's `SETUP.md`, byte for byte, from [`SetupSheet`] data;
//! - [`file_summaries`], [`toolpath_previews`]: the draft preview payloads of `gcodile-model`.
//!
//! Nesting, stacks, plates and inlays (phase 6) are not here.

mod files;
mod minutes;
mod preview;
mod setup;

use core::fmt;

pub use files::{FilePlan, plan_files};
pub use minutes::{checker_names, format_minutes, python_sum, tool_changes};
pub use preview::{file_summaries, toolpath_previews};
pub use setup::{Engines, MilledSummary, MissedFeature, SetupFile, SetupSheet, setup_sheet};

/// Why a plan cannot be made.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PlanError {
    /// The machine has no mill section; the message is Python's `Machine.as_mill` one.
    NotAMill(String),
}

impl fmt::Display for PlanError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NotAMill(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for PlanError {}
