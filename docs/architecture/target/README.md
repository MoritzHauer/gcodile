# The goal: one reusable core, thin host adapters, a staged path to Rust

This folder describes where gcodile's architecture is going, not what it is. The current state is in the numbered
sections one folder up ([../README.md](../README.md)). Nothing here is built yet. The frame is
[ADR 0009](../adr/0009-reusable-core-with-thin-host-adapters.md) (Accepted).

| File | Content |
|---|---|
| README.md (this file) | The goal and why, the principles, the four layers, context and crate graph, what stays Python, the open decisions |
| [protocol-v3.md](protocol-v3.md) | The host protocol: messages, versions, capabilities, progress and cancel, results, errors, transports |
| [adapters.md](adapters.md) | The plugin and extension model, the adapter contract and checklist, Inkscape, FreeCAD, SolidCraft, the next hosts |
| [geometry-and-tolerances.md](geometry-and-tolerances.md) | Measured backend numbers, the backend policy, the tolerance gates, the test oracles |
| [roadmap.md](roadmap.md) | Phases 0-6 with gates and **ESTIMATE**s, the planned ADRs, risks K1-K13, the hard-to-change entries the goal adds |

## What the goal is

One core holds gcodile's CNC and G-code features: the plain data model, geometry, operations, posts and the
independent verifier. Every host reuses it. Inkscape, FreeCAD, SolidCraft and later applications reach it through
thin adapters that speak one versioned protocol. The core grows from today's Python package into a Rust workspace,
kernel by kernel, with the Python version as the oracle for each step.

## Why: reach, not speed

Speed alone does not justify Rust. The measurements say so:

| Measurement | Number | Source |
|---|---|---|
| B2-clear (V-carved "GCODE" with floor clearing), before the algorithm fixes | 57 s | the architecture review of 2026-11-22 |
| B2-clear after them, no native code added | 13.6 s (wall, workers 1) | `bench/baseline.json` at `14f4e6a`, `python -m bench.run --repeat 3` |
| Pocket offset loop on the B2 text, GEOS against pure Rust (geo / i_overlay) | 0.006 s against 0.076 s: Rust 13x **slower** | Rust spike, see [geometry-and-tolerances.md](geometry-and-tolerances.md) |
| Buffers plus union (the V-carve reach step) | 1.015 s against 0.307 s: Rust 3.3x faster, about 1 s of a 13.6 s build | the same spike |
| Medial walk (`_refine`, `_parabola` in `gcodile/medial.py:62-108`) | 3.86 s was an unsimplified worst case; 1.14 s in B2-clear | the same spike; `bench/baseline.json` at `f7f32a3` |
| The largest Python stages in the bench | the engagement check (`sweep.engagement`) 4.6-6.6 s in B2 and B7; the inlay pair check (`inlay_fit.verify_pair`) 19.0 s of B3's 34.5 s; `vcarve.simplify` 0.95-2.86 s | `bench/baseline.json` at `f7f32a3` |

The algorithm fixes gave about 4x. A Rust port gives a few kernels a real gain (first the engagement check and the
pair check, then `vcarve.simplify` and the medial walk; [roadmap.md](roadmap.md) ranks them) and loses on others.

Reach does justify a Rust core:
- A SolidCraft plugin can only be a WebAssembly component. A browser page or a CNCjs widget can only run
  WebAssembly or JavaScript.
- Today's core cannot build for WebAssembly: its geometry is GEOS (shapely), Boost (pyvoronoi) and numpy.
- A pure-Rust core can. A 683 KB test module (geo offset and union, boostvoronoi, JSON) had zero imports, ran in
  Node, and matched shapely to 0.004 % in area.

So the goal is a framework that every host can embed: a WebAssembly-clean Rust core grown behind Python's plain-data
model and golden oracles, followed by one host protocol and thin host adapters. Each stage pays off even if the next
one never comes ([roadmap.md](roadmap.md)).

## Principles

