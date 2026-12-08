//! Verifier kernels (ADR 0015), the native twins of the checker's simulation code:
//!
//! - [`heightmap`]: the grid simulation of `gcodile/heightmap.py` (flat and ball end mills, V-bits), with the deepest
//!   cut per pass of `heightmap._carve(..., track=True)`.
//! - [`sweep`]: the exact surfaces of `gcodile/sweep.py` (flat end mills and V-bits with a flat tip): the closed-form
//!   height of one move, the quadtree `surface` and the engagement check `engagement`.
//!
//! Both follow the Python code operation for operation, so they give the same floats on the same input. The
//! checker's rules themselves stay in `gcodile/check.py` for now.
//!
//! A core crate (ADR 0014): no I/O, no threads, no clock, WebAssembly-clean, no third-party type in the public API.
//! By ADR 0015 it depends on `gcodile-model` and `gcodile-dialect` only (`scripts/check_rust_layers.py`).

pub mod heightmap;
pub mod sweep;

pub use heightmap::{DepthResult, Extent, Heightmap};
pub use sweep::{Cuts, CutsView};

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
}
