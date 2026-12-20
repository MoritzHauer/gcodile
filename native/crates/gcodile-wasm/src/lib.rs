//! Headless WebAssembly harness (ADR 0014, roadmap phase 4 step 4): the phase 4 core crates' entry points as plain
//! exports of a `wasm32-unknown-unknown` `cdylib`, for the golden cases run in Node
//! (`node/run_goldens.mjs`).
//!
//! - [`api`]: every kernel as a function from a JSON request to a JSON answer (or an error message). It builds on
//!   every target, so the host jobs lint and test it.
//! - The exports (`abi`, wasm32 only): `gcodile_wasm_alloc` / `gcodile_wasm_free` for the request buffer, one
//!   `gcodile_wasm_<kernel>(ptr, len) -> status` per kernel (0 = done, 1 = refused; the answer or the message is
//!   then at `gcodile_wasm_output_ptr()` / `gcodile_wasm_output_len()` until the next call), and
//!   `gcodile_wasm_abi_version()`. No wasm-bindgen, no JS glue, no WASI: the linked `.wasm` imports nothing
//!   (`scripts/check_wasm_imports.py`).
//! - The build's one `getrandom` hook (`__getrandom_v03_custom`, wasm32 only, risk K13): a fixed-seed PRNG, never
//!   all zeros, deterministic per instance and call order. Only leaf crates define it, never a core crate.
//!
//! The `harness` feature (default) is the exports and the hook; a leaf that only wants [`api`] and [`job`] (the
//! component smoke) turns it off.
//!
//! A panic aborts: in a WebAssembly host it is a trap (`unreachable`), never a wrong answer.

pub mod api;
pub mod job;

#[cfg(all(target_arch = "wasm32", feature = "harness"))]
mod abi;
#[cfg(all(target_arch = "wasm32", feature = "harness"))]
mod random;
