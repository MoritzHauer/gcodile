//! Protocol v3 as plain data (`docs/architecture/target/protocol-v3.md`): the message types, strict JSON reading, the
//! request-id rules, the JSON-RPC error codes and the `engine call` exit codes, a method registry that runs handlers
//! with a cancel token and sorts what comes out into the classes of the error model, and the result and finding shapes.
//!
//! The Python reference is `gcodile/engine/` (`transport.py`, `serve.py`, `call.py`, `results.py`).
//!
//! A core crate (ADR 0014): no I/O, threads, clock or processes. What needs them is the transports' (`gcodile-engine`):
//! reading stdin, writing stdout, the progress clock, the log file of an engine fault. They come in through
//! [`Context`] and [`Registry::on_fault`]. JSON travels as text (`&str` / `String`); serde_json's types stay inside.
//!
//! Where Rust differs from the Python engine, and why:
//! - A handler answers JSON text. [`Registry::dispatch`] reads it back with the strict reader, so an answer that is
//!   not one JSON object (or holds `NaN`, `Infinity`) is an engine fault, as in Python. A Rust `f64::NAN` that is
//!   serialised by serde_json becomes `null`, so it cannot reach the wire as a bare `NaN`.
//! - A panic in a handler is an engine fault ([`Registry::dispatch`] catches it), as protocol-v3.md "Error model"
//!   asks for Rust.

mod cancel;
mod codes;
mod digest;
mod json;
mod message;
mod registry;
mod results;

pub use cancel::{CancelFlag, Cancelled};
pub use codes::{
    EXIT_BAD_REQUEST, EXIT_CANCELLED, EXIT_FAULT, EXIT_OK, EXIT_REFUSED, INTERNAL_ERROR,
    INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR, REQUEST_CANCELLED,
    exit_for_error,
};
pub use digest::input_digest;
pub use json::{JsonError, Params, ascii_json, parse_strict};
pub use message::{
    CANCEL, ErrorObject, Incoming, PROGRESS, ProgressNote, Request, RequestId, encode_error,
    encode_progress, encode_result, parse_line,
};
pub use registry::{
    BadRequest, Context, Fault, Handler, MethodError, Outcome, Progress, Registry, RegistryError,
};
pub use results::{
    Artefact, ResultBuilder, ResultFinding, SEVERITY_ERROR, SEVERITY_INFO, SEVERITY_WARNING,
    severity_of,
};

/// The protocol's integer version.
pub const PROTOCOL: u32 = 3;
