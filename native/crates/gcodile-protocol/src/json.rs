//! Strict JSON (`transport.loads`): `NaN`, `Infinity` and `-Infinity`, which Python's reader takes, are refused (the
//! reader here refuses them by itself); output is compact and ASCII only (`transport.dumps`).

use std::fmt;

use serde_json::Value;

/// Why a text is not JSON this protocol takes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JsonError(pub String);

impl fmt::Display for JsonError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for JsonError {}

/// A request's params: any JSON value, kept as it was read.
#[derive(Debug, Clone, PartialEq)]
pub struct Params {
    value: Value,
}

impl Params {
    /// The empty object, what a request without params means.
    #[must_use]
    pub fn empty() -> Self {
        Self {
            value: Value::Object(serde_json::Map::new()),
        }
    }

    /// The params as compact JSON text.
    #[must_use]
    pub fn text(&self) -> String {
        self.value.to_string()
    }

    #[must_use]
    pub fn is_object(&self) -> bool {
        self.value.is_object()
    }

    /// Python's type name of the value (for "params must be a JSON object, not list").
    #[must_use]
    pub fn python_type(&self) -> &'static str {
        match &self.value {
            Value::Null => "NoneType",
            Value::Bool(_) => "bool",
            Value::Number(n) if n.is_f64() => "float",
            Value::Number(_) => "int",
            Value::String(_) => "str",
            Value::Array(_) => "list",
            Value::Object(_) => "dict",
        }
    }

    pub(crate) fn from_value(value: Value) -> Self {
        Self { value }
    }

    pub(crate) fn value(&self) -> &Value {
        &self.value
    }
}

/// Read `text` as strict JSON.
///
/// # Errors
/// [`JsonError`] when it is not JSON, or holds `NaN`, `Infinity` or a number no `f64` holds.
pub fn parse_strict(text: &str) -> Result<Params, JsonError> {
    parse_value(text).map(Params::from_value)
}

pub(crate) fn parse_value(text: &str) -> Result<Value, JsonError> {
    serde_json::from_str(text).map_err(|e| JsonError(e.to_string()))
}

/// Compact JSON text with every non-ASCII character as `\uXXXX` (surrogate pairs above U+FFFF), as Python's
/// `json.dumps(ensure_ascii=True)`: no raw newline or odd byte can end up inside a message. `json` must be compact
/// JSON as serde_json writes it (non-ASCII only inside strings).
#[must_use]
pub fn ascii_json(json: &str) -> String {
    if json.is_ascii() {
        return json.to_owned();
    }
    let mut out = String::with_capacity(json.len() + 16);
    for c in json.chars() {
        if c.is_ascii() {
            out.push(c);
        } else {
            let mut buf = [0u16; 2];
            for unit in c.encode_utf16(&mut buf) {
                out.push_str(&format!("\\u{unit:04x}"));
            }
        }
    }
    out
}
