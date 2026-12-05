# 5. Building blocks

## Containers

| Container | Runs in | Code |
|---|---|---|
| Engine: library and CLI | gcodile's own Python environment (3.11 or newer) | `gcodile/` |
| Web app | The engine's process, `gcodile app`: `http.server` on 127.0.0.1 and `app.html` | `gcodile/app.py`, `gcodile/app.html` |
| Inkscape extension | Inkscape's Python with inkex; shares no code with `gcodile/` | `inkscape/` |
| Projects | Loaded by the engine: `job.py` runs in the engine's process | `projects/<name>/` |
| Machine and tool data | Package data, read by `gcodile/config.py` with `importlib.resources` | `gcodile/data/machines/`, `gcodile/data/tools/` |
| Benchmark | Its own processes, one per case | `bench/` |

## Engine modules by layer

```mermaid
flowchart TB
  L0["entry: __main__, app, project, parallel, inkscape/* (separate process)"]
  L1["workflows: workflow/*, code, plate, plate_layers, stack, inlay_package, package"]
  L2["generators: ops, passes, vcarve, medial, inlay, inlay_model, inlay_outline, pieces, nest, plan, laser/build"]
  L3["verification (independent): gcode, check, sweep, sim, inlay_fit, laser/check"]
  L4["model: problems, config, params, settings, shapes, drawing, motifs, toolpath, trace, raster"]
  Out["output: post, job, report, viewer"]
  L0 --> L1 --> L2 --> L4
  L1 --> L3
  L1 --> Out
  L3 --> L4
  L3 -.->|"milled.py today (violation)"| L2
```

| Layer | Modules | Notes |
|---|---|---|
| Entry | `__main__`, `app`, `project`, `parallel`; `inkscape/*` in another process | `__main__` holds every subcommand. `app` dispatches through its `OPS`, `CODE_OPS` and `PLATE_OPS` tables. |
| Workflows | `workflow/*`, `code`, `plate`, `plate_layers`, `stack`, `inlay_package`, `package` | One function per step, shared by the CLI, the app and Python callers. |
| Generators | `ops`, `passes`, `vcarve`, `medial`, `inlay`, `inlay_model`, `inlay_outline`, `pieces`, `nest`, `plan`, `laser/build` | Operations implement `generate(job) -> Toolpath` (`Profile` in `ops.py` is the pattern). |
| Verification | `gcode`, `check`, `sweep`, `sim`, `inlay_fit`, `laser/check`; `milled` (see below) | Works on parsed output only ([ADR 0001](adr/0001-checker-independent-of-generators.md)). |
| Model | `problems`, `config`, `params`, `settings`, `shapes`, `drawing`, `motifs`, `toolpath`, `trace`, `raster` | Profiles, parameters, geometry helpers. |
| Output | `post`, `job`, `report`, `viewer` | G-code writer, the build of one job, setup sheets, `viewer.html`. |

Other modules: `mpl` (selects matplotlib's Agg backend once, used by every renderer), and the laser
modules `laser/{burn,labels,layers,svg,stack}`, which sit beside `laser/build` and `laser/check`, and `laser/cli`,
the `gcodile laser check | burn | stack` commands called by `__main__` ([ADR 0007](adr/0007-laser-scripts-retired.md)).

## Layer rules

These rules are `import-linter` contracts in `[tool.importlinter]` of `pyproject.toml`, enforced by
`tests/test_import_rules.py` in the default `pytest` run. Imports under `if TYPE_CHECKING:` are not counted.

1. **Independence** (`independence`): `gcodile.gcode`, `gcodile.check`, `gcodile.sweep`, `gcodile.sim` and
   `gcodile.milled` must not import `ops`, `passes`, `vcarve`, `medial`, `inlay`, `stack`, `plate`. This keeps Q1
   true and is the single most valuable rule.
2. **Layers** (`layers`): `__main__|app` > `workflow|code|plate|plate_layers|stack|inlay_package|package` >
   generators > model.
3. **No cycles** (`acyclic`) between the modules of a package.
4. **Inkscape boundary** (`inkscape`): `inkscape/*` must not import `gcodile` (it runs in another Python).

Each import that breaks a rule today is on the contract's explicit ignore list with a comment naming its debt.
The test fails when one of them goes away, so its entry goes with it:
- `milled -> ops` and `milled -> vcarve` (rule 1): `milled.py` imports them inside functions to rebuild the
  design it compares against, the dashed edge in the diagram; debt D3.
- `pieces -> stack` (rule 2): `Layer` and `Piece` are model types but live in the workflow module `stack`;
  debt D16.
- `plate -> plate_layers` (rule 3): `plate` hands layered pieces to `plate_layers` through deferred imports, and
  `plate_layers` imports `plate`; debt D4.

How main stands against them today:
- Rule 1 holds for the four checker modules: `gcode` imports nothing from gcodile; `check` imports `sim`, `sweep`,
  `config` and `gcode`; `sweep` and `sim` import `config`, `gcode` and (in `sim`) `mpl`.
- `inlay_fit.py` imports `inlay` and `medial._polygons`, generator modules. It is not a source of the
  `independence` contract, but the diagram's verification layer depends only on the model; debt D13.
- Rule 4 is enforced by the `inkscape` contract. Besides, the extension's tests run it in a separate Python that
  has inkex but not gcodile's dependencies (`INKEX_PYTHON` in `.github/workflows/ci.yml`, `tests/test_package.py`),
  so such an import would fail there too.
