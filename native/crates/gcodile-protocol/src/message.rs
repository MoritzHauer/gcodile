//! The v3 messages (JSON-RPC 2.0, one JSON object per line) and how a line becomes one (`serve.py`'s `handle`).

use serde_json::{Map, Value, json};

use crate::codes::{INVALID_REQUEST, PARSE_ERROR};
use crate::json::{Params, parse_value};

/// The method of the host's cancel notification: `{"id": <request id>}`.
pub const CANCEL: &str = "$/cancel";
/// The method of the engine's progress notification.
pub const PROGRESS: &str = "$/progress";

/// A JSON-RPC id this engine takes: a string, an integer or null (never a float, bool, list or object).
/// Kept as its compact JSON text, so it is hashable and is echoed exactly.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct RequestId(String);

impl RequestId {
    #[must_use]
    pub fn null() -> Self {
        Self("null".to_owned())
    }

    /// The id a JSON value is, or `None` when it is not a legal id (`serve._is_id`).
    fn of(v: &Value) -> Option<Self> {
        match v {
            Value::Null | Value::String(_) => Some(Self(v.to_string())),
            Value::Number(n) if n.is_i64() || n.is_u64() => Some(Self(v.to_string())),
            _ => None,
        }
    }

    /// The id as JSON text.
    #[must_use]
    pub fn json(&self) -> &str {
        &self.0
    }

    /// For a thread name or a message: `3`, `a` (a string without its quotes).
    #[must_use]
    pub fn display(&self) -> String {
        serde_json::from_str::<Value>(&self.0)
            .ok()
            .and_then(|v| v.as_str().map(str::to_owned))
            .unwrap_or_else(|| self.0.clone())
    }
}

/// A JSON-RPC error object. `detail` is not sent: it is what a transport writes to its log (a fault's traceback).
#[derive(Debug, Clone, PartialEq)]
pub struct ErrorObject {
    pub code: i64,
    pub message: String,
    /// The `data` member as compact JSON text.
    pub data: Option<String>,
    pub detail: Option<String>,
}

impl ErrorObject {
    #[must_use]
    pub fn new(code: i64, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            data: None,
            detail: None,
        }
    }

    /// The error as compact JSON text: `{"code", "message", "data"?}`.
    #[must_use]
    pub fn json(&self) -> String {
        let mut o = Map::new();
        o.insert("code".to_owned(), json!(self.code));
        o.insert("message".to_owned(), json!(self.message));
        let mut text = Value::Object(o).to_string();
        if let Some(data) = &self.data {
            // keep the order code, message, data as Python writes it
            text.pop();
            text.push_str(",\"data\":");
            text.push_str(data);
            text.push('}');
        }
        text
    }
}

/// One request that wants an answer.
#[derive(Debug, Clone, PartialEq)]
pub struct Request {
    pub id: RequestId,
    pub method: String,
    /// `None` when the request has no `params` member.
    pub params: Option<Params>,
    /// The request member `"out_dir"` beside `method` and `params` (a gcodile extension).
    pub out_dir: Option<String>,
}

/// What one input line is.
#[derive(Debug, Clone, PartialEq)]
pub enum Incoming {
    /// An empty line: nothing to do.
    Blank,
    Request(Request),
    /// `$/cancel {"id"}` for this request.
    Cancel(RequestId),
    /// A notification other than `$/cancel`, or a malformed one: never answered.
    Ignored,
    /// A line that gets an error answer at once, with this id (`null` when it cannot be read).
    Reply(RequestId, ErrorObject),
}

fn reply(id: RequestId, code: i64, message: &str) -> Incoming {
    Incoming::Reply(id, ErrorObject::new(code, message))
}

