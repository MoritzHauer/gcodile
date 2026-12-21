//! The command line of `gcodile-engine` (see `main.rs` for the usage).

use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

use crate::data::Data;
use crate::methods::registry;
use crate::transport::{call, log_faults, serve};

const USAGE: &str = "usage: gcodile-engine [--data <dir>] call <method> [--params <file>] [--out <dir>]\n       gcodile-engine [--data <dir>] serve [--out <dir>]\n       gcodile-engine --version";

fn die(text: &str) -> ExitCode {
    eprintln!("{text}");
    ExitCode::from(2)
}

/// Run the command line (`std::env::args`) and return the exit code.
pub fn run() -> ExitCode {
    let mut args = std::env::args().skip(1);
    let (mut data, mut out, mut params): (Option<PathBuf>, Option<PathBuf>, Option<PathBuf>) =
        (None, None, None);
    let mut positional: Vec<String> = Vec::new();
    while let Some(a) = args.next() {
        let mut value = |name: &str| {
            args.next()
                .map(PathBuf::from)
                .ok_or_else(|| format!("{name} needs a value"))
        };
        let got = match a.as_str() {
            "--data" => value("--data").map(|v| data = Some(v)),
            "--out" => value("--out").map(|v| out = Some(v)),
            "--params" => value("--params").map(|v| params = Some(v)),
            "--version" | "-V" => {
                println!("gcodile-engine {}", env!("CARGO_PKG_VERSION"));
                return ExitCode::SUCCESS;
            }
            "--help" | "-h" => {
                println!("{USAGE}");
                return ExitCode::SUCCESS;
            }
            _ if a.starts_with("--") => Err(format!("unknown option {a}")),
            _ => {
                positional.push(a);
                Ok(())
            }
        };
        if let Err(e) = got {
            return die(&format!("{e}\n{USAGE}"));
        }
    }
    let data = match Data::locate(data.as_deref()) {
        Ok(d) => d,
        Err(e) => return die(&e.to_string()),
    };
    let mut reg = match registry(&data) {
        Ok(r) => r,
        Err(e) => return die(&e.to_string()),
    };
    log_faults(&mut reg);
    let reg = Arc::new(reg);
    // `gcodile-engine engine call ...` is accepted too, so a host that starts "<program> engine call" (the host kit)
    // can use this binary as its program
    if positional.first().is_some_and(|a| a == "engine") && positional.len() > 1 {
        positional.remove(0);
    }
    let code = match positional.as_slice() {
        [cmd, method] if cmd == "call" => call(&reg, method, params.as_deref(), out.as_deref()),
        [cmd] if cmd == "serve" && params.is_none() => serve(&reg, out.as_deref()),
        _ => return die(USAGE),
    };
    ExitCode::from(u8::try_from(code).unwrap_or(3))
}
