//! Material library, stock block, post-processor context, and combined library data.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::ModelError;
use crate::machine::{Machine, ProvenanceMap, extract_profile_meta};
use crate::tool::Tool;

/// A sheet material in the material library (`gcodile/data/tools/materials.toml`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Material {
    pub id: String,
    pub title: String,
    pub preset: String,
    #[serde(default)]
    pub thicknesses: Vec<f64>,
    pub sheet: [f64; 2],
    #[serde(default)]
    pub verify: String,
    #[serde(default)]
    pub color: String,
}

impl Material {
    /// Return whether `thickness` (mm) matches an in-stock board thickness within 0.05 mm.
    #[must_use]
    pub fn in_stock(&self, thickness: f64) -> bool {
        self.thicknesses
            .iter()
            .any(|&t| (t - thickness).abs() < 0.05)
    }
}

fn default_stock_material() -> String {
    "wood".to_owned()
}

/// I/O-free raw material block (`StockData` in Python).
///
/// Z0 is the stock top surface; X0 Y0 is the front-left corner unless `origin` offsets it.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Stock {
    pub size_x: f64,
    pub size_y: f64,
    pub thickness: f64,
    #[serde(default = "default_stock_material")]
    pub material: String,
    #[serde(default)]
    pub origin: [f64; 2],
}

impl Stock {
    /// The stock in G-code coordinates: `(min_x, min_y, max_x, max_y)`.
    #[must_use]
    pub fn bounds(&self) -> (f64, f64, f64, f64) {
        let [ox, oy] = self.origin;
        (-ox, -oy, self.size_x - ox, self.size_y - oy)
    }

    /// Description of where X0 Y0 lies, for setup sheets and G-code comments (no parentheses).
    ///
    /// Offsets are formatted as Python's `f"{round(v, 2):g}"` (`gcodile/model/types.py`), `-0` included.
    #[must_use]
    pub fn zero(&self) -> String {
        let [ox, oy] = self.origin;
        if ox.abs() < 1e-9 && oy.abs() < 1e-9 {
            return "front-left stock corner".to_owned();
        }
        format!(
            "front-left corner of the cut's outer edge, where the cutter reaches furthest left and front; \
             {} mm right of and {} mm behind the stock's front-left corner",
            format_g(round_to(ox, 2)),
            format_g(round_to(oy, 2)),
        )
    }

    /// Key into the tool presets, resolved against a supplied material map without performing I/O.
    #[must_use]
    pub fn resolve_preset<'a>(&'a self, materials: &'a BTreeMap<String, Material>) -> &'a str {
        materials
            .get(&self.material)
            .map_or(self.material.as_str(), |m| m.preset.as_str())
    }
}

/// Python's `round(value, places)`: the correctly rounded decimal (ties to even on the exact binary value).
#[must_use]
pub fn round_to(value: f64, places: usize) -> f64 {
    if !value.is_finite() {
        return value;
    }
    format!("{value:.places$}").parse().unwrap_or(value)
}

/// Python's `f"{value:g}"`: 6 significant digits, trailing zeros dropped, exponent form outside `1e-4..1e6`.
#[must_use]
pub fn format_g(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_owned();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.to_owned();
    }
    if value == 0.0 {
        return if value.is_sign_negative() { "-0" } else { "0" }.to_owned();
    }
    let sci = format!("{value:.5e}");
    let (mantissa, exp) = sci.split_once('e').unwrap_or((sci.as_str(), "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    let strip = |s: &str| -> String {
        if s.contains('.') {
            s.trim_end_matches('0').trim_end_matches('.').to_owned()
        } else {
            s.to_owned()
        }
    };
    if (-4..6).contains(&exp) {
        let decimals = usize::try_from(5 - exp).unwrap_or(0);
        strip(&format!("{value:.decimals$}"))
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{}e{sign}{:02}", strip(mantissa), exp.unsigned_abs())
    }
}

const fn default_precision() -> u8 {
    3
}

/// Plain-data context passed to a post-processor for one tool file.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PostContext {
    pub job_name: String,
    pub machine: Machine,
    pub stock: Stock,
    pub tool: Tool,
    #[serde(default)]
    pub air_frame: bool,
    #[serde(default)]
    pub arcs: bool,
    #[serde(default = "default_precision")]
    pub precision: u8,
}

/// A machine profile together with its tool and material libraries, as plain data.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct LibraryData {
    pub machine: Machine,
    pub tools: BTreeMap<String, Tool>,
    pub materials: BTreeMap<String, Material>,
}

/// Parse a material library TOML document, stripping top-level `schema` and `[provenance]`.
pub fn parse_materials_toml(
    toml_str: &str,
) -> Result<(BTreeMap<String, Material>, ProvenanceMap), ModelError> {
    let mut table: toml::Table = toml::from_str(toml_str)?;
    let provenance = extract_profile_meta(&mut table)?;
    let mut materials = BTreeMap::new();
    for (mat_id, value) in table {
        let mut mat_table = match value {
            toml::Value::Table(t) => t,
            other => {
                return Err(ModelError::InvalidProfile(format!(
                    "material entry '{mat_id}' must be a table, got {other}"
                )));
            }
        };
        mat_table.insert("id".to_owned(), toml::Value::String(mat_id.clone()));
        let mat: Material = toml::Value::Table(mat_table).try_into()?;
        materials.insert(mat_id, mat);
    }
    Ok((materials, provenance))
}
