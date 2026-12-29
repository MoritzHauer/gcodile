//! The two stdio transports of protocol v3 (protocol-v3.md "Transports"; `gcodile/engine/call.py` and `serve.py`).
//!
//! `call`: one request from `--params <file>` or stdin, one answer on stdout (the result, or `{"error": {...}}`),
//! progress lines `gcodile-progress {...}` on stderr, the exit code of the error model: 0 ok, 1 refused, 2 bad request,
//! 3 engine fault, 4 cancelled. With `--params`, stdin is free and a thread watches it: when the host closes it (EOF),
//! the request is cancelled. Only a pipe or a socket is watched: a terminal or /dev/null as stdin is not an EOF that
//! cancels.
//!
//! `serve`: JSON-RPC 2.0, one JSON object per line. Each request runs in its own thread with its own cancel flag and
//! may answer in any order; `$/progress` notifications go to the host; `$/cancel {"id"}` cancels a request (it answers
//! error -32800); `engine.shutdown` answers, waits for the running requests and ends the session (exit 0); EOF on
//! stdin ends it too, but cancels the running requests first (the host is gone). stdout carries only messages, one
//! write per line under a lock; logs and tracebacks never go there.

use std::collections::HashMap;
use std::io::{BufRead, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Instant;

use gcodile_protocol::{
    CancelFlag, Context, EXIT_BAD_REQUEST, EXIT_OK, EXIT_REFUSED, ErrorObject, Fault,
    INVALID_REQUEST, Incoming, Outcome, PARSE_ERROR, ProgressNote, Registry, RequestId, ascii_json,
    encode_error, encode_progress, encode_result, exit_for_error, parse_line, parse_strict,
};

pub const LOG_DIR_ENV: &str = "GCODILE_ENGINE_LOG_DIR";
const PROGRESS_PREFIX: &str = "gcodile-progress ";
const HELLO: &str = "engine.hello";
const SHUTDOWN: &str = "engine.shutdown";
/// A request runs on a thread of its own with room for the deep recursions of the geometry.
const STACK: usize = 64 * 1024 * 1024;

/// Wire the fault log into a registry: a fault's detail goes to `<log dir>/engine-<trace_id>.log`.
pub fn log_faults(registry: &mut Registry) {
    registry.on_fault(|method, detail| {
        use std::hash::{BuildHasher, Hasher};
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u32(std::process::id());
        h.write(method.as_bytes());
        let trace_id = format!("{:016x}", h.finish());
        let dir = std::env::var_os(LOG_DIR_ENV)
            .filter(|v| !v.is_empty())
            .map_or_else(|| std::env::temp_dir().join("gcodile"), PathBuf::from);
        let path = dir.join(format!("engine-{trace_id}.log"));
        let text = format!("gcodile engine fault {trace_id} in {method}\n{detail}\n");
        let log = if std::fs::create_dir_all(&dir)
            .and_then(|()| std::fs::write(&path, text))
            .is_ok()
        {
            path.to_string_lossy().into_owned()
        } else {
            String::new()
        };
        Fault { trace_id, log }
    });
}

fn seconds(start: Instant) -> f64 {
    (start.elapsed().as_secs_f64() * 10.0).round() / 10.0
}

// ---------------------------------------------------------------- call

#[cfg(unix)]
fn stdin_is_watchable() -> bool {
    use std::os::unix::fs::FileTypeExt;
    std::fs::metadata("/dev/stdin")
        .is_ok_and(|m| m.file_type().is_fifo() || m.file_type().is_socket())
}

#[cfg(not(unix))]
fn stdin_is_watchable() -> bool {
    false
}

/// Set `flag` when stdin reaches EOF (the host closed it). Whatever the host writes there is ignored.
fn watch_stdin(flag: CancelFlag) {
    if !stdin_is_watchable() {
        return;
    }
    let _ = thread::Builder::new()
        .name("gcodile-stdin-watch".to_owned())
        .spawn(move || {
            let mut buf = [0u8; 65536];
            let mut stdin = std::io::stdin().lock();
            while matches!(stdin.read(&mut buf), Ok(n) if n > 0) {}
            flag.cancel();
        });
}

fn print_line(line: &str) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{}", ascii_json(line));
    let _ = out.flush();
}

