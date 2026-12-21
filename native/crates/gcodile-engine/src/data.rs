//! Where the library data comes from: `gcodile/data` (machines, tool libraries, materials, dialects), read as files.
//!
//! The folder is, in this order: the `--data <dir>` option, the environment variable `GCODILE_DATA`, the repository's
//! `gcodile/data` that this binary was built from (found from the crate's own path at build time), then the same
//! folder looked for above the binary (`<exe>/../../../../gcodile/data` and its parents). The Python engine's local
//! settings (`GCODILE_SETTINGS`) are not read: the Rust engine answers with the shipped values.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use gcodile_dialect::Dialect;
use gcodile_model::{
    LibraryData, Machine, Material, ProvenanceMap, Tool, parse_machine_toml, parse_materials_toml,
    parse_tools_toml,
};

pub const DATA_ENV: &str = "GCODILE_DATA";
const MATERIALS: &str = "materials";

/// A refusal of the data: the message names the file.
#[derive(Debug, Clone, PartialEq)]
pub enum DataError {
    /// Something the request names is not in the library (Python's `UnknownName`).
    Unknown(String),
    /// A file that cannot be read or does not hold what it should (Python's `InputError` / `MissingData`).
    Broken(String),
}

impl std::fmt::Display for DataError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unknown(m) | Self::Broken(m) => f.write_str(m),
        }
    }
}

/// A machine profile with everything its jobs need.
pub struct Loaded {
    pub library: LibraryData,
    pub dialect: Dialect,
    /// The tool library's ids in the file's order (`job.tools` in Python is a dict in file order).
    pub tool_order: Vec<String>,
}

/// A tool or material library as read: the entries by id, their provenance, and their ids in the file's order.
pub type Library<T> = (BTreeMap<String, T>, ProvenanceMap, Vec<String>);

#[derive(Debug, Clone)]
pub struct Data {
    root: PathBuf,
}

fn looks_like_data(p: &Path) -> bool {
    p.join("machines").is_dir() && p.join("tools").is_dir() && p.join("dialects").is_dir()
}

impl Data {
    /// The data folder as the module's text says.
    ///
    /// # Errors
    /// [`DataError::Broken`] when `--data` or `GCODILE_DATA` is not a data folder, or none is found.
    pub fn locate(option: Option<&Path>) -> Result<Self, DataError> {
        if let Some(p) = option {
            return Self::at(p, "--data");
        }
        if let Some(p) = std::env::var_os(DATA_ENV).filter(|v| !v.is_empty()) {
            return Self::at(Path::new(&p), DATA_ENV);
        }
        let built = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../gcodile/data");
        if looks_like_data(&built) {
            return Ok(Self { root: built });
        }
        if let Ok(exe) = std::env::current_exe() {
            for dir in exe.ancestors().skip(1) {
                let p = dir.join("gcodile/data");
                if looks_like_data(&p) {
                    return Ok(Self { root: p });
                }
            }
        }
        Err(DataError::Broken(format!(
            "no gcodile data folder found: give --data <dir> or set {DATA_ENV} (the folder holds machines/, tools/ and dialects/)"
        )))
    }

    fn at(p: &Path, whence: &str) -> Result<Self, DataError> {
        if looks_like_data(p) {
            Ok(Self {
                root: p.to_path_buf(),
            })
        } else {
            Err(DataError::Broken(format!(
                "{whence} {} is not a gcodile data folder (it needs machines/, tools/ and dialects/)",
                p.display()
            )))
        }
    }

    #[must_use]
    pub fn root(&self) -> &Path {
        &self.root
    }

    fn read(&self, rel: &str) -> Result<String, DataError> {
        fs::read_to_string(self.root.join(rel))
            .map_err(|e| DataError::Broken(format!("cannot read {rel}: {e}")))
    }

