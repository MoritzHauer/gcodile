# Roadmap: phases 0-6

How gcodile gets from today's Python package to the goal in [README.md](README.md). Each phase has an entry gate,
the work, an exit gate, what it delivers on its own, and a kill criterion where one applies. No phase starts before
the one before it passes its exit gate, except where marked.

All estimates are **ESTIMATE**: person-days (pd) for one developer who knows the code. They are planning numbers,
not measurements. One developer means the phases run one after another; see [Order and overlap](#order-and-overlap).

## Overview

| # | Phase | ESTIMATE | What the owner gets even if the next phase never comes |
|---|---|---:|---|
| 0 | Write down today and the goal | 2-4 pd | current-state docs that match the code; these goal docs; ADR 0009 |
| 1 | Python seams and contract freezing | 18-30 pd | a clean model package, a checker that loads light, written schemas for every contract, golden fixtures |
| 2 | Protocol v3 on the Python engine | 10-15 pd | one protocol for all hosts, cancel, findings tied to host objects, output folders that never hold half-written files |
| 3 | Adapters on v3: Inkscape migration, FreeCAD, SolidCraft external | 23-38 pd | gcodile in three hosts; FreeCAD users can check their CAM files; SolidCraft parts get gcodile's V-carve |
| 4 | Rust strangler behind the same protocol and Python API | 28-46 pd | the first Rust in the repo: G-code dialect, checker kernels, the medial walk; a WebAssembly checker for the browser and CNCjs |
| 5 | WebAssembly-clean Rust core (profile, pocket, drill, V-carve) | 45-70 pd | the SolidCraft in-app plugin and a browser engine without a server |
| 6 | (optional) inlay, plates and stacks in Rust | 45-70 pd | everything in every host |

## Phase 0: write down today and the goal (2-4 pd)

- **Delivers**: the current-state architecture docs brought in line with the code; ADRs 0006-0008 accepted; these goal
  docs and ADR 0009.
- **Exit gate**: the docs PRs merged on the owner's word.
- **Kill criterion**: none; the docs are worth having whatever comes next.

## Phase 1: Python seams and contract freezing (18-30 pd)

- **Entry gate**: phase 0's docs merged, so every refactor is checked against written rules.
- **Work, the seams** (each its own PR):

  | Seam | Change | Ends |
  |---|---|---|
  | S1 | split `job` into the `Job` model and `build_job`. The model does no I/O: `Job.__post_init__` loads the machine and the tool library today (`gcodile/job.py:30-31, 39-43`), which moves to the build services. `Built` keeps its simulated stock (`Built.milled`, `job.py:17, 61-66`) and stays in the build services, or splits off a plain `MilledSummary` for the model. The manual-spindle rpm check (`job.py:141-144`, the only rpm check when `spindle_control` is manual) moves with the build and keeps its test | the model and the build in one module |
  | S2 | move the layer-stack model types (`Layer`, `Piece`, …) out of `stack` | D16 |
  | S3 | move the V-bit model out of `inlay_model` | a generator module holding model types |
  | S4 | move the SVG reader from `laser/` to a formats module | the general reader living in the laser package |
  | S5 | split `sim` into heightmap (verifier side) and render (preview side) | the heightmap and the renderer in one module (matplotlib already loads lazily, through `gcodile/mpl.py`) |
  | S6 | clean up `check`: no re-exports, helpers that are not checks moved out | modules importing `Finding` from the checker |
  | S7 | `milled` gets the design as data | D3, the `independence` ignores |
  | S8 | `inlay_fit` gets its constants from the model | D13 |
  | S9 | a public `medial` API | D4's private imports of `medial` |
  | S10 | break the `plate` / `plate_layers` cycle | the `acyclic` ignore (D4) |
  | S11 | break the `project` / `viewer` type cycle: `ProjectBuild` moves to the model, or the viewer takes plain data | `project.py:77` importing the viewer while `viewer.py:33` imports `ProjectBuild` for its types |
  | S12 | split stack and laser: `stack` builds laser layers through `laser.build` (`stack.py:646`), which imports `plan` (`laser/build.py:26`), which imports `Stack` for its types (`plan.py:28`). The stack types come from the model (S2), and laser layers are built by a service both call | the `stack` / `laser.build` / `plan` cycle |

- **Work, besides the seams**:
  - a new `gcodile/model/` package with the plain-data types (`Stock`, `Machine`, `Tool`, `Region`, `PathSet`,
    `Operation`, `Job`, `Toolpath`, `Finding`, `Artefact`, `Result`, the stack types) and their JSON Schema;
  - the `layers` contract lists every module of the build, including the ones in no layer today;
  - the `independence` contract loses its ignores.
- **Contracts frozen**:
  - JSON Schemas for the result, the progress line, `pair.json` and the settings answer;
  - `schema = 1` in the profiles, and VERIFY / ESTIMATE / owned as structured provenance fields instead of TOML
    comments (`gcodile/settings.py:59-69` reads them from comments today; a Rust TOML reader drops comments). A test
    keeps comments and fields in agreement during the change;
  - the finding-code registry;
  - a version in `project.json`;
  - the golden fixtures, recorded from the Python engine.
- **Exit gate**:
  - all import-linter contracts kept, with no ignores for D3, D4 or D16;
  - the 744 tests and the bench green;
  - `import gcodile.check` loads none of shapely, PIL, contourpy or matplotlib (a test asserts it). Today it loads
    PIL and contourpy through `gcodile/__init__.py` → `job` → `milled` (`milled.py:21, 24`); matplotlib is not
    loaded eagerly, and a second test asserts that the heightmap module's syntax tree imports no matplotlib;
  - goldens committed.
- **Delivers on its own**: a codebase where the next feature is cheaper; a checker that starts fast on other
  software's files; written contracts any host or a later Rust port can rely on.
- **Kill criterion**: none. Each seam is worth it alone.

## Phase 2: protocol v3 on the Python engine (10-15 pd)

- **Entry gate**: phase 1's model and schemas exist.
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

## Phase 3: adapters on v3 (23-38 pd)

- **Entry gate**: phase 2's exit gate. To publish anything outside the repo: the owner's licence answer (OD6), the
  engine distribution for beginners (OD7), and the open questions on release scope, name and maintenance
  ([README.md](README.md#open-decisions)).
- **Work** ([adapters.md](adapters.md)):
  - Inkscape on v3 (5-8 pd);
  - FreeCAD slices F1 and F2 (13-20 pd), F3 later; this rests on OD4;
  - SolidCraft external route (5-10 pd); this rests on OD3.

  One developer builds them one after another; the order follows the owner's priorities.
- **Exit gate**:
  - each adapter passes the review checklist in [adapters.md](adapters.md);
  - each has a headless round-trip test like B6;
  - FreeCAD F1 checks a file posted by FreeCAD CAM on the Shapeoko profile.
- **Delivers on its own**: gcodile in three hosts, with the same findings and files in each.
- **Kill criterion**: per adapter. An adapter whose host blocks the contract (for example, SolidCraft's geometry
  exports cannot give 2D profiles) is dropped or deferred on its own; the others go on.

## Phase 4: Rust strangler (28-46 pd; before or after phases 2-3, see OD5)

- **Entry gate**:
  - phase 1's model and goldens exist;
  - planned ADR 0014 (Rust workspace and optional native wheel) accepted; it amends ADR 0003, which allows native code
    only through maintained third-party wheels;
  - the owner's licence answer (OD6) before the first crate or wheel is published. Building in the repo does not need
    it.
- **Work, in this order**:
  1. **R1, workspace and dialect (8-13 pd)**: a `native/` cargo workspace; CI with `cargo test`, the `wasm32` build of
     every core crate, `cargo deny` with a licence allow-list, and the `cargo metadata` layer check; `gcodile-model`;
     `gcodile-dialect` (dialect data and the parser, no writer); `gcodile-post` (toolpath to G-code text, posts as
     data); `gcodile-py`; an optional native wheel (maturin, abi3). The Python package uses it when present and falls
     back otherwise. The dialect keeps today's two readings: the strict allow-list for gcodile's own files
     (`STRICT_G`, `STRICT_M`, `gcodile/gcode.py:41-42`) and the lenient one for other software's files, which accepts
     more G-words and records any M-word (`gcode.py:110, 126`). The post keeps the precision per operation (3
     decimals by default, `post.py:19`; 5 for the inlay pair, `inlay.py:72`) and the air frame (`post.py:40-80`).
  2. **R2, verifier kernels (10-15 pd, plus 5-8 pd for the WebAssembly build and the browser check page, budgeted
     separately)**: checker, sweep and heightmap in `gcodile-verify`; parity with the Python checker on all goldens;
     B7 (10.5 s, 7.2 s of it check, 6.6 s engagement) is the bench target; `gcodile-wasm` in its checker-only build,
     and the browser check page.
  3. **R3, the medial walk (5-10 pd)**: `_refine`, `_parabola` and the walk in Rust behind `medial`'s public API (S9).
     The walk also tests its look-ahead points against the region (`shapely.contains_xy(region, look[:, 0],
     look[:, 1])`, `gcodile/medial.py:181`) and raises `InputError` when the axis is not clear (`:182-184`), so the
     Rust walk's signature takes the region and gets a point-in-polygon test of its own. Voronoi stays pyvoronoi in the
     Python engine, with boostvoronoi in Rust where the walk needs it in one piece. B2 is the bench target.

  The kernel candidates, ranked by their measured time (`bench/baseline.json` at `f7f32a3`, B2-clear 13.6 s wall,
  B2-plain 11.1 s, B3 34.5 s, B7 10.5 s):

  | Kernel | Measured | Where it goes |
  |---|---|---|
  | `sweep.engagement` (the engagement check) | 4.6-6.6 s: B2-clear 4.61 s, B2-plain 5.81 s, B3 3.04 s (2 calls), B7 6.61 s | R2 |
  | `inlay_fit.verify_pair` (the pair check) | 19.0 s of B3's 34.5 s | `gcodile-verify`; ported with the inlay in phase 6 unless the bench and the owner move it earlier (not budgeted in phase 4) |
  | `vcarve.simplify` (an iterative Douglas-Peucker, `gcodile/vcarve.py:56-90`) | 0.95-2.86 s: B2-clear 0.99 s, B2-plain 0.95 s, B3 2.86 s (7 calls) | a small kernel next to R3 (not budgeted in phase 4) |
  | `medial.medial_paths` (the medial walk) | 1.14 s in B2-clear, 1.15 s in B2-plain, 0.11 s in B3. The 3.86 s measured earlier was an unsimplified worst case | R3 |
  | `sim.simulate_files` (the carving) | 0.085 s in B2-clear: already vectorized in numpy | a Rust heightmap only for WebAssembly hosts (R2) |
- **Exit gate per kernel**: the gates in [geometry-and-tolerances.md](geometry-and-tolerances.md); the Python fallback
  still green in CI (one job without the wheel); the baseline re-measured.
- **Delivers on its own**: Rust in the repo on a structure that grows into the goal; a faster checker and V-carve where
  the bench shows it; the first WebAssembly host (the browser check page; CNCjs follows).
- **Kill criterion**: a kernel that fails its gates after one fix round stays Python, and the decision is written
  down. The engagement check carries the largest measured time in R2; the medial walk is about 1.1 s of a B2 build.
- Under OD1 "yes" the phase 4 crates are kept WebAssembly-clean from the start; under "no" this is where the Rust work
  ends. Under OD2 "no" `gcodile-py` and the Python fallback change.

## Phase 5: WebAssembly-clean core (45-70 pd)

- **Entry gate**:
  - the owner answered OD1 "yes";
  - a concrete host is ready: SolidCraft's `craft:plugin` at 1.0 (or its 0.x accepted), or the owner wants the
    browser app without a server;
  - phase 4's R1, R2 and R3 done;
  - a spike of raygeo's Rust API (1-2 pd): `plan_clearing`, `plan_profile` and a configurable arc tolerance, against
    geo / i_overlay, which stays the default ([geometry-and-tolerances.md](geometry-and-tolerances.md#backend-policy));
  - a zero-WASI component smoke test (1 pd): a component built with wit-bindgen and checked with wasm-tools that
    runs B2 and reports its memory and fuel;
  - entry tests written against the Python engine for the places where the Python result depends on GEOS's own
    behaviour: the round caps of the V-carve offsets (`QUAD = 64`, `gcodile/vcarve.py:36`; `REACH_QUAD = 16` at
    `:44`), the 0.1 µm mitre seam that closes hairline gaps (`gcodile/ops.py:160`), and the 12 `buffer(0)` repairs
    in `gcodile/`;
  - the spike and the smoke test count inside this phase's estimate.
- **Work**:
  - `gcodile-geom` on geo / i_overlay and boostvoronoi;
  - `gcodile-ops` (profile, pocket, drill, engrave, tabs);
  - `gcodile-vcarve` (the full V-carve with levels and floor clearing);
  - `gcodile-plan` (order, minutes, setup-sheet data, preview data);
  - `gcodile-protocol`, `gcodile-engine` (a Rust binary), `gcodile-component`, `gcodile-wasm` (full);
  - the browser app's engine, or the SolidCraft in-app plugin;
  - the tolerance gates re-run on the pure-Rust backend.
- **Exit gate**:
  - the tolerance gates on every golden case that uses profile, pocket, drill or V-carve;
  - whole-job times within Q3 in the WebAssembly build;
  - V-carve peak memory within SolidCraft's default limits, or a documented setting.
- **Delivers on its own**: SolidCraft in-app; a browser engine; a Rust engine binary that needs no Python for profile
  and V-carve jobs.
- **Kill criterion** (derived from the exit gate): an operation kind whose pure-Rust version does not pass the hard
  gates (accuracy no worse than Python, the same checker verdicts) after one fix round is not offered in WebAssembly
  builds; `capabilities.ops` does not list it, and the decision is written down.

## Phase 6 (optional): inlay, plates and stacks in Rust (45-70 pd)

Only when a WebAssembly host needs inlays or stacks. Until then those jobs run on the Python engine, and WebAssembly
builds do not list them in `capabilities.ops`. Phases 5 and 6 together are "everything in Rust" for milling.
`job.py`, the workflow, the app, the Python checker and the laser still stay Python. A Rust port of the laser comes
later, and only when a host asks for it.

- **Entry gate**: a WebAssembly host that needs inlays or stacks; phase 5 done.
- **Delivers on its own**: inlays, plates and stacks in every host.
- **Kill criterion**: no host asks for it; then it is never started.

## Order and overlap

```mermaid
gantt
  dateFormat X
  axisFormat %s
  title Phases in person-days (ESTIMATE, midpoints, one developer)
  section Python
  P0 docs                 :p0, 0, 3s
  P1 seams and contracts  :p1, after p0, 24s
  P2 protocol v3          :p2, after p1, 13s
  P3 adapters             :p3, after p2, 30s
  section Rust
  P4 R1 workspace, dialect  :r1, after p3, 10s
  P4 R2 verifier, wasm page :r2, after r1, 19s
  P4 R3 medial walk         :r3, after r2, 8s
  P5 wasm-clean core        :p5, after r3, 58s
  P6 inlay, plates, stacks  :p6, after p5, 58s
```

One developer means one track at a time. The chart draws one of the two orders that open decision OD5 chooses
between: the adapters first, so phase 4 starts at about day 70. In the other order, Rust R1-R3 come right after
phase 1 (about day 27) and phases 2-3 follow at about day 64. Phase 4 needs only phase 1's model and goldens, so either
order works. Parallel tracks are possible only with agent-assisted implementation against written specs, and even
then one maintainer reviews every PR, which bounds how much runs at once.

## Totals

| Path | ESTIMATE |
|---|---:|
| Phases 1-3 (no Rust) | 51-83 pd |
| Phase 4 (Rust kernels, a WebAssembly checker) | 28-46 pd |
| Phase 5 (WebAssembly-clean core) | 45-70 pd |
| Phase 6 (inlay, plates, stacks) | 45-70 pd |
| **Rust work, phases 4-6** | **118-186 pd** |
| Everything, phases 1-6, excluding phase 0 (2-4 pd) | 169-269 pd |
| For comparison: a big-bang full port | 130-200 pd, and it loses `job.py` |

The staged path does not make Rust cheaper. It keeps `job.py` and the Python API, lets the owner stop after any phase
without a half-finished rewrite, and puts the Python version behind every Rust step as the oracle. Its price: for a
while two implementations of the same kernels must agree (risk K8). Phases 1-3 are worth doing even if no Rust is ever
written.

## ADRs per phase

ADR 0009 (the frame) is written now. The others are planned; the numbers are proposals and may shift when they are
written. Each is Proposed in its PR and Accepted on merge ([adr/README.md](../adr/README.md)).

| # | ADR | Phase | Relation |
|---|---|---|---|
| 0009 | [Reusable core with thin host adapters](../adr/0009-reusable-core-with-thin-host-adapters.md) | 0 | written; the frame for the rest |
| 0010 | Plain-data model package and the finding-code registry | 1 | new |
| 0011 | Host protocol v3: JSON-RPC over NDJSON, families, versions, `engine.hello` as a superset, the error model, the staging folder | 2 | extends 0002 and 0006 and hard-to-change entry 3 |
| 0012 | Profiles get a schema version and provenance fields | 1 | extends 0004 |
| 0013 | Posts as data | 1-4 | new |
| 0014 | Rust workspace and optional native wheel: the crate graph, the WebAssembly-clean rule, `cargo deny`, the Python fallback | 4 | amends 0003 |
| 0015 | Verifier independence across two languages: the parity rule, both checkers per rule | 4 | extends 0001 |
| 0016 | Geometry backend and tolerance policy | 4 | new; hard-to-change entry 5 |
| 0017 | Plugin and extension model: data, an entry-point registry, nothing binary | 2 | new |
| 0018 | Licence | when the owner answers OD6 | new |
| 0019 | SolidCraft in-app component | 5 | new; rests on OD1 and OD3 |
| 0020 | User data home (D15) | 1-2 | new |

## Risks

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| K1 | Toolpath drift between GEOS and pure Rust breaks tuned tolerances (hard-to-change entry 5) | likely / high | the tolerance gates; phase 5's entry tests on GEOS-dependent behaviour; GEOS stays the native reference; a looser limit only by ADR |
| K2 | Rust brings little speed | measured / medium | speed is not the goal; each kernel has a bench gate and a kill criterion |
| K3 | Type cycles make the seam refactors slow | likely / medium | phase 1 goes seam by seam, each its own PR |
| K4 | Adapters copy logic again | likely / medium | the adapter review checklist; the host kit; `library.list` |
| K5 | gcarve or GPL code taints the core | low / high | gcarve only as a black box; the `cargo deny` allow-list; the licence ADR before any port |
| K6 | Packaging: two wheels, a binary, WebAssembly | likely / high for beginners (Q2) | the native wheel is optional; one engine binary per system; the Python fallback keeps `pip install gcodile` working |
| K7 | The user data home (D15) is not designed | certain / medium | planned ADR 0020 before phase 2 offers `settings.*` to new hosts |
| K8 | **The strangler stalls half-way**: two implementations of the same kernels, kept in step forever | medium / high | port per kernel, each with a gate; delete a Python kernel only by ADR after a full release cycle; never start a kernel without its exit test written |
| K9 | **Weaker independence in WebAssembly-only hosts** (Rust checker on Rust output) | certain there / medium | separate crates, the `cargo metadata` check, differential CI against the Python checker |
| K10 | **SolidCraft's identity or API**: the identity is not certain (OD3); `craft:plugin` is 0.x and may break | medium / medium | the external route first, with no ABI dependency; phase 5 gated on 1.0 or the owner's acceptance |
| K11 | **Capacity**: one maintainer, Rust plus Python plus four hosts | likely / high | phases run one after another and deliver alone; phases 5-6 are optional; agents implement against written specs, and the one maintainer's review bounds how much runs at once |
| K12 | **Protocol lock-in**: once third-party adapters ship, v3 is public | certain / medium | additive-only versions; the schemas in `gcodile/data/`; the golden fixtures as conformance tests for adapter authors |
| K13 | **One random-number hook in WebAssembly builds**: boostvoronoi pulls in getrandom 0.3 (through cpp_map and rand). On `wasm32-unknown-unknown` it needs `getrandom_backend="custom"`, a global RUSTFLAGS setting, and only one crate in the build may define the hook | likely / medium | `gcodile-wasm` alone defines the hook; it is a deterministic PRNG, never zeros; the `wasm32` CI build checks it |

## Hard-to-change entries the goal adds

These are **goal entries**. They do not apply today, and [hard-to-change.md](../hard-to-change.md) does not list
them. Each joins it, with the next free number, in the PR that lands its phase. Today's entries in
[hard-to-change.md](../hard-to-change.md) all stay.

| Id | Entry | Applies from | Why it is hard | Touch only with |
|---|---|---|---|---|
| T1 | **Protocol v3 messages and the `engine.hello` keys** | phase 2 | adapters in other repos and hosts read them | a new protocol version; old ones stay readable |
| T2 | **Finding codes** | phase 1 (registry), phase 2 (in the protocol) | adapters and users match on them | additive only; a rename only through an alias table |
| T3 | **Model field names and units** | phase 1 | the schema, both languages and every adapter depend on them | a new document version |
| T4 | **The crate graph's verifier boundary** | phase 4 | it is ADR 0001 in structure | an ADR superseding planned ADR 0015 |
| T5 | **The tolerance policy** | phase 4 | every golden fixture and bench guard depends on it | an ADR superseding planned ADR 0016 |
| T6 | **The licence** | when the owner answers OD6 | everything published under it stays under it | the owner, with every contributor's consent |
| T7 | **Dialect files** | phase 1-4 (posts as data) | machines in the field run what they produce | a byte-identical golden per dialect |