fn error_line(e: &ErrorObject) -> String {
    format!("{{\"error\":{}}}", e.json())
}

/// `gcodile-engine call <method> [--params file] [--out dir]`; returns the exit code.
#[must_use]
pub fn call(
    registry: &Arc<Registry>,
    method: &str,
    params_file: Option<&Path>,
    out_dir: Option<&Path>,
) -> i32 {
    let read = || -> Result<String, String> {
        match params_file {
            Some(f) => std::fs::read_to_string(f).map_err(|e| e.to_string()),
            None => {
                let mut bytes = Vec::new();
                std::io::stdin()
                    .lock()
                    .read_to_end(&mut bytes)
                    .map_err(|e| e.to_string())?;
                String::from_utf8(bytes).map_err(|e| e.to_string())
            }
        }
    };
    let params = match read().and_then(|t| {
        if t.trim().is_empty() {
            Ok(None)
        } else {
            parse_strict(&t).map(Some).map_err(|e| e.to_string())
        }
    }) {
        Ok(p) => p,
        Err(e) => {
            let whence =
                params_file.map_or_else(|| "stdin".to_owned(), |f| f.display().to_string());
            print_line(&error_line(&ErrorObject::new(
                PARSE_ERROR,
                format!("cannot read the params from {whence}: {e}"),
            )));
            return EXIT_BAD_REQUEST;
        }
    };
    let cancel = CancelFlag::new();
    if params_file.is_some() {
        watch_stdin(cancel.clone());
    }
    let start = Instant::now();
    let ctx = Context {
        out_dir: out_dir.map(|p| p.to_string_lossy().into_owned()),
        progress: Arc::new(move |step, cutter, fraction| {
            let note = ProgressNote {
                step,
                cutter,
                seconds: seconds(start),
                fraction,
            };
            let mut err = std::io::stderr().lock();
            let _ = writeln!(err, "{PROGRESS_PREFIX}{}", ascii_json(&note.line()));
            let _ = err.flush();
        }),
        cancel,
        client: None,
    };
    let reg = registry.clone();
    let method = method.to_owned();
    let worker = thread::Builder::new()
        .name("gcodile-request".to_owned())
        .stack_size(STACK)
        .spawn(move || reg.dispatch(&method, params.as_ref(), &ctx));
    let outcome = match worker.map_err(|e| e.to_string()).and_then(|h| {
        h.join()
            .map_err(|_| "the request thread panicked".to_owned())
    }) {
        Ok(o) => o,
        Err(e) => Outcome::Error(registry.fault("call", &e, &e)),
    };
    match outcome {
        Outcome::Error(e) => {
            print_line(&error_line(&e));
            exit_for_error(e.code)
        }
        Outcome::Result { json, refused } => {
            print_line(&json);
            if refused { EXIT_REFUSED } else { EXIT_OK }
        }
    }
}

// ---------------------------------------------------------------- serve

/// The requests in flight: their cancel flags and their threads.
type Running = HashMap<RequestId, (CancelFlag, Option<JoinHandle<()>>)>;

struct Session {
    registry: Arc<Registry>,
    out_dir: Option<String>,
    out: Mutex<std::io::Stdout>,
    client: Mutex<Option<String>>,
    running: Mutex<Running>,
}

/// Python's repr of an id, for the "still running" message.
fn id_repr(id: &RequestId) -> String {
    match id.json() {
        "null" => "None".to_owned(),
        s if s.starts_with('"') => format!("'{}'", id.display()),
        s => s.to_owned(),
    }
}

impl Session {
    fn send(&self, line: &str) {
        let mut out = self
            .out
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let _ = writeln!(out, "{}", ascii_json(line));
        let _ = out.flush();
    }

