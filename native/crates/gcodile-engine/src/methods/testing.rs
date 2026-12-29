//! Test-only methods, registered only when `GCODILE_ENGINE_TEST_METHODS=1` (`gcodile/engine/testing.py`). They let
//! the transport tests reach what no real method should: an engine fault and a slow request that only a cancel
//! ends. A shipped host never sets the variable, and `engine.hello` never lists them.

use std::time::{Duration, Instant};

use gcodile_protocol::{Context, MethodError, Params};
use serde_json::Value;

/// The environment variable that switches them on.
pub const ENV: &str = "GCODILE_ENGINE_TEST_METHODS";

/// `test.fault`: a panic, which the registry answers as an engine fault.
///
/// # Panics
/// Always.
pub fn fault(_params: &Params, _ctx: &Context) -> Result<String, MethodError> {
    panic!("a deliberate fault for the tests");
}

/// `test.slow {"seconds"?}`: loops until cancelled (or `seconds`, default 30, have passed), telling progress first.
///
/// # Errors
/// [`MethodError::Cancelled`] when the request is cancelled.
pub fn slow(params: &Params, ctx: &Context) -> Result<String, MethodError> {
    let p: Value = serde_json::from_str(&params.text()).unwrap_or(Value::Null);
    let seconds = p.get("seconds").and_then(Value::as_f64).unwrap_or(30.0);
    let end = Instant::now() + Duration::from_secs_f64(seconds.max(0.0));
    (ctx.progress)("Waiting", None, Some(0.0));
    while Instant::now() < end {
        ctx.cancel.check()?;
        std::thread::sleep(Duration::from_millis(10));
    }
    Ok("{\"ok\":true}".to_owned())
}

/// `test.refuse`: a refusal, a result with `"ok": false`.
///
/// # Errors
/// Never.
pub fn refuse(_params: &Params, _ctx: &Context) -> Result<String, MethodError> {
    Ok("{\"ok\":false,\"findings\":[{\"severity\":\"error\",\"code\":\"job.input\",\"text\":\"refused for the test\"}]}".to_owned())
}
