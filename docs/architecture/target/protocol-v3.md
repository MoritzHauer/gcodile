# gcodile protocol v3: the host protocol

The one contract between the engine and every host. It generalizes today's `job.json` v2, the `gcodile engine`
handshake, the progress lines and `gcodile settings` ([ADR 0002](../adr/0002-inkscape-runs-the-engine-as-a-process.md),
[ADR 0006](../adr/0006-job-json-v2-handshake-and-progress.md), [ADR 0008](../adr/0008-settings-command-for-the-inkscape-settings-window.md)).
Under the owner's Rust-first order (OD5), phase 2 follows phase 5a: it builds protocol v3 on the Python engine only
([roadmap.md](roadmap.md)) and gets its own ADR then (planned ADR 0011). The Rust protocol crate (`gcodile-protocol`)
and Rust transports are built once, in phase 5b, after phase 2 freezes v3 ([built](#built-in-phase-5b-rust-engine)). What phase 2 built on the Python engine, and
where it settles a detail left open below, is in [Built in phase 2](#built-in-phase-2).

## Shape

- **JSON-RPC 2.0 messages.** Over stdio they are framed as **one JSON object per line** (NDJSON). Compact JSON has
  no raw newlines, so this is enough. Content-Length headers would add work for every adapter author and solve
  nothing here.
- **Two modes of the same messages:**
  - **one-shot**: `gcodile engine call <method> [--params file] [--out dir]` reads the params from the file or else
    from stdin, writes the answer as one JSON object to stdout and progress lines to stderr, and exits. `--out` sets
    `out_dir` for the methods that write files. Inkscape and file pipelines use this.
  - **session**: `gcodile engine serve` keeps one process for many requests, notifications and cancels. FreeCAD's
    live preview, the SolidCraft bridge and other long-lived hosts use this.
- **In-process transports** (WebAssembly component, WebAssembly with JS, PyO3) carry the same JSON. Their framing is
  the function call `call(method, json) -> json`.

## Built in phase 2

Phase 2 built v3 on the Python engine, in `gcodile/engine/` (the `engine` layer of the import rules,
[05-building-blocks.md](../05-building-blocks.md)); [ADR 0011](../adr/0011-protocol-v3-on-the-python-engine.md)
(Proposed) records it. The strict schemas are in `gcodile/data/schemas/` (`hello`, `opkind`, `job-v3`, `result-v3`,
`pair-result-v3`, `library`, with today's `settings`, `progress` and `inlay-result`), checked by the writers' tests on
real output, never at run time ([contracts.md](../contracts.md#protocol-v3)). The recorded answers of
`scripts/record_v3_goldens.py` are the v3 golden fixtures, `tests/golden_v3/` (`tests/test_golden_v3.py`; the
recorder's `--verify` replays them). What it settles here:

- **Transports.** `engine call` reads blank params as `{}` and watches stdin for EOF only when it is a pipe or a
  socket; an unknown method is `-32601` and unreadable params `-32700`, both exit 2; an `InputError` escaping a
  handler is a bad request; a fault's traceback goes to `<temp>/gcodile/engine-<trace_id>.log` (`data.log` names
  it). In a session a request may carry `out_dir` beside `method` and `params`, notifications other than `$/cancel`
  are ignored, batches are refused, and `engine.shutdown` lets running requests finish. `gcode.check` and
  `gcode.simulate` take `{text, machine, tool, stock: {width, height, thickness}, material?, origin?}`, and
  `gcode.simulate` gives the `removal` heightmap inline on request (`cell`, `nx`, `ny`, `origin`, `z` as
  little-endian float32 in base64). `library.*` answers hold to `library.schema.json`.
- **`engine.hello` and the operation registry.** `capabilities.ops` comes from `gcodile/opkinds.py`
  (`capabilities(machine_kind=None)`); one kind's entry holds to `opkind.schema.json`: `title`, `machine`,
  `geometry` (which operation keys carry the shape: `polygon`, `lines`, `rings`, `points`), `since` (the first job
  version with the kind), `source` (`builtin` or `plugin:<distribution>`) and `params` (type, unit,
  `minimum`/`exclusiveMinimum`/`maximum`, `step`, default, `enum`, `tool_type`, `required`, `nullable`). The Python
  engine lists `drill` (new, `ops.Drill`) but not yet `laser_cut` and `laser_engrave`: the laser pipeline builds from
  SVG and `LaserJob`, not from a job document's operations. `engine.hello` carries `findings` (WARNING,
  `job.ops.plugin_*`) only when an operation plugin did not load. Third-party kinds: [docs/plugins.md](../../plugins.md).
- **The job family** (`gcodile/engine/job.py`, `jobdoc.py`). The params of `job.*` are the job document itself
  (version 1, 2 or 3); `job-v3.schema.json` is its strict schema. A subpath in `segments` is a list whose first item
  `{"to": p}` is its start, then lines `{"to"}`, arcs `{"to", "bulge"}` (bulge = tan(sweep/4), positive
  counter-clockwise) and cubics `{"to", "c1", "c2"}`; it is closed when its end lies within `close` of its start
  (`gcodile/model/segments.py`). `tolerance` and `close` may be set on the job and on an operation. A cut or pocket
  whose rings lie apart is refused (`job.region.separate`), as the extension refuses it. `dialect` must be the
  machine's dialect id (`grbl`); there is no override yet. Several flat cutters: the cutter whose last operation
  comes latest runs last, so the cut-outs free the part in the last flat file. `drill` runs in v3 jobs (through
  `opkinds`); `laser_cut`, `laser_engrave` and plugin kinds are refused with `job.op.unsupported`, other kinds with
  `job.op.unknown`. `job.package` writes its result to `<name>.result.json` (role `result` in `artefacts`; further
  roles `parts` for the SVG and `milled`); `job.clear` takes the job document or `{"name"}` and answers `removed`.
  `job.plan` builds in a private temporary folder for real minutes, so it costs as much as a build (D27). A v1 or
  v2 document through `job.package` makes the same file bytes as `gcodile package` (`tests/test_golden_v3.py`).
  Result: `result-v3.schema.json`.
- **The pair family** (`gcodile/engine/pair.py`). The params of `pair.*` are the pair document (`pair.json`
  version 1) itself, read leniently (unknown keys dropped, so the `pair.json` written beside the boards stays one the
  strict `gcodile inlay` reads); `pair.package` also takes `allow_long_job`. A document of another format or version
  is a bad request; every other problem of the drawing or the boards is a refusal. A refusal leaves only
  `result.json`, which keeps today's inlay result shape (`inlay-result.schema.json`); the v3 answer is the method's
  result (`pair-result-v3.schema.json`), with artefact roles `router`, `setup`, `preview`, `trim`, `input`, `report`
  and `result`. `pair.validate` runs the pair's quick checks (cutters, depths, room, the outline the tip can cut)
  without planning a path, so its `ok` does not promise the pair.
- **Cancel.** The entry points take `cancel: CancelToken = NEVER` (`job.build_job`, `toolpaths_of`,
  `package.package`, `inlay_package.make_inlay_package`, `inlay.plan_pair`, `nest.nest`, `check.check`/`checked`,
  `parallel.start`/`call`) and run under `gcodile.model.cancel.using(token)`, a `ContextVar` of the thread; the loops
  below call `cancel.check()`. So no `generate(job)`, geometry helper or verifier function got a new parameter, and a
  `Job` carries no thread-bound object into worker processes. Checks sit after each progress step, per
  offset/depth level, per row path and ladder level, every 1024 Voronoi edges, per quadtree level and engagement
  batch, and before and after every native kernel call: about 1300 for the bench's b2-vcarve-clear. A cancel then
  takes effect within the longest step that cannot be interrupted: one GEOS call or one preview, about 1.5 s on that
  case in pure Python. A cancelled `build_job` removes the job's `.nc` files and previews, `package` clears the
  job's files, a pair leaves nothing. `parallel` workers cannot see the token: once it is set, nothing more is
  submitted and the futures not yet started are cancelled; a build already running in a worker finishes there.
- **Staging** ([below](#output-on-refusal-cancel-and-crash)). `job.package` stages in
  `out_dir/.gcodile-stage-<name>-*`, the pair in `out_dir/.gcodile-stage-pair-*`; `job.clear`, `pair.clear` and the
  next run remove the stale ones (for the pair also `.inlay-*` of earlier versions). `tests/test_engine_gate.py`
  holds the rule through the real `engine call` process: a refusal leaves only its result, a cancel (stdin closed
  while a file is written) and a SIGKILL while the files are staged leave no router file or setup sheet of the job
  name, and after the kill `job.clear` removes the stage, as does the next run.
- **Findings without host UI.** A v3 finding's `text` names no host menu or page: a `package.Problem` worded for
  the Inkscape extension carries a host-neutral sentence too (`Problem.neutral`, read through `v3_text`), and
  `inlay_model.host_neutral` swaps the host words of `TEXT_NOT_PATH` and `INLAY_LONG_JOB`. The v2-shaped
  `errors`/`warnings`, `gcodile package`, `gcodile inlay` and its `result.json` keep today's sentences word for word,
  because the unchanged extension shows them. The Inkscape words are data, keyed by finding code:
  `gcodile/data/hints/inkscape.json` (`format` `"gcodile-hints"`, `version` 1, read by
  `gcodile.model.findings.host_hints("inkscape")`), for the Inkscape adapter on v3 to show beside a finding.
  `tests/test_engine_texts.py` holds both sides. Still Inkscape-worded: the setup sheet and `zero_point` (D23).
- **Exit gate.** The unchanged Inkscape extension passes its tests and B6 against this engine (B6 still runs the
  legacy `gcodile engine` and `gcodile package`, D30); the v3 golden fixtures, the refusal, cancel and kill tests and
  the published schemas are listed above. The host kit (`hostkit/gcodile_host.py`, [docs/hostkit.md](../../hostkit.md))
  calls `job.clear` / `pair.clear` after a forced end or a crash; its tests run on Linux only for now (D31).

## Built in phase 5b (Rust engine)

Phase 5b builds the Rust side of v3: the core crate `gcodile-protocol` (messages, strict JSON, ids, codes, the method
registry, result shapes) and the leaf binary `gcodile-engine` (`native/crates/gcodile-engine`), which runs the two stdio
transports above on the Rust milling core. The Python engine stays the reference; the same goldens run on both.

**How to run it.** `cargo build --release -p gcodile-engine` in `native/`, then
`gcodile-engine call job.package --params job.json --out dir` or `gcodile-engine serve`; the host kit starts it as
`Engine(["<path>/gcodile-engine"])` (it takes a leading `engine` word, `gcodile-engine engine call ...`). The library is
read from `gcodile/data`: `--data <dir>`, else `$GCODILE_DATA`, else the repository the binary was built from. The
test-only methods `test.fault`, `test.slow` and `test.refuse` exist with `GCODILE_ENGINE_TEST_METHODS=1`.

**Method coverage** (a method the Rust core cannot do yet is not registered: it answers `-32601` and is not in
`engine.hello`):

| Method | Rust | Why not |
|---|---|---|
| `engine.hello`, `engine.shutdown` | yes | `capabilities` lists only what runs: `cut_out`, `cut_hole`, `pocket`, `engrave`, `vcarve`; `documents` has `job` 1-3 only |
| `library.list`, `library.get` | yes | the shipped values; the local settings of the Python engine are not laid over them |
| `gcode.check` | yes | `gcodile-verify` |
| `job.validate`, `job.plan`, `job.package`, `job.clear` | yes | jobs of versions 1-3 with profile, pocket, trace (engrave) and V-carve |
| `gcode.simulate` | no | the removal heightmap and picture inside the method family are not wired |
| `pair.*` | no | the V-inlay is Python (README "What stays Python") |
| `settings.*` | no | the settings window is Python's `gcodile settings` |

**Deviations from the Python engine.**
- `drill` is not run: a v3 job with it is refused with `job.op.unsupported` ("This engine cannot run 'drill' in a job.");
  `capabilities.ops` lacks it. `laser_cut` and `laser_engrave` are refused as in Python.
- `engine.hello` has no `settings` and no `documents.settings` (`hello.schema.json` makes both optional, owner decision
  2026-12-21; the Inkscape Settings window already refuses an engine without them), and no `documents.pair`. `capabilities.geometry` is
  `gcodile-geom`, `backends` (V-carve jobs) names `gcodile-geom` and `boostvoronoi`, `checker` is
  `gcodile-verify <version>`.
- No milled-result analysis (`milled.analyse`): no `build.milled` findings and no `<name>_milled.jpg`; `<name>_milled.png`
  is the shaded result of `gcodile-render`, and the per-file `<stem>.png` is the toolpath top view only. Pictures are
  not a contract. `SETUP.md` is `gcodile-plan`'s sheet, not the Inkscape-flavoured one of `package.py`.
- Cancel is cooperative between steps (each progress step, after the pocket relief, before the move into `out_dir`):
  the Rust generators have no cancel token yet, so one operation's generator, one checker run or the simulation is not
  interrupted. A cancelled `job.package` removes the job's files and its staging folder, as in Python.
- A V-bit's `.nc` is not vertex for vertex the Python one (ADR 0016: GEOS vs `gcodile-geom`, pyvoronoi vs boostvoronoi,
  bounded by [geometry-and-tolerances.md](geometry-and-tolerances.md)); every flat-cutter file, the `.svg` and the
  answers (findings, minutes, router list) are byte for byte or equal to Python's on the golden jobs
  (`tests/test_golden_v3_rust.py`).
- A fault's log goes to `<temp>/gcodile/engine-<trace_id>.log` (`$GCODILE_ENGINE_LOG_DIR`), as in Python; a Rust panic is
  caught by `dispatch` and answers as the fault. A Rust `f64::NAN` serialises to `null`, so an answer cannot hold a bare
  `NaN`.

## Message families

| Family | Methods and notifications | Purpose | Today |
|---|---|---|---|
| engine | `engine.hello`, `engine.shutdown` | versions, capabilities, engine version | `gcodile engine` handshake (`gcodile/package.py:95`) |
| library | `library.list`, `library.get` | machines, cutters, V-bits, materials, dialects, with their provenance (VERIFY, ESTIMATE, owned) | the `.inx` option lists; the handshake's `vbits` |
| settings | `settings.get`, `settings.set`, `settings.reset` | the user's local settings | `gcodile settings` get, set and reset (ADR 0008; `gcodile/__main__.py:515`) |
| job | `job.validate`, `job.plan`, `job.package`, `job.clear` | check a job without building; plan it (order, cutters, minutes); build and write the files into `out_dir`; remove that job's files from `out_dir` | `gcodile package` (ADR 0006) |
| gcode | `gcode.check`, `gcode.simulate` | the independent checker on any file; heightmap and minutes | `gcodile check` |
| pair | `pair.validate`, `pair.package`, `pair.outline`, `pair.clear` | the V-inlay: its own two-board document (pocket and plug, checked as a pair), not an operation inside a job. `pair.package` writes both boards into `out_dir`; `pair.outline` writes no files and answers with the outline the V-bit can make of the drawing and what it loses | `gcodile inlay` on `pair.json`, and `gcodile inlay --outline` (`gcodile/__main__.py:527, 611-613`; no schema or handshake today, D10) |
| control | `$/progress` (engine to host), `$/cancel` (host to engine) | progress and cancel | `gcodile-progress` lines on stderr; ending the process |

The laser operation kinds (`laser_cut`, `laser_engrave`) are served by the Python engine. The laser stays Python
through phase 5, and a Rust engine does not list them in `capabilities.ops` ([README.md](README.md#what-stays-python)).

v3 carries only 2D input. 3D input (an STL for heightmap work) would arrive later as a file reference in a new
document version, never inline.

## Versions and capability negotiation

- **The protocol has one integer version: 3.** Versions 1 and 2 are today's `job.json` versions. The numbering
  continues them, so "v3" means the same thing for the protocol and the job document.
- **Each document has its own versions**: `job` 1, 2, 3; `pair` 1; `settings` 1. An engine lists what it reads.
- **A host writes the lowest version that holds its content**, as the extension does today
  (`inkscape/gcodile_common.py:343-344`: version 2 only for a job with a V-carving). Older engines then keep working
  for jobs that need nothing new.
- **Additive within a version.** A new optional field or capability is not a new version; a changed meaning is.
  Readers validate with `additionalProperties` allowed and ignore unknown fields. The strict schemas, with
  `additionalProperties: false`, run only in the producers' conformance tests. An unknown operation kind is refused
  with a finding, never skipped. Today's readers are strict: `gcodile/data/job.schema.json` sets
  `additionalProperties: false` on every object (lines 8, 17, 29, 61, 74, 88, 101), and `inlay_model.read_inlay`
  refuses unknown keys (`gcodile/inlay_model.py:230, 233, 285, 334`). Phase 2 relaxes both for v3 readers.

### `engine.hello`

`engine.hello` answers with today's handshake object plus new keys. The old keys keep their old meaning:

```json
{"protocol": "gcodile", "protocols": [3], "engine": "0.9.0",
 "format": "gcodile-job", "reads": [1, 2, 3], "progress": true, "settings": 1, "vbits": [ ... ],
 "documents": {"job": [1, 2, 3], "pair": [1], "settings": [1]},
 "capabilities": {"ops": {"cut_out": {"params": { ... }}, "vcarve": { ... }},
                  "dialects": ["grbl-1.1"], "previews": ["drawing", "toolpath", "removal"],
                  "geometry": "geos", "session": true, "cancel": true, "transports": ["stdio"]}}
```

**Why `reads` stays a list and the per-document map is the new key `documents`.** The installed extension checks
`version in (info.get("reads") or [])` (`inkscape/gcodile_common.py:391-393`). If `reads` became a map
`{"job": [...], "pair": [...]}`, that test would look at the map's keys, and every installed extension would refuse
every v2 job against a new engine. So `reads` keeps meaning "the job versions this engine reads", and the map of all
documents is a new key that old extensions ignore.

- `gcodile engine` with no arguments keeps printing this object as one line, so today's extension keeps working.
- A v3 host sends `engine.hello` with `{"client": {"name": "inkscape-gcodile", "version": "…"}, "protocols": [3]}`.
  The engine answers with the highest common protocol, or a bad-request error that names the versions it has.
- `capabilities.ops` lists every operation kind this engine can run, each with its parameters: type, unit, limits,
  default. Adapters build their forms from it instead of hard-coding them. An engine lists only what it runs: a
  WebAssembly build without the inlay does not list `pair` in `documents`, and one without the laser lists no laser
  kinds.
- `capabilities.geometry` names the geometry backend ([geometry-and-tolerances.md](geometry-and-tolerances.md)). The
  setup sheet names it too. A host never picks it.

## How v3 generalizes job.json v2 and the handshake

| v2 today | v3 | Why |
|---|---|---|
| keys `format`, `version`, `units`, `name`, `stock`, `cutter`, `machine`, `options`, `operations` | the same keys, `version: 3`, and an optional `dialect` | old fields keep their meaning |
| operation `id`, `label` | `id` becomes the **`shape_id`** that findings and previews refer to | findings land on the host's objects |
| `outer`/`holes` polylines in mm; `rings` with even-odd (v2 V-carve) | also `segments`: lines, arcs as endpoint-anchored `{"to": [x, y], "bulge": b}`, and cubics, with a flattening `tolerance` and a closing distance. Their defaults are today's extension values: curves flattened to within 0.05 mm, ends within 0.01 mm count as closed (`FLAT`, `CLOSE`, `inkscape/gcodile_common.py:31-32`) | hosts send exact curves and the core flattens them; region grouping moves from the extension into the core, so its rule holds for every host |
| kinds `cut_out`, `cut_hole`, `pocket`, `engrave`, `vcarve` | also `drill`, `laser_cut`, `laser_engrave`, each listed in `capabilities.ops`. The inlay is the `pair` family, not a kind | one intent vocabulary for every host |
| one `cutter` per job, plus `bit` per V-carve | a `cutter` per operation is allowed | several cutters without a second job |
| result `ok, errors[{text,label}], warnings[...], zero_point, minutes, files{}, router[]` (`gcodile/package.py`, `Result.as_dict`) | `ok, findings[], artefacts[], previews, minutes, zero_point, input_digest, engine`. `errors`, `warnings`, `files` and `router` stay as derived fields while any host reads v2 | adapters stop computing output names themselves |
| progress line `gcodile-progress {"step","cutter","seconds"}` on stderr | the same line in one-shot mode; `$/progress {"token","step","cutter","seconds","fraction"?}` in session mode | one payload, two framings |
| the handshake object | the `engine.hello` result, a superset | the old extension keeps working |

ADR 0002's rule becomes the general one: **an adapter that can start a process uses the engine over stdio.** The
in-process transports are for hosts that cannot start one (SolidCraft plugins, browsers) or that are Python already
(PyO3, kept for now under OD8).

## Progress and cancel

| Transport | Progress | Cancel | Output |
|---|---|---|---|
| stdio one-shot | stderr lines `gcodile-progress {...}` | the host closes the engine's stdin (params then come with `--params`), and the engine cancels cooperatively; a host that must force it ends the process group (POSIX) or the Windows Job Object | staged, see below |
| stdio session | `$/progress` notifications | `$/cancel {"id"}`; the engine answers that request with error `-32800`. EOF on stdin ends the session | staged |
| WebAssembly component | `control.progress(fraction, message)` | the core polls `control.cancelled()` through the cancel token | files only into a folder the user granted, one `files.write-file` call each; publishing several files is not atomic. The result is one undo step |
| WebAssembly + JS | a JS callback | an `AbortSignal` mapped onto the cancel token | no files: artefacts come back as bytes |
| PyO3 (OD8) | a Python callable (today's `Progress` type, `gcodile/job.py:77`) | a cancel flag object; Ctrl-C sets it | Python writes the files |

- **The cancel token is core data.** Every long loop (offset levels, the medial walk, the sweep) checks it between
  steps. WebAssembly has no signals, so cooperative cancel is the only kind that works everywhere.
- **EOF on stdin is the watchdog.** An engine whose host died stops by itself, on every system, without signals.

### Output on refusal, cancel and crash

The safety rule of today stays: **after a refusal, a cancel or a crash, no router file and no setup sheet of that job
name remains**, so nothing that failed or was never finished can be run by mistake. Today `package()` clears the
job's own files before it builds and again after a refusal (`gcodile/package.py:341, 350`), and the Make extension
clears them after a refusal and after a cancel (`inkscape/gcodile_make.py`, `not_made` and the `run.cancelled`
branch, lines 51 and 89-90). The V-inlay pair already builds in a staging folder (`gcodile/inlay_package.py:162`).

In v3, for the file transports:
- The engine clears that job's files when it starts, then builds into a hidden staging folder inside the output
  folder (`out_dir/.gcodile-stage-*`), so a crash never leaves half-written files beside the user's.
- On success it moves the new files in, removes the job's files the run no longer makes (what `clear()` matches),
  and writes the result and the setup sheet last.
- On a refusal it leaves only its result and the failure previews. On a cancel it leaves nothing of that job.
- After a forced end or a crash, the host kit calls `job.clear` (for a pair, `pair.clear`) with the same `out_dir`,
  so the engine, not the adapter, decides which files are that job's. The next run removes stale staging folders.

Keeping the old output on a cancel would be a change to this safety rule. It needs its own ADR and is not planned.

## Results and findings

```json
{"ok": false,
 "findings": [{"severity": "error", "code": "job.region.open", "text": "The outline is not closed.",
               "shape_id": "path12", "op": 0, "label": "Outline"}],
 "artefacts": [{"role": "router", "name": "sign_1_flat-4mm-2f.nc", "cutter": "flat-4mm-2f", "order": 1, "minutes": 3.2}],
 "previews": {"toolpath": { ... }}, "minutes": 3.2, "zero_point": "X0 Y0 on the front-left corner …",
 "input_digest": "sha256:…", "engine": "0.9.0"}
```

- `severity` is `error` (do not run), `warning` (look at it) or `info`: the checker's levels.
- **`code` is stable and namespaced**: `job.*` for input problems, `check.*` for the checker, `build.*` for the
  generators, `pair.*` for the V-inlay pair. Text may change between releases; codes may not. A test lists every code
  and fails on an unknown or removed one.
- **Three error types become one finding.** Today there are three: `problems.Finding` with a level and an optional
  code (`gcodile/problems.py:23-27`), `inlay_model.InlayProblem` with a code from its message table
  (`gcodile/inlay_model.py:105`), and `package.Problem`, text and label with no code (`gcodile/package.py:65-70`).
- **No host UI text in engine findings.** The legacy messages name Inkscape's menus and page (the
  `package.Problem` texts in `gcodile/package.py`, `TEXT_NOT_PATH` and `INLAY_LONG_JOB` in
  `gcodile/inlay_model.py`, `gcodile/drawing.py:159`; D23 in [11-risks-and-debt.md](../11-risks-and-debt.md)). In
  v3 a finding says what is wrong and where; the adapter adds its host's remediation hint by code, such as
  Inkscape's "Path > Join" (built: [Built in phase 2](#built-in-phase-2), findings).
- `shape_id` and `label` let an adapter point at the object: the path's id in Inkscape, the sketch feature in
  FreeCAD, the feature id in SolidCraft.

**Aliases from today's codes.** v3 answers carry the v3 code; the v2-shaped fields keep today's text. Today's codes
and uppercase levels map like this:

| Today | Where | v3 |
|---|---|---|
| level `ERROR`, `WARNING`, `INFO` | `gcodile/problems.py:24` | severity `error`, `warning`, `info` |
| `UNCHECKED_CODE` | `gcodile/check.py:113` | `check.gcode.unchecked` |
| `CUT_TOO_DEEP` | `gcodile/check.py:214, 222` | `check.cut.too_deep` |
| `VCARVE_OPEN_PATH` | `gcodile/vcarve.py:439` | `build.vcarve.open_path` |
| `VCARVE_EMPTY` | `gcodile/vcarve.py:540` | `build.vcarve.empty` |
| `INPUT` (the default code of `InputError`) | `gcodile/problems.py:37` | `job.input` |
| `THICKNESS_REQUIRED` | `gcodile/inlay_model.py:47, 300` | `pair.thickness.required` |
| `TEXT_NOT_PATH` | `gcodile/inlay_model.py:63` | `pair.shape.text` |
| `INLAY_LONG_JOB` | `gcodile/inlay_model.py:86`, `gcodile/inlay_package.py:227` | `pair.long_job` |
| `OUTLINE_LOSS` | `gcodile/inlay_outline.py:41, 102` | `pair.outline.loss` |
| every other key of the inlay message table (`gcodile/inlay_model.py`, `MESSAGES`) | | `pair.` plus the key in lower case |

The finding-code registry (`gcodile/model/findings.py`, `LEGACY_ALIASES` and `canonical_code`) holds this table.
- `artefacts` name every file with its role (`router`, `preview`, `setup`, …), cutter, order and minutes. Adapters
  read names from here and never compute them.
- `input_digest` lets a host tell whether its files are stale.

### Previews as data

| Preview | Data | Used by |
|---|---|---|
| drawing | the regions and paths as the engine read them, with `shape_id` | every host, to show what was read |
| toolpath | polylines per cutter and pass, marked rapid, cut or plunge | every host, as an overlay where the host has one |
| removal | a heightmap: cell size, nx, ny, z as little-endian float32 in base64, or a grayscale PNG | the "milled" picture, the inlay fit |

Previews are opt-in: a request names the previews it wants (`"previews": ["toolpath"]`), and the answer carries no
other. The heavy ones (removal heightmaps, pictures) travel as files or blobs named in `artefacts`, not inline. That
keeps each answer inside the limits of the in-process hosts: SolidCraft caps params, each host result and the final
result at 1 MiB each. Hosts that only show a picture ask for a PNG. Golden tests compare preview data, never pixels.

## Error model

| Class | Meaning | `engine call` exit code | stdout of `engine call` (one JSON object) | JSON-RPC in a session | Host shows |
|---|---|---:|---|---|---|
| ok | files made; findings may hold warnings | 0 | the result: `{"ok": true, "findings": [...], "artefacts": [...], ...}` | result, `ok: true` | warnings beside the files |
| refused | the design cannot be made safely; the findings say why | 1 | the result: `{"ok": false, "findings": [...], "artefacts": [...], ...}` | result, `ok: false` | the findings on the objects |
| bad request | not a valid v3 message: schema, version, units | 2 | `{"error": {"code": -32602, "message": "...", "data": {"findings": [...]}}}` | error `-32602`, with `data.findings` | "update gcodile or the extension" |
| engine fault | a bug: an uncaught exception or a panic | 3 | `{"error": {"code": -32603, "message": "...", "data": {"trace_id": "..."}}}` | error `-32603`, with `data.trace_id` | "this is a gcodile bug", with the log path |
| cancelled | the host cancelled, and the engine stopped cooperatively | 4 | `{"error": {"code": -32800, "message": "cancelled"}}` | error `-32800` | nothing |
| ended | the host or the system ended the process | by signal, or the code the host set | nothing, or an incomplete line the host ignores | - | nothing; the host kit calls `job.clear` |

Refusals are results, not errors: a normal answer with a reason per object. Exit codes 2, 3 and 4 are new and belong
to `engine call` only, so adapters can tell "fix your drawing" from "report a bug". The legacy `gcodile package`
keeps today's codes, 0 when the result is ok and 1 otherwise (`gcodile/package.py:628-634`), for the extensions
already installed. In Rust a panic never crosses a transport: every entry point catches it and answers as an engine
fault.

## Transports

| Transport | Crate or command | Hosts | Why this one |
|---|---|---|---|
| stdio one-shot | `gcodile engine call` | Inkscape, FreeCAD (first slices), CLI scripts, file pipelines | any language can start a process; a crash cannot take the host down (ADR 0002) |
| stdio session | `gcodile engine serve` | FreeCAD live preview, the SolidCraft external bridge, Blender without a wheel | no start-up cost per request; progress and cancel as messages |
| WebAssembly component | `gcodile-component` (SolidCraft's WIT world `craft:plugin@0.2.0`) | SolidCraft in-app | the only way into a SolidCraft plugin |
| WebAssembly + JS | `gcodile-wasm` | phase 4: headless CI smoke harness; browser UI hosts (check page, CNCjs widget, browser app) remain open under OD1 | no install; the checker alone is small |
| PyO3 (OD8) | `gcodile-py` (abi3 wheel) | phase 4: direct kernel functions bridging today's Python engine (workflow, app, CLI, Inkscape) and the Python test suite; phase 5b: `call(method, json)` for Blender, Rayforge and MeerK40t add-ons | Python engine bridge and direct test oracle from phase 4; in-process Python hosts from phase 5b |

There is no C ABI. No host has asked for one, and it would be a fifth surface to keep stable.

## One sequence per transport

**stdio one-shot (Inkscape Make):**

```mermaid
sequenceDiagram
  participant U as User
  participant X as Inkscape extension
  participant E as gcodile engine (process)
  U->>X: Extensions > gcodile > Make
  X->>E: gcodile engine (no args)
  E-->>X: hello: reads [1,2,3], capabilities
  X->>X: paths, ids, intent -> job (lowest version that fits)
  X->>E: gcodile engine call job.package --params job.json --out dir
  loop each step
    E-->>X: stderr: gcodile-progress {"step","cutter","seconds"}
  end
  E->>E: clear the job's files, build into out_dir/.gcodile-stage-*, move in on success
  E-->>X: stdout: result {ok, findings[shape_id], artefacts}
  X-->>U: report window, findings with label and SVG id
```

**stdio session (FreeCAD live preview):**

```mermaid
sequenceDiagram
  participant F as FreeCAD addon (QProcess)
  participant E as gcodile engine serve
  F->>E: {"id":1,"method":"engine.hello","params":{...}}
  E-->>F: {"id":1,"result":{protocols:[3], capabilities}}
  F->>E: {"id":2,"method":"library.list"}
  E-->>F: machines, cutters with provenance
  F->>E: {"id":3,"method":"job.plan","params":{job v3}}
  E-->>F: {"method":"$/progress","params":{"token":3,...}}
  F->>E: {"method":"$/cancel","params":{"id":3}} (the user edits the sketch)
  E-->>F: {"id":3,"error":{"code":-32800}}
  F->>E: {"id":4,"method":"job.plan","params":{new job}}
  E-->>F: {"id":4,"result":{previews, findings}}
```

**WebAssembly component (SolidCraft in-app, phase 5b):**

```mermaid
sequenceDiagram
  participant U as User
  participant S as SolidCraft (wasmtime host)
  participant C as gcodile component
  U->>S: run "gcodile: V-carve" on a sketch, a face or a flat pattern
  S->>C: entry.execute("vcarve", params json)
  C->>S: commands.run("document.inspect" or "model.faces" or "sheet.flat_pattern", ...)
  S-->>C: the 2D profile of a sketch, a planar face or a flat pattern (mm)
  C->>C: job v3 -> plan -> toolpaths -> verify (Rust checker)
  loop
    C->>S: control.progress(fraction, message)
    C->>S: control.cancelled()?
  end
  C->>S: files.write-file(grant, "sign.nc", data)
  C-->>S: result json {ok, findings, artefacts}
  S-->>U: one undo step, findings in the log
```

**WebAssembly + JS (browser check page; open under OD1):**

```mermaid
sequenceDiagram
  participant U as User
  participant P as Web page
  participant W as gcodile-wasm (checker build)
  U->>P: drop a .nc file, pick machine and cutter
  P->>W: call("gcode.check", {text, machine, stock, tool})
  W-->>P: findings, minutes, removal heightmap
  P-->>U: verdict, findings with line numbers, picture
```

**PyO3 (Python engine bridge and test oracle from phase 4; external Python hosts from phase 5b; kept for now under OD8):**

```mermaid
sequenceDiagram
  participant J as Inkscape / CLI / app / tests
  participant P as gcodile (Python package)
  participant R as native module (PyO3, optional)
  J->>P: build(job)
  P->>P: Job -> model data
  alt native wheel present and kernel enabled
    P->>R: medial_walk(graph) / check(program, ...)
    R-->>P: plain data
  else
    P->>P: Python implementation (reference)
  end
  P-->>J: files, findings, previews
```

An external Python host (a Rayforge or Blender add-on) uses the second PyO3 surface from phase 5b: it calls
`call("job.package", json)` on the native module and gets the same answer as from `engine call`, without a process.

The PyO3 path is kept for now under OD8 ([README.md](README.md#open-decisions)) as the Python engine bridge and direct
test oracle (the owner may revisit dropping it for a JSON-protocol-only core later), now that OD2 marked `job.py` as
not a priority front end. SolidCraft (`tangency-labs/solidcraft`, confirmed under OD3) in-app scope is confirmed under
OD1, while `gcodile-component` still depends on `craft:plugin` reaching 1.0 (or acceptance of 0.x breaks) in phase 5b.
All browser UI hosts (both the checker-only page and a full browser app) remain open under OD1.
