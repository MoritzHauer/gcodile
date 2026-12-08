//! The G-code writer (ADR 0013): toolpaths plus a post context plus a controller dialect into G-code text.
//!
//! A port of `gcodile/post.py` to the byte:
//!
//! - [`num`]: the number format, the exact binary value rounded with ties to even (Python's `f"{v:.{p}f}"`),
//!   trailing zeros and the dot stripped, `-0` written as `0`.
//! - [`write_gcode`] / [`post`]: the header comments, the dialect's preamble, the vertical `G0 Z<safe>`, the optional
//!   air frame, the spindle words, the moves (an axis is written again only when its unrounded value moved more
//!   than half a unit of the last decimal), the postamble and the end word; comments wrapped to the dialect's
//!   `max_line`, and a longer command line refused.
//! - [`fit_arcs`]: the optional arc fit (G2/G3 with I J centres within [`ARC_TOL`]), only when the dialect can write
//!   arcs **and** the machine profile says `arcs = true`.
//!
//! The caller's precision applies to X, Y, Z, I and J only; F, the safe Z, the air frame and the header dimensions
//! use the dialect's `format.decimals`, and the spindle speed is the integer rpm.
//!
//! I/O-free and WebAssembly-clean (ADR 0014): the caller hands in the dialect (`gcodile_dialect::Dialect`) and the
//! moves. The public API carries no third-party type.

mod arcs;
mod num;
mod wrap;
mod write;

pub use arcs::{
    ARC_MAX_R, ARC_MAX_SWEEP, ARC_MIN_CHORD, ARC_MIN_MOVES, ARC_RADIUS_MISMATCH, ARC_TOL, FitArc,
    Fitted, arc_through, fit_arcs,
};
pub use num::num;
pub use write::{FRAME_WAIT, FRAME_Z, PostJob, PostPath, post, write_gcode};

use thiserror::Error;

/// Why the writer refuses. Carries no third-party type.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum PostError {
    /// The inputs ask for something the writer does not write (Python's `InputError`): a precision below 1, arcs
    /// on a machine or dialect that cannot run them, a move line longer than the dialect's `max_line`.
    #[error("{0}")]
    Input(String),
    /// Inputs that do not fit together (Python's `ValueError`): toolpaths of several tools in one file.
    #[error("{0}")]
    Value(String),
}