/// Read one line of a session (`serve.Session.handle`'s reading half).
#[must_use]
pub fn parse_line(raw: &[u8]) -> Incoming {
    if raw.iter().all(u8::is_ascii_whitespace) {
        return Incoming::Blank;
    }
    let msg = match std::str::from_utf8(raw)
        .map_err(|e| e.to_string())
        .and_then(|t| parse_value(t).map_err(|e| e.0))
    {
        Ok(v) => v,
        Err(e) => return reply(RequestId::null(), PARSE_ERROR, &format!("not JSON: {e}")),
    };
    let Value::Object(msg) = msg else {
        return reply(
            RequestId::null(),
            INVALID_REQUEST,
            "a message is one JSON object (batches are not supported)",
        );
    };
    let has_id = msg.contains_key("id");
    let rid = match msg.get("id") {
        None => RequestId::null(),
        Some(v) => match RequestId::of(v) {
            Some(id) => id,
            None => {
                return reply(
                    RequestId::null(),
                    INVALID_REQUEST,
                    "id must be a string, an integer or null",
                );
            }
        },
    };
    let method = msg.get("method").and_then(Value::as_str);
    let params_ok = msg
        .get("params")
        .is_none_or(|p| p.is_object() || p.is_array());
    let (true, Some(method)) = (
        msg.get("jsonrpc").and_then(Value::as_str) == Some("2.0") && params_ok,
        method,
    ) else {
        return if has_id {
            reply(
                rid,
                INVALID_REQUEST,
                "not a JSON-RPC 2.0 request: needs \"jsonrpc\": \"2.0\", a \"method\" string and params as an object",
            )
        } else {
            Incoming::Ignored
        };
    };
    if !has_id {
        if method == CANCEL
            && let Some(Value::Object(p)) = msg.get("params")
        {
            // a missing "id" in the params reads as null, as `params.get("id")` does in Python
            if let Some(id) = RequestId::of(p.get("id").unwrap_or(&Value::Null)) {
                return Incoming::Cancel(id);
            }
        }
        return Incoming::Ignored;
    }
    let out_dir = match msg.get("out_dir") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.clone()),
        Some(_) => {
            return reply(
                rid,
                INVALID_REQUEST,
                "out_dir must be a folder path as text",
            );
        }
    };
    Incoming::Request(Request {
        id: rid,
        method: method.to_owned(),
        params: msg.get("params").cloned().map(Params::from_value),
        out_dir: out_dir.filter(|s| !s.is_empty()),
    })
}

/// A result answer as one line (without the newline). `result` is JSON text.
#[must_use]
pub fn encode_result(id: &RequestId, result: &str) -> String {
    format!(
        "{{\"jsonrpc\":\"2.0\",\"id\":{},\"result\":{result}}}",
        id.json()
    )
}

/// An error answer as one line (without the newline).
#[must_use]
pub fn encode_error(id: &RequestId, error: &ErrorObject) -> String {
    format!(
        "{{\"jsonrpc\":\"2.0\",\"id\":{},\"error\":{}}}",
        id.json(),
        error.json()
    )
}

/// What a method tells the host while it works: the step in plain words, the cutter it concerns, the seconds since
/// the request started, and how far along it is (0 to 1) when it knows.
#[derive(Debug, Clone, PartialEq)]
pub struct ProgressNote<'a> {
    pub step: &'a str,
    pub cutter: Option<&'a str>,
    pub seconds: f64,
    pub fraction: Option<f64>,
}

impl ProgressNote<'_> {
    /// The payload: `{"step", "cutter", "seconds", "fraction"?}`, with Python's `json.dumps` spacing
    /// (the stderr line of `engine call` is `gcodile-progress ` and this).
    fn payload(&self, token: Option<&RequestId>) -> Vec<(&'static str, String)> {
        let mut v = Vec::new();
        if let Some(t) = token {
            v.push(("token", t.json().to_owned()));
        }
        v.push(("step", json!(self.step).to_string()));
        v.push((
            "cutter",
            self.cutter
                .map_or_else(|| "null".to_owned(), |c| json!(c).to_string()),
        ));
        v.push(("seconds", json!(self.seconds).to_string()));
        if let Some(f) = self.fraction {
            v.push(("fraction", json!(f.clamp(0.0, 1.0)).to_string()));
        }
        v
    }

    /// The stderr line of one-shot mode, without the prefix and the newline.
    #[must_use]
    pub fn line(&self) -> String {
        let parts: Vec<String> = self
            .payload(None)
            .iter()
            .map(|(k, v)| format!("\"{k}\": {v}"))
            .collect();
        format!("{{{}}}", parts.join(", "))
    }
}

/// A `$/progress` notification of request `token` as one line (without the newline).
#[must_use]
pub fn encode_progress(token: &RequestId, note: &ProgressNote<'_>) -> String {
    let parts: Vec<String> = note
        .payload(Some(token))
        .iter()
        .map(|(k, v)| format!("\"{k}\":{v}"))
        .collect();
    format!(
        "{{\"jsonrpc\":\"2.0\",\"method\":\"{PROGRESS}\",\"params\":{{{}}}}}",
        parts.join(",")
    )
}