| # | Principle | Where it comes from |
|---|---|---|
| P1 | **One core, many hosts.** The core does not know which host calls it. | CLAUDE.md "keep the core machine-agnostic", extended to hosts |
| P2 | **Plain data at every boundary.** What crosses a boundary is serializable data with a schema, not a class with behaviour. | job.json v1/v2 already works this way (`gcodile/data/job.schema.json`) |
| P3 | **The verifier is independent of the generators**, in both languages, and tested against them. | [ADR 0001](../adr/0001-checker-independent-of-generators.md); the import-linter contract `independence` (`pyproject.toml:43-53`) |
| P4 | **Machines and posts are data.** A new machine or controller dialect is a TOML file, not code. | CLAUDE.md; [ADR 0004](../adr/0004-data-ships-as-package-data.md) |
| P5 | **Core crates are WebAssembly-clean.** No C dependencies, no files, threads, clock or processes in the core. The engine layer does I/O and hands the core data. | SolidCraft plugins run without WASI; browsers have no files |
| P6 | **Python stays the oracle (and the engine bridge while Rust grows).** The Python implementation is the reference until a Rust kernel passes its gate. `job.py` is not a priority front end (OD2), so the build makes no promise that the `job.py` Python API stays stable; the workflow, the app, the CLI and today's Python engine stay Python until Rust replaces them (PyO3 binding kept for now under OD8; may be revisited later). | [ADR 0009](../adr/0009-reusable-core-with-thin-host-adapters.md), [OD2](#open-decisions), [OD8](#open-decisions) |
| P7 | **Adapters stay thin.** No CAM logic, no copied rules, no hard-coded library in an adapter. | today's extension copies the output names (`inkscape/gcodile_common.py:399-410`) and hard-codes cutter ids (`inkscape/gcodile_make.inx:8-16`) |
| P8 | **Versions are integers and additive.** Readers say which versions they read. A change that is not additive is a new version, and old versions stay readable. | [ADR 0006](../adr/0006-job-json-v2-handshake-and-progress.md) |

## The four layers

| Layer | Holds | Today | In the goal |
|---|---|---|---|
| 1 Core | plain data model, geometry, operations, posts as data, the verifier | the `gcodile` package | a Rust cargo workspace whose core crates do no I/O and build for `wasm32` |
| 2 Engine | **gcodile protocol v3** and its transports | `gcodile package`, `gcodile engine`, `gcodile settings` | one JSON protocol over stdio (one-shot and session), a WebAssembly component, WebAssembly with a JS API, and a PyO3 binding (kept for now as the Python engine bridge and test oracle under OD8; may be revisited later) |
| 3 Python front ends | `job.py` with `param()`/`named()`, the workflow, the app, the CLI, picture tracing | the same | workflow, app, CLI and picture tracing stay Python, calling Rust kernels through PyO3 (kept for now under OD8) or protocol v3; `job.py` is not a priority front end and its Python API has no stability promise (OD2) |
| 4 Adapters | one per host: collect geometry and intent, call the engine, show findings, place files | `inkscape/` | Inkscape, FreeCAD, SolidCraft, later hosts; no CAM logic in any of them |

Imports only go downwards: adapters to the engine, the engine to the build services, the services to the core. The
build services (build a job, package its files, write the setup sheet) sit in layer 2 under the protocol: in Python
they are `build_job` and the packaging code; in Rust they are `gcodile-plan` (pure data) plus the file writing in
`gcodile-engine`. Inside the core, the verifier imports only the model and the dialect's parser and allow-lists, never
the post, the generators or the geometry that makes toolpaths.

## Target context

