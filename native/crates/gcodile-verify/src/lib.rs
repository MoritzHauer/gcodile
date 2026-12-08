//! Verifier kernels (ADR 0015), the native twins of the checker's simulation code:
//!
//! - [`heightmap`]: the grid simulation of `gcodile/heightmap.py` (flat and ball end mills, V-bits), with the deepest
//!   cut per pass of `heightmap._carve(..., track=True)`.
//! - [`sweep`]: the exact surfaces of `gcodile/sweep.py` (flat end mills and V-bits with a flat tip): the closed-form
//!   height of one move, the quadtree `surface` and the engagement check `engagement`.
//!
//! - [`check`]: the checker's rules of `gcodile/check.py` (`check`, `estimate_minutes`, `vbit_engagement`), the
//!   independent second checker of ADR 0015. The Python checker stays the oracle of the parity tests.
//!
//! All follow the Python code operation for operation, so they give the same floats on the same input.
//!
//! A core crate (ADR 0014): no I/O, no threads, no clock, WebAssembly-clean, no third-party type in the public API.
//! By ADR 0015 it depends on `gcodile-model` and `gcodile-dialect` only (`scripts/check_rust_layers.py`).

pub mod check;
pub mod heightmap;
pub mod sweep;

pub use check::{
    CheckOptions, DEPTH_RES, ENGAGE_CELL, ENGAGE_TOL, MIN_FLOOR, XY_TOL, check, estimate_minutes,
    vbit_engagement,
};
pub use heightmap::{DepthResult, Extent, Heightmap};
pub use sweep::{Cuts, CutsView};

/// The crate's version, named on setup sheets as the checker that ran (`gcodile-verify <VERSION>`, ADR 0015).
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

use thiserror::Error;

/// Errors of the verifier kernels.
#[derive(Debug, Clone, PartialEq, Error)]
pub enum VerifyError {
    /// The cutter shape has no kernel (Python raises `Unsupported` with the same text).
    #[error("{0}")]
    Unsupported(String),

    /// An argument is out of range or arrays do not fit together.
    #[error("{0}")]
    InvalidInput(String),

    /// The exact surface scan's work list grew too large (Python raises `MemoryError`).
    #[error("too many cutter moves per area for the exact surface scan")]
    TooManyPairs,

    /// The checker got a machine without a mill section (Python raises `InputError` with the same text).
    #[error("{0}")]
    NotAMill(String),
}
