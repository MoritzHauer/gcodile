# 0011. Protocol v3 on the Python engine: NDJSON JSON-RPC, one-shot and session over stdio

- Status: Proposed
- Date: 2026-12-20

## Context

Phase 2 of [roadmap.md](../target/roadmap.md) builds the host protocol of
[protocol-v3.md](../target/protocol-v3.md) on the Python engine, before the Rust transports of phase 5b freeze it.
Today a host talks to the engine through three separate commands, each with its own shape: `gcodile engine` (the
handshake, [ADR 0006](0006-job-json-v2-handshake-and-progress.md)), `gcodile package` (job.json in, one result
object out, progress lines on stderr) and `gcodile settings` ([ADR 0008](0008-settings-command-for-the-inkscape-settings-window.md)).
Long-lived hosts (FreeCAD live preview, the SolidCraft bridge) need many requests per process, progress and cancel
as messages. The installed Inkscape extension must keep working unchanged against the new engine: it reads the
handshake line of `gcodile engine` and checks `version in info["reads"]` (`inkscape/gcodile_common.py`).

## Decision

- **JSON-RPC 2.0, framed as one compact JSON object per line (NDJSON)**, ASCII only. `gcodile/engine/` is the one
  package that knows JSON-RPC: a method registry (`@method("family.verb")`, `gcodile/engine/__init__.py`), the
  shared dispatch and error answers (`transport.py`) and one module per method family. The `engine` package is its
  own import layer between the entry points and the services.
- **Two modes of the same messages:**
  - **one-shot** `gcodile engine call <method> [--params file] [--out dir]` (`call.py`): params from the file, or
    else stdin (blank is `{}`); one JSON object on stdout; today's `gcodile-progress {...}` lines on stderr, with an
    optional `fraction`.
  - **session** `gcodile engine serve [--out dir]` (`serve.py`): requests, answers and notifications on
    stdin/stdout. A request may name its own `out_dir` beside `method` and `params`.
- **`gcodile engine` without arguments is unchanged**: it prints today's handshake line. `engine.hello` answers with
  that object plus `protocol`, `protocols`, `engine`, `documents` and `capabilities` (`hello.py`, strict schema
  `hello.schema.json`); `reads` stays a list. A client names its `protocols`; no common version is a bad request
  that names the versions the engine has.
- **The error model of protocol-v3.md**, with one exit code per class for `engine call`: 0 ok, 1 refused (a result
  with `"ok": false`, never an error), 2 bad request (`-32602` with `data.findings`; also `-32601` unknown method and
  `-32700` unreadable params), 3 engine fault (`-32603` with `data.trace_id`; the traceback goes to
  `<temp>/gcodile/engine-<trace_id>.log`, or `GCODILE_ENGINE_LOG_DIR`, and the message names the file), 4 cancelled
  (`-32800`). An `InputError` that escapes a handler is input the services refuse, not a bug: it answers as a bad
  request with its finding. In a session the same classes are JSON-RPC errors; a line that is no JSON answers
  `-32700`, a message that is no request `-32600`, with `"id": null` when the id cannot be read. Batches are not
  supported.
- **Cooperative cancel through `CancelToken`** (`gcodile/model/cancel.py`). One-shot: when the params come with
  `--params`, a thread watches stdin, and EOF (the host closed it) sets the token. Only a pipe or a socket is watched,
  so a host that starts the engine with a terminal or `/dev/null` as stdin is never cancelled by accident. Session:
  `$/cancel {"id"}` sets that request's token and the request answers `-32800`.
- **A worker thread per session request**, each with its own token, so a cancel or a quick `settings.get` is
  answered while a long job runs. Answers may come in any order; every stdout write is one line under a lock.
  Progress is `$/progress {"token": <request id>, "step", "cutter", "seconds", "fraction"?}`. Notifications get no
  answer; apart from `$/cancel` they are ignored.
- **EOF on stdin ends a session**: running requests are cancelled, then the engine exits 0, so an engine whose host
  died stops by itself. `engine.shutdown` answers, lets running requests finish and ends the session.
- **The method families of this ADR call the code of the commands they generalize**: `settings.*` and
  `gcodile settings` share `settings_methods.answer` (same answers, `settings.schema.json`); `gcode.check` and
  `gcode.simulate` share `gcode_methods.inspect` with `gcodile check` and answer in the v3 result shape with
  `check.*` codes. `library.list` and `library.get` (`library.py`, strict schema `library.schema.json`) give
  machines, cutters, materials and dialects as the engine uses them, with provenance per field (VERIFY, ESTIMATE,
  [ADR 0012](0012-profile-schema-and-provenance.md)) and `owned` for cutters.
- **Test-only methods** (`test.fault`, `test.slow`, `test.refuse`; `testing.py`) are registered only when
  `GCODILE_ENGINE_TEST_METHODS=1`, so the transport tests reach a fault and a cancel through the real CLI.

## Alternatives considered

- **Content-Length framing (as LSP).** Every adapter author would write a header parser; compact JSON has no raw
  newline, so a line is a complete frame.
- **An asyncio event loop instead of threads.** The services are synchronous, CPU-bound Python; an event loop would
  still run them in executor threads. Plain threads are less code, and cooperative cancel works the same.
- **Cancel by signal (SIGINT/SIGTERM) in one-shot.** No signals on WebAssembly and different semantics on Windows;
  stdin EOF works on every system and doubles as the dead-host watchdog. A host that must force an end still ends
  the process group.
- **Cancel on any stdin EOF, whatever stdin is.** A host that starts the engine with `/dev/null` as stdin would get
  every call cancelled at once.
- **Make `reads` a map of documents.** Breaks every installed extension (`version in info["reads"]` would test the
  map's keys).
- **Answer a refusal as an error.** Adapters could then not tell "fix your drawing" from "update gcodile"; a refusal
  is a result with a reason per object.

## Consequences

- Easier: one protocol for every process host, one registry for new method families (`transport.METHOD_MODULES`),
  exit codes that tell a drawing problem from a bug, a session host with progress and cancel as messages.
- Harder: three more commands of the CLI are a public contract (`engine call`, `engine serve`, the session's
  `out_dir` member). Session handlers run concurrently and must not share mutable state; local settings written by
  `settings.set` while a job runs are seen by that job only where it loads them.
- Sections, diagrams and layer rules that change with it: [protocol-v3.md](../target/protocol-v3.md) ("Built in
  phase 2"), the `engine` layer of the import-linter contract in `pyproject.toml`, the shipped schemas
  (`hello`, `library`, the optional `fraction` of `progress`). Extends [ADR 0002](0002-inkscape-runs-the-engine-as-a-process.md),
  [ADR 0006](0006-job-json-v2-handshake-and-progress.md) and [ADR 0008](0008-settings-command-for-the-inkscape-settings-window.md).
