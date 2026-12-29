//! The v3 result shape, shared by every method family (protocol-v3.md "Results and findings"; `results.py`):
//!
//! ```text
//! {"ok", "findings": [{"severity", "code", "text", "shape_id"?, "op"?, "label"?}], "artefacts": [...],
//!  "previews": {...}, "minutes", "zero_point", "input_digest", "engine"}
//! ```

use gcodile_model::{Finding, Severity, canonical_code};
use serde::Serialize;
use serde_json::{Map, Value};

pub const SEVERITY_ERROR: &str = "error";
pub const SEVERITY_WARNING: &str = "warning";
pub const SEVERITY_INFO: &str = "info";

/// The v3 severity of a checker level.
#[must_use]
pub const fn severity_of(level: Severity) -> &'static str {
    match level {
        Severity::Error => SEVERITY_ERROR,
        Severity::Warning => SEVERITY_WARNING,
        Severity::Info => SEVERITY_INFO,
    }
}

/// One v3 finding. `code` is the canonical name (a legacy alias is mapped).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ResultFinding {
    pub severity: String,
    pub code: String,
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub shape_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub op: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
}

impl ResultFinding {
    /// `severity` is `error`, `warning` or `info` (the checker's uppercase levels are accepted).
    #[must_use]
    pub fn new(severity: &str, code: &str, text: impl Into<String>) -> Self {
        let severity = match severity {
            "ERROR" => SEVERITY_ERROR,
            "WARNING" => SEVERITY_WARNING,
            "INFO" => SEVERITY_INFO,
            other => other,
        };
        Self {
            severity: severity.to_owned(),
            code: canonical_code(code).to_owned(),
            text: text.into(),
            shape_id: None,
            op: None,
            label: None,
        }
    }

    /// A model finding; `default_code` names it when it has no code of its own.
    #[must_use]
    pub fn from_model(f: &Finding, default_code: &str) -> Self {
        let code = if f.code.is_empty() {
            default_code
        } else {
            &f.code
        };
        Self::new(severity_of(f.level), code, f.text.clone())
    }

    #[must_use]
    pub fn at(
        mut self,
        shape_id: Option<String>,
        op: Option<usize>,
        label: Option<String>,
    ) -> Self {
        self.shape_id = shape_id;
        self.op = op;
        self.label = label;
        self
    }
}

/// One file of a run with its role (`router`, `preview`, `setup`, `parts`, `milled`, `result`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Artefact {
    pub role: String,
    pub name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cutter: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub order: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub minutes: Option<f64>,
}

impl Artefact {
    #[must_use]
    pub fn new(role: &str, name: impl Into<String>) -> Self {
        Self {
            role: role.to_owned(),
            name: name.into(),
            cutter: None,
            order: None,
            minutes: None,
        }
    }
}

/// A v3 result under construction (`results.result`).
#[derive(Debug, Clone)]
pub struct ResultBuilder {
    map: Map<String, Value>,
}

impl ResultBuilder {
    /// `ok`, the findings, and the other members at their empty values.
    ///
    /// # Panics
    /// Never: a finding is plain text and numbers.
    #[must_use]
    pub fn new(ok: bool, findings: &[ResultFinding]) -> Self {
        let mut map = Map::new();
        map.insert("ok".to_owned(), Value::Bool(ok));
        map.insert(
            "findings".to_owned(),
            serde_json::to_value(findings).expect("findings are JSON"),
        );
        map.insert("artefacts".to_owned(), Value::Array(Vec::new()));
        map.insert("previews".to_owned(), Value::Object(Map::new()));
        map.insert("minutes".to_owned(), Value::Null);
        map.insert("zero_point".to_owned(), Value::Null);
        map.insert("input_digest".to_owned(), Value::Null);
        Self { map }
    }

    /// # Panics
    /// Never: an artefact is plain text and numbers.
    #[must_use]
    pub fn artefacts(mut self, artefacts: &[Artefact]) -> Self {
        self.map.insert(
            "artefacts".to_owned(),
            serde_json::to_value(artefacts).expect("artefacts are JSON"),
        );
        self
    }

    #[must_use]
    pub fn minutes(mut self, minutes: Option<f64>) -> Self {
        self.map.insert(
            "minutes".to_owned(),
            minutes.map_or(Value::Null, Value::from),
        );
        self
    }

    #[must_use]
    pub fn zero_point(mut self, text: Option<&str>) -> Self {
        self.map.insert(
            "zero_point".to_owned(),
            text.map_or(Value::Null, Value::from),
        );
        self
    }

    #[must_use]
    pub fn input_digest(mut self, digest: &str) -> Self {
        self.map
            .insert("input_digest".to_owned(), Value::from(digest));
        self
    }

    #[must_use]
    pub fn engine(mut self, version: &str) -> Self {
        self.map.insert("engine".to_owned(), Value::from(version));
        self
    }

    /// A family's own key (and the derived v2 fields while hosts read v2).
    ///
    /// # Panics
    /// When `value` cannot be serialised (a map with non-text keys).
    #[must_use]
    pub fn extra<T: Serialize>(mut self, key: &str, value: &T) -> Self {
        self.map.insert(
            key.to_owned(),
            serde_json::to_value(value).expect("an extra member is JSON"),
        );
        self
    }

    /// The result as compact JSON text.
    #[must_use]
    pub fn build(self) -> String {
        Value::Object(self.map).to_string()
    }
}