```mermaid
flowchart LR
  owner([Maker])
  subgraph hosts[Host applications]
    ink[Inkscape]
    fc[FreeCAD]
    sc[SolidCraft]
    web[Browser / CNCjs]
    py["Workflow app, CLI<br/>(job.py not a priority, OD2)"]
    later[Blender, Rayforge, MeerK40t, file pipelines]
  end
  core[[gcodile core<br/>model, geometry, ops, posts, verifier]]
  data[(Profiles and libraries)]
  mach[(CNC router / laser<br/>via a G-code sender)]
  owner --> hosts
  ink -- protocol v3, stdio --> core
  fc -- protocol v3, stdio --> core
  sc -- external: stdio<br/>in-app: WASM component --> core
  web -- WASM + JS --> core
  py -- "Python engine, PyO3 (OD8)" --> core
  later -- "stdio, files or PyO3 (OD8)" --> core
  data --> core
  core -- .nc, previews, SETUP.md, findings --> hosts
  hosts -- .nc --> mach
```

## Crate graph

The goal's Rust workspace. Arrows are dependencies. Pink crates are the only ones that may do I/O, threads or host
calls; everything below them builds for `wasm32-unknown-unknown`.

```mermaid
flowchart BT
  model[gcodile-model<br/>plain data + JSON Schema]
  geom[gcodile-geom<br/>offset, boolean, medial graph]
  dialect[gcodile-dialect<br/>dialect data, parser, allow-lists]
  post[gcodile-post<br/>toolpath to G-code text]
  verify[gcodile-verify<br/>checker, sweep, heightmap,<br/>milled review, inlay_fit]
  formats[gcodile-formats<br/>SVG and DXF to model data]
  render[gcodile-render<br/>previews with tiny-skia]
  ops[gcodile-ops<br/>profile, pocket, drill, engrave, tabs]
  vcarve[gcodile-vcarve<br/>medial walk, levels]
  inlay[gcodile-inlay<br/>phase 6]
  plan[gcodile-plan<br/>order, minutes, setup and preview data]
  proto[gcodile-protocol<br/>v3 messages, dispatch, cancel token]
  eng[gcodile-engine<br/>binary: stdio, files, threads]
  comp[gcodile-component<br/>SolidCraft plugin]
  wasm[gcodile-wasm<br/>JS API]
  pyb["gcodile-py<br/>PyO3 wheel (OD8)"]
  geom --> model
  dialect --> model
  post --> model
  post --> dialect
  verify --> model
  verify --> dialect
  formats --> model
  render --> model
  ops --> geom
  ops --> model
  vcarve --> geom
  vcarve --> ops
  inlay --> vcarve
  plan --> ops
  plan --> vcarve
  plan -- "phase 6 feature" --> inlay
  plan --> post
  proto --> plan
  proto --> verify
  proto --> formats
  proto --> render
  eng --> proto
  comp --> proto
  wasm -- "full JS API, phase 5b (if OD1 browser)" --> proto
  wasm -- "headless smoke, phase 4" --> verify
  pyb -- "phase 4: kernel functions" --> verify
  pyb -- "phase 4: kernel functions" --> vcarve
  pyb -- "phase 4" --> dialect
  pyb -- "phase 5b: call(method, json)" --> proto
  classDef io fill:#fde,stroke:#a36;
  class eng,comp,wasm,pyb io;
```

Rules for the graph, enforced in CI from the first Rust commit:
- **`gcodile-verify` depends only on `gcodile-model` and `gcodile-dialect`.** A check on `cargo metadata` fails the
  build if any path leads from `verify` to `post` or to a generator (`geom`, `ops`, `vcarve`, `inlay`, `plan`). It is
  the Rust twin of the `independence` contract. The pair check (`inlay_fit`) is a verifier and lives here, not in
  `gcodile-inlay`.
- Every core crate builds for `wasm32-unknown-unknown`.
- `rayon` only behind a `parallel` feature, which the engine binary and the PyO3 crate (OD8) turn on.
- No third-party type in a core crate's public API. `geo::Polygon` stays inside `gcodile-geom`; the model has its
  own `Region`. A geometry library can then be swapped without touching the rest.
