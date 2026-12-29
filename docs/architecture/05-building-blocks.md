# 5. Building blocks

## Containers

| Container | Runs in | Code |
|---|---|---|
| Engine: library and CLI | gcodile's own Python environment (3.11 or newer) | `gcodile/`: 59 modules, 18,601 lines (`wc -l`, 2026-12-06, f7f32a3) |
| Web app | The engine's process, `gcodile app`: `http.server` on 127.0.0.1, `app.html` and the milling guide `/guide` | `gcodile/app.py`, `gcodile/app.html`, `gcodile/guide.py`, `gcodile/guide.html` |
| Inkscape extension | Inkscape's Python with inkex; shares no code with `gcodile/` | `inkscape/`: 10 modules and 4 `.inx` files |
| Projects | Loaded by the engine: `job.py` runs in the engine's process | `projects/<name>/` |
| Machine, dialect and tool data | Package data, read with `importlib.resources` by `gcodile/config.py` (profiles, tools) and `gcodile/dialect.py` (controller dialects, ADR 0013) | `gcodile/data/machines/`, `gcodile/data/dialects/`, `gcodile/data/tools/`, `gcodile/data/schemas/` |
| Native workspace (optional) | Rust workspace (edition 2024, MSRV 1.90); core crates `gcodile-model`, `gcodile-dialect`, `gcodile-formats`, `gcodile-post`, `gcodile-geom`, `gcodile-ops`, `gcodile-vcarve`, `gcodile-plan`, `gcodile-render`, `gcodile-protocol` and `gcodile-verify` (WASM-clean; `gcodile-post` is the G-code writer, `gcodile-geom` the geometry primitives on i_overlay, `gcodile-ops` the milling operations (so far profile, pocket and trace), `gcodile-vcarve` the `simplify` and `medial_paths` kernels, `gcodile-plan` the pure-data job orchestration (so far file plan, run-time totals, setup sheet and draft previews), `gcodile-formats` the SVG reader and the Rust-only ASCII DXF reader, `gcodile-render` phase 5b's PNG previews with tiny-skia and the removal heightmap export, for hosts without Python, `gcodile-verify` the independent checker's rules (ADR 0015) and the heightmap and exact-sweep kernels) and the leaf crates: the Rust engine process `gcodile-engine` (phase 5b: protocol v3 over stdio, `call` and `serve`), optional PyO3 `abi3` wheel `gcodile-py` (`_gcodile_native`, with rust-numpy) and the headless WebAssembly harness `gcodile-wasm` (`extern "C"` exports, run in Node by CI); outside the workspace the zero-WASI component smoke `gcodile-component-smoke` and its Wasmtime host | `native/crates/gcodile-model/`, `native/crates/gcodile-dialect/`, `native/crates/gcodile-formats/`, `native/crates/gcodile-post/`, `native/crates/gcodile-geom/`, `native/crates/gcodile-ops/`, `native/crates/gcodile-vcarve/`, `native/crates/gcodile-plan/`, `native/crates/gcodile-render/`, `native/crates/gcodile-verify/`, `native/crates/gcodile-protocol/`, `native/crates/gcodile-engine/`, `native/crates/gcodile-py/`, `native/crates/gcodile-wasm/`, `native/tools/component-smoke/`, `native/tools/component-host/` ([ADR 0014](adr/0014-rust-workspace-and-optional-native-wheel.md)) |
| Benchmark | Its own processes, one per case | `bench/` |

The engine's external contracts (file formats, the process protocol, the G-code dialect, the profiles) are in
[contracts.md](contracts.md).

## Engine modules by role

The engine has a machine-agnostic core: a model, generators that turn a design into toolpaths, the G-code
dialect (writer and parser) and a verifier that works on parsed G-code. Around it sit the build orchestration,
the application services, the formats and the entry points. The core is not cut out as a separate package: the
knots are listed below the diagram.

The diagram groups the modules by their layer in the `layers` contract (rule 2 below) and draws the runtime
imports between the groups (top-level and function-local imports; `TYPE_CHECKING` imports are left out). The
order is entry > protocol v3 engine > engine adapters and services > build > generators and laser > dialect and verifier > model and io.
Generators may use the dialect (the inlay planner writes and parses G-code) but not the verifier (rule 5); the
dialect and the verifier never import a generator (rules 1 and 2). Red edges go against that order. Left out for
readability: the entry points' edges to the build, generators, io and model groups.

```mermaid
flowchart TB
  entry["entry: __main__, app, __init__"]
  v3["protocol v3 engine: engine/*"]
  eng["engine adapters: package, inlay_package"]
  apps["application services: workflow/*, code, plate_service, plate, plate_layers, project"]
  build["build: job, design, report, stack, project_build, viewer, parallel, opkinds"]
  gen["generators: ops, passes, nest, plan, pieces, stack_model, medial, vcarve, inlay, inlay_outline"]
  las["laser: laser/{build, burn, check, cli, labels, layers, stack}"]
  ver["dialect and verifier: gcode, post, check, sweep, heightmap, sim, inlay_fit, milled"]
  io["io: formats/svg, drawing, motifs, raster, trace"]
  model["model: model/*, problems, config, toolpath, params, dialect, settings, guide, shapes, inlay_model, mpl, _native"]
  entry --> v3 & apps & eng & las & ver
  v3 --> eng & build & gen & ver & model
  eng --> build & gen & ver & model
  apps --> build & gen & las & io & model
  build --> gen & las & ver & model
  las --> gen & io & model
  gen --> ver & io & model
  ver --> io & model
  io --> model
  model --> io
  gen --> build
  linkStyle 33 stroke:#c00,stroke-width:2px
```

The protocol v3 engine (`gcodile/engine/`, phase 2) sits in a layer of its own above the services: its method
families call `package`, `inlay_package` and `settings`, the operation registry `opkinds` (build layer), the inlay
generators (`inlay`, `inlay_outline`, `medial`) and the dialect and verifier (`gcode`, `check`, `sim`) for the
`gcode.*` methods. Only `__main__` imports it (`gcodile engine call | serve`).

