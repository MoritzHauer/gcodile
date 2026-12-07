# 4. Solution strategy

gcodile is a Python library with a CLI on top: a pipeline from geometry to toolpaths to G-code, followed by an
independent verification of the written files. The project format is Python itself (`job.py`), so the engine,
the projects and the skills share one language.

```
design (shapely) -> operations -> toolpath -> G-code -> parse -> check -> simulate -> preview, setup sheet
                    (generators)                        (verification, independent of the generators)
```

## Approach per quality goal

| Goal | Approach |
|---|---|
| Q1 Safety | Generate, write, then re-read the file and check it with rules that share no code with the generators ([ADR 0001](adr/0001-checker-independent-of-generators.md)). The checker also runs on files from other software. Every build renders a preview, which an agent looks at before saying done. |
| Q2 Beginner install | Native code only through maintained wheels ([ADR 0003](adr/0003-native-code-through-maintained-wheels.md)). The wheel is a working install ([ADR 0004](adr/0004-data-ships-as-package-data.md)); not met where pyvoronoi has no wheel (R2). |
| Q3 Make responsiveness | Inkscape runs the engine as a separate process ([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md)). `gcodile package` builds the job once, without a sheet plan. `import gcodile` does not load matplotlib or the layer stack (`gcodile/__init__.py`, `gcodile/mpl.py`). Time budgets in `bench/test_budgets.py`. |
| Q4 Understandable failure | Input that cannot be made is one `[ERROR]` line naming the cause, at every entry point, never a traceback (`gcodile/problems.py`, below). |
| Q5 Changeability | Machines are data, operations are one class with `generate(job) -> Toolpath`, check rules are cases in one function. Lint, types and tests in CI. |

## Cross-cutting concepts

- **Units and zero.** mm everywhere; Z0 on top of the stock; X0 Y0 front-left, as in
  [02-constraints.md](02-constraints.md).
- **Machine profiles.** `gcodile/data/machines/<id>.toml`, a general part plus a `[mill]` or `[laser]` section, read
  by `gcodile/config.py` with `importlib.resources`. Tool and material libraries in `gcodile/data/tools/`. No data
  found is `config.MissingData`, exit 2 at the CLI. A local overlay in the gitignored
  `private/settings/` changes values without touching the shipped files (`gcodile/settings.py`).
- **Error model.** One model, written down in `gcodile/problems.py`. Everything the user reads is a `Finding` line
  with a level (`ERROR`, `WARNING`, `INFO`). Input that cannot be made raises `InputError` or a subclass
  (`WorkflowError`, `InlayProblem`, `package.JobFileError`, `ParamError` and the rest); every `gcodile` subcommand
  prints it as one `[ERROR]` line and exits 2, `package` and `inlay` put it in their existing JSON answer, and the app
  answers 400. Any other exception is a bug and keeps its traceback. Operations report on their own toolpath through
  `Toolpath.findings` (a V-carve's uncut thin strokes and open paths), which come before the checker's findings.
- **Parallelism.** `gcodile/parallel.py` builds stack layers, sheet loads and laser files in a forkserver pool
  (`GCODILE_WORKERS`, default the CPU cores, at most 8), preloading `gcodile.job`. The files are the same byte for
  byte as a build in one process. Peak memory grows with the number of workers.
- **Lazy loading.** matplotlib is imported inside the functions that draw, after `mpl.agg()` selects the Agg
  backend; the layer-stack names on the package come through a module-level `__getattr__`; pyvoronoi is imported
  on first use in `gcodile/medial.py`. `tests/test_imports.py` keeps this true.
- **Caching.** None: `out/` is rebuilt on every build. The workflow keeps a hash of the project state
  (`workflow/build.py`, `_state_hash`) but uses it only to mark a result stale.
- **Provenance.** Profile values marked `VERIFY` (assumption) or `ESTIMATE` (rough number); tool presets from
  the FLKA Shapeoko checklist ([docs/reference/](../reference/)).
- **Performance fitness functions.** `bench/` (B1-B7, G1): line counts and accuracy guards on every push, time
  budgets nightly (`.github/workflows/bench.yml`).
- **Golden fixtures.** `tests/golden/` holds 9 frozen reference cases recorded from committed repo inputs by
  `scripts/record_goldens.py` (with `GCODILE_SETTINGS` isolated to an empty temporary directory and `private/`
  inputs refused). `expected*.nc.gz`, `toolpaths.json.gz`, and `medial_paths.json.gz` use deterministic gzip
  (`mtime=0`, no embedded filename, compression level 9), while `input.json`, `parsed.json`, `findings.json`,
  `metrics.json`, and `manifest.json` stay plain JSON. `tests/golden/manifest.json` records SHA-256 checksums
  over each file's decompressed bytes (plus stored size). `tests/test_goldens.py` splits verification into two
  checks: posting recorded toolpaths must produce byte-identical G-code against `expected*.nc.gz` with exact
  finding levels, codes, and texts on the recorded G-code (numeric values within `1e-6`), while regenerated
  toolpaths and medial paths from frozen inputs must match structure and counts exactly with every coordinate,
  `rho`, and feed within `1e-6 mm` (no exact float equality or hashes of float bytes).
