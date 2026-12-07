//! Toolpath intermediate representation (`Move` and `Toolpath`).

use serde::{Deserialize, Serialize};

use crate::finding::Finding;
use crate::geometry::Point2;

/// One linear move in mm (`feed: None` denotes a G0 rapid move).
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Move {
    pub x: f64,
    pub y: f64,
    pub z: f64,
    #[serde(default)]
    pub feed: Option<f64>,
}

impl Move {
    /// Construct a move to 2D point `xy` at height `z`.
    #[must_use]
    pub const fn at(xy: Point2, z: f64, feed: Option<f64>) -> Self {
        Self {
            x: xy.x,
            y: xy.y,
            z,
            feed,
        }
    }

    /// Return whether this is a rapid (`G0`) move.
    #[must_use]
    pub const fn is_rapid(&self) -> bool {
        self.feed.is_none()
    }
}

/// Flat list of moves produced by an operation for one tool.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Toolpath {
    pub tool_id: String,
    pub rpm: u32,
    pub moves: Vec<Move>,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub findings: Vec<Finding>,
}