    fn ids(&self, dir: &str) -> Vec<String> {
        let mut ids: Vec<String> = fs::read_dir(self.root.join(dir))
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().to_string_lossy().into_owned();
                name.strip_suffix(".toml").map(str::to_owned)
            })
            .collect();
        ids.sort();
        ids
    }

    #[must_use]
    pub fn machine_ids(&self) -> Vec<String> {
        self.ids("machines")
    }

    #[must_use]
    pub fn dialect_ids(&self) -> Vec<String> {
        self.ids("dialects")
    }

    /// The tool libraries that are cutters (everything in `tools/` but the materials).
    #[must_use]
    pub fn cutter_libraries(&self) -> Vec<String> {
        self.ids("tools")
            .into_iter()
            .filter(|l| l != MATERIALS)
            .collect()
    }

    /// The text of a machine profile.
    ///
    /// # Errors
    /// [`DataError::Unknown`] for an id without a profile.
    pub fn machine_text(&self, id: &str) -> Result<String, DataError> {
        if !self.machine_ids().iter().any(|m| m == id) {
            return Err(DataError::Unknown(format!(
                "unknown machine '{id}' (known: {})",
                self.machine_ids().join(", ")
            )));
        }
        self.read(&format!("machines/{id}.toml"))
    }

    /// # Errors
    /// [`DataError::Unknown`] for an id without a profile, [`DataError::Broken`] for one that does not parse.
    pub fn machine(&self, id: &str) -> Result<(Machine, ProvenanceMap), DataError> {
        parse_machine_toml(id, &self.machine_text(id)?)
            .map_err(|e| DataError::Broken(e.to_string()))
    }

    /// # Errors
    /// [`DataError::Unknown`] for a library that is not there.
    pub fn tools_text(&self, library: &str) -> Result<String, DataError> {
        if !self.ids("tools").iter().any(|l| l == library) {
            return Err(DataError::Unknown(format!(
                "no tool library gcodile/data/tools/{library}.toml (libraries: {})",
                self.ids("tools").join(", ")
            )));
        }
        self.read(&format!("tools/{library}.toml"))
    }

    /// The tools of a library with their provenance, and their ids in the file's order.
    ///
    /// # Errors
    /// As [`Data::tools_text`], and [`DataError::Broken`] for a file that does not parse.
    pub fn tools(&self, library: &str) -> Result<Library<Tool>, DataError> {
        let text = self.tools_text(library)?;
        let (tools, prov) = parse_tools_toml(&text)
            .map_err(|e| DataError::Broken(format!("tools/{library}.toml: {e}")))?;
        Ok((tools, prov, file_order(&text)))
    }

    /// # Errors
    /// [`DataError::Broken`] for a library that does not parse.
    pub fn materials(&self) -> Result<Library<Material>, DataError> {
        let text = self.tools_text(MATERIALS)?;
        let (m, prov) = parse_materials_toml(&text)
            .map_err(|e| DataError::Broken(format!("tools/materials.toml: {e}")))?;
        Ok((m, prov, file_order(&text)))
    }

    /// # Errors
    /// [`DataError::Unknown`] for a dialect that is not shipped.
    pub fn dialect_text(&self, id: &str) -> Result<String, DataError> {
        if !self.dialect_ids().iter().any(|d| d == id) {
            return Err(DataError::Unknown(format!(
                "unknown dialect '{id}' (shipped: {})",
                self.dialect_ids().join(", ")
            )));
        }
        self.read(&format!("dialects/{id}.toml"))
    }

    /// # Errors
    /// As [`Data::dialect_text`], and [`DataError::Broken`] for a dialect that does not parse.
    pub fn dialect(&self, id: &str) -> Result<Dialect, DataError> {
        Dialect::from_toml(&self.dialect_text(id)?)
            .map_err(|e| DataError::Broken(format!("dialects/{id}.toml: {e}")))
    }

    /// A machine with its cutter library, materials and dialect (`package.to_job`'s `resolved`).
    ///
    /// # Errors
    /// What [`Data::machine`], [`Data::tools`], [`Data::materials`] and [`Data::dialect`] refuse; a laser has no cutters.
    pub fn load(&self, machine_id: &str) -> Result<Loaded, DataError> {
        let (machine, _) = self.machine(machine_id)?;
        let mill = machine
            .as_mill()
            .map_err(|e| DataError::Broken(e.to_string()))?
            .clone();
        let dialect = self.dialect(&mill.dialect).map_err(|e| match e {
            DataError::Unknown(_) => DataError::Unknown(format!(
                "{machine_id}.toml: unknown mill.dialect {:?} (shipped: {})",
                mill.dialect,
                self.dialect_ids().join(", ")
            )),
            other => other,
        })?;
        let (tools, _, tool_order) = self.tools(&mill.tools)?;
        let (materials, _, _) = self.materials()?;
        Ok(Loaded {
            library: LibraryData {
                machine,
                tools,
                materials,
            },
            dialect,
            tool_order,
        })
    }
}

/// The table names of a TOML library in the order the file lists them (the first path segment of each `[header]`).
fn file_order(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix('[')
            && !rest.starts_with('[')
            && let Some(header) = rest.split(']').next()
        {
            let first = header
                .split('.')
                .next()
                .unwrap_or("")
                .trim()
                .trim_matches('"')
                .to_owned();
            if !first.is_empty() && first != "provenance" && !out.contains(&first) {
                out.push(first);
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_order_is_the_order_of_the_headers() {
        let text = "schema = 1\n[b]\nx = 1\n[b.presets.wood]\nrpm = 1\n[a]\nx = 2\n[provenance]\n";
        assert_eq!(file_order(text), ["b", "a"]);
    }
}
