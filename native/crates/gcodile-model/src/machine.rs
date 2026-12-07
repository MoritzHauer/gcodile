//! Machine profiles (`MillSpec`, `LaserSpec`, `Machine`) and structured TOML provenance.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::ModelError;
use crate::kinds::{LaserMotion, LaserSource, MachineKind, ProvenanceFlag, SpindleControl};

/// Map from dotted profile field key to its structured provenance.
pub type ProvenanceMap = BTreeMap<String, Provenance>;

/// Structured provenance for one field of a shipped machine, tool, or material profile.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Provenance {
    pub note: String,
    #[serde(default)]
    pub flag: Option<ProvenanceFlag>,
}

/// Mill-specific settings of a `Machine` profile.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MillSpec {
    pub tools: String,
    pub clamp_area: Vec<f64>,
    pub spindle: String,
    pub spindle_rpm: [u32; 2],
    pub spindle_control: SpindleControl,
    pub collets: Vec<f64>,
    pub max_feed: f64,
    pub rapid_feed: f64,
    pub max_spoilboard_cut: f64,
    pub safe_z: f64,
    #[serde(default)]
    pub rapid_feed_z: Option<f64>,
    #[serde(default)]
    pub acceleration: Option<f64>,
    #[serde(default)]
    pub z_acceleration: Option<f64>,
    #[serde(default)]
    pub junction_deviation: Option<f64>,
    #[serde(default)]
    pub arcs: bool,
    /// The controller dialect (`gcodile/data/dialects/<id>.toml`, ADR 0013); "grbl" when absent.
    #[serde(default = "default_dialect")]
    pub dialect: String,
}

fn default_dialect() -> String {
    "grbl".to_owned()
}

/// Laser-specific settings of a `Machine` profile.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct LaserSpec {
    pub source: LaserSource,
    pub power_w: f64,
    pub motion: LaserMotion,
    pub autofocus: bool,
    pub handoff: String,
}

/// A machine profile (`gcodile/data/machines/<id>.toml`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Machine {
    pub id: String,
    pub title: String,
    pub kind: MachineKind,
    pub controller: String,
    pub software: String,
    #[serde(default)]
    pub work_area: Vec<f64>,
    #[serde(default)]
    pub docs: String,
    #[serde(default)]
    pub mill: Option<MillSpec>,
    #[serde(default)]
    pub laser: Option<LaserSpec>,
}

impl Machine {
    /// Return the mill settings, or an error on a machine of another kind.
    pub fn as_mill(&self) -> Result<&MillSpec, ModelError> {
        self.mill.as_ref().ok_or_else(|| ModelError::Input {
            code: "INPUT".to_owned(),
            message: format!("{} is a {}, not a mill", self.id, self.kind),
        })
    }

    /// Return the laser settings, or an error on a machine of another kind.
    pub fn as_laser(&self) -> Result<&LaserSpec, ModelError> {
        self.laser.as_ref().ok_or_else(|| ModelError::Input {
            code: "INPUT".to_owned(),
            message: format!("{} is a {}, not a laser", self.id, self.kind),
        })
    }
}

