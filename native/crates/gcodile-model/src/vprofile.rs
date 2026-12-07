//! Canonical V-bit profile geometry (pure math, mirroring `gcodile/model/vprofile.py`).

use serde::{Deserialize, Serialize};

use crate::ModelError;
use crate::kinds::ToolType;
use crate::tool::Tool;

/// Largest flat tip (mm) supported for straight-sided V-bits.
pub const MAX_TIP: f64 = 0.5;
/// Reserve (mm) kept below a V-bit's usable depth.
pub const DEPTH_RESERVE: f64 = 0.05;
/// Minimum base floor (mm) left under a pocket.
pub const MIN_BASE_FLOOR: f64 = 1.0;

/// Format a length for prose: at most `places` decimals, no trailing zeros or `-0`.
#[must_use]
pub fn mm(v: f64, places: usize) -> String {
    let formatted = format!("{v:.places$}");
    let trimmed = if formatted.contains('.') {
        formatted.trim_end_matches('0').trim_end_matches('.')
    } else {
        formatted.as_str()
    };
    if trimmed.is_empty() || trimmed == "-0" {
        "0".to_owned()
    } else {
        trimmed.to_owned()
    }
}

/// How deep a V-bit cuts before its largest diameter or cutting edge length is reached.
#[must_use]
pub fn vbit_usable_depth(tool: &Tool) -> f64 {
    let half_angle_rad = (tool.angle.unwrap_or(0.0) / 2.0).to_radians();
    let cone_depth = (tool.diameter - tool.tip_flat) / (2.0 * half_angle_rad.tan());
    tool.flute_length.min(cone_depth)
}

/// A straight-sided V-bit with a flat tip: radius `r0` at the tip, then `tan` mm wider per mm of height.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct VProfile {
    pub tool_id: String,
    pub angle: f64,
    pub tip: f64,
    pub diameter: f64,
    pub length: f64,
}

impl VProfile {
    /// Construct a `VProfile` from a `Tool`, validating that it is a supported straight-sided V-bit.
    pub fn from_tool(tool: &Tool) -> Result<Self, ModelError> {
        let valid_angle = tool.angle.is_some_and(|a| a > 0.0 && a < 180.0);
        if tool.tool_type != ToolType::Vbit || !valid_angle {
            let what = if tool.tool_type == ToolType::Ball {
                "a rounded tip"
            } else {
                "no V angle"
            };
            return Err(ModelError::Input {
                code: "VBIT_TIP_UNSUPPORTED".to_owned(),
                message: format!(
                    "This version supports straight-sided V-bits with a flat tip up to 0.5 mm. '{}' \
                     has {what}. Enter the measured flat diameter; rounded tips need another cutter.",
                    tool.id
                ),
            });
        }
        if !(0.0..=MAX_TIP).contains(&tool.tip_flat) || tool.tip_flat >= tool.diameter {
            let tip = format!("a {} mm flat tip", mm(tool.tip_flat, 3));
            return Err(ModelError::Input {
                code: "VBIT_TIP_UNSUPPORTED".to_owned(),
                message: format!(
                    "This version supports straight-sided V-bits with a flat tip up to 0.5 mm. '{}' \
                     has {tip}. Enter the measured flat diameter; rounded tips need another cutter.",
                    tool.id
                ),
            });
        }
        Ok(Self {
            tool_id: tool.id.clone(),
            angle: tool.angle.unwrap_or(0.0),
            tip: tool.tip_flat,
            diameter: tool.diameter,
            length: tool.flute_length,
        })
    }

    /// Tangent of the half included angle (`tan(angle / 2)`).
    #[must_use]
    pub fn tan(&self) -> f64 {
        (self.angle / 2.0).to_radians().tan()
    }

    /// Flat tip radius in mm (`tip / 2`).
    #[must_use]
    pub fn r0(&self) -> f64 {
        self.tip / 2.0
    }

    /// How deep the cone cuts before its largest diameter or cutting edge length is reached.
    #[must_use]
    pub fn usable_depth(&self) -> f64 {
        self.length
            .min((self.diameter - self.tip) / (2.0 * self.tan()))
    }

    /// Cutter radius `h` mm above the tip.
    #[must_use]
    pub fn radius_at_depth(&self, h: f64) -> f64 {
        self.r0() + h * self.tan()
    }

    /// How deep the bit sinks into a slot of `width` mm.
    #[must_use]
    pub fn depth_for_width(&self, width: f64) -> f64 {
        ((width - self.tip) / (2.0 * self.tan())).max(0.0)
    }
}