Generators → `io` is `pieces.py:28` (`raster.polygons`); model → `io` is `settings` taking the laser
colours `CUT` and `ENGRAVE` from `formats.svg`. Generators and laser share a layer (`laser/build` nests with `nest` and plans sheets with `plan`), and so
do `io` and the model.

The red edge, with its imports (the two entries of the contract's ignore list):

| From → to | Import | Debt |
|---|---|---|
| generators → build | `inlay.py:44` `Job`, `resolved`; `plan.py:21` `Built`, `Job`, `resolved` | D18 |

| Role | Modules | Notes |
|---|---|---|
| Entry | `__main__`, `app`, `__init__`; `inkscape/*` in another process | `__init__` is the package facade for `job.py` projects and loads every export lazily via `__getattr__` (D19 resolved); it is the container of the `layers` contract, not a layer. `__main__` holds every subcommand and adds the `laser` ones from `laser/cli`, which sits in the laser package's layer (it imports only laser and bottom-layer modules). `app` dispatches through its `OPS`, `CODE_OPS` and `PLATE_OPS` tables. |
| Engine adapters | `package` (job.json), `inlay_package` (pair.json) | The process protocol for the Inkscape extension ([contracts.md](contracts.md)). |
| Protocol v3 engine | `engine/{call, serve, transport, hello, results, jobdoc, job, pair, library, settings_methods, gcode_methods, testing}` | JSON-RPC 2.0 over one-shot `engine call` and the NDJSON session `engine serve` ([target/protocol-v3.md](target/protocol-v3.md), [contracts.md](contracts.md#protocol-v3)). `transport` holds the method table, the error codes, `$/progress` and the cancel watch; `jobdoc` reads job v1 to v3 into one document; `job` holds `job.validate`, `plan`, `package` and `clear` with the staging folder; `pair` the inlay family; `library` and `settings_methods` the data methods; `testing` a fake method for the transport tests. |
| Application services | `workflow/*`, `code`, `plate_service`, `plate`, `plate_layers`, `project` | One function per step, shared by the CLI, the app and Python callers. `plate_service` sits above `plate` and `plate_layers`, which no longer import each other (S10). `settings` serves the Settings window but sits in the bottom layer: it imports only `config`, `dialect`, `formats` and the model. |
| Build | `job`, `design`, `report`, `stack`, `project_build`, `viewer`, `parallel` | `job` holds both the `Job` type and `build_job` (generate, write, parse, simulate, check, review, setup sheet); `design` turns a job's operations into the `Design` data `milled` compares against, and `report` writes the setup sheet and SVG (it reads the operations to name the V-carve engines), both only for `build_job`. `stack` holds `Stack` and `build_stack`; the layer-stack model types (`Layer`, `Piece`, `Rotary`, `Linear`, `PinTrack`, `Alignment`, `pose_matrix`) live in `stack_model` (generators layer, D16 resolved by S2); `stack` re-exports them for the public API. `project_build` holds a built project (`ProjectBuild`), `viewer` writes its `viewer.html`, and `parallel` runs builds in worker processes. `opkinds` is the operation registry: one `OpKind` per job.json operation (its fields, its geometry rule and its builder), the built-in kinds plus the `gcodile.ops` entry point; `package` and the engine read it. |
| Generators | `ops`, `passes`, `nest`, `plan`, `pieces`, `stack_model`, `medial`, `vcarve`, `inlay`, `inlay_outline` | Operations implement `generate(job) -> Toolpath` (`Profile` in `ops.py` is the pattern). `vcarve` takes the canonical `VProfile` from `model.vprofile` (`vcarve.py:30`); `inlay_model.VProfile` subclasses it for inlay error translation and numpy `.kernel()`. |
| Dialect and verifier | `post`, `gcode`; `check`, `sweep`, `heightmap`, `sim`, `inlay_fit`, `milled` | `post` writes and `gcode` parses the machine's dialect (`mill.dialect`, default `grbl`), read through `dialect`; `check` takes its line limit from it. `gcode.parse` runs the native `parse` kernel when the wheel is loaded, and pure Python otherwise. `heightmap` is the pure-numpy simulation kernel (zero matplotlib); `sim` holds the matplotlib preview renderer and re-exports the kernel functions; `milled` compares the simulated result with a `Design` and draws it. The verifier works on parsed output only ([ADR 0001](adr/0001-checker-independent-of-generators.md)); `inlay_fit` also reads the inlay spec from `inlay_model` (bottom layer, D13). |
| Laser | `laser/{build, burn, check, cli, labels, layers, stack}` | Laser files for LightBurn. `laser/build` uses the sheet planning of `plan` (`laser/build.py:26`). One package in the generators layer. |
| IO | `formats/svg`, `drawing`, `motifs`, `raster`, `trace` | `formats/svg` is the general SVG reader (and the laser hand-off writer), used by `laser`, `drawing`, `motifs`, `plate` and `settings`; in the bottom layer of the `layers` contract (D20, resolved by S4). |
| Model | `model/*`, `problems`, `config`, `toolpath`, `params`, `dialect`, `settings`, `guide`, `shapes`, `inlay_model`, `mpl`, `_native` | Stdlib-only `gcodile/model/` holds the plain-data types (`Machine`, `Tool`, `StockData`, `VProfile`, `Region`, `PathSet`, `OperationSpec`, `JobSpec`, `PostContext`, `LibraryData`, `Move`, `Toolpath`, `Finding`, `InputError`, `FINDING_CODES`, draft previews, JSON Schemas; [ADR 0010](adr/0010-plain-data-model-and-finding-codes.md)). `problems`, `config` and `toolpath` re-export their existing types (`config.Stock` is `StockData`; the material's preset comes from `Job.preset`, which reads the materials `resolved(job)` loaded); `_native` holds the optional `_gcodile_native` dispatch/fallback hook (`GCODILE_NATIVE`, `GCODILE_NATIVE_DISABLE`). `dialect` loads and validates the controller dialects, `gcodile/data/dialects/<id>.toml` ([ADR 0013](adr/0013-posts-as-data.md)), and imports only `model`. `shapes` holds the text outlines and other geometry helpers that the generators, `motifs` and `laser/labels` share; `inlay_model` the inlay spec, the `pair.json` reader and the depth rules (it imports only `config`, `problems` and the model); `mpl` selects matplotlib's Agg backend once for every renderer. Internal modules import `Finding` from `problems` and `vbit_usable_depth` from `model.vprofile` (no longer re-exported from `check`). |

### The knots that keep the core from being a separate package

- **One import cycle**, the `job` knot, through the 11 `TYPE_CHECKING` imports (8 of which import from `job`); it is
  no runtime cycle, so Python and import-linter ignore it. (Three more ended: `plate` ↔ `plate_layers`, number 2, with
  S10; `project` ↔ `viewer`, number 3, with S11; and `laser.build` → `plan` → `stack` → `laser.build` with S12:
  `parts_of_stack` and `laser_parts` moved from `plan` into `stack`, so `plan` no longer imports `Stack`, and `stack`
  imports `laser.build` at the top.)
  1. the `job` knot (D18): `job`, `milled`, `ops`, `passes`, `post`, `report`, `vcarve`. `job` imports `ops`,
     `post`, `milled` and `report` at run time (`job.py:13-21`), and `ops`, `post`, `vcarve`, `design` and
     `report` import `Job` back under `TYPE_CHECKING`. `nest`, `parallel` and `viewer` import `Job` or `Built`
     the same way, and `inlay` and `plan` import `job` at run time;
  2. (the former `plate` ↔ `plate_layers` cycle is gone, S10);
  3. (the former `project` ↔ `viewer` cycle is gone, S11: `ProjectBuild` lives in `project_build`, which `project` and
     `viewer` both import).
- **Model types no longer live in higher modules**: `Layer`, `Piece` and the other layer-stack types moved into `stack_model` (S2, D16), the general SVG reader into `formats` (S4, D20), and `VProfile` from `inlay_model` into `gcodile/model/vprofile.py`.
- **No verifier imports generators any more**: `milled` takes a `Design` as data (S7, D3), and `inlay_fit` takes its constants from the model (S8, D13).
- **The mode dispatch lives above both** (S10, D4): `plate` works on one plate and does not import `plate_layers`, which
  builds on it. `plate_service` imports both and picks by `Plate.mode` (`set_plate`, `check`, `build`, `steps`, `view`,
  `summary`, `simulate`, `export`); `app` and `__main__` call it. `plate` takes the layered mode as a `layers=` argument
  (`plate.Layers`) where it needs it, and refuses a layered plate otherwise.

## Layer rules

These rules are `import-linter` contracts in `[tool.importlinter]` of `pyproject.toml`, enforced by
`tests/test_import_rules.py` in the default `pytest` run. Imports under `if TYPE_CHECKING:` are not counted
(`exclude_type_checking_imports = true`).

1. **Independence** (`independence`): `gcodile.gcode`, `gcodile.check`, `gcodile.sweep`, `gcodile.heightmap`, `gcodile.sim` and
   `gcodile.milled` must not import `ops`, `passes`, `vcarve`, `medial`, `inlay`, `stack`, `plate`. This keeps Q1
   true and is the single most valuable rule. It holds in both languages: the checker's Rust twin `gcodile-verify`
   depends on no generator crate (`rust-layers`, [Rust crate graph rules](#rust-crate-graph-rules),
   [ADR 0015](adr/0015-verifier-independence-across-two-languages.md)).
2. **Layers** (`layers`), seven layers, exhaustive (every module of `gcodile` is in one):
   `__main__`, `app` >
   `engine` >
   `workflow`, `code`, `plate_service`, `plate`, `plate_layers`, `project`, `inlay_package`, `package` >
   `stack`, `job`, `design`, `report`, `viewer`, `project_build`, `parallel`, `opkinds` >
   `ops`, `passes`, `vcarve`, `medial`, `inlay`, `inlay_outline`, `stack_model`, `pieces`, `nest`, `plan`, `laser` >
   `gcode`, `post`, `check`, `sweep`, `heightmap`, `sim`, `inlay_fit`, `milled` >
   `model`, `formats`, `problems`, `config`, `params`, `settings`, `guide`, `shapes`, `drawing`, `motifs`, `toolpath`, `trace`,
   `raster`, `dialect`, `inlay_model`, `mpl`, `_native`.
3. **No cycles** (`acyclic`) between the modules of a package.
4. **Inkscape boundary** (`inkscape`): `inkscape/*` must not import `gcodile` (it runs in another Python).
5. **Generators without the verifier** (`generators-verifier`): `ops`, `passes`, `vcarve`, `medial`, `inlay`,
   `inlay_outline`, `stack_model`, `pieces`, `nest`, `plan` and `laser` must not import `check`, `sweep`, `heightmap`,
   `sim`, `inlay_fit` or `milled`; rule 2 alone would allow it. What a generator makes is judged afterwards, as in Rust
   (`gcodile-plan` -/-> `gcodile-verify`). Direct imports only (`allow_indirect_imports`): the paths through `job`
   (`inlay` → `job` → `check`, `plan` → `job` → `sim`) are the D18 knot.

Two imports break a rule today, both of rule 2 and both D18: `inlay` → `job` and `plan` → `job` (generators into
the build). They are on the `layers` contract's ignore list with a comment naming the debt; the other contracts have
no ignore list (D3, D4 and D16 took theirs with them). A new break goes on the contract's explicit ignore list with a
comment naming its debt.

What the contracts cover, and what they do not (`lint-imports`: 5 kept, 0 broken):
- Rule 1 holds in both the import graph and at runtime for `gcode`, `check`, `sweep`, `heightmap` and `sim`:
  `gcode` imports only `dialect` (which imports only `model`) and `_native`; `heightmap` imports `gcode` and `model`; `check` imports `heightmap`,
  `sweep`, `gcode`, `dialect`, `model` and `problems` (`tests/test_imports.py` asserts `import gcodile.check` loads none of
  shapely, PIL, contourpy or matplotlib); `sweep` imports `config`, `gcode` and `problems`; `sim` imports
  `heightmap`, `gcode`, `model` and `mpl`.
- `inlay_fit` is a source module of rule 1 since S8 (D13); its constants come from `model.inlay_budget`. Rule 2
  holds it to the model too: `inlay_model`, which it reads, is in the bottom layer.
- Rule 2 names 54 entries: 49 modules and the packages `engine`, `workflow`, `laser`, `model` and `formats`, which cover
  every module of `gcodile/` but the package's own `__init__` (the contract's container) (D17 resolved). Rule 2 is
  stricter than rule 1 where they overlap: nothing in the dialect-and-verifier layer may import a generator, laser,
  the build or a service. `exhaustive = true` makes `lint-imports` fail on a module in no layer, and
  `tests/test_import_rules.py::test_every_module_is_in_a_layer` names it.
- Rule 4 is enforced by the `inkscape` contract. Besides, the extension's tests run it in a separate Python that
  has inkex but not gcodile's dependencies (`INKEX_PYTHON` in `.github/workflows/ci.yml`, `tests/test_package.py`),
  so such an import would fail there too.

### Rust crate graph rules

The Rust workspace in `native/` ([ADR 0014](adr/0014-rust-workspace-and-optional-native-wheel.md)) holds so far
`gcodile-model` (core), `gcodile-dialect` (core: the dialect types, the TOML loader and the strict and lenient
G-code reader, in parity with `gcode.parse`; [ADR 0013](adr/0013-posts-as-data.md)), `gcodile-post` (core, depends
only on `gcodile-model` and `gcodile-dialect`: the G-code writer of `gcodile/post.py` with its number format, comment
wrapping, air frame and arc fit; byte for byte with arcs off, with arcs on gated by path and checker verdict as ADR
0013 says), `gcodile-geom` (core, depends only on `gcodile-model` and `i_overlay`; phase 5a's first slice, the
geometry primitives only: `buffer` of a `Region` and `buffer_paths` of a `PathSet` with round, mitre or bevel joins and
round or flat caps at GEOS's `quad_segs` or an arc tolerance, `union`, `difference`, `intersection`, `repair` with
the effect of GEOS's `buffer(0)` (one lobe of a bow-tie), `area` and `hausdorff_distance`; and, under `src/geos/` and GEOS's LGPL 2.1, ports of
GEOS 3.14 that give its results to the bit: `topology_preserving_simplify`, `interior_point`,
`maximum_inscribed_circle` and the predicates `is_valid`, `contains_point`, `distance_to_boundary`, `ring_distance`
and `covers` (on GEOS's primitives, not a port of RelateNG); no i_overlay type leaves
the crate, [ADR 0016](adr/0016-geometry-backend-and-tolerance-policy.md); its `tests/geos_entry.rs` ports the pure
geometry of `tests/test_geos_entry.py`; known gap: `buffer_paths` with flat caps and mitre joins can differ from
GEOS by up to 0.59 mm, which the engine never asks for (it uses mitre joins only on polygon buffers: `inlay.py`,
`plate.py`, `ops.py:160`), [geometry-and-tolerances.md](target/geometry-and-tolerances.md#known-gaps-of-gcodile-geom-against-geos);
`gcodile-ops` builds on it, and the medial graph stays in `gcodile-vcarve` until a
later slice), `gcodile-ops` (core, depends only on `gcodile-model` and `gcodile-geom`, so i_overlay comes in through
`gcodile-geom` alone; a generator, which `gcodile-verify` never reaches, ADR 0015; phase 5a's first slice of it, the
profile only: `profile(spec, stock, library)`, the twin of `gcodile/ops.py`'s `Profile.generate`, takes a
`ProfileSpec`, the `Stock` and the `LibraryData` (machine, tools, materials) and returns a `Toolpath`: the offset
ring at `quad_segs = 16`, conventional or climb, the left-most start point, the passes spread evenly under the
stepdown, the ramp, and the tabs, with the depth as given (a through cut's overcut is in it); its
`tests/profile_parity.rs` holds it to the Python engine on the profile of the golden cases `heart-profile` and
`pocket-and-trace` and on synthetic cases recorded by `scripts/record_ops_fixtures.py`: the same moves within the golden
corpus' `1e-6` mm, the same posted G-code bytes, and the same checker findings; the second slice, `pocket(spec, stock,
library)` and `cutting_shape(spec)`, the twins of `Pocket.generate` and `Pocket.cutting_shape`: offset rings innermost
first, islands, the 0.1 µm mitre seam, ramp entry, lifted feed links or a retract when a link leaves the region, and
the canonical region, ring and entry order with `TIE` = 1e-9 mm; its `tests/pocket_parity.rs` holds it on every Pocket
the golden corpus generates and on synthetic cases from the same script (`tests/fixtures/pocket.json`): the same
moves within `1e-6` mm and the same G-code bytes except on three curved golden pockets where `gcodile-geom`'s offset
places a few vertices up to 7 µm off GEOS's (held there to ADR 0016's diagnostic bound), the same checker findings on
all; the third slice, `trace(spec, stock, library)`, the twin of `Trace.generate`: the tool centre on each line, an
open line back and forth and a closed one (ends within `np.allclose`) lap after lap, nearest line next, in the
canonical order of both engines (a closed line counter-clockwise from its left-top point, an open line at its nearer
end, ties within `TIE` broken left-top first, then by the first step); its `tests/trace_parity.rs` holds it on the
golden trace of `pocket-and-trace` and on synthetic cases from the same script (`tests/fixtures/trace.json`): the same
moves within `1e-6` mm and the same G-code bytes on every case (it takes no offset), the same checker findings; no
kernel in `gcodile-py` yet), `gcodile-vcarve` (core, depends on `gcodile-model`, `gcodile-geom`, `gcodile-ops` and `boostvoronoi`: `simplify`, the twin of
`gcodile/vcarve.py:simplify`, and `medial_paths`, the twin of `gcodile/medial.py:medial_paths_from_rings` on the
same integer grid, with boostvoronoi as its Voronoi diagram; [ADR 0016](adr/0016-geometry-backend-and-tolerance-policy.md)
keeps boostvoronoi inside this crate, and no boostvoronoi type leaves `medial.rs`. Its first V-carve slice:
`clip` (`medial.py:clip`), `carve_lines` and `carve_moves` (`vcarve.py:carve_lines` and `cut_in_levels` with
`Cutting` and `closed_walk`, then `simplify`), which build the V-bit's path of a carving without floor clearing
from the two GEOS areas Python makes, the simplified outline and the cap region, both put in `canonical` order
(rings from their left-top point; the walk starts at the deepest end, left-top among ties within `TIE`); its `tests/carve_parity.rs` holds them to the Python engine on the golden plain V-carvings and V-engravings
and on synthetic cases from `scripts/record_ops_fixtures.py` (`tests/fixtures/carve.json`): the same moves within
`1e-6` mm, the same G-code bytes and the same checker findings on every case. Slice 2a: `vcarve` and `vengrave`,
the operations from their specs without floor clearing, with the cap offset, the V-engraving's region and the
open-path warning on `gcodile-geom` and every refusal; its `tests/op_parity.rs` holds them to the same gates on the
same cases, the cap vertex for vertex. Slice 2b: `simplify_outline`, `thin_strokes` (`VCarve._thin`) and `widest`
(the refused V-engraving's widest place) on `gcodile-geom`'s GEOS ports, held to GEOS's outline, warning and widest
place on GEOS's region; five V-engravings whose outline is simplified on `gcodile-geom`'s union and groove offset leave
Python's toolpath (an offset vertex is the first divergence) and are held to the strict tier on GEOS's region and,
through `gcodile-verify`'s heightmap, to Python's carved result (deepest z, removed volume, cells within
max(0.02, 0.002·d)). Slice 3: the floor clearing, `plan` (`VCarve.plan`: one `Toolpath` per cutter, the setup-sheet
notes, the uncut and the unreachable floor) and `vcarve` with `clear_floor` on, in `floor.rs` and `passes.rs` (the
rows and ladders of `gcodile/passes.py` on a segment clip against the area): the end mills' rest clearing is a
`gcodile-ops` `pocket` on the shape `_mill` makes (so `gcodile-vcarve` now depends on `gcodile-ops`, the edge the
target graph has), then the V-bit's walls and cap contour, its coarse, stepped and straight rows
(`_floor_rows`) and its passes into the inside corners (`_corners`), and the floor measured on the moves
(`reached`, `floor_swept`). Every area is built on `gcodile-geom`; its `tests/plan_parity.rs` holds it to the two
golden clearings `b2-vcarve-clear` and `star-clear`: Python's notes word for word, the same tools, rpm, labels and
generator findings, but none of the four toolpaths on the strict tier. Each is a pinned exception
(`GEOMETRY_DIFFERS`): the end mill's cutting shape and the V-bit's rows come out of `gcodile-geom`'s offsets a few
1e-4 mm from GEOS's (the V-bit's path agrees with Python's within `1e-6` mm for the first 6167 of 7857 moves of
`star-clear` and 44937 of 48753 of `b2-vcarve-clear`, then a row end differs and a tied nearest row is picked the
other way), and each is held to the carved result (deepest z within 1e-5 mm, volume within 1 %, at most 10 % of the
cut cells beyond max(0.02, 0.002·d); measured 0.002 % and 0.1 %) and to the checker's findings (the V-bit's file checked with the end mill's file as `before`, as `build_job` does: its deepest cut per pass is Python's 0.5117 and 0.5077 mm, and no Rust toolpath of the plan gets `check.cut.too_deep`; the run-time estimate within 1 %). A synthetic fixture set (`record_ops_fixtures.py`) for the
other floor shapes (several end mills, islands, a mill that fits nowhere) is still to be recorded where the Python
engine runs), `gcodile-plan` (core, depends only on `gcodile-model` and `serde` so far, never on `gcodile-verify`, which in turn never reaches it, as ADR 0015 counts it with the generators: the build services' pure data, layer 2 of [target/README.md](target/README.md), with the file writing left to `gcodile-engine` (phase 5b); phase 5a's first slice: `plan_files(job_name, toolpaths, tool_order)`, the grouping of `gcodile/job.py`'s `build_job` (one `.nc` per cutter, `tool_order` first, then first use; `<job>_<n>_<tool>` with several files), `python_sum` (CPython's compensated float `sum`, so `Built.minutes` agrees bit for bit), `tool_changes`, `format_minutes` and `checker_names` (`Plan.tool_changes`, `plan.minutes`, `check.checker_names`), `setup_sheet(&SetupSheet)`, the twin of `gcodile/report.py`'s `setup_sheet` that renders a plain job's `SETUP.md` from data, and `file_summaries` and `toolpath_previews`, which fill the model's draft `VerifiedFileSummary` and `ToolpathPreview` (no Python producer yet); each file's findings and run time come in as data from the checker, since `check.estimate_minutes` stays in `gcodile-verify`; its `tests/plan_parity.rs` holds it to whole `build_job` runs of the eight plain milling golden jobs (not the inlay pair `notch-inlay-nc`) and synthetic ones, to `report.setup_sheet` on constructed data and to the minute helpers, all recorded by `scripts/record_plan_fixtures.py`: the same files and the same `SETUP.md` bytes, the run-time total exactly; nesting, the plan sheet, stacks, plates and inlays stay Python for now; no kernel in `gcodile-py`), `gcodile-render` (core, depends only on `gcodile-model` and, outside the model, on `tiny-skia` (BSD-3-Clause) and `png`, never on `gcodile-verify` or a generator; phase 5b's first slice, ahead of protocol v3: it draws preview *data* for hosts without Python, and pixels are not a contract, so its pictures are equivalent in content to `gcodile/sim.py`'s, not identical; `toolpath_png(stock, moves)` is the top view (rapids dashed grey, cutting moves coloured by their lower Z in viridis reversed, so a holding tab shows as a lifted stretch, the stock outline, the red X0 Y0 cross; no text, since no font ships), `shaded_png` the milled result (copper by depth, lit from the front-left, block minima above 900 cells), and `removal_depths` and `removal_gray16_png` the removal heightmap export (mm per cell, or a 16-bit greyscale PNG, 65535 = stock top, 0 = cut through); the inputs are the model's `Stock` and `Move` (a `ToolpathPreview`'s moves) and `HeightGrid`, the cells of `gcodile-verify`'s `Heightmap` copied by the caller, because render may not depend on the verifier; returns PNG bytes and does no I/O; `tests/render.rs`: image size, pixel colours at known points, PNG round trips, and smoke runs on the heart's golden toolpath (B1) and the `b2-vcarve-clear` heightmap with a time budget, no reference images; no kernel in `gcodile-py`, not in `gcodile-wasm` yet), `gcodile-formats` (core, depends only on `gcodile-model` and `roxmltree` (MIT OR Apache-2.0, pure Rust, with `memchr` below it), no I/O; phase 5b's first slice, built ahead of phase 2 because it does not depend on protocol v3: `read_svg(text, cut_color)`, the twin of `gcodile/formats/svg.py`'s reader, returns plain data (the cut, fill and stroke subpaths in mm with Y up, white fills, text marks, and the `problems`, `warnings` and `notes` lines) with Python's flattening rule (cubic `max(4, ceil(polygon length / step))` segments, at most 2000; arcs, circles and rounded rects likewise), `read_frame` the `gcodile:origin` and `gcodile:size` of an exported drawing; where Python raises (a number that does not parse, a number after `Z`, which loops forever there) it reports a problem; the geometry Python builds with shapely stays with the caller or `gcodile-geom`; `read_dxf(text)` and `read_dxf_bytes(bytes)` read ASCII DXF, which exists only in Rust by owner decision of 2026-12-19 (OD9 in [target/README.md](target/README.md#open-decisions)), so there is no Python twin, no parity test and no recorder: LINE, LWPOLYLINE (bulge arcs, closed flag), POLYLINE/VERTEX/SEQEND (2D), CIRCLE, ARC and ELLIPSE (also partial) come back as `DxfPath`s (the SVG reader's `SubPath` in mm with Y up, plus the layer and the ACI colour, the entity's own or its layer's), flattened by the SVG reader's rule (`max(4, ceil(length / 0.1 mm))` segments, at most 2000, one shared helper); units come from `$INSUNITS` (unitless or missing is mm, with a `notes` line); extrusion `0,0,-1` mirrors X and any other extrusion skips the entity with a warning; every other entity type (SPLINE, INSERT, TEXT, HATCH, ...), 3D polylines and meshes (POLYLINE flags 8, 16, 64), and all Paper Space entities (group 67 = 1: title blocks, borders) are skipped with one `warnings` line each and a count; binary DXF and malformed group codes or values become `problems` lines, never a panic; separate LINE and ARC entities are not joined into loops (the caller does that); `tests/dxf_geometry.rs` holds the hand-derived tests and a truncation no-panic test; `tests/svg_geometry.rs` holds hand-derived geometry and `tests/svg_parity.rs` the recorded Python output of `scripts/record_formats_fixtures.py`, which skips with a message while `tests/fixtures/formats.json` is not recorded), `gcodile-verify` (core, depends only on `gcodile-model`,
`gcodile-dialect` and `thiserror`: the independent checker of ADR 0015. `check`, the twin of `gcodile/check.py`'s
rules with the same finding codes; `heightmap`, the twin of `gcodile/heightmap.py` with the deepest-pass tracking;
and `sweep`, the twin of `gcodile/sweep.py`'s exact surface quadtree and V-bit engagement), and `gcodile-py` (leaf,
the only crate with pyo3 and rust-numpy), whose `_gcodile_native` exports the kernels `parse`, `post`, `simplify`,
`medial_paths`, `heightmap`, `sweep_engagement`, `sweep_surface` and `check` and the constant `VERIFY_VERSION` (all
running without the GIL; the array kernels borrow contiguous float64 numpy arrays in place). `check.check` reaches
`check` through `_native.kernel("check")` (`GCODILE_NATIVE_DISABLE=check`) for canonical input (model records that
read back unchanged from their JSON, a dialect read from its TOML text and unchanged since, integers that fit) and
runs the Python rules for anything else; `check.checked` also returns the name of the checker that ran, which
`job.Output.checker`, `package.Result.checker` and the setup sheets carry (`check.checker_names`), and `tests/test_verify_parity.py` holds the two to the same findings (ADR 0015's
parity rule). `gcode.parse` reaches `parse` through `_native.kernel("parse")` (`GCODILE_NATIVE_DISABLE=parse`);
`post.to_gcode` reaches `post` through `_native.kernel("post")` (`GCODILE_NATIVE_DISABLE=post`) for a dialect read from
its TOML text, unchanged since, and re-raises its refusals as `InputError`; `vcarve.simplify` reaches `simplify` through
`_native.kernel("simplify")` (`GCODILE_NATIVE_DISABLE=simplify`); `medial.medial_paths_from_rings` reaches
`medial_paths` through `_native.kernel("medial_paths")` (`GCODILE_NATIVE_DISABLE=medial_paths`), hands it the closed
rings and gets the lines back (no Voronoi diagram crosses the boundary; pyvoronoi is then not imported), re-raises its
refusals as `InputError`, and `medial.backends()` names the engines in use for the setup sheets and
`package.Result.backends` (ADR 0016); `heightmap._carve`, `sweep.engagement` and
`sweep.surface` reach the verify kernels the same way under their own names. Each keeps the Python/numpy code as the
reference (`GCODILE_NATIVE=0`). Of the other crates named below, `gcodile-formats`, `gcodile-plan`, `gcodile-protocol`, `gcodile-engine`, `gcodile-wasm` and `gcodile-component-smoke` exist (see "The headless WebAssembly harness" below); the rest do not exist yet. Its rules are checked in CI, every cargo
step running in `native/`:

- `scripts/check_rust_layers.py` (`rust-layers`) reads `cargo metadata` twice, unfiltered (every target) and with
  `--filter-platform wasm32-unknown-unknown`, following normal and build edges, never dev-dependencies. In both
  passes: verifier independence of `gcodile-verify` from `gcodile-post`, the generators, the geometry deny-list and
  any third-party crate it shares with a generator outside the shared base
  ([ADR 0015](adr/0015-verifier-independence-across-two-languages.md)); `gcodile-model` on no workspace crate,
  `gcodile-dialect` and `gcodile-formats` only on `gcodile-model`, `gcodile-plan` not on `gcodile-verify`; no path dependency outside the
  workspace; and every workspace crate not listed as a leaf (`gcodile-py`, `gcodile-wasm`, `gcodile-engine`,
  `gcodile-component`, `gcodile-component-smoke`) is a core crate whose closure holds no leaf crate, no `*-sys`
  crate, `cc`, `cmake`, `bindgen`, `links` key, `wasm-bindgen`, `js-sys`, `web-sys`, `tokio`, `pyo3`, or `rayon`
  under its own default features (the unfiltered pass catches such a crate behind a host-only
  `[target.'cfg(...)'.dependencies]` table). In the wasm32 pass only: no `wasi`/`wasi-*` and no getrandom with
  `wasm_js`/`js` (getrandom 0.3 lists `wasi` for the `wasi` target, which the WebAssembly build never links). The
  crates named there that do not exist yet are fenced the moment they appear. Tests: `tests/test_check_rust_layers.py`.
- `native/clippy.toml` bans `std::fs`, `std::net`, `std::process`, `std::thread`, `Instant` and `SystemTime`
  (`disallowed-types`, `disallowed-methods`; `rust-check` runs clippy with `--all-targets -D warnings`). Only a
  host integration test that reads `tests/golden/` opts out, in its own file.
- `native/deny.toml` (`rust-deny`): permissive licences only (BSL-1.0 for boostvoronoi), crates.io only, no git
  sources, no wildcard versions, no known advisories or yanked crates, and no `ahash` 0.8.13 or later: boostvoronoi's
  `ahash` is held at 0.8.12 in `native/Cargo.lock`, since later versions turn on getrandom's `wasm_js` for wasm32.
- `rust-wasm` builds every workspace crate but `gcodile-py` for `wasm32-unknown-unknown`; `rust-msrv` checks them
  with Rust 1.90. The same job then holds the headless build to ADR 0014's zero-import rule and to the goldens:
  `scripts/check_wasm_imports.py` fails on any import of the linked `gcodile_wasm.wasm` (`wasm-tools print`;
  tests: `tests/test_check_wasm_imports.py`), and `native/crates/gcodile-wasm/node/run_goldens.mjs` instantiates it
  in Node 20 with an empty import object and runs the golden cases under ADR 0015/0016's tolerances (below);
  `run_jobs.mjs` then runs whole jobs from their specs under the same tiers and the Q3 time gate. It
  builds the component smoke's core module, checks it for zero imports, wraps it with `wasm-tools component new`
  and runs `cargo deny` on the smoke's own `Cargo.lock` under the same `native/deny.toml`. Tool versions are
  pinned (`wasm-tools@1.264.0`, `cargo-deny@0.22.3`, the smoke's `wit-bindgen` in its lock). Every cargo, `cargo deny` and maturin step that resolves the
  graph passes `--locked`, so CI builds exactly `native/Cargo.lock`.

### The Rust engine process (phase 5b)

`gcodile-protocol` (core, depends only on `gcodile-model`, `serde` and `serde_json`, which stay inside it; checked by
`scripts/check_rust_layers.py` like the other core crates) is protocol v3 as data: the request, result, error,
progress and `$/cancel` messages and how a line becomes one (`parse_line`: the id rules of `serve.py`, a batch or a
float id is `-32600`), the strict JSON reader (no `NaN`, no `Infinity`), the JSON-RPC error codes and the `engine call`
exit codes, the method `Registry` and its `dispatch` (a handler gets the params, a `Context` with the out folder, the
progress callback and a `CancelFlag`; a panic, an answer that is not one JSON object or one that holds `NaN` is an
engine fault with a trace id; a cancel is `-32800`), the result and finding shapes (`ResultBuilder`, `ResultFinding`,
`Artefact`, `input_digest`: the sha256 of the params' canonical JSON, with a small SHA-256 of its own). It does no I/O,
starts no thread and reads no clock: the transports bring those in through `Context` and `Registry::on_fault`.
`gcodile-engine` (leaf, a library and the binary `gcodile-engine`) is the transports and the methods: `call` and `serve`
(`transport.rs`; a thread per request in a session), the data folder `gcodile/data` (`--data`, `GCODILE_DATA`, else the
repository the binary was built from; `data.rs`), `engine.hello`, `engine.shutdown`, `library.list`, `library.get`,
`gcode.check` and the job family (`job/`): the job document of versions 1 to 3 read as `gcodile/engine/jobdoc.py` reads
it (`doc.rs`, `segments.rs`), the checks of `package.to_job` on `gcodile-geom` (`tojob.rs`, `geo.rs`), the relief of
`prepare_pockets` (`pockets.rs`), the build on `gcodile-ops`, `gcodile-vcarve`, `gcodile-plan`, `gcodile-post`,
`gcodile-verify` and `gcodile-render` (`build.rs`), and the staging and `out_dir` rules of `gcodile/engine/job.py`
(`run.rs`). What it does not have is in [protocol-v3.md](target/protocol-v3.md#built-in-phase-5b-rust-engine). Tests:
`gcodile-protocol/tests/protocol.rs`, `gcodile-engine/tests/engine.rs` (the transports against the binary, without
Python), `tests/test_golden_v3_rust.py` (the v3 goldens and more jobs against the Python engine) and
`tests/test_hostkit_rust.py` (the host kit drives the binary).

### The headless WebAssembly harness and the component smoke

`gcodile-wasm` (leaf, `cdylib` + `rlib`) is the phase 4 core compiled to `wasm32-unknown-unknown` with no
wasm-bindgen, no JS glue and no WASI. Its handlers (`src/api.rs`) take a JSON request and answer JSON text on every
target, so host `cargo test` and clippy cover them; only the exports (`src/abi.rs`) and the getrandom hook
(`src/random.rs`) are wasm32-only. The ABI: `gcodile_wasm_alloc(len)` and `gcodile_wasm_free(ptr, len)` for the
request buffer; each kernel `gcodile_wasm_<kernel>(ptr, len) -> u32` reads `len` bytes of UTF-8 JSON at `ptr` and
returns 0 with the JSON answer or 1 with the refusal's message, both read with `gcodile_wasm_output_ptr()` and
`gcodile_wasm_output_len()` (valid until the next call); `gcodile_wasm_abi_version()` is 1. Kernels: `version`,
`load_machine`, `load_tools`, `parse` (`gcodile-dialect`), `check` (`gcodile-verify`, with the run time),
`heightmap` and `vbit_engagement` (the verify heightmap and exact-sweep kernels, as `check` calls them), `post`
(`gcodile-post`), `simplify` and `medial_paths` (`gcodile-vcarve`), and, since phase 5a, the whole-job kernels
(`src/job.rs`): `build` runs a `JobSpec` (every operation through `gcodile-ops` Profile, Pocket and Trace and
`gcodile-vcarve` `plan` and `vengrave`, one file per tool through `gcodile-plan`, the writer, and the checker on each
file after the earlier ones) and answers the toolpaths, the notes and, per file, the posted G-code, the generator's and
the checker's findings and the run time; `profile`, `pocket`, `trace`, `vcarve` and `vengrave` do the same for one
operation spec on a stock; `carved_diff` compares two files' carved surfaces cell by cell (the parity tests' gate
for a pinned exception). Their requests carry the library as TOML text (`machine_toml`, `tools_toml`,
`materials_toml`, `dialect_toml`), may switch the checker off (`check: false`) and set the writer's `precision`; a
pocket's relief (`clearance`) comes in with its spec, since `prepare_pockets` stays Python's. A refusal is status 1
with the Python message, as everywhere. The new exports only add to the ABI, so `gcodile_wasm_abi_version()` stays 1.
It defines the build's one
`__getrandom_v03_custom` (risk K13): boostvoronoi's `ahash` seeds itself through getrandom, so without the hook the
module would import `env.__getrandom_v03_custom`. The hook is a SplitMix64 stream from a fixed seed, deterministic per
instance and call order (a fresh instance making the same calls in the same order gets the same bytes on any host),
never all zeros. No core crate defines it.

The Node run (`run_goldens.mjs <wasm> [--all]`, `node:fs`, `node:zlib` and `node:crypto` only) compares as
`tests/test_goldens.py` and `tests/test_native.py` do: `post` with arcs off byte-equal to `expected*.nc.gz`; the
`parse` summary of `parsed.json`; findings with level, code and text exactly and `value`, run time, deepest cut and
height map within 1e-6; `medial_paths` on every `medial.json` shape under ADR 0016's gates (counts, points within
max(2, 1 %), rho within 1e-6, Hausdorff in (x, y, rho) within max(1e-4, xy_error), the refusals' messages); and
`simplify` on the recorded V-carve toolpaths at three tolerances, held to ADR 0016's rule (rapids, ends and feeds
kept, every left-out move within the tolerance of its chord). The default set, run in CI, covers every kernel:
`checker-adversarial`, `heart-profile`, `pocket-and-trace`, `star-clear`, `medial-and-geos-edge`; `--all` adds
`sign-vengrave`, both B2 V-carves and the inlay pair.

`node/run_jobs.mjs <wasm> [--all] [--case name] [--runs n]` (same rules, sharing `node/common.mjs`) runs whole jobs
through `build` from the recorded `input.json`: `heart-profile` (B1), `pocket-and-trace`, `star-clear` and with `--all`
`b2-vcarve-plain` and `b2-vcarve-clear` (B2-clear). It holds each toolpath to the tiers of the Rust parity tests, never
looser: strict (every move within 1e-6 mm, the file byte-equal to `expected*.nc`, the recorded findings) except the
pinned exceptions where `gcodile-geom`'s offset leaves GEOS's (the floor clearing and the V carving of both
V-carvings under `plan_parity.rs`'s carved-result tier, the holes pocket of `pocket-and-trace` under
`pocket_parity.rs`'s); and it fails when a whole job exceeds the Q3 budget (5 s for profiles and pockets, 30 s for
V-carved text). The measured times are in
[geometry-and-tolerances.md](target/geometry-and-tolerances.md#whole-job-times-in-webassembly). `sign-vengrave` and
`notch-inlay-nc` are not run: the first's tier needs the GEOS region of `carve.json`, the second is an inlay pair
(phase 6).

`gcodile-component-smoke` (`native/tools/component-smoke/`, excluded from the workspace, its own `Cargo.lock`) is a
Component Model guest on `wit-bindgen` whose world `gcodile:smoke/smoke` (`wit/smoke.wit`) exports `check` (a JSON
request, the findings as JSON) and `medial-paths` (a region as JSON, typed `list<medial-path>` back). Its core
module is built for `wasm32-unknown-unknown`, not `wasm32-wasip2`, so the component imports nothing, and it defines
the same getrandom hook. `gcodile-component-host` (`native/tools/component-host/`, excluded too, Wasmtime with an
empty linker) runs it, checks the answers against the goldens and measures fuel and peak memory (07-deployment.md).
`scripts/check_rust_layers.py` reads only workspace members, so the two tools are held by the import check and the
smoke's `cargo deny` run instead.