- `gcodile-formats` turns SVG and DXF bytes into model data and does no I/O itself. `gcodile-render` draws previews
  from preview data with tiny-skia, for hosts without Python; the Python engine keeps matplotlib.
- The PyO3 crate (kept for now as the Python engine bridge and direct test oracle under OD8; may be revisited later)
  has two surfaces. From phase 4 it offers direct kernel functions (the checker kernels, the medial walk and
  `vcarve.simplify`) that today's Python engine (and so the Inkscape extension) and the existing Python test suite
  call in place of the Python versions. From phase 5b it adds `call(method, json)`, protocol v3 in-process for
  external Python hosts such as Rayforge or Blender.

The graph grows from the bottom: `model`, `dialect`, `post`, `verify` and `py` (OD8) first (phase 4 R1-R2), then
the medial walk and `simplify` in `vcarve` (R3), with a headless `wasm` smoke build and an early zero-WASI component
smoke check at the end of phase 4; then the host-agnostic WebAssembly-clean milling core (`geom`, `ops`, full `vcarve`,
`plan`) in phase 5a; then the protocol and transport crates (`formats`, `render`, `protocol`, `engine`, `component`,
PyO3 `call(method, json)` (OD8) and, if browser hosts are confirmed under OD1, the public JS `wasm` API) in phase 5b
after protocol v3 freezes in phase 2; `inlay` in phase 6 ([roadmap.md](roadmap.md)).

## What stays Python

| Part | Why | In the goal |
|---|---|---|
| `job.py` SDK: `Job`, `param()`, `named()`, shapes, text, motifs | Exists today ([hard-to-change.md](../hard-to-change.md) entry 2), but is not a priority front end (OD2) | No stability promise for the `job.py` Python API. While today's Python engine remains in place, it keeps using the Python implementation (or PyO3 kernels, kept for now under OD8) on a best-effort basis |
| Workflow (`gcodile/workflow/`), app, CLI | Glue and UI, no hot loops | Unchanged; they call services |
| Picture tracing (`trace`, `raster`, contourpy) | numpy-heavy; only the workflow uses it | Python |
| **The Python checker** | The independent oracle (ADR 0001); it judges files from any software | Kept, and run in CI over every golden fixture, even after a Rust checker exists |
| The Python generators | The reference every Rust kernel is measured against | Kept until a Rust kernel passes its gate; removed per kernel only by an ADR, never in bulk |
| Previews with matplotlib | Pixels are not a contract | Python renders from preview *data*; Rust renders (`gcodile-render`, tiny-skia) only for hosts without Python |
| Text to outlines (matplotlib `TextPath`) | Hosts send outlines already; only `job.py` turns text into outlines | Python; no font shaping in the Rust core |
| Laser (`gcodile/laser/`) | Small; no WebAssembly host asks for it | Python through phase 5 and phase 6, and the Python engine serves the protocol's laser methods. A Rust port may come later, only when a host asks for it |

## Open decisions

These belong to the owner. OD2, OD3, OD5, OD6, OD8 and OD9 are answered and OD1 is partially answered; the remaining rows (OD4
and OD7) are still open and proceed on the default named in each row until the owner answers. Every part of these
docs that depends on one points here by its id.

