# Hard to change

Ranked: the first entry is the most expensive to change. A change that touches one of these needs an ADR
([adr/README.md](adr/README.md)).

| # | Area | Why it is hard | Cost of a change |
|---|---|---|---|
| 1 | **The G-code dialect and the checker's independence** (`gcodile/post.py`, `gcodile/gcode.py`, `gcodile/check.py`, `sweep.py`, `sim.py`; [ADR 0001](adr/0001-checker-independent-of-generators.md), [ADR 0005](adr/0005-optional-arc-output.md)) | Every file the owner trusts at the machine depends on it. The checker must keep working on files from other software. | Arcs (G2/G3) are now an optional output, refused unless the profile says `arcs = true` (ADR 0005). A further dialect change (new codes) needs the parser, every check rule and the simulation to follow first; a shortcut through generator code would remove the safety net Q1 rests on. |
| 2 | **`job.py` as the project format and its public API** (`Job`, the operations, `Stack`, `param`, `named`; `gcodile/__init__.py`, `gcodile/params.py`) | Every project, skill and agent session writes against it. Projects are Python, so the engine's language is part of the format. | Every project and skill changes with it; a different engine language would mean a different project format. |
| 3 | **The Inkscape-engine contract**: `job.json` (versions 1 and 2, `gcodile/data/job.schema.json`) and `pair.json`, argv, exit codes, JSON on stdout, the handshake `gcodile engine`, the progress lines on stderr and `gcodile settings` with its overview ([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md), [ADR 0006](adr/0006-job-json-v2-handshake-and-progress.md), [ADR 0008](adr/0008-settings-command-for-the-inkscape-settings-window.md)) | Installed extensions and installed engines are updated separately and will drift. | Both sides change together, with a version bump, the schema and its tests on both sides; the extension asks the handshake before it writes a newer version or opens the Settings window (`pair.json` has no handshake yet, D10). |
| 4 | **Zero point and unit conventions** (mm; Z0 stock top; X0 Y0 front-left, per [02-constraints.md](02-constraints.md)) | The setup sheets, the G-code headers and the human at the machine rely on them. | A wrong zero crashes a cutter; any change needs every generator, the checker, the setup sheets and the docs at once. |
| 5 | **The native geometry stack**: GEOS semantics through shapely, pyvoronoi's integer scaling in `gcodile/medial.py` ([ADR 0003](adr/0003-native-code-through-maintained-wheels.md)) | Every tolerance in the generators and the checker is tuned against it. | Replacing a library means re-tuning tolerances and re-checking the accuracy guards in `bench/`. |

## Easy to extend

| Change | Where | Needs an ADR? |
|---|---|---|
| A new mill operation | A class with `generate(job) -> Toolpath` in `gcodile/ops.py` (or its own module), plus a test through the simulation | No |
| A new machine | `gcodile/data/machines/<id>.toml` and `docs/machines/<id>.md`; a new field goes into the kind's spec in `gcodile/config.py` | No |
| A new cutter or material | `gcodile/data/tools/mill.toml`, `gcodile/data/tools/materials.toml` | No |
| A new check rule | `gcodile/check.py`, with a case in `test_checker_catches` | No |
| A new workflow or CLI subcommand | `gcodile/workflow/`, `gcodile/__main__.py` | No |
| An additive field in `job.json` or `pair.json` that older engines may ignore | `gcodile/package.py`, `gcodile/inlay_model.py` and the extension | No |
| A new benchmark case or budget | `bench/cases.py`, `bench/test_budgets.py` | No |
