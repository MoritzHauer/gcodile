//! Cycle-free, I/O-free plain-data domain model shared across gcodile crates.
//!
//! Units are millimetres (`mm`), `mm/min`, `mm/s^2`, `rpm`, and degrees; `Z0` is the stock top.
//! No file I/O is performed in library code: callers pass TOML/JSON strings directly.
//!
//! Serde rule: reading is as lenient as Python's `from_dict()` (a field `model.schema.json` lists as required but
//! Python defaults, such as `Polygon2D.holes` or `TabsSpec.*`, may be left out and takes the same default; TOML
//! profiles may leave out `work_area` and `thicknesses`), unknown fields are rejected, and value constraints of the
//! schema are enforced (`TabsSpec.count >= 1`, registered finding codes). Writing always emits every field, so the
//! output validates against `model.schema.json`.

pub mod cancel;
pub mod finding;
pub mod geometry;
pub mod kinds;
pub mod machine;
pub mod numeric;
pub mod operation;
pub mod preview;
pub mod stock;
pub mod tool;
pub mod toolpath;
pub mod vprofile;

use thiserror::Error;

/// Errors returned by model validation and TOML profile parsing.
///
/// Carries no third-party type (ADR 0014): a TOML error is kept as its message.
#[derive(Debug, Error)]
pub enum ModelError {
    #[error("TOML parse error: {0}")]
    Toml(String),

    #[error("invalid profile: {0}")]
    InvalidProfile(String),

    #[error("{message}")]
    Input { code: String, message: String },

    #[error("{0}")]
    UnknownName(String),
}

impl From<toml::de::Error> for ModelError {
    fn from(e: toml::de::Error) -> Self {
        Self::Toml(e.to_string())
    }
}

pub use cancel::{CancelToken, NeverCancel};
pub use finding::{ALL_FINDING_CODES, Finding, Severity, canonical_code, is_known_code};
pub use geometry::{PathSet, Point2, Polygon2D, Region, Ring2D};
pub use kinds::{
    CutDirection, LaserMotion, LaserSource, MachineKind, ProfileSide, ProvenanceFlag,
    SpindleControl, ToolType,
};
pub use machine::{LaserSpec, Machine, MillSpec, Provenance, ProvenanceMap, parse_machine_toml};
pub use operation::{
    JobSpec, OperationSpec, PocketSpec, ProfileSpec, TabsSpec, TraceSpec, VCarveSpec, VEngraveSpec,
};
pub use preview::{DrawingPreview, ToolpathPreview, VerifiedFileSummary};
pub use stock::{
    LibraryData, Material, PostContext, Stock, format_g, parse_materials_toml, round_to,
};
pub use tool::{Preset, Tool, parse_tools_toml};
pub use toolpath::{Move, Toolpath};
pub use vprofile::{DEPTH_RESERVE, MAX_TIP, MIN_BASE_FLOOR, VProfile, mm, vbit_usable_depth};
