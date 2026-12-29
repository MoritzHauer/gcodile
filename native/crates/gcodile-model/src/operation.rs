//! Cycle-free plain-data operation and job specifications (`OperationSpec`, `JobSpec`).

use serde::{Deserialize, Deserializer, Serialize};

use crate::geometry::{PathSet, Polygon2D, Region};
use crate::kinds::{CutDirection, ProfileSide};
use crate::stock::Stock;

const fn default_tab_count() -> u32 {
    4
}
fn deserialize_tab_count<'de, D: Deserializer<'de>>(deserializer: D) -> Result<u32, D::Error> {
    let count = u32::deserialize(deserializer)?;
    if count == 0 {
        return Err(serde::de::Error::custom(
            "tabs.count must be at least 1 (leave tabs out for no tabs)",
        ));
    }
    Ok(count)
}
const fn default_tab_width() -> f64 {
    6.0
}
const fn default_tab_height() -> f64 {
    1.5
}

/// Holding tabs left at the bottom of a profile cut so the part stays attached.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct TabsSpec {
    /// At least 1 (`model.schema.json` `TabsSpec.count` has `"minimum": 1`); no tabs is `tabs: None`.
    #[serde(
        default = "default_tab_count",
        deserialize_with = "deserialize_tab_count"
    )]
    pub count: u32,
    #[serde(default = "default_tab_width")]
    pub width: f64,
    #[serde(default = "default_tab_height")]
    pub height: f64,
}

impl Default for TabsSpec {
    fn default() -> Self {
        Self {
            count: default_tab_count(),
            width: default_tab_width(),
            height: default_tab_height(),
        }
    }
}

const fn default_profile_side() -> ProfileSide {
    ProfileSide::Outside
}
const fn default_direction() -> CutDirection {
    CutDirection::Conventional
}
const fn default_ramp_length() -> f64 {
    10.0
}
fn default_profile_label() -> String {
    "profile".to_owned()
}

/// Cut along a contour (outside, inside, or on the line) in depth passes.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ProfileSpec {
    pub shape: Polygon2D,
    pub tool: String,
    pub depth: f64,
    #[serde(default = "default_profile_side")]
    pub side: ProfileSide,
    #[serde(default = "default_direction")]
    pub direction: CutDirection,
    #[serde(default)]
    pub stepdown: Option<f64>,
    #[serde(default)]
    pub feed: Option<f64>,
    #[serde(default)]
    pub plunge: Option<f64>,
    #[serde(default)]
    pub rpm: Option<u32>,
    #[serde(default)]
    pub tabs: Option<TabsSpec>,
    #[serde(default = "default_ramp_length")]
    pub ramp_length: f64,
    #[serde(default = "default_profile_label")]
    pub label: String,
}

const fn default_stepover() -> f64 {
    0.4
}
fn default_pocket_label() -> String {
    "pocket".to_owned()
}
const fn default_link_clearance() -> f64 {
    0.2
}
const fn default_true() -> bool {
    true
}

/// Clear an area to a flat depth with concentric offset passes.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PocketSpec {
    pub shape: Region,
    pub tool: String,
    pub depth: f64,
    #[serde(default = "default_stepover")]
    pub stepover: f64,
    #[serde(default)]
    pub stepdown: Option<f64>,
    #[serde(default)]
    pub feed: Option<f64>,
    #[serde(default)]
    pub plunge: Option<f64>,
    #[serde(default)]
    pub rpm: Option<u32>,
    #[serde(default = "default_ramp_length")]
    pub ramp_length: f64,
    #[serde(default = "default_pocket_label")]
    pub label: String,
    #[serde(default = "default_direction")]
    pub direction: CutDirection,
    #[serde(default = "default_link_clearance")]
    pub link_clearance: f64,
    #[serde(default = "default_true")]
    pub open_edges: bool,
    #[serde(default)]
    pub clearance: Option<Region>,
}

fn default_trace_label() -> String {
    "trace".to_owned()
}

/// Follow open polylines with the cutter centre on the line.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct TraceSpec {
    pub lines: PathSet,
    pub tool: String,
    pub depth: f64,
    #[serde(default)]
    pub stepdown: Option<f64>,
    #[serde(default)]
    pub feed: Option<f64>,
    #[serde(default)]
    pub plunge: Option<f64>,
    #[serde(default)]
    pub rpm: Option<u32>,
    #[serde(default = "default_trace_label")]
    pub label: String,
}

fn default_vcarve_label() -> String {
    "V carving".to_owned()
}
const fn default_ridge() -> f64 {
    0.05
}

/// V-carve a region down to `max_depth`, with optional flat-end-mill floor clearing.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct VCarveSpec {
    pub region: Region,
    pub open_lines: PathSet,
    pub tool: String,
    pub max_depth: f64,
    #[serde(default)]
    pub reference_z: f64,
    #[serde(default)]
    pub stepdown: Option<f64>,
    #[serde(default)]
    pub feed: Option<f64>,
    #[serde(default)]
    pub plunge: Option<f64>,
    #[serde(default)]
    pub rpm: Option<u32>,
    #[serde(default = "default_vcarve_label")]
    pub label: String,
    #[serde(default)]
    pub clearing: Vec<String>,
    #[serde(default = "default_ridge")]
    pub ridge: f64,
    #[serde(default = "default_true")]
    pub clear_floor: bool,
}

fn default_vengrave_label() -> String {
    "V engraving".to_owned()
}

/// Plain V-carving with a V-bit alone over closed regions and/or open grooves.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct VEngraveSpec {
    pub region: Region,
    pub open_lines: PathSet,
    pub tool: String,
    #[serde(default)]
    pub width: Option<f64>,
    #[serde(default)]
    pub max_depth: Option<f64>,
    #[serde(default)]
    pub stepdown: Option<f64>,
    #[serde(default)]
    pub feed: Option<f64>,
    #[serde(default)]
    pub plunge: Option<f64>,
    #[serde(default)]
    pub rpm: Option<u32>,
    #[serde(default = "default_vengrave_label")]
    pub label: String,
}

/// Tagged union of all plain-data milling operation specifications.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum OperationSpec {
    Profile(ProfileSpec),
    Pocket(PocketSpec),
    Trace(TraceSpec),
    Vcarve(VCarveSpec),
    Vengrave(VEngraveSpec),
}

/// Plain-data description of a mill job: machine id, stock, and operations.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct JobSpec {
    pub name: String,
    pub machine_id: String,
    pub stock: Stock,
    pub operations: Vec<OperationSpec>,
    #[serde(default)]
    pub notes: Vec<String>,
    #[serde(default)]
    pub air_frame: bool,
    #[serde(default)]
    pub arcs: bool,
    #[serde(default)]
    pub tool_order: Vec<String>,
}