| Id | Question | Status | What depends on it |
|---|---|---|---|
| OD1 | Are the SolidCraft in-app plugin and browser hosts in scope? | **Partially answered: SolidCraft in-app plugin is in scope (yes); browser hosts remain open.** | Every phase 4 and phase 5a core crate is built WebAssembly-clean (`wasm32-unknown-unknown`, zero WASI) from the start, targeting SolidCraft. Phase 5 splits into phase 5a (the host-agnostic milling core, built before `craft:plugin` reaches 1.0) and phase 5b (the SolidCraft `gcodile-component` and other Rust transports, after protocol v3 and gated on `craft:plugin` 1.0 or acceptance of 0.x breaks). Browser UI hosts (the checker-only browser page, CNCjs/gSender widget, full browser app) are deferred until confirmed; headless `gcodile-wasm` smoke tests still enforce WebAssembly cleanliness in CI. Phase 6 stays optional. |
| OD2 | Does `job.py` stay a first-class project format? | **Answered: no priority.** `job.py` projects are not a priority front end; the build makes no promise that the `job.py` Python API stays stable. | [ADR 0009](../adr/0009-reusable-core-with-thin-host-adapters.md), Principle P6 and "What stays Python". The PyO3 binding is kept for now as the Python engine bridge and direct test oracle (answered under **OD8** below; may be revisited later). Existing `job.py` projects still exist today ([hard-to-change.md](../hard-to-change.md) entry 2). |
| OD3 | Is the dictated "SolidCraft" the open-source Rust CAD `tangency-labs/solidcraft`? | **Answered: yes, `tangency-labs/solidcraft`.** | The SolidCraft external adapter in phase 3, the in-app component in phase 5b, and the SolidCraft plugin memory/fuel ceilings checked in phase 4 and phase 5a. |
| OD4 | Does gcodile stay the engine, or does FreeCAD CAM become it? | **Open decision, planned on: gcodile stays the engine.** FreeCAD is a host whose CAM files gcodile checks | The FreeCAD slices in [adapters.md](adapters.md) |
| OD5 | With one developer the work runs one track at a time. Does the Rust core come before or after protocol v3 and the adapters? | **Answered: Rust core first**, planned before built | The order chart in [roadmap.md](roadmap.md): minimal phase 1 prerequisites (phase 1a) run first, followed directly by phase 4 (Rust strangler kernels) and phase 5a (WebAssembly-clean milling core). Remaining phase 1 seams (phase 1b), protocol v3 on the Python engine (phase 2), Rust transports and the SolidCraft component (phase 5b), and the host adapters (phase 3) follow. Parallel tracks only with agent-assisted implementation, still bounded by one maintainer's review |
| OD6 | Under which licence is gcodile published? | **Answered: MIT** (`LICENSE` since #74, 2026-12-11; confirmed by the owner 2026-12-20, [ADR 0018](../adr/0018-licence-mit.md)). The GEOS ports in `native/crates/gcodile-geom` keep LGPL-2.1-only; bundled icons and fonts keep their own licences. The facts the decision rests on are below. | Publishing in phase 3 and later (releases, phase 4's wheel); SolidCraft in-tree contribution; reuse of MIT code; porting GPL code. Phases 1 and 2 do not depend on it |
| OD7 | How does a beginner get the engine? | **Open decision, planned on: a separate engine install** (a binary archive, or pipx), as the plan assumes | Whether quality goal Q2 holds (no-terminal install and the sample built in under 10 minutes, [01-introduction-and-goals.md](../01-introduction-and-goals.md)). The alternative is a pinned, checksummed download on first use by the FreeCAD and Inkscape add-ons, which is an outward network call. Either way it covers macOS notarization and Windows code signing. Due before phase 3 publishes anything |
| OD8 | With `job.py` not a priority (OD2), does the Python-to-Rust binding (the PyO3 crate `gcodile-py`) stay anyway, or is it dropped for a core behind the JSON protocol only? | **Answered: keep for now.** The PyO3 binding (`gcodile-py`) is kept for now as the bridge that lets today's Python engine—and so the Inkscape extension—use the Rust kernels from phase 4, and lets the existing Python tests check them directly, with no promise that the `job.py` Python API stays stable. "For now" means the owner may revisit dropping it for a core behind the JSON protocol only later. | `gcodile-py`, phase 4's strangler dispatch and the 744 tests as a direct oracle (plus phase 5b's in-process `call(method, json)` for Python hosts); cost unchanged. Dropping it later would save about 4-6 pd (**ESTIMATE**) of binding work, at the cost of the direct test oracle and reaching users only once the Rust engine replaces the Python one behind protocol v3. |
| OD9 | Does DXF get a Python reader to match, or is it Rust-only? | **Answered 2026-12-19: Rust-only.** `gcodile-formats` reads ASCII DXF (LINE, LWPOLYLINE, POLYLINE, CIRCLE, ARC, ELLIPSE; units from `$INSUNITS`; other entities warned about, not read) with no Python twin, no parity test and no recorder. Rust and Python features may diverge from here; the proof is hand-derived tests | `gcodile-formats` ([05-building-blocks.md](../05-building-blocks.md)), phase 5b in [roadmap.md](roadmap.md), the file-pipelines row of [adapters.md](adapters.md) |

Also open and not covered by this plan: the first release's scope, the public name and home, who maintains it, and
which systems are supported. Phases 1 and 2 do not depend on them; publishing in phase 3 does. The plan assumes
Windows, macOS and Linux and one maintainer (risk K11).

### The licence facts (OD6)

What each candidate allows, for the routes in this plan: the facts behind the owner's decision for MIT ([ADR 0018](../adr/0018-licence-mit.md)).

| Licence | Inkscape extension | FreeCAD addon | SolidCraft plugin, distributed separately | Bundled by SolidCraft | SolidCraft in-tree | Static Rust and WebAssembly linking | Embedded in-process or as static WebAssembly inside a permissive host (a CNCjs widget, a Rayforge add-on, a browser app) | Reuse MIT code (for example raygeo) | Port GPL code (F-Engrave's clean-up) |
|---|---|---|---|---|---|---|---|---|---|
| GPL-3.0-or-later | yes | yes | yes | not offered | no | yes; the combined host becomes GPL-3 | only if the host accepts that the combined program becomes GPL-3 | yes | yes |
| LGPL-2.1/3 | yes | yes | yes | not offered | no | awkward (the relinking clause does not fit static Rust or one `.wasm`) | awkward, for the same reason | yes | no |
| MPL-2.0 | yes (GPL-compatible only without Exhibit B) | yes | yes | not offered | no | yes (file-level copyleft) | yes; the host keeps its licence, changed gcodile files stay MPL-2.0 | yes | no |
| MIT OR Apache-2.0 | yes | yes | yes | not offered | yes | yes | yes | yes | no |

Notes:
- "SolidCraft plugin, distributed separately" holds for every licence but GPL-2.0-only.
- "Bundled by SolidCraft" is not offered under any licence: SolidCraft keeps every plugin outside its own repo.
- SolidCraft is MIT OR Apache-2.0. Taking code into its tree needs the same terms. Its maintainer closed the in-tree
  CAM pull requests and wrote that CAM lives in its own app.
- Only GPL-3 allows porting F-Engrave's GPL clean-up code.
- An Inkscape extension imports `inkex` (GPL-2.0-or-later), so it should carry a GPL-compatible licence. FreeCAD is
  LGPL-2.1, so its addon may carry any licence. Blender's `bpy` is GPL-3.0-or-later, so a Blender add-on that imports
  it is distributed under GPL-3-compatible terms. bCNC is GPL-2.0-only, so its code cannot be combined with GPL-3
  code.

## How this folder relates to the current-state docs

- The current-state sections, [hard-to-change.md](../hard-to-change.md) and [contracts.md](../contracts.md), plus
  ADRs 0001-0008, describe `main` today. They stay the authority for what the code does.
- This folder describes the goal. When a phase lands, its changes move into the current-state sections in the same
  PR, together with its ADR, and the matching entry here is marked as done.
- The goal's hard-to-change entries are listed in [roadmap.md](roadmap.md). They join
  [hard-to-change.md](../hard-to-change.md) only when their phase lands.
- Debt and risk ids (`D…`, `R…`) are those of [11-risks-and-debt.md](../11-risks-and-debt.md). The goal's own risks
  are `K1`-`K13` in [roadmap.md](roadmap.md).
- Estimates are marked **ESTIMATE** and are person-days (pd) for one developer who knows the code.
