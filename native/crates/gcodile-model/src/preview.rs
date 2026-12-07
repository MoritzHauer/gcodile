//! Draft plain-data verification summary and preview payloads.

use serde::{Deserialize, Serialize};

use crate::finding::Finding;
use crate::geometry::Region;
use crate::stock::Stock;
use crate::toolpath::Move;

/// Summary of one verified G-code output file.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct VerifiedFileSummary {
    pub name: String,
    pub tool_id: String,
    pub rpm: u32,
    pub minutes: f64,
    #[serde(default)]
    pub findings: Vec<Finding>,
}

/// Drawing geometry as read by the engine: stock bounds and labelled regions.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct DrawingPreview {
    pub stock: Stock,
    #[serde(default)]
    pub shapes: Vec<(String, Region)>,
}

/// Toolpath moves for one cutter, for host overlay previews.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ToolpathPreview {
    pub tool_id: String,
    #[serde(default)]
    pub moves: Vec<Move>,
}
