# Roadmap: phases 0-6

How gcodile gets from today's Python package to the goal in [README.md](README.md). Each phase has an entry gate,
the work, an exit gate, what it delivers on its own, and a kill criterion where one applies. No phase starts before
the one before it passes its exit gate, except where marked.

All estimates are **ESTIMATE**: person-days (pd) for one developer who knows the code. They are planning numbers,
not measurements. One developer means the phases run one after another; see [Order and overlap](#order-and-overlap).

## Overview

Listed in the Rust-first execution order chosen under OD5 ([README.md](README.md#open-decisions)).

| # | Phase | ESTIMATE | What the owner gets even if the next phase never comes |
|---|---|---:|---|
| 0 | Write down today and the goal | 2-4 pd | current-state docs that match the code; these goal docs; ADR 0009 |
| 1a | Minimal Python prerequisites for Rust | 8-13 pd | a plain-data model package, finding-code registry, profile provenance, a light checker with heightmap and medial seams, frozen golden fixtures |
| 4 | Rust strangler behind the Python engine (headless WASM and early component smoke) | 24-36 pd | the first Rust in the repo: G-code dialect and post, verifier kernels, medial walk and `vcarve.simplify`, optional PyO3 wheel (kept for now under OD8) with Python fallback, headless WebAssembly smoke and early SolidCraft memory/fuel check (browser UI deferred under OD1) |
| 5a | WebAssembly-clean Rust milling core | 26-34 pd | host-agnostic pure-Rust geometry, milling operations (profile, pocket, trace, V-carve, V-engrave), pure-data planner, and verified SolidCraft memory/fuel envelope (built before `craft:plugin` 1.0) |
| 1b | Remaining Python seams and contract freezing | 10-17 pd | remaining seams (stack, laser, plate, milled, inlay, viewer), remaining schemas, full `import-linter` contracts with zero ignores |
| 2 | Protocol v3 on the Python engine | 10-15 pd | one protocol for all hosts, cancel, findings tied to host objects, staging folders, host kit, `gcodile.ops` registry |
| 5b | Rust transports, `gcodile-protocol` and SolidCraft in-app component | 19-36 pd | `gcodile-protocol` (booked once here), `gcodile-formats`, `gcodile-render`, `gcodile-engine` binary, SolidCraft `gcodile-component` (gated on `craft:plugin` 1.0 or 0.x acceptance), PyO3 `call(method, json)` (OD8) |
| 3 | Adapters on v3: Inkscape migration, FreeCAD, SolidCraft external | 23-38 pd | gcodile in three hosts; FreeCAD users can check their CAM files; SolidCraft external route (optional once in-app is targeted: 18-28 pd without it) |
| 6 | (optional) inlay, plates and stacks in Rust | 45-70 pd | everything in every host |

## Phase 0: write down today and the goal (2-4 pd)

- **Delivers**: the current-state architecture docs brought in line with the code; ADRs 0006-0009 accepted; these goal
  docs.
- **Exit gate**: the docs PRs merged on the owner's word.
- **Kill criterion**: none; the docs are worth having whatever comes next.

## Phase 1: Python seams and contract freezing (18-30 pd; split into 1a and 1b)

Under OD5 (Rust core first), phase 1 splits into **phase 1a** (`8-13 pd`, only the model, seams and goldens that Rust
directly depends on, run before phase 4) and **phase 1b** (`10-17 pd`, the remaining Python-only seams and schemas, run
after phase 5a and before phase 2). Total: `8-13 + 10-17 = 18-30 pd`.

- **All twelve seams** (each its own PR):

  | Seam | Sub-phase | Change | Ends |
  |---|---|---|---|
  | S1 | 1a (partial) / 1b (full) | split `job` into the `Job` model and `build_job`. Phase 1a adds plain-data `OperationSpec`/`JobSpec`/`StockData` in `gcodile/model/` while keeping `Job`/`Stock` backwards-compatible in Python; phase 1b removes I/O from `Job.__post_init__` (`gcodile/job.py:28, 33, 39-43`), `Stock.preset` and `Built.milled` (`job.py:17, 61-66`). The manual-spindle rpm check (`job.py:141-144`, debt D24) moves into `check.py` in phase 1a so both checkers enforce it | the model and the build in one module |
  | S2 | 1b | move the layer-stack model types (`Layer`, `Piece`, …) out of `stack` | D16 |
  | S3 | 1a | move the V-bit model (`VProfile`, `DEPTH_RESERVE`, `MIN_BASE_FLOOR`) out of `inlay_model` | a generator module holding model types |
  | S4 | 1b | move the SVG reader from `laser/` to a formats module | D20; the general reader living in the laser package |
  | S5 | 1a | split `sim` into heightmap (verifier side) and render (preview side) | the heightmap and the renderer in one module (matplotlib already loads lazily, through `gcodile/mpl.py`) |
  | S6 | 1a | clean up `check`: remove `Finding` re-exports across internal modules, move `vbit_usable_depth` out, lazy `gcodile/__init__.py` | D19; modules importing `Finding` from the checker |
  | S7 | 1b | `milled` gets the design as data | D3, the `independence` ignores |
  | S8 | 1b | `inlay_fit` gets its constants from the model | D13 |
  | S9 | 1a | a public `medial` API with a plain-data ring entry point | D4's private imports of `medial` |
  | S10 | 1b | break the `plate` / `plate_layers` cycle | the `acyclic` ignore (D4) |
  | S11 | 1b | break the `project` / `viewer` type cycle: `ProjectBuild` moves to the model, or the viewer takes plain data | `project.py:77` importing the viewer while `viewer.py:33` imports `ProjectBuild` for its types |
  | S12 | 1b | split stack and laser: `stack` builds laser layers through `laser.build` (`stack.py:646`), which imports `plan` (`laser/build.py:26`), which imports `Stack` for its types (`plan.py:28`). The stack types come from the model (S2), and laser layers are built by a service both call | the `stack` / `laser.build` / `plan` cycle |

### Phase 1a: minimal Rust prerequisites (8-13 pd; before phase 4)

- **Entry gate**: phase 0's docs merged, so every refactor is checked against written rules.
- **Work**:
  - a new `gcodile/model/` package with the cycle-free plain-data types shared with Rust (`StockData`, `Machine`,
    `Tool`, `VProfile`, `Region`, `PathSet`, `OperationSpec`, `JobSpec`, `PostContext`, `Toolpath`, `Finding`, draft
    preview data) and their JSON Schemas (`model.schema.json`, `findings.schema.json`; partial S1, S3);
  - the finding-code registry (T2) and moving the manual-spindle rpm check (`gcodile/job.py:141-144`, D24) into
    `check.py`;
  - `schema = 1` in the profiles and structured `[provenance]` fields (`VERIFY` / `ESTIMATE` / owned) instead of TOML
    comments (read by `settings.notes`, `gcodile/settings.py:71-81` at `73adcc6`; D22,
    [ADR 0012](../adr/0012-profile-schema-and-provenance.md), built), stripped cleanly so `config.py`, `settings.py` and
    the Settings UI keep working unchanged;
  - seams S5 (heightmap kernel split from matplotlib renderer), S6 (light `check`, D19) and S9 (public `medial` API),
    plus the native dispatch fallback hook for phase 4;
  - the golden fixtures, recorded from the Python engine on repo-only inputs with `GCODILE_SETTINGS` isolated from
    personal overlays.
- **Exit gate (1a)**:
  - all existing `import-linter` contracts green (with `gcodile.model` in the bottom layer);
  - the 744 tests (at `f7f32a3`; more since) and the bench green;
  - `import gcodile.check` loads none of shapely, PIL, contourpy or matplotlib (a test asserts it). Today it loads
    PIL and contourpy through `gcodile/__init__.py` → `job` → `milled` (`milled.py:21, 24`); matplotlib is not
    loaded eagerly, and a second test asserts that the heightmap module's syntax tree imports no matplotlib;
  - finding-code registry, model schemas, profile provenance and frozen goldens committed.

### Phase 1b: remaining Python seams and contract freezing (10-17 pd; after phase 5a)

- **Entry gate**: phase 5a done (or any time before phase 2).
- **Work**:
  - remaining seams S1-full, S2, S4, S7, S8, S10, S11 and S12 (none of these modules — `stack`, `plate`, `laser`,
    `milled`, `inlay_fit`, `workflow`, `viewer` — is called by or ported into the phase 4-5a Rust core);
  - remaining contracts frozen: JSON Schemas for the result, the progress line, `pair.json` and the settings answer,
    and a version in `project.json` (`gcodile/data/schemas/`, [contracts.md](../contracts.md), built);
  - the `layers` contract lists every module of the build, including the ones in no layer today (D17);
  - the `independence` and `acyclic` contracts lose their ignores (D3, D4, D16).
- **Exit gate (1b)**:
  - all `import-linter` contracts kept, with no ignores for D3, D4 or D16;
  - the 744 tests and the bench green;
  - remaining schemas and `project.json` version frozen.
- **Delivers on its own (1a + 1b)**: a codebase where the next feature is cheaper; a checker that starts fast on other
  software's files; written contracts any host or Rust crate can rely on.
- **Kill criterion**: none. Each seam is worth it alone.

## Phase 2: protocol v3 on the Python engine (10-15 pd; after phase 5a and phase 1b)

- **Entry gate**: phase 1b's remaining seams and schemas exist (runs after phase 5a under OD5).
- **Scope note**: phase 2 builds protocol v3 on the **Python engine only**. The Rust `gcodile-protocol` crate is
  budgeted once, in phase 5b, once phase 2 freezes v3.
- **Work** ([protocol-v3.md](protocol-v3.md)):
  - `engine.hello` as a superset of today's handshake;
  - `gcodile engine call` and `gcodile engine serve`;
  - job v3: segments, `shape_id`, a cutter per operation;
  - findings with codes and ids, artefacts, the input digest;
  - the staging folder: the engine builds into a hidden folder inside the output folder, so a crash never leaves
    half-written files ([protocol-v3.md](protocol-v3.md#output-on-refusal-cancel-and-crash));
  - `$/progress` and `$/cancel`, with a cooperative cancel token in the long loops;
  - `library.list` with provenance;
  - the host kit (one Python file), with cross-platform process handling
    ([adapters.md](adapters.md#the-shared-adapter-contract));
  - the operation registry and the `gcodile.ops` entry point.
- **Exit gate**:
  - the **unchanged** current Inkscape extension passes its tests and B6 against the new engine;
  - the v3 golden fixtures pass;
  - a refusal, a cancel and a killed engine each leave no router file or setup sheet of that job name; a refusal
    leaves only its result and failure previews (tests, as today's safety rule);
  - the host kit's tests pass on Linux, Windows and macOS;
  - the schemas are published in `gcodile/data/`.
- **Delivers on its own**: one documented contract for every host; cancel; findings that point at objects; no
  half-written files after a crash.
- **Kill criterion**: none; v3 is useful to the Inkscape extension alone.
- **Status (2026-12-20, branch `lab/phase-2`, not yet on `main`)**: built on the Python engine in `gcodile/engine/`
  and `gcodile/opkinds.py` ([protocol-v3.md](protocol-v3.md#built-in-phase-2); [ADR 0011](../adr/0011-protocol-v3-on-the-python-engine.md)
  stays Proposed until the review). Exit gate, item by item:
  - the unchanged Inkscape extension passes its tests (`tests/test_package.py`, `test_inkscape_inlay.py`,
    `test_settings.py`, with a Python that has inkex, `INKEX_PYTHON`) and B6 (`bench.run --cases B6`), both checked
    with inkex 1.4.1 from PyPI. B6 runs the extension's legacy calls, `gcodile engine` and `gcodile package`, on the
    same engine; a v3 round trip in B6 waits for the Inkscape adapter on v3 in phase 3 (D30 in
    [11-risks-and-debt.md](../11-risks-and-debt.md));
  - the v3 golden fixtures pass: `tests/golden_v3/` (13 cases: `engine.hello`, `job.validate`, `plan` and `package`
    for v1 and v3 documents with arcs, cubics and a cutter per operation, a refusal, a bad request, an unknown
    method, `pair.validate` with and without a refusal, `gcode.check`),
    recorded by `scripts/record_v3_goldens.py`, replayed through `engine call` and one `engine serve` session by
    `tests/test_golden_v3.py`; a v1 document makes the same file bytes as the legacy `gcodile package`;
  - refusal, cancel and kill: `tests/test_engine_gate.py`, through the real `engine call` process;
  - the host kit (`hostkit/gcodile_host.py`, [docs/hostkit.md](../../hostkit.md)): `tests/test_hostkit.py` passes on
    Linux, with the Windows Job Object code tested against a fake `kernel32`. Owner's decision (2026-12-20): the
    kit's tests run on Linux only for now; a Windows and macOS CI run is deferred (D31);
  - the schemas are in `gcodile/data/schemas/` (`hello`, `opkind`, `job-v3`, `result-v3`, `pair-result-v3`,
    `library`) and the Inkscape hints in `gcodile/data/hints/inkscape.json` ([contracts.md](../contracts.md#protocol-v3)).

  New debt: D26-D31 in [11-risks-and-debt.md](../11-risks-and-debt.md).

## Phase 3: adapters on v3 (23-38 pd)

- **Entry gate**: phase 2's exit gate. To publish anything outside the repo: the licence is MIT (OD6 answered,
  [ADR 0018](../adr/0018-licence-mit.md); binaries that link `gcodile-geom` meet LGPL-2.1 first, D32), the
  engine distribution for beginners (OD7), and the open questions on release scope, name and maintenance
  ([README.md](README.md#open-decisions)).
- **Work** ([adapters.md](adapters.md)):
  - Inkscape on v3 (5-8 pd);
  - FreeCAD slices F1 and F2 (13-20 pd), F3 later; this rests on OD4;
  - SolidCraft external route (5-10 pd, optional once the in-app plugin in phase 5b is targeted; skipping it leaves
    phase 3 at 18-28 pd; SolidCraft confirmed under OD3).

  One developer builds them one after another; the order follows the owner's priorities.
- **Exit gate**:
  - each adapter passes the review checklist in [adapters.md](adapters.md);
  - each has a headless round-trip test like B6;
  - FreeCAD F1 checks a file posted by FreeCAD CAM on the Shapeoko profile.
- **Delivers on its own**: gcodile in three hosts, with the same findings and files in each.
- **Kill criterion**: per adapter. An adapter whose host blocks the contract (for example, SolidCraft's geometry
  exports cannot give 2D profiles) is dropped or deferred on its own; the others go on.

## Phase 4: Rust strangler (24-36 pd; after phase 1a under OD5; done 2026-12-08)

- **Entry gate**:
  - phase 1a's model, seams and golden fixtures exist (met: the golden corpus `tests/golden/` is on `main` since
    `e007273`);
  - [ADR 0014](../adr/0014-rust-workspace-and-optional-native-wheel.md) (Rust workspace and optional native wheel;
    it amends ADR 0003, which allows native code only through packages that publish maintained binary wheels),
    [ADR 0013](../adr/0013-posts-as-data.md) (posts as data),
    [ADR 0015](../adr/0015-verifier-independence-across-two-languages.md) (verifier independence) and
    [ADR 0016](../adr/0016-geometry-backend-and-tolerance-policy.md) (geometry backend and tolerances) accepted
    (met: all four are Accepted);
  - the owner's licence answer (OD6) before the first crate or wheel is published (met: MIT,
    [ADR 0018](../adr/0018-licence-mit.md)). Building in the repo (with `publish = false`) did not need it.
- **Work, in this order**:
  1. **R1, workspace, model, dialect, post and PyO3 (8-12 pd; PyO3 kept for now under OD8)**: a `native/` cargo workspace (edition
     2024, MSRV 1.90, committed `Cargo.lock`); CI jobs `rust-check`, `rust-msrv`, `rust-wasm` (the `wasm32` build of
     every core crate), `rust-deny` (`cargo deny` with a licence allow-list), `rust-layers`
     (`scripts/check_rust_layers.py`, the `cargo metadata` layer check) and `test-native`, each later check landing
     with the first crate that needs it ([ADR 0014](../adr/0014-rust-workspace-and-optional-native-wheel.md)); `gcodile-model`; `gcodile-dialect` (dialect data and the parser, no writer);
     `gcodile-post` (toolpath to G-code text, posts as data); `gcodile-py` (OD8); an optional native wheel (maturin,
     abi3). Today's Python engine (and so the Inkscape extension) and the existing Python test suite use it when
     present and fall back otherwise. The dialect keeps today's two readings: the strict allow-list for
     gcodile's own files (`STRICT_G`, `STRICT_M`, `gcodile/gcode.py:41-42`) and the lenient one for other software's
     files, which accepts more G-words and records any M-word (`gcode.py:110, 124-125`). The post keeps the precision
     per operation (3 decimals by default, `post.py:19`; 5 for the inlay pair, `inlay.py:72`) and the air frame
     (`post.py:40-80`). The same PR moves the Python writer, reader and checker onto `gcodile/data/dialects/grbl.toml`
     with no change to any byte or finding code (`post.py`, `gcode.py`, `check.py`, the new `MillSpec.dialect`; about
     1 pd of R1, **ESTIMATE**; [ADR 0013](../adr/0013-posts-as-data.md)).
  2. **R2, verifier kernels (8-12 pd)**: checker, sweep and heightmap in `gcodile-verify`; parity with the Python
     checker on all goldens; B7 (10.5 s, 7.2 s of it check, 6.6 s engagement) is the bench target.
  3. **R3, the medial walk and `vcarve.simplify` (5-8 pd)**: `_refine`, `_parabola` and the walk (4-6 pd) in
     `gcodile-vcarve` behind `medial`'s public API (S9), plus `vcarve.simplify` (1-2 pd, iterative Douglas-Peucker,
     `gcodile/vcarve.py:56-90`, measured 0.95-2.86 s across B2 and B3). The walk also tests its look-ahead points
     against the region (`shapely.contains_xy(region, look[:, 0], look[:, 1])`, `gcodile/medial.py:181`) and raises
     `InputError` when the axis is not clear (`:182-184`), so the Rust walk's signature takes the region and gets a
     point-in-polygon test of its own. Voronoi stays pyvoronoi in the Python engine, with boostvoronoi in Rust where
     the walk needs it in one piece. B2 and B3 are the bench targets.
  4. **Headless WebAssembly build and early zero-WASI component smoke (3-4 pd)**: `gcodile-wasm` as a headless Node.js
     CI harness compiling the phase 4 core crates to `wasm32-unknown-unknown` with a single deterministic custom
     `getrandom` hook (risk K13), verifying zero WASI/JS imports and golden parity, plus an early zero-WASI Component
     Model smoke test (`gcodile-component-smoke`, its own leaf crate; `wit-bindgen` + `wasm-tools`) on phase 4's
     `gcodile-verify` and `medial_paths` to validate the
     component toolchain and measure B2 memory and fuel before phase 5a begins. **Built**: `native/crates/gcodile-wasm`
     (`extern "C"` JSON exports, the one getrandom hook), `scripts/check_wasm_imports.py`, the Node golden run
     (`native/crates/gcodile-wasm/node/run_goldens.mjs`), `native/tools/component-smoke` and its Wasmtime host
     `native/tools/component-host`, all in the `rust-wasm` CI job but the host; the B2 memory and fuel baseline is in
     [07-deployment.md](../07-deployment.md#headless-webassembly-and-the-component-smoke).
  - **Browser check page (deferred under OD1)**: the checker-only browser web page (5-8 pd previously budgeted in R2)
    is not built while browser hosts remain open under OD1 ([README.md](README.md#open-decisions)).
  - **Estimate reconciliation**: phase 4 was previously 28-46 pd (R1 8-13 + R2 verifier 10-15 + R2 WASM & browser
    check page 5-8 + R3 5-10). Deferring the 5-8 pd browser check UI under OD1, tightening R1/R2/R3 after phase 1a
    freezes `heightmap.py`, finding codes and goldens, adding `vcarve.simplify` (1-2 pd, previously unbudgeted) and
    moving the 1 pd zero-WASI component smoke test forward from phase 5's entry gate brings phase 4 to **24-36 pd**.

  The kernel candidates, ranked by their measured time (`bench/baseline.json` at `f7f32a3`, B2-clear 13.6 s wall,
  B2-plain 11.1 s, B3 34.5 s, B7 10.5 s):

  | Kernel | Measured | Where it goes |
  |---|---|---|
  | `sweep.engagement` (the engagement check) | 4.6-6.6 s: B2-clear 4.61 s, B2-plain 5.81 s, B3 3.04 s (2 calls), B7 6.61 s | R2 |
  | `inlay_fit.verify_pair` (the pair check) | 19.0 s of B3's 34.5 s | `gcodile-verify`; ported with the inlay in phase 6 unless the bench and the owner move it earlier (not budgeted in phase 4) |
  | `vcarve.simplify` (an iterative Douglas-Peucker, `gcodile/vcarve.py:56-90`) | 0.95-2.86 s: B2-clear 0.99 s, B2-plain 0.95 s, B3 2.86 s (7 calls) | R3 (budgeted in phase 4) |
  | `medial.medial_paths` (the medial walk) | 1.14 s in B2-clear, 1.15 s in B2-plain, 0.11 s in B3. The 3.86 s measured earlier was an unsimplified worst case | R3 |
  | `sim.simulate_files` (the carving) | 0.085 s in B2-clear: already vectorized in numpy | a Rust heightmap only for WebAssembly hosts (R2) |
- **Exit gate per kernel**: the gates in [geometry-and-tolerances.md](geometry-and-tolerances.md); the Python fallback
  still green in CI (one job without the wheel); the baseline re-measured; headless `gcodile-wasm` and early component
  smoke green with zero WASI/JS imports.
- **Delivers on its own**: Rust in the repo on a structure that grows into the goal; a faster checker and V-carve where
  the bench shows it; a verified zero-WASI WebAssembly build and early SolidCraft component memory/fuel baseline (with
  the browser check page deferred until OD1 confirms browser hosts).
- **Kill criterion**: a kernel that fails its gates after one fix round (one follow-up PR that changes the kernel,
  never a gate, [ADR 0016](../adr/0016-geometry-backend-and-tolerance-policy.md)) stays Python in the Python engine,
  and the decision is written down. The engagement check carries the largest measured time in R2; the medial walk is about 1.1 s of a B2 build.
- Because OD1 confirmed the SolidCraft in-app plugin (confirmed as `tangency-labs/solidcraft` under OD3), every phase 4
  crate is kept WebAssembly-clean from the start. Under OD2 `job.py` is not a priority front end; under OD8
  ([README.md](README.md#open-decisions)) `gcodile-py` and the Python fallback are kept for now as the Python engine
  bridge and direct test oracle (the owner may revisit dropping them for a JSON-protocol-only core later, which would
  save about 4-6 pd, **ESTIMATE**, at the cost of the direct test oracle and reaching users only once the Rust engine
  replaces the Python one).

- **Exit** (2026-12-08), the exit gate point by point, at `main` `6ee5c63` (#56-#62 merged):
  - **Tolerance gates** ([geometry-and-tolerances.md](geometry-and-tolerances.md#tolerance-gates)): the CI run on
    `6ee5c63` is green in every job, `test-native` among them. It installs the wheel and runs the Python suite with
    `GCODILE_NATIVE=1`: the golden fixtures (`tests/test_goldens.py`, byte-identical posted G-code, findings within
    `1e-6`), the checker parity (`tests/test_verify_parity.py`) and the cheap bench guards. In the bench below every
    accuracy guard (the removed-material gate and `worst_bite`), every line count and the checker's errors are equal
    to the last digit between the native and the pure-Python run, and no case is more than 5 % slower native (the
    time gate A; B1 2.15 s against 2.13 s, run again: 2.09 s against 2.12 s).
  - **Python fallback**: the `test` job installs no wheel and runs the suite, the project builds and the cheap bench
    guards on pure Python; green on `6ee5c63`. The nightly bench (`bench.yml`) also runs without the wheel.
  - **Baseline re-measured**: pure Python (`GCODILE_NATIVE=0`) was re-measured on the Intel Core i5-6200U below
    against the committed `bench/baseline.json` (`14f4e6a`, a Ryzen 7 PRO 4750U on Python 3.12.3, x1.48 faster by
    the calibration: 0.239 s against 0.354 s). Scaled by the calibration every case is within -1 to +6 % of it (B1
    +6 %, B2-plain +1 %, B2-clear +3 %, B3 -1 %, B4 +4 %, B7 +2 %, G1 -1 %; B5 -17 %): the Python path did not
    regress. `baseline.json` itself was kept on purpose: it comes from the faster machine, and since the
    calibration only ever loosens budgets, a baseline from the slower one would loosen the nightly budgets in CI.
    B6 was not measured (no Python with inkex on the machine). The native speedups below are against Python on the
    same machine. The import budget tightened from 1.0 s to the review's 0.6 s (0.234 s in the baseline, 0.276 s
    in the last nightly).
  - **Headless `gcodile-wasm` and the component smoke**: the `rust-wasm` job, green on `6ee5c63`, builds every core
    crate for `wasm32-unknown-unknown`, checks zero imports on `gcodile_wasm.wasm` and the component smoke's core
    module (`scripts/check_wasm_imports.py`), runs the golden cases in Node with an empty import object and builds
    the component; the B2 memory and fuel baseline is in
    [07-deployment.md](../07-deployment.md#headless-webassembly-and-the-component-smoke).
  - **Kill criterion**: no kernel failed its gates, so none fell back under it. `inlay_fit.verify_pair` stays Python
    because it is out of phase 4's scope (phase 6, see the kernel table), not because of a gate: 26.8 s of B3's
    50.5 s on this machine, unchanged native.
  - **Native against Python**, best of 3 per case, the native run straight after the Python one (`bench.run
    --repeat 3` with `GCODILE_NATIVE=0`, then `=1`, at `5991e04`: `6ee5c63` plus the bench's native field), on an
    Intel Core i5-6200U (2 cores, 4 threads, 2.3 GHz), 7.7 GB, Linux 6.12, Python 3.13.5, numpy 2.5.5, shapely 2.2.0
    on GEOS 3.14.1, `GCODILE_WORKERS=1`; calibration 0.354 s and 0.361 s; load average 0.76-1.39 over
    both runs, about the one thread the bench itself keeps busy. Native: `_gcodile_native` ABI 1,
    `gcodile-verify` 0.1.0. The times are this machine's (**ESTIMATE** for any other). With the wheel the whole
    checker runs in `gcodile-verify`, so `sweep.engagement` has no time of its own there; B7's check stands for it.

    | Case | Python wall | Native wall | Speedup | Kernel times, Python to native |
    |---|---:|---:|---:|---|
    | B1 | 2.13 s | 2.15 s | x1.0 | `parse` 0.013 to 0.005 s, `post` 0.007 to 0.003 s; the build is pictures and `milled` |
    | B2-plain | 16.63 s | 6.36 s | x2.6 | engagement 9.29 s to inside the native check; `simplify` 1.41 to 0.022 s; `medial_paths` 1.55 to 0.16 s |
    | B2-clear | 20.88 s | 12.21 s | x1.7 | engagement 8.04 s to inside the native check; `simplify` 1.44 to 0.026 s; `medial_paths` 1.51 to 0.14 s; floor clearing stays Python (`VCarve.plan` 5.9 s native) |
    | B3 | 50.54 s | 40.79 s | x1.24 | `verify_pair` 26.79 to 26.58 s (Python); engagement 5.03 s (2 calls) to inside the native check; `simplify` 4.27 to 0.079 s (7 calls) |
    | B4 | 14.83 s | 14.41 s | x1.03 | `parse`, `post`, `heightmap`: 0.23 to 0.11 s together; the build is pictures and `milled` |
    | B5 | 5.71 s | 5.68 s | x1.0 | no kernel (laser workflow) |
    | B6 | skipped | skipped | - | no Python with inkex on the machine |
    | B7 | 15.90 s | 4.54 s | x3.5 | check 11.01 to 2.57 s (`check.check` 10.67 to 2.39 s, x4.5) |

    Per kernel against the kernel table above (measured on the earlier machine, x1.48 faster by calibration):
    `sweep.engagement` (table: 6.61 s in B7) is 10.28 s of B7's 10.67 s Python check here, and the whole native
    check takes 2.39 s, x4.5; `vcarve.simplify` (table: 0.95-2.86 s) x54-x64 across B2, B3 and G1;
    `medial.medial_paths` (table: 1.14-1.15 s in B2) x9.6-x10.6 in B2; `sim.simulate_files` (table: 0.085 s in
    B2-clear) x1.4-x1.7 through the `heightmap` kernel; `inlay_fit.verify_pair` (table: 19.0 s) stays Python, x1.0.

## Phase 5: WebAssembly-clean core and transports (45-70 pd; split into 5a and 5b)

Under OD1 (SolidCraft in-app plugin yes; browser hosts open) and OD5 (Rust core first), phase 5 splits into
**phase 5a** (`26-34 pd`, the host-agnostic WebAssembly-clean milling core, run right after phase 4) and **phase 5b**
(`19-36 pd`, the Rust protocol and transport crates including SolidCraft's `gcodile-component`, run after phase 2
freezes protocol v3). Total: `26-34 + 19-36 = 45-70 pd`.

### Phase 5a: WebAssembly-clean milling core (26-34 pd; after phase 4 under OD5)

- **Entry gate**:
  - the owner confirmed SolidCraft in-app scope (OD1, done);
  - **relaxed `craft:plugin` gate**: phase 5a builds the host-agnostic milling core **before** SolidCraft's
    `craft:plugin` reaches 1.0, because none of phase 5a's crates depend on the `craft:plugin` WIT ABI. Only phase 5b's
    `gcodile-component` waits on `craft:plugin` 1.0 or an owner decision accepting 0.x breaks;
  - phase 4 (R1, R2, R3, headless WebAssembly build and early zero-WASI component smoke) done (met: phase 4's
    exit record, 2026-12-08);
  - a spike of raygeo's Rust API (1-2 pd, counted inside phase 5a): `plan_clearing`, `plan_profile` and a configurable
    arc tolerance, against geo / i_overlay, which stays the default
    ([geometry-and-tolerances.md](geometry-and-tolerances.md#backend-policy)) (met: the choice stays closed,
    [spikes/raygeo-2026-12.md](../spikes/raygeo-2026-12.md), #64);
  - entry tests written against the Python engine for the places where the Python result depends on GEOS's own
    behaviour: the round caps of the V-carve offsets (`QUAD = 64`, `gcodile/vcarve.py:36`; `REACH_QUAD = 16` at
    `:44`), the 0.1 µm mitre seam that closes hairline gaps (`gcodile/ops.py:160`), and the 12 `buffer(0)` repairs
    in `gcodile/` (met: `tests/test_geos_entry.py`, #65; ported to Rust in
    `gcodile-geom`'s `tests/geos_entry.rs`).
- **Work** (existing milling behaviour only; new operation kinds such as `drill` stay out of phase 5a):
  - `gcodile-geom` on geo / i_overlay and boostvoronoi (no third-party types in its public API). **Started**: the
    geometry primitives on i_overlay (offset, booleans, `buffer(0)` repair) and the Rust port of the entry tests'
    pure geometry; the medial graph moves in later;
  - `gcodile-ops` (existing milling operations: profile with tabs, pocket, trace/engrave, shared passes). **Started**
    (shared passes done: `path::depth_levels`, one helper for the depth levels of all three operations):
    the profile with tabs, on `gcodile-geom`, within `1e-6` mm of the Python engine on the golden and recorded cases
    (`tests/profile_parity.rs`); the pocket (offset rings, islands, the 0.1 µm mitre seam, ramps and links, the
    canonical cut order of both engines), within `1e-6` mm and the same G-code bytes on 24 of its 27 golden and
    recorded cases and within ADR 0016's diagnostic bound on three curved golden pockets where `gcodile-geom`'s
    offset vertices leave GEOS's by up to 7 µm (`tests/pocket_parity.rs`, same findings on all); the trace (open
    lines back and forth, closed ones lap after lap, nearest line next, with a canonical order, start and winding in
    both engines), within `1e-6` mm and the same G-code bytes on all 23 of its golden and recorded cases and the
    same findings, as it takes no offset (`tests/trace_parity.rs`); no PyO3 kernel yet,
    since gate A needs the flat-cutter ideal surface in the bench first (ADR 0016); an interim Rust-only
    removed-material gate holds the three operations to the Python engine
    ([geometry-and-tolerances.md](geometry-and-tolerances.md#removed-material-for-flat-cutters-the-interim-rust-only-gate));
    the same interim gate exists for V-carve and V-engrave
    ([geometry-and-tolerances.md](geometry-and-tolerances.md#removed-material-for-v-bits-the-interim-rust-only-gate));
  - `gcodile-vcarve` (the full V-carve with levels, multi-cutter floor clearing, corner ladders and V-engrave).
    **Done**: the carving within `1e-6` mm and the same G-code bytes on all 12 golden and recorded cases
    (`tests/carve_parity.rs`); `VCarve` and `VEngrave` from their specs on `gcodile-geom`, with the outline
    simplifier, the maximum inscribed circle and the interior point as exact GEOS 3.14.1 ports (`tests/op_parity.rs`);
    the floor clearing (end mills through `gcodile-ops`' pocket, the V-bit's floor rows and inside-corner passes),
    a few 1e-4 mm from GEOS's offsets (`tests/plan_parity.rs`); wired into `gcodile-wasm`'s whole-job `build`
    kernel;
  - `gcodile-plan` (pure-data job orchestration: order, minutes, setup-sheet data, draft preview data; zero I/O, zero
    dependency on `gcodile-verify`). **Started**: one file per cutter in `build_job`'s order and names, the run-time
    total (CPython's compensated `sum`), tool changes and the checker line, a plain job's `SETUP.md` rendered from
    data, and the model's draft file summaries and toolpath previews, on `gcodile-model` alone; the same files, the
    same `SETUP.md` bytes and the run-time total bit for bit on whole builds of the eight plain milling golden jobs
    (`notch-inlay-nc` is an inlay pair) and synthetic cases (`tests/plan_parity.rs`); the per-file estimate stays in `gcodile-verify` and comes in as data;
    nesting, the plan sheet and phase 6's stacks, plates and inlays not yet;
  - full-pipeline headless `gcodile-wasm` Node.js smoke tests and full `B1`/`B2-clear` zero-WASI component linear
    memory, metered fuel and wall-time measurements against SolidCraft's plugin limits
    ([adapters.md](adapters.md#solidcraft-new-external-in-phase-3-in-app-in-phase-5b)). **Measured** (2026-12-21,
    [07-deployment.md](../07-deployment.md#whole-jobs-in-the-component-phase-5a)): memory fits the 128 MiB ceiling; after the cheaper
    V-bit engagement check (the checker call 21.8 G on B2-plain, 17.1 G on B2-clear's V-bit file, was 104.6 G and
    133.3 G) B2-plain's whole job is 32.3 G in one call. B2-clear's is 111.8 G, over the 100 G ceiling because its
    generators take 95.6 G. **Owner decision 2026-12-21:** the in-app route runs such a job in two calls (`build`
    with `check: false`, then `check`), each within the ceiling; cheaper generators are phase 5b work (done, 2026-12-21:
    B2-clear with the checker on is 85.6 G in one call, see the 5b work list);
  - the tolerance gates re-run on the pure-Rust backend. **Done** for the removed-material gate (both interim
    Rust-only gates above) and the checker verdict and G-code text (the parity tests); one V-engrave case,
    `vengrave-zigzag-stepdown`, was over the rule on `max_left` (Rust 0.0153 mm, Python 0.0132 mm); it passes after the
    one fix round (the ring start of a lines-only V-engraving region, now GEOS's), so all 20 cases hold the rule.
- **Exit gate (5a)**:
  - the tolerance gates on every golden case that uses profile, pocket, trace, V-engrave or V-carve;
  - whole-job times within Q3 in the WebAssembly build;
  - V-carve peak memory and fuel measured within SolidCraft's raised ceilings, or a documented manifest setting;
  - the pure-Python fallback still green in CI.
- **Delivers on its own**: the complete host-agnostic, WebAssembly-clean Rust milling core with a verified SolidCraft
  memory/fuel envelope, ready for any native or WebAssembly transport.

### Phase 5b: Rust transports, protocol and SolidCraft in-app component (19-36 pd; after phase 2)

- **Entry gate**:
  - phase 5a done and phase 2's protocol v3 frozen;
  - for `gcodile-component`: SolidCraft's `craft:plugin` reaches 1.0, or the owner accepts following its 0.x breaks;
  - for publishing outside the repo: OD7 (beginner engine distribution); the licence is MIT (OD6, ADR 0018), and a
    binary that links `gcodile-geom` meets LGPL-2.1 for its GEOS ports first (D32).
- **Work**:
  - `gcodile-protocol` (protocol v3 messages, dispatch, cancel token — booked once here, not in phase 2); **built**
    (core crate: messages, strict JSON, ids, error and exit codes, registry with cancel and fault handling, result
    shapes; Rust tests; not yet wired into `gcodile-component` or `gcodile-py::call`);
  - `gcodile-formats` (SVG and DXF bytes to model data, zero I/O); the SVG reader is built ahead of phase 2 (it needs no
    protocol v3), as the twin of `gcodile/formats/svg.py`; the ASCII DXF reader is Rust-only by owner decision of 2026-12-19 ([OD9](README.md#open-decisions)): no
    Python twin, no parity test, hand-derived tests; it reads LINE, LWPOLYLINE, POLYLINE, CIRCLE, ARC and ELLIPSE, warns
    about every other entity type, and leaves joining entities into loops to the caller;
  - `gcodile-render` (PNG previews with tiny-skia, removal heightmap export);
  - `gcodile-engine` (native stdio CLI binary); **built** for plain milling jobs: `call` and `serve`, `engine.hello`,
    `engine.shutdown`, `library.*`, `gcode.check` and `job.validate`/`plan`/`package`/`clear` for profile, pocket, trace
    and V-carve; the v3 goldens for these methods pass on it ([protocol-v3.md](protocol-v3.md#built-in-phase-5b-rust-engine)
    lists what is still Python: `pair.*`, `settings.*`, `gcode.simulate`, `drill`, the milled-result analysis);
  - `gcodile-component` (SolidCraft in-app plugin targeting `craft:plugin`, planned ADR 0019); a job whose one call
    would pass the fuel ceiling runs as `build` with `check: false` and then `check` (owner decision 2026-12-21);
  - cheaper generators (owner decision 2026-12-21): B2-clear's `build` without the checker took 95.6 G fuel in the
    component, about 4 % under SolidCraft's 100 G ceiling; profile the floor clearing, the medial walk and the writer,
    and cut their cost with the same results byte for byte (the parity tests and goldens), so B2-clear fits in one call
    with headroom. **Done (2026-12-21), target 80 G not reached:** the generators are 78.5 G (-18 %) and B2-clear with
    the checker on 85.6 G (was 111.8 G; 14 % under the ceiling, so it fits in one call), B2-plain 15.3 G (was 32.3 G),
    `star-clear` 40.3 G (was 45.3 G), every answer, G-code byte and finding unchanged. What did it: a correctly rounded
    `hypot` for `wasm32` that costs a tenth of the software one (the checker fell from 16.3 G to 7.0 G), `Rings`
    visiting each segment once, rings built when asked for, the pocket's first offset reused, and the component's
    LTO profile; about 70 % of the generators is still `i_overlay`'s segment tests, which only a change in its
    results could make cheaper ([07-deployment.md](../07-deployment.md#whole-jobs-in-the-component-phase-5a)). The
    two-call route stays the fallback for larger jobs;
  - `gcodile-py`'s second surface `call(method, json)` for external Python hosts (kept for now under OD8);
  - public JS API in `gcodile-wasm` and a browser app engine only if browser hosts are confirmed under OD1.
- **Exit gate (5b)**:
  - protocol v3 conformance goldens pass on `gcodile-engine`, `gcodile-component` and `gcodile-py::call` (OD8);
  - `gcodile-component` passes the adapter review checklist ([adapters.md](adapters.md#review-checklist-for-an-adapter))
    and runs end-to-end inside SolidCraft within its plugin limits.
- **Delivers on its own**: the SolidCraft in-app plugin; a Rust engine binary that needs no Python for profile, pocket
  and V-carve jobs; in-process protocol v3 for Python hosts (and a browser engine if browser hosts are confirmed under
  OD1).
- **Kill criterion** (derived from the exit gates): an operation kind whose pure-Rust version does not pass the hard
  gates (accuracy no worse than Python, the same checker verdicts, the same G-code for the same toolpath, the whole
  job within Q3; not the speed against GEOS, [ADR 0016](../adr/0016-geometry-backend-and-tolerance-policy.md)) after
  one fix round is not offered in WebAssembly builds; `capabilities.ops` does not list it, and the decision is written down.

## Phase 6 (optional): inlay, plates and stacks in Rust (45-70 pd)

Only when a WebAssembly host needs inlays or stacks. Until then those jobs run on the Python engine, and WebAssembly
builds do not list them in `capabilities.ops`. Phases 5 and 6 together are "everything in Rust" for milling.
The workflow, the app, the Python checker and the laser still stay Python (`job.py` is not a priority front end under
OD2). A Rust port of the laser comes later, and only when a host asks for it.

- **Entry gate**: a WebAssembly host that needs inlays or stacks; phase 5 done.
- **Delivers on its own**: inlays, plates and stacks in every host.
- **Kill criterion**: no host asks for it; then it is never started.

## Order and overlap

```mermaid
gantt
  dateFormat X
  axisFormat %s
  title Phases in person-days (ESTIMATE, midpoints, one developer)
  section Rust core first (OD5)
  P0 docs                        :p0, 0, 3s
  P1a Rust prereqs               :p1a, after p0, 11s
  P4 Rust strangler              :p4, after p1a, 30s
  P5a WASM-clean core            :p5a, after p4, 30s
  section Protocol, transports and adapters
  P1b remaining seams            :p1b, after p5a, 14s
  P2 protocol v3 (Python)        :p2, after p1b, 13s
  P5b Rust transports, component :p5b, after p2, 28s
  P3 adapters                    :p3, after p5b, 30s
  section Optional
  P6 inlay, plates, stacks       :p6, after p3, 58s
```

One developer means one track at a time. The chart draws the Rust-first order chosen under OD5
([README.md](README.md#open-decisions)): minimal phase 1 prerequisites (`P1a`, days 3-14) unlock phase 4 (`P4`, days
14-44) and the host-agnostic WebAssembly-clean milling core (`P5a`, days 44-74) directly, without waiting on protocol
v3, host adapters or `craft:plugin` 1.0. Remaining Python seams (`P1b`, days 74-88), protocol v3 on the Python engine
(`P2`, days 88-101), Rust transports and the SolidCraft component (`P5b`, days 101-129, once v3 is frozen and
`craft:plugin` reaches 1.0 or 0.x is accepted) and the host adapters (`P3`, days 129-159) follow; optional `P6` (days
159-217) starts only if a WebAssembly host asks for inlays or stacks. Parallel tracks are possible only with
agent-assisted implementation against written specs, and even then one maintainer reviews every PR, which bounds how
much runs at once.

## Totals

| Path | ESTIMATE |
|---|---:|
| **Rust core track (phases 1a, 4, 5a)** | **58-83 pd** |
| — Phase 1a (minimal Rust prerequisites) | 8-13 pd |
| — Phase 4 (Rust strangler, headless WASM and early component smoke) | 24-36 pd |
| — Phase 5a (WebAssembly-clean milling core) | 26-34 pd |
| **Post-core track (phases 1b, 2, 5b, 3)** | **62-106 pd** |
| — Phase 1b (remaining Python seams) | 10-17 pd |
| — Phase 2 (protocol v3 on the Python engine) | 10-15 pd |
| — Phase 5b (Rust transports, `gcodile-protocol`, SolidCraft component) | 19-36 pd |
| — Phase 3 (adapters: Inkscape, FreeCAD, SolidCraft external; 18-28 pd without SolidCraft external) | 23-38 pd |
| **Optional: Phase 6 (inlay, plates, stacks in Rust)** | **45-70 pd** |
| *Cross-check: Phase 1 total (1a + 1b)* | *18-30 pd* |
| *Cross-check: Phase 5 total (5a + 5b; `gcodile-protocol` booked once, in 5b)* | *45-70 pd* |
| *Cross-check: Python / non-Rust work (phases 1a, 1b, 2, 3)* | *51-83 pd* |
| *Cross-check: Rust work (phases 4, 5a, 5b, 6)* | *114-176 pd* |
| **Everything, phases 1-6, excluding phase 0 (2-4 pd)** | **165-259 pd** |
| For comparison: a big-bang full port | 130-200 pd, with no deliverable until the end and no Python test oracle |

Reconciliation with the original unsplit estimates: `P1a (8-13) + P1b (10-17) = 18-30 pd`; `P5a (26-34) + P5b (19-36)
= 45-70 pd` (with `gcodile-protocol` booked once, in phase 5b, and the 1 pd zero-WASI component smoke moved forward to
phase 4); `P4 (24-36 pd)` reflects `28-46 pd` minus the deferred `5-8 pd` browser check UI (OD1), tighter R1/R2/R3
after phase 1a freezes `heightmap.py`/finding codes/goldens, plus `vcarve.simplify` (`1-2 pd`) and the early component
smoke (`1 pd`). That `-4` to `-10 pd` net change in phase 4 brings total Rust work from `118-186 pd` to `114-176 pd`
and everything (phases 1-6) from `169-269 pd` to `165-259 pd`.

The staged path does not make Rust cheaper. It lets the owner stop after any phase without a half-finished rewrite,
keeps today's Python engine working through the transition, and puts the Python version behind every Rust step as the
oracle (with the PyO3 binding kept for now under OD8; the owner may revisit dropping it later, which would save about
4-6 pd, **ESTIMATE**, at the cost of the direct test oracle and reaching users only once the Rust engine replaces the
Python one). Its price: for a while two implementations of the same kernels must agree (risk K8).

## ADRs per phase

ADRs 0009 (the frame), 0010 and 0012 (phase 1a, built) are accepted. ADRs 0013-0016 are accepted ahead of phase 4,
approved before its code is built; phase 4 itself is not built yet (no `native/` workspace on `main`), and each ADR's
arc42 and hard-to-change changes land with the phase 4 PR named in its Consequences. The others are planned; their
numbers are proposals and may shift when they are written. Each is Proposed in its PR and Accepted on merge
([adr/README.md](../adr/README.md)).

| # | ADR | Phase | Relation |
|---|---|---|---|
| 0009 | [Reusable core with thin host adapters](../adr/0009-reusable-core-with-thin-host-adapters.md) | 0 | accepted; the frame for the rest |
| 0010 | [Plain-data model package and the finding-code registry](../adr/0010-plain-data-model-and-finding-codes.md) | 1a | accepted; built |
| 0011 | Host protocol v3: JSON-RPC over NDJSON, families, versions, `engine.hello` as a superset, the error model, the staging folder | 2 | planned; extends 0002 and 0006 and hard-to-change entry 3 |
| 0012 | [Profiles get a schema version and provenance fields](../adr/0012-profile-schema-and-provenance.md) | 1a | accepted; built; extends 0004 |
| 0013 | [Posts as data](../adr/0013-posts-as-data.md) | 4 | accepted, not built; extends 0004 and 0005; goal entry T7 |
| 0014 | [Rust workspace and optional native wheel](../adr/0014-rust-workspace-and-optional-native-wheel.md): the crate graph, the WebAssembly-clean rule, `cargo deny`, `scripts/check_rust_layers.py`, the CI jobs and when each lands, the Python fallback | 4 | accepted, not built; amends 0003; PyO3 wheel kept for now under OD8; phase 4's entry gate |
| 0015 | [Verifier independence across two languages](../adr/0015-verifier-independence-across-two-languages.md): the parity rule, both checkers per rule | 4 | accepted; built in R2 (`gcodile-verify`'s kernel `check`, parity in `tests/test_verify_parity.py`); extends 0001; goal entry T4, hard-to-change entry 13 |
| 0016 | [Geometry backend and tolerance policy](../adr/0016-geometry-backend-and-tolerance-policy.md): the frozen Python golden baseline, the gates for Rust | 4-5a | accepted; in force since R3's `medial_paths` kernel (boostvoronoi in `gcodile-vcarve`, gate A in `tests/test_native.py`); hard-to-change entries 5 and 12 (goal entry T5) |
| 0017 | Plugin and extension model: data, an entry-point registry, nothing binary | 2 | new |
| 0018 | [Licence: MIT](../adr/0018-licence-mit.md); the GEOS ports in `gcodile-geom` keep LGPL-2.1-only | - | accepted 2026-12-20 |
| 0019 | SolidCraft in-app component | 5b | new; SolidCraft (`tangency-labs/solidcraft`, OD3) in-app confirmed under OD1 |
| 0020 | User data home (D15) | 1b-2 | new |
| 0021 | [Cut direction: the names say what the cutter does](../adr/0021-cut-direction-names.md) | - | accepted 2026-12-29; built |

## Risks

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| K1 | Toolpath drift between GEOS and pure Rust breaks tuned tolerances (hard-to-change entry 5) | likely / high | the tolerance gates; phase 5a's entry tests on GEOS-dependent behaviour; GEOS stays the native reference; a looser limit only by ADR |
| K2 | Rust brings little speed | measured / medium | speed is not the goal; each kernel has a bench gate and a kill criterion |
| K3 | Type cycles make the seam refactors slow | likely / medium | phase 1 goes seam by seam, each its own PR |
| K4 | Adapters copy logic again | likely / medium | the adapter review checklist; the host kit; `library.list` |
| K5 | gcarve or GPL code taints the core | low / high | gcarve only as a black box; the `cargo deny` allow-list; the licence ADR before any port |
| K6 | Packaging: two wheels, a binary, WebAssembly | likely / high for beginners (Q2) | the native wheel is optional; one engine binary per system; the Python fallback keeps `pip install gcodile` working |
| K7 | The user data home (D15) is not designed | certain / medium | planned ADR 0020 before phase 2 offers `settings.*` to new hosts |
| K8 | **The strangler stalls half-way**: two implementations of the same kernels, kept in step forever | medium / high | port per kernel, each with a gate; delete a Python kernel only by ADR after a full release cycle; never start a kernel without its exit test written |
| K9 | **Weaker independence where the Rust checker judges Rust output** (WebAssembly-only hosts; the Python engine once a Rust generator kernel and the Rust verifier are both on) | certain there / medium | separate crates, the `cargo metadata` check with a derived ban on shared crates, the checker cross product in CI against the Python checker, the Python reference verdict on request (`GCODILE_NATIVE_DISABLE`), the checker named on the setup sheet ([ADR 0015](../adr/0015-verifier-independence-across-two-languages.md)) |
| K10 | **SolidCraft's plugin API**: `craft:plugin` is 0.x and may break (identity confirmed as `tangency-labs/solidcraft` under OD3) | medium / medium | phase 5a builds the host-agnostic milling core with zero `craft:plugin` ABI dependency; only phase 5b's `gcodile-component` waits on `craft:plugin` 1.0 or the owner's acceptance of 0.x breaks (and phase 3's external route has no plugin ABI dependency) |
| K11 | **Capacity**: one maintainer, Rust plus Python plus four hosts | likely / high | phases run one after another and deliver alone; phase 5 splits into host-agnostic core (5a) and transports (5b), and phase 6 is optional; agents implement against written specs, and the one maintainer's review bounds how much runs at once |
| K12 | **Protocol lock-in**: once third-party adapters ship, v3 is public | certain / medium | additive-only versions; the schemas in `gcodile/data/`; the golden fixtures as conformance tests for adapter authors |
| K13 | **One random-number hook in WebAssembly builds**: boostvoronoi pulls in getrandom 0.3 (through cpp_map and rand). On `wasm32-unknown-unknown` it needs `getrandom_backend="custom"`, a cfg for the whole build (set once in `native/.cargo/config.toml`), and only one crate in the build may define the hook | likely / medium | every `wasm32` build sets the cfg, core crates included; only leaf WebAssembly binaries (`gcodile-wasm`, `gcodile-component-smoke` and later `gcodile-component`) define the hook, never a core crate; it is a deterministic PRNG, never zeros; the zero-import check on the leaf artefacts catches a missing hook ([ADR 0014](../adr/0014-rust-workspace-and-optional-native-wheel.md)) |

## Hard-to-change entries the goal adds

These are **goal entries**. They do not apply today, and [hard-to-change.md](../hard-to-change.md) does not list
them. Each joins it, with the next free number, in the PR that lands its phase. T7 joined as entry 11 with the R1
dialect files (`grbl.toml`, `gcodile-dialect`), T5 as entry 12 with the first Rust generator kernel (R3,
`medial_paths` in `gcodile-vcarve`), T4 as entry 13 with the Rust checker (`gcodile-verify`'s kernel `check`).
Today's entries in
[hard-to-change.md](../hard-to-change.md) all stay.

| Id | Entry | Applies from | Why it is hard | Touch only with |
|---|---|---|---|---|
| T1 | **Protocol v3 messages and the `engine.hello` keys** | phase 2 | adapters in other repos and hosts read them | a new protocol version; old ones stay readable |
| T2 | **Finding codes** | phase 1a (registry), phase 2 (in the protocol) | adapters and users match on them | additive only; a rename only through an alias table |
| T3 | **Model field names and units** | phase 1a | the schema, both languages and every adapter depend on them | a new document version |
| T4 | **The crate graph's verifier boundary** | phase 4 | it is ADR 0001 in structure | an ADR superseding [ADR 0015](../adr/0015-verifier-independence-across-two-languages.md) |
| T5 | **The tolerance policy** | phase 4 | every golden fixture and bench guard depends on it | an ADR superseding [ADR 0016](../adr/0016-geometry-backend-and-tolerance-policy.md) |
| T6 | **The licence** | MIT since #74 (2026-12-11), [ADR 0018](../adr/0018-licence-mit.md) | everything published under it stays under it | the owner, with every contributor's consent |
| T7 | **Dialect files** | phase 4 (posts as data) | machines in the field run what they produce | a reviewed golden per dialect (byte-identical with arcs off), [ADR 0013](../adr/0013-posts-as-data.md) |