/// Strip top-level `schema` and `[provenance]` metadata from a parsed profile TOML table.
pub(crate) fn extract_profile_meta(table: &mut toml::Table) -> Result<ProvenanceMap, ModelError> {
    if let Some(schema) = table.remove("schema")
        && schema.as_integer() != Some(1)
    {
        return Err(ModelError::InvalidProfile(format!(
            "unsupported profile schema version: {schema}"
        )));
    }
    let mut provenance = BTreeMap::new();
    if let Some(raw_prov) = table.remove("provenance") {
        let prov_table = raw_prov.as_table().ok_or_else(|| {
            ModelError::InvalidProfile("[provenance] must be a TOML table".to_owned())
        })?;
        for (key, value) in prov_table {
            let entry = match value {
                toml::Value::Table(entry_tbl) => {
                    // As strict as `Provenance`'s `deny_unknown_fields`: only `note` and `flag`.
                    if let Some(unknown) = entry_tbl.keys().find(|k| *k != "note" && *k != "flag") {
                        return Err(ModelError::InvalidProfile(format!(
                            "provenance.{key} has unknown field {unknown:?} (expected \"note\", \"flag\")"
                        )));
                    }
                    let note = match entry_tbl.get("note") {
                        None => String::new(),
                        Some(toml::Value::String(s)) => s.clone(),
                        Some(v) => {
                            return Err(ModelError::InvalidProfile(format!(
                                "provenance.{key}.note must be a string, got {v}"
                            )));
                        }
                    };
                    let flag = match entry_tbl.get("flag") {
                        None => None,
                        Some(v) => Some(v.as_str().and_then(ProvenanceFlag::parse).ok_or_else(
                            || {
                                ModelError::InvalidProfile(format!(
                                    "provenance.{key}.flag must be \"VERIFY\" or \"ESTIMATE\", got {v}"
                                ))
                            },
                        )?),
                    };
                    Provenance { note, flag }
                }
                toml::Value::String(note) => Provenance {
                    note: note.clone(),
                    flag: None,
                },
                other => {
                    return Err(ModelError::InvalidProfile(format!(
                        "provenance.{key} must be a table or string, got {other}"
                    )));
                }
            };
            provenance.insert(key.clone(), entry);
        }
    }
    Ok(provenance)
}

/// Parse a machine profile TOML document, stripping top-level `schema` and `[provenance]`.
pub fn parse_machine_toml(
    id: &str,
    toml_str: &str,
) -> Result<(Machine, ProvenanceMap), ModelError> {
    let mut table: toml::Table = toml::from_str(toml_str)?;
    let provenance = extract_profile_meta(&mut table)?;
    table.insert("id".to_owned(), toml::Value::String(id.to_owned()));
    let machine: Machine = toml::Value::Table(table).try_into()?;
    if (machine.kind == MachineKind::Mill) != machine.mill.is_some()
        || (machine.kind == MachineKind::Laser) != machine.laser.is_some()
    {
        return Err(ModelError::Input {
            code: "INPUT".to_owned(),
            message: format!(
                "{id}.toml: kind '{}' needs a matching [{}] section",
                machine.kind, machine.kind
            ),
        });
    }
    Ok((machine, provenance))
}

#[cfg(test)]
mod tests {
    use super::*;

    const MILL_JSON: &str = r#"{"tools": "mill", "clamp_area": [0, 0, 10, 10], "spindle": "router",
        "spindle_rpm": [10000, 30000], "spindle_control": "manual", "collets": [6.35], "max_feed": 5000,
        "rapid_feed": 5000, "max_spoilboard_cut": 1, "safe_z": 5"#;

    #[test]
    fn mill_spec_without_dialect_is_grbl() {
        let spec: MillSpec =
            serde_json::from_str(&format!("{MILL_JSON}}}")).expect("a MillSpec without dialect");
        assert_eq!(spec.dialect, "grbl");
        let named: MillSpec =
            serde_json::from_str(&format!("{MILL_JSON}, \"dialect\": \"other\"}}"))
                .expect("a MillSpec with dialect");
        assert_eq!(named.dialect, "other");
    }

    #[test]
    fn machine_toml_without_dialect_is_grbl() {
        let toml_str = "title = \"t\"\nkind = \"mill\"\ncontroller = \"c\"\nsoftware = \"s\"\n\
            [mill]\ntools = \"mill\"\nclamp_area = [0.0, 0.0, 10.0, 10.0]\nspindle = \"router\"\n\
            spindle_rpm = [10000, 30000]\nspindle_control = \"manual\"\ncollets = [6.35]\nmax_feed = 5000.0\n\
            rapid_feed = 5000.0\nmax_spoilboard_cut = 1.0\nsafe_z = 5.0\n";
        let (machine, _) =
            parse_machine_toml("m", toml_str).expect("a machine without mill.dialect");
        assert_eq!(
            machine.as_mill().map(|m| m.dialect.as_str()).ok(),
            Some("grbl")
        );
    }
}