    fn running(&self) -> std::sync::MutexGuard<'_, Running> {
        self.running
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }

    fn start(self: &Arc<Self>, req: gcodile_protocol::Request) {
        let flag = CancelFlag::new();
        {
            let mut running = self.running();
            if running.contains_key(&req.id) {
                drop(running);
                let e = ErrorObject::new(
                    INVALID_REQUEST,
                    format!("request id {} is still running", id_repr(&req.id)),
                );
                self.send(&encode_error(&req.id, &e));
                return;
            }
            running.insert(req.id.clone(), (flag.clone(), None));
        }
        let me = self.clone();
        let id = req.id.clone();
        let method = req.method.clone();
        let spawned = thread::Builder::new()
            // a thread name cannot hold NUL (a JSON id may, as `\u0000`): spawn would fail on it
            .name(format!(
                "gcodile-request-{}",
                id.display().replace('\0', "?")
            ))
            .stack_size(STACK)
            .spawn({
                let flag = flag.clone();
                move || {
                    let start = Instant::now();
                    let token = req.id.clone();
                    let tell = me.clone();
                    let ctx = Context {
                        out_dir: req.out_dir.clone().or_else(|| me.out_dir.clone()),
                        progress: Arc::new(move |step, cutter, fraction| {
                            let note = ProgressNote {
                                step,
                                cutter,
                                seconds: seconds(start),
                                fraction,
                            };
                            tell.send(&encode_progress(&token, &note));
                        }),
                        cancel: flag,
                        client: me
                            .client
                            .lock()
                            .unwrap_or_else(std::sync::PoisonError::into_inner)
                            .clone(),
                    };
                    let line = match me.registry.dispatch(&req.method, req.params.as_ref(), &ctx) {
                        Outcome::Error(e) => encode_error(&req.id, &e),
                        Outcome::Result { json, .. } => {
                            if req.method == HELLO
                                && let Some(p) = &req.params
                                && let Ok(v) = serde_json::from_str::<serde_json::Value>(&p.text())
                                && let Some(c) = v.get("client").filter(|c| c.is_object())
                            {
                                *me.client
                                    .lock()
                                    .unwrap_or_else(std::sync::PoisonError::into_inner) =
                                    Some(c.to_string());
                            }
                            encode_result(&req.id, &json)
                        }
                    };
                    // answer and free the id under one lock: a client may reuse the id as soon as it reads the answer
                    let mut running = me.running();
                    me.send(&line);
                    running.remove(&req.id);
                }
            });
        match spawned {
            Ok(h) => {
                // the thread may already be done and have removed itself: only a still-listed entry keeps the handle
                if let Some(entry) = self.running().get_mut(&id) {
                    entry.1 = Some(h);
                }
            }
            Err(e) => {
                self.running().remove(&id);
                let err = self.registry.fault(&method, &e.to_string(), &e.to_string());
                self.send(&encode_error(&id, &err));
            }
        }
    }

    fn cancel(&self, id: &RequestId) {
        if let Some((flag, _)) = self.running().get(id) {
            flag.cancel();
        }
    }

    fn wait(&self, cancel: bool) {
        let handles: Vec<JoinHandle<()>> = {
            let mut running = self.running();
            if cancel {
                running.values().for_each(|(f, _)| f.cancel());
            }
            running.values_mut().filter_map(|(_, h)| h.take()).collect()
        };
        for h in handles {
            let _ = h.join();
        }
    }

    /// Handle one line; false once the session should end (after `engine.shutdown`).
    fn handle(self: &Arc<Self>, raw: &[u8]) -> bool {
        match parse_line(raw) {
            Incoming::Blank | Incoming::Ignored => true,
            Incoming::Reply(id, e) => {
                self.send(&encode_error(&id, &e));
                true
            }
            Incoming::Cancel(id) => {
                self.cancel(&id);
                true
            }
            Incoming::Request(req) => {
                let keep_going = req.method != SHUTDOWN;
                self.start(req);
                keep_going
            }
        }
    }
}

/// `gcodile-engine serve [--out dir]`: a stdio session; returns the exit code (0).
#[must_use]
pub fn serve(registry: &Arc<Registry>, out_dir: Option<&Path>) -> i32 {
    let session = Arc::new(Session {
        registry: registry.clone(),
        out_dir: out_dir.map(|p| p.to_string_lossy().into_owned()),
        out: Mutex::new(std::io::stdout()),
        client: Mutex::new(None),
        running: Mutex::new(HashMap::new()),
    });
    let mut stdin = std::io::stdin().lock();
    let mut line = Vec::new();
    let mut ended_by_host = true;
    loop {
        line.clear();
        match stdin.read_until(b'\n', &mut line) {
            Ok(0) | Err(_) => break,
            Ok(_) => {
                if !session.handle(&line) {
                    ended_by_host = false;
                    break;
                }
            }
        }
    }
    session.wait(ended_by_host);
    EXIT_OK
}
