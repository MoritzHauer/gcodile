//! Milling operations: a design plus a cutter into a [`Toolpath`](gcodile_model::Toolpath), the Rust twins of
//! `gcodile/ops.py` (phase 5a).
//!
//! A core crate (ADR 0014): no I/O, no threads, no clock, WebAssembly-clean. Its public API speaks `gcodile-model`
//! types only; offsets go through `gcodile-geom` (ADR 0016). It is a generator, so `gcodile-verify` never reaches it
//! (ADR 0015, `scripts/check_rust_layers.py`).
//!
//! Each operation follows its Python twin step for step, with the same floating-point order where numpy's is known
//! (pairwise sums, `np.remainder`, `np.searchsorted`). The offset ring comes from `gcodile-geom`, not GEOS, so an
//! offset operation agrees with Python within ADR 0016's diagnostic bound, not vertex for vertex
//! (`docs/architecture/target/geometry-and-tolerances.md`); a profile on the line (`side = "on"`) takes no offset
//! and agrees within the golden corpus' `1e-6` mm.
//!
//! The start point is canonical: the ring's left-most point, the top-most of ties, in Python as here. It hangs on the
//! geometry alone, not on the vertex order GEOS or `gcodile-geom` returns.
//!
//! The pocket's cut order is canonical too (regions, rings and entry points by a rule of the geometry, ties within
//! [`TIE`]), in Python as here, and so is the trace's (lines, their entry ends and a closed line's start and
//! winding). The trace takes no offset, so it agrees with Python within `1e-6` mm on every case.
//!
//! Slice scope (phase 5a): [`profile`] with tabs, [`pocket`] and its [`cutting_shape`], [`trace`].

mod path;
mod pocket;
mod profile;
mod trace;

use core::fmt;

use gcodile_geom::GeomError;
use gcodile_model::ModelError;

pub use pocket::{SEAM, TIE, cutting_shape, pocket};
pub use profile::profile;
pub use trace::trace;

/// mm above the stock top where rapids stop and feed moves begin (`gcodile/ops.py`'s `RETRACT`).
pub const RETRACT: f64 = 1.0;

/// Why an operation gives no toolpath.
#[derive(Debug, Clone, PartialEq)]
pub enum OpsError {
    /// The design cannot be cut as given (Python's `InputError`); the message is the Python one.
    Input(String),
    /// A tool or a preset the job does not have (Python's `UnknownName`); the message is the Python one.
    UnknownName(String),
    /// The geometry backend refused the input (a non-finite coordinate).
    Geom(GeomError),
}

impl fmt::Display for OpsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Input(msg) | Self::UnknownName(msg) => f.write_str(msg),
            Self::Geom(e) => e.fmt(f),
        }
    }
}

impl std::error::Error for OpsError {}

impl From<GeomError> for OpsError {
    fn from(e: GeomError) -> Self {
        Self::Geom(e)
    }
}

impl From<ModelError> for OpsError {
    fn from(e: ModelError) -> Self {
        match e {
            ModelError::UnknownName(msg) => Self::UnknownName(msg),
            ModelError::Input { message, .. } => Self::Input(message),
            other => Self::Input(other.to_string()),
        }
    }
}
