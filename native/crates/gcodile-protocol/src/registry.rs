//! The method registry and `dispatch` (`transport.dispatch`): runs one handler and sorts what comes out into the
//! classes of protocol-v3.md "Error model": a result (ok or refused), a bad request, an engine fault or a cancel.

use std::collections::BTreeMap;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{Value, json};

use crate::cancel::{CancelFlag, Cancelled};
use crate::codes::{INTERNAL_ERROR, INVALID_PARAMS, METHOD_NOT_FOUND, REQUEST_CANCELLED};
use crate::json::{Params, parse_value};
use crate::message::ErrorObject;
use crate::results::ResultFinding;

/// `ctx.progress(step, cutter, fraction)`: told what the call does now; changes nothing it makes.
pub type Progress = Arc<dyn Fn(&str, Option<&str>, Option<f64>) + Send + Sync>;

/// What a handler gets besides its params: where to write (`--out`), how to report progress, the cancel token.
#[derive(Clone)]
pub struct Context {
    pub out_dir: Option<String>,
    pub progress: Progress,
    pub cancel: CancelFlag,
    /// `engine.hello`'s `client` in a session, as JSON text, else `None`.
    pub client: Option<String>,
}

impl Context {
    /// A context that tells nobody anything and is never cancelled.
    #[must_use]
    pub fn silent() -> Self {
        Self {
            out_dir: None,
            progress: Arc::new(|_, _, _| {}),
            cancel: CancelFlag::new(),
            client: None,
        }
    }

    /// Tell the host what the call does now.
    pub fn tell(&self, step: &str, cutter: Option<&str>) {
        (self.progress)(step, cutter, None);
    }
}

/// A message that is not valid v3. `findings` say what is wrong, when there is more to say.
#[derive(Debug, Clone, PartialEq)]
pub struct BadRequest {
    pub message: String,
    pub findings: Vec<ResultFinding>,
    pub code: i64,
}

impl BadRequest {
    #[must_use]
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            findings: Vec::new(),
            code: INVALID_PARAMS,
        }
    }

    #[must_use]
    pub fn with_findings(mut self, findings: Vec<ResultFinding>) -> Self {
        self.findings = findings;
        self
    }

    /// The error object, `data.findings` always there.
    #[must_use]
    pub fn error(&self) -> ErrorObject {
        let data = json!({"findings": serde_json::to_value(&self.findings).unwrap_or(Value::Array(Vec::new()))});
        ErrorObject {
            code: self.code,
            message: self.message.clone(),
            data: Some(data.to_string()),
            detail: None,
        }
    }
}

/// What a handler fails with.
#[derive(Debug, Clone, PartialEq)]
pub enum MethodError {
    BadRequest(BadRequest),
    Cancelled,
    /// An engine fault: the text is the detail for the log.
    Fault(String),
}

impl From<BadRequest> for MethodError {
    fn from(b: BadRequest) -> Self {
        Self::BadRequest(b)
    }
}

impl From<Cancelled> for MethodError {
    fn from(_: Cancelled) -> Self {
        Self::Cancelled
    }
}

/// A handler: the request's params and the context in, the result as JSON text (one object) out.
pub type Handler = Arc<dyn Fn(&Params, &Context) -> Result<String, MethodError> + Send + Sync>;

/// What a transport tells of an engine fault it logged.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fault {
    pub trace_id: String,
    /// The log file's path, `""` when none could be written.
    pub log: String,
}

type FaultReporter = Arc<dyn Fn(&str, &str) -> Fault + Send + Sync>;

/// What one request came to: a result (JSON text), or an error. `refused` is a result with `"ok": false`.
#[derive(Debug, Clone, PartialEq)]
pub enum Outcome {
    Result { json: String, refused: bool },
    Error(ErrorObject),
}

/// A method registered twice.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RegistryError(pub String);

impl std::fmt::Display for RegistryError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "engine method {:?} registered twice", self.0)
    }
}

impl std::error::Error for RegistryError {}

/// The methods an engine has, by name (`family.verb`).
#[derive(Clone)]
pub struct Registry {
    methods: BTreeMap<String, Handler>,
    reporter: FaultReporter,
}

static FAULTS: AtomicU64 = AtomicU64::new(1);

impl Default for Registry {
    fn default() -> Self {
        Self {
            methods: BTreeMap::new(),
            reporter: Arc::new(|_, _| Fault {
                trace_id: format!("{:016x}", FAULTS.fetch_add(1, Ordering::Relaxed)),
                log: String::new(),
            }),
        }
    }
}

