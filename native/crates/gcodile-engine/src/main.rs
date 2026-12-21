//! `gcodile-engine`: protocol v3 over stdio on the Rust core.
//!
//! ```text
//! gcodile-engine [--data <dir>] call <method> [--params <file>] [--out <dir>]
//! gcodile-engine [--data <dir>] serve [--out <dir>]
//! ```
//!
//! A leading `engine` is accepted (`gcodile-engine engine call ...`), the way the host kit starts its program.
//!
//! `call` reads the params from `--params` or else from stdin, answers with one JSON object on stdout and progress
//! lines on stderr; the exit code is 0 ok, 1 refused, 2 bad request, 3 engine fault, 4 cancelled. `serve` keeps one
//! process for many requests. `--data` is the `gcodile/data` folder (default: `GCODILE_DATA`, then the repository the
//! binary was built from; see `data.rs`).

// The engine is a native process. On wasm32 (CI builds every workspace crate for it) the binary is an empty stub that
// does not link the library, so nothing of the geometry stack needs the getrandom hook only `gcodile-wasm` defines.
#[cfg(not(target_arch = "wasm32"))]
fn main() -> std::process::ExitCode {
    gcodile_engine::cli::run()
}

#[cfg(target_arch = "wasm32")]
fn main() {}
