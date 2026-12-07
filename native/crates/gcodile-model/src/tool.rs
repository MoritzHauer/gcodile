//! Tool and cutting-preset definitions and TOML library parsing.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::ModelError;
use crate::kinds::ToolType;
use crate::machine::{ProvenanceMap, extract_profile_meta};

/// Material cutting preset for a tool (`rpm`, `feed`, `plunge`, `stepdown`).
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Preset {
    pub rpm: u32,
    pub feed: f64,
    pub plunge: f64,
    pub stepdown: f64,
}

/// A cutter in a tool library (`gcodile/data/tools/mill.toml`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Tool {
    pub id: String,
    #[serde(rename = "type")]
    pub tool_type: ToolType,
    pub diameter: f64,
    pub flutes: u32,
    pub flute_length: f64,
    #[serde(default)]
    pub presets: BTreeMap<String, Preset>,
    #[serde(default)]
    pub owned: bool,
    #[serde(default)]
    pub angle: Option<f64>,
    #[serde(default)]
    pub tip_flat: f64,
    #[serde(default)]
    pub shank_diameter: Option<f64>,
    #[serde(default)]
    pub verify: String,
}

impl Tool {
    /// Cutter radius in mm (`diameter / 2`).
    #[must_use]
    pub fn radius(&self) -> f64 {
        self.diameter / 2.0
    }

    /// Look up a material preset by key.
    pub fn preset(&self, material: &str) -> Result<&Preset, ModelError> {
        self.presets.get(material).ok_or_else(|| {
            let available = if self.presets.is_empty() {
                "-".to_owned()
            } else {
                self.presets
                    .keys()
                    .map(String::as_str)
                    .collect::<Vec<_>>()
                    .join(", ")
            };
            ModelError::UnknownName(format!(
                "tool {} has no preset for '{material}' (available: {available})",
                self.id
            ))
        })
    }
}

/// Parse a tool library TOML document, stripping top-level `schema` and `[provenance]`.
pub fn parse_tools_toml(
    toml_str: &str,
) -> Result<(BTreeMap<String, Tool>, ProvenanceMap), ModelError> {
    let mut table: toml::Table = toml::from_str(toml_str)?;
    let provenance = extract_profile_meta(&mut table)?;
    let mut tools = BTreeMap::new();
    for (tool_id, value) in table {
        let mut tool_table = match value {
            toml::Value::Table(t) => t,
            other => {
                return Err(ModelError::InvalidProfile(format!(
                    "tool entry '{tool_id}' must be a table, got {other}"
                )));
            }
        };
        tool_table.insert("id".to_owned(), toml::Value::String(tool_id.clone()));
        let tool: Tool = toml::Value::Table(tool_table).try_into()?;
        tools.insert(tool_id, tool);
    }
    Ok((tools, provenance))
}