impl Registry {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Register a handler. A name is registered once.
    ///
    /// # Errors
    /// [`RegistryError`] when `name` is taken.
    pub fn register<F>(&mut self, name: &str, handler: F) -> Result<(), RegistryError>
    where
        F: Fn(&Params, &Context) -> Result<String, MethodError> + Send + Sync + 'static,
    {
        if self.methods.contains_key(name) {
            return Err(RegistryError(name.to_owned()));
        }
        self.methods.insert(name.to_owned(), Arc::new(handler));
        Ok(())
    }

    /// The transport's way to log an engine fault: `(method, detail)` in, a fresh trace id and the log path out.
    pub fn on_fault<F>(&mut self, reporter: F)
    where
        F: Fn(&str, &str) -> Fault + Send + Sync + 'static,
    {
        self.reporter = Arc::new(reporter);
    }

    /// The method names, sorted.
    #[must_use]
    pub fn names(&self) -> Vec<&str> {
        self.methods.keys().map(String::as_str).collect()
    }

    #[must_use]
    pub fn has(&self, name: &str) -> bool {
        self.methods.contains_key(name)
    }

    /// An engine fault as an error object: the detail goes through the transport's reporter (a log file).
    #[must_use]
    pub fn fault(&self, method: &str, what: &str, detail: &str) -> ErrorObject {
        let f = (self.reporter)(method, detail);
        let told = if f.log.is_empty() {
            format!("the detail could not be written: {detail}")
        } else {
            format!("the detail is in {}", f.log)
        };
        ErrorObject {
            code: INTERNAL_ERROR,
            message: format!("engine fault in {method} ({what}); this is a gcodile bug, {told}"),
            data: Some(json!({"trace_id": f.trace_id, "log": f.log}).to_string()),
            detail: Some(detail.to_owned()),
        }
    }

    /// Run one request. Never panics: a panic in a handler is an engine fault.
    #[must_use]
    pub fn dispatch(&self, method: &str, params: Option<&Params>, ctx: &Context) -> Outcome {
        let Some(handler) = self.methods.get(method) else {
            return Outcome::Error(ErrorObject::new(
                METHOD_NOT_FOUND,
                format!(
                    "unknown method '{method}' (this engine has: {})",
                    self.names().join(", ")
                ),
            ));
        };
        let empty = Params::empty();
        let params = params.unwrap_or(&empty);
        if params.value().is_null() {
            return self.run(method, handler, &empty, ctx);
        }
        if !params.is_object() {
            return Outcome::Error(
                BadRequest::new(format!(
                    "{method}: params must be a JSON object, not {}",
                    params.python_type()
                ))
                .error(),
            );
        }
        self.run(method, handler, params, ctx)
    }

    fn run(&self, method: &str, handler: &Handler, params: &Params, ctx: &Context) -> Outcome {
        match catch_unwind(AssertUnwindSafe(|| handler(params, ctx))) {
            Err(panic) => {
                let what = panic
                    .downcast_ref::<&str>()
                    .map(|s| (*s).to_owned())
                    .or_else(|| panic.downcast_ref::<String>().cloned())
                    .unwrap_or_else(|| "a panic".to_owned());
                Outcome::Error(self.fault(
                    method,
                    &format!("panic: {what}"),
                    &format!("panic: {what}"),
                ))
            }
            Ok(Err(MethodError::BadRequest(b))) => Outcome::Error(b.error()),
            Ok(Err(MethodError::Cancelled)) => {
                Outcome::Error(ErrorObject::new(REQUEST_CANCELLED, "cancelled"))
            }
            Ok(Err(MethodError::Fault(detail))) => {
                Outcome::Error(self.fault(method, &detail, &detail))
            }
            Ok(Ok(text)) => match parse_value(&text) {
                Ok(Value::Object(o)) => {
                    let refused = o.get("ok") == Some(&Value::Bool(false));
                    Outcome::Result {
                        json: Value::Object(o).to_string(),
                        refused,
                    }
                }
                Ok(other) => {
                    let kind = Params::from_value(other).python_type();
                    Outcome::Error(self.fault(
                        method,
                        &format!("TypeError: {method} answered {kind}, not an object"),
                        "the answer is not an object",
                    ))
                }
                Err(e) => Outcome::Error(self.fault(
                    method,
                    &format!("ValueError: {e}"),
                    &format!("the answer is not JSON: {e}"),
                )),
            },
        }
    }
}
