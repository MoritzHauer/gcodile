//! The Rust engine as a process (phase 5b): protocol v3 over stdio (`docs/architecture/target/protocol-v3.md`).
//!
//! A leaf crate (ADR 0014): it reads files and stdin and writes stdout, and runs a thread per request in a session.
//! The protocol (messages, registry, results) is `gcodile-protocol`; the milling is the core crates.
// A leaf crate: files, stdin/stdout, threads and the clock are its job (clippy.toml fences the core crates).
#![allow(clippy::disallowed_types, clippy::disallowed_methods)]

pub mod cli;
pub mod data;
pub mod job;
pub mod methods;
pub mod transport;
