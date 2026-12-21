//! The JSON-RPC error codes and the `engine call` exit codes of protocol-v3.md "Error model".

pub const PARSE_ERROR: i64 = -32700;
pub const INVALID_REQUEST: i64 = -32600;
pub const METHOD_NOT_FOUND: i64 = -32601;
/// "Bad request": not a valid v3 message (schema, version, units).
pub const INVALID_PARAMS: i64 = -32602;
/// "Engine fault": a bug.
pub const INTERNAL_ERROR: i64 = -32603;
pub const REQUEST_CANCELLED: i64 = -32800;

pub const EXIT_OK: i32 = 0;
/// A result with `"ok": false`.
pub const EXIT_REFUSED: i32 = 1;
pub const EXIT_BAD_REQUEST: i32 = 2;
pub const EXIT_FAULT: i32 = 3;
pub const EXIT_CANCELLED: i32 = 4;

/// The `engine call` exit code of an error answer (`call.py`'s `EXIT_FOR_ERROR`); an unlisted code is a bad request.
#[must_use]
pub const fn exit_for_error(code: i64) -> i32 {
    match code {
        INTERNAL_ERROR => EXIT_FAULT,
        REQUEST_CANCELLED => EXIT_CANCELLED,
        _ => EXIT_BAD_REQUEST,
    }
}
