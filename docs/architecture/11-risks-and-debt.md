# 11. Risks and debt

Ids are stable: an item keeps its id when it is resolved, and a new item gets the next free number. R1-R6 and
D1-D11 come from the architecture review of 2026-11-22; D12-D14 were added with these docs. Work in flight is
listed here until it lands on main.

## Risks

| Id | Risk | Evidence | Next step |
|---|---|---|---|
| R1 | **The wheel is unusable.** It has no machine or tool data, and it fails silently: `gcodile machines` prints nothing and exits 0. | `pyproject.toml` package data is `app.html` only; `config.ROOT` assumes a checkout ([07-deployment.md](07-deployment.md)) | Machine and tool data as package data, read with `importlib.resources`; `gcodile machines` fails when it finds none; a CI job that installs the wheel and builds `projects/heart`. In flight. |
| R2 | **pyvoronoi wheel gaps**: no wheels for Intel macOS, Windows on ARM or glibc older than 2.28, and it is a required dependency, so the whole install fails there | PyPI file list of pyvoronoi 1.2.8; `pyproject.toml` | Decide the support matrix. Build the missing wheels with cibuildwheel, or make pyvoronoi optional so V-carve and inlay degrade with a message ([ADR 0003](adr/0003-native-code-through-maintained-wheels.md)). |
| R3 | **Inkscape blocked for long V-carves** once V-carve is offered in Make: a V-carved word takes over a minute today | B2 in [06-runtime.md](06-runtime.md); Make blocks Inkscape for the engine's whole run | A time budget with progress, or a background worker. Faster V-carve first. The contract change needs an ADR that follows [ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md). |
| R4 | **The inlay fit verdict depends on CPU speed**: `verify_pair` gives up after `TIME_LIMIT = 900` s, so a valid inlay can fail on a slow machine | `gcodile/inlay_fit.py` | Budget the check in evaluated points (`MAX_POINTS` exists), not seconds, or report "not verified" as a warning. |
| R5 | **The app runs any `job.py` with no authentication.** It is safe only because it binds to 127.0.0.1; [issue #13](https://github.com/MoritzHauer/cnc-gcodile/issues/13) wants it on the tailnet | `gcodile/app.py` (`serve`) | No publishing beyond localhost without an allow-list of projects and authentication. An ADR first. |
| R6 | **Silent geometry loss in repairs**: `buffer(0)` and `make_valid` can drop slivers, with no area check after them | review finding | An area check before and after each repair that raises a finding above a tolerance. |

## Debt

| Id | Debt | Evidence | Next step |
|---|---|---|---|
| D1 | **Plain jobs are built twice**: on their own stock and again as sheet load S1, the same single part on a board. Doubles CPU time and memory of every plain `gcodile build`. | `project.build_project` (`gcodile/project.py`), `plan.parts_of_job`; `job.build_job` calls = 2 in B1 and B2 (`bench/baseline.json`) | Skip the sheet layout for a single-part plain job. In flight. |
| D2 | Eager pyplot import, 0.5-0.9 s per CLI call | - | **Resolved** in [#34](https://github.com/MoritzHauer/cnc-gcodile/pull/34): matplotlib loads in the renderers (`gcodile/mpl.py`), `tests/test_imports.py` guards it. |
| D3 | **The milled-result verifier imports the generators** (`ops`, `vcarve`, `inlay_model`) to rebuild the design | `gcodile/milled.py`, function-local imports | Pass the design geometry in, or move the design reconstruction to a model-level module. Until then, an explicit ignore in the independence rule ([05-building-blocks.md](05-building-blocks.md)). |
| D4 | 27 imports of private names across modules (for example `medial._polygons` in 6 places); about 60 function-local imports, some deliberate lazy loads, some hiding cycles, and nothing says which | `grep` over `gcodile/` | Rename helpers that are public in practice (`_polygons` to `polygons`); comment each deferred import with its reason. |
| D5 | mypy debt with `check_untyped_defs`: 222 findings (2026-11-22), up from 175 | `pyproject.toml` `[tool.mypy]` comment | A ratchet: fail CI when the count rises. |
| D6 | The default test suite takes about 25 minutes (2026-11-22, `pytest -q --durations=40`); inlay tests take most of it | Q5 in [01-introduction-and-goals.md](01-introduction-and-goals.md) | Session-cached inlay fixtures marked slow; the full suite nightly, a fast subset per push. |
| D7 | The legacy `laser/` scripts duplicate `gcodile/laser/` and are still the backend of the skills `laser-svg-create` and `laser-svg-review` | `laser/`, `.claude/skills/laser-svg-*/SKILL.md`; excluded from ruff in `pyproject.toml` | Port the two skills to `gcodile.laser`, then archive the folder. |
| D8 | Undeclared dependencies: contourpy (used by `milled.py` and `trace.py`, comes in through matplotlib); scipy and svgelements (`laser/` scripts) | `pyproject.toml` `dependencies` | Declare contourpy. An optional extra for the legacy laser scripts until D7. |
| D9 | Stale docstring: `medial.py` says only the V-inlay needs pyvoronoi, but `vcarve.py` uses the medial axis too | `gcodile/medial.py` module docstring | One-line fix. |
| D10 | The Inkscape-engine JSON contract is written down twice and has no handshake. Both files carry `format` and `version: 1` and the engine refuses other versions, but the extension cannot ask an installed engine which versions it reads, and no shared schema is tested from both sides | `gcodile/package.py` header and `inkscape/gcodile_common.job_data`; `inlay_model.read_inlay` and `inkscape/gcodile_inlay_common.py` | One schema file both sides test against; an engine handshake (for example a version query) before the contract changes ([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md)). |
| D11 | **Generator `ValueError` reaches the user as a traceback**, for example a V-carve deeper than the bit can cut | V-carve and medial-axis errors; four error styles ([04-solution-strategy.md](04-solution-strategy.md)) | One error model at the entry points: generator errors become findings, together with V-carve warnings. In flight. |
| D12 | **The layer rules are not enforced**; they are written down only | [05-building-blocks.md](05-building-blocks.md) | The four rules as `import-linter` contracts inside `pytest`, `milled` on a commented ignore list (D3). In flight. |
| D13 | `inlay_fit.py`, a verifier, imports the generator modules `inlay` (`CARRIER_MARGIN`, `error_budget`) and `medial` (`_polygons`) | `gcodile/inlay_fit.py` imports | Move the shared constants and the polygon helper to a model-level module, or record the dependency as allowed. |
| D14 | **The checker linearises arcs at a fixed 0.5 mm arc length**: on a 1 mm radius the chord is about 0.03 mm off, on 0.3 mm about 0.1 mm, much coarser than the generators' tolerances. `sweep` judges straight moves only, so G2/G3 output would be checked on chords | `gcode._arc` (`step=0.5`) in `gcodile/gcode.py` | A chord tolerance (for example 0.005 mm) with a test, before any G2/G3 output. In flight. |
