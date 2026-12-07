//! Controller dialects as data (ADR 0013) and the G-code reader that follows them.
//!
//! - [`Dialect::from_toml`] reads a dialect file (`gcodile/data/dialects/<id>.toml`) with every rule of ADR 0013,
//!   the same rules as `gcodile/dialect.py` (`parse_dialect_toml`).
//! - [`parse`] / [`parse_with_arc_tol`] read G-code like `gcodile/gcode.py` (`parse`): the same segments, problems,
//!   notes, modal codes, spindle words and line lengths. Python's `gcode.parse` calls it as the native kernel
//!   `parse` (crate `gcodile-py`).
//!
//! I/O-free and WebAssembly-clean (ADR 0014): callers pass the TOML and G-code text. The public API carries no
//! third-party type; a TOML syntax error is kept as its message.

mod dialect;
mod parse;
mod text;

pub use dialect::{
    ArcsSpec, CommentStyle, Dialect, DialectError, DwellSpec, DwellUnit, FLOOR_ARCS, FLOOR_LINES,
    FormatSpec, IGNORE_FORBIDDEN, LenientReadSpec, MAX_DECIMALS, MAX_LINE_CAP, ProgramSpec, SCHEMA,
    SpindleSpec, StrictReadSpec,
};
pub use parse::{CHORD_TOL, MAX_ARC_PIECES, Program, Segment, parse, parse_with_arc_tol};
