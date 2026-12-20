# External contracts

The boundaries where gcodile meets another program, a file the owner edits, or the machine. For each: who writes
it, who reads it, where its schema lives, and what is versioned. The rule for changing one is in
[hard-to-change.md](hard-to-change.md) (entries 1 to 3 and 6) and [adr/README.md](adr/README.md): an additive
field that older readers ignore needs no ADR; anything else does. The readers do not all ignore new fields:
`package.to_job` does, `job.schema.json` forbids them (`additionalProperties: false`, 7 times) but is checked
only by the tests, and `inlay_model.read_inlay` refuses them (D25). The contract schemas in
`gcodile/data/schemas/` (results, progress line, `pair.json`, settings answer, `project.json`; roadmap phase 1b)
are strict in the same way and checked the same way: by the writers' tests, on real output, never at run time.

| Contract | Writer | Reader | Schema | Versioned |
|---|---|---|---|---|
| `job.json` | `inkscape/gcodile_common.py` `job_data` | `gcodile package` (`package.to_job`) | `gcodile/data/job.schema.json` | yes: `format`, `version` 1 or 2 |
| Engine handshake | `gcodile engine` (`package.handshake`) | `inkscape/gcodile_common.py` `engine`, `reads` | in code | by capability keys |
| Progress lines | `package --progress` (`package.reporter`) | `inkscape/gcodile_progress.py` | `gcodile/data/schemas/progress.schema.json` | no; gated by the handshake key `progress` |
| Result JSON | `package` (`Result`), `inlay` (`InlayResult`, another shape) | the Make and Inlay extensions | `gcodile/data/schemas/result.schema.json`, `inlay-result.schema.json` | no |
| Output file names | `package.outputs`, `PER_CUTTER`, `_name` | the Make extension | in code, twice | no |
| `pair.json` | `inkscape/gcodile_inlay_common.py` | `gcodile inlay` (`inlay_model.read_inlay`) | `gcodile/data/schemas/pair.schema.json` (the reader: `KEYS`) | `format`, `version` 1, exact match; no handshake |
| `gcodile settings` | `__main__.py` (`settings.overview`, `change`) | the Inkscape Settings window, the app | `gcodile/data/schemas/settings.schema.json` | handshake key `settings: 1` |
| G-code dialect | `post.to_gcode`, or any other software | `gcode.parse` (or the native `parse` kernel, `gcodile-dialect`) → `check`; the machine's sender | `gcodile/data/dialects/<id>.toml`, read by `gcodile/dialect.py` and `gcodile-dialect` | `schema = 1`; the machine's `mill.dialect` names it ([ADR 0013](adr/0013-posts-as-data.md)) |
| Machine, tool and material TOMLs | package data, plus the local overlay | `config`, `settings`, the skill `mill-project-create` | `gcodile/model/types.py`, `gcodile/data/schemas/model.schema.json` | yes: `schema = 1` on shipped files ([ADR 0012](adr/0012-profile-schema-and-provenance.md)); overlays unversioned |
| Plain-data model & finding codes | `gcodile/model/` (`to_dict`, `check.py`, `vcarve.py`) | `gcodile/model/` (`from_dict`), `inlay_package`, `bench/metrics` | `gcodile/data/schemas/model.schema.json`, `findings.schema.json` | additive finding codes ([ADR 0010](adr/0010-plain-data-model-and-finding-codes.md)) |
| `project.json` | `workflow/state.py`, `plate.py` | the same, the app, the skill `image-workflow` | `gcodile/data/schemas/project.schema.json` (the dataclasses) | `version` 1 (missing = 1, newer refused); `"kind": "plate"` tells the two apart |
| `job.py` projects | the owner, the skills | `project.build_project`, `code` | the public Python API | no |
| `.inx` files | the extension | Inkscape | Inkscape's `.inx` format | no |

## job.json, the handshake and the process boundary

The Inkscape extension runs in Inkscape's Python and never imports gcodile: the `inkscape` import-linter
contract forbids it, and the extension's tests run in a Python without gcodile's dependencies
([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md), [05-building-blocks.md](05-building-blocks.md)).
It finds the engine through `$GCODILE`, then the path in `gcodile.conf` (written by `install.sh`), then `gcodile`
on the `PATH` (`gcodile_common.program`), and starts it as a process for four commands: `engine`, `package`,
`inlay` and `settings`.

- **`job.json`** holds plain data only: outlines in mm, depths, cutter and machine ids. `format` is
  `"gcodile-job"`; version 2 is version 1 plus the `vcarve` operation, and the extension writes it only for a
  job that holds one (`gcodile_common.job_data`). The engine reads `READS = (1, 2)` (`package.py:50`). The schema
  file (JSON Schema draft 2020-12) is tested from both sides in `tests/test_package.py`: from the engine's
  (`test_schema_holds_both_versions_from_the_engine_side`) and against the extension's `job_data` output, run in
  a Python with inkex (`test_extension_writes_version_2_only_with_a_v_carving`)
  ([ADR 0006](adr/0006-job-json-v2-handshake-and-progress.md)).
- **Handshake.** `gcodile engine` prints one JSON line:
  `{"format", "reads": [1, 2], "progress": true, "settings": 1, "vbits": [...]}` (`package.handshake`). Make asks
  it before it writes version 2; the Settings window opens only when `settings` is there; the Set extension takes
  its V-bit list from `vbits` (`inkscape/gcodile_set.py:43`). New capabilities are new keys. An engine without
  the command is an old engine.
- **Progress lines.** With `--progress`, `package` writes `gcodile-progress {"step", "cutter", "seconds"}` lines
  on stderr (`package.reporter`). The prefix is defined on both sides (`package.PROGRESS`,
  `gcodile_progress.PREFIX`). The JSON after the prefix: `gcodile/data/schemas/progress.schema.json`.
- **Result.** One JSON object on stdout: `ok`, `errors` and `warnings` (each `{text, label}`), `zero_point`,
  `minutes`, `files`, `checker` (the checker that judged the files, `check.checker_names`: `gcodile-verify
  <version>` for a file the native kernel judged, `gcodile.check <version>` for one the Python rules judged, both
  joined with " and " when the files went to both, ADR 0015; the setup sheet names it too; an
  additive key: an extension that does not know it ignores it), for version 2 `router` (every router file in order,
  with its cutter and time; `package.Result.as_dict`), and, when the job has a V-carve, `backends`: `{"geometry":
  "shapely/GEOS", "voronoi": "pyvoronoi" | "boostvoronoi (gcodile-vcarve)"}`, the engines that drew it
  (`medial.backends()`; an additive key, absent otherwise, [ADR 0016](adr/0016-geometry-backend-and-tolerance-policy.md)).
  The setup sheet names the same engines on its `**Engines:**` line. Exit code 0 when `ok`, else 1; input that cannot be made is an `errors` entry, not
  exit code 2 (`package.main`). Schema: `gcodile/data/schemas/result.schema.json`.
- **Output file names.** `<name>.nc`, `.png`, `.svg`, `_milled.png`, `_milled.jpg`, `SETUP.md`, and
  `<name>_<n>_<cutter>.nc|png` for each cutter of a multi-cutter job (`package.outputs`, `PER_CUTTER`, `_name`).
  The extension repeats all three rules in `gcodile_common.py:399-410` ("same rule as gcodile.package");
  `tests/test_package.py:330, 901` keep the copies equal in CI. What CI cannot see is version skew between a
  separately installed extension and engine, and a new host copying the rule again (D21, R8).

- **Messages name Inkscape.** Engine errors and setup sheets point to Inkscape menus and "the Inkscape page"
  (D23), so the text is part of this adapter's contract, not host-neutral.

## Three error shapes and the finding-code registry

The engine still answers errors in three shapes across its legacy boundaries, now backed by one canonical
finding-code registry (`gcodile/model/findings.py`, `gcodile/data/schemas/findings.schema.json`,
[ADR 0010](adr/0010-plain-data-model-and-finding-codes.md)):
- `model.errors.Finding(level, text, code, value)` (re-exported by `problems.py`), from the checker and the build.
  Every finding emitted by `check.py` and `vcarve.py` carries a registered canonical namespaced code
  (`check.*`, `build.*`); legacy aliases (`UNCHECKED_CODE`, `CUT_TOO_DEEP`, `VCARVE_*`, `INPUT`) map to canonical
  codes through `canonical_code()`.
- `inlay_model.InlayProblem`, raised for a pair that cannot be made, with a message key from `MESSAGES` (for
  example `THICKNESS_REQUIRED`) as its `code`. Every key in `MESSAGES` (and `OUTLINE_LOSS`) is registered as a
  legacy alias under `pair.*` in `FINDING_CODES`.
- `package.Problem(text, label)`, the `errors` and `warnings` of `job.json`'s result. It has no code.

## pair.json (V-inlay)

Written by `inkscape/gcodile_inlay_common.py`, read by `inlay_model.read_inlay` through `gcodile inlay
<pair.json>`. `format` is `"gcodile-inlay"`, `version` 1, and the reader refuses any other version and any unknown
key (`KEYS`); schema `gcodile/data/schemas/pair.schema.json`. There is no handshake (D10). With `--json` the
answer is one JSON object on stdout, a shape of its own (`inlay_package.InlayResult.as_dict`: `ok`, `title`,
`problems`, `machine`, `depths`, `files`, `minutes`, `fit`, `notes`, `pictures`, `zero_point` and more), also
written to `result.json`; exit code 0 when `ok`, else 1. Schema: `gcodile/data/schemas/inlay-result.schema.json`.

## gcodile settings and the local overlay

`gcodile settings show | set | reset` prints one JSON line, `{"ok": true, "settings": {...}}` or
`{"ok": false, "error": ..., "scope": ...}` (`__main__.py:575-589`); the app serves the same through
`GET/POST /api/settings` ([ADR 0008](adr/0008-settings-command-for-the-inkscape-settings-window.md)). A change is
written as a TOML file holding only the changed keys under `config.settings_dir()` = `private/settings/`
(`settings.write`) and merged over the shipped profile on load (`config.merge`). The location follows
`config.ROOT`, the checkout (D15). The answer's schema: `gcodile/data/schemas/settings.schema.json`; the overlay
files have none.

## G-code dialect and the checker

The writer is `post.to_gcode`; the reader is `gcode.parse`, then `check.check` with `sweep` and `sim`. The same
reader and rules check files from other software ([ADR 0001](adr/0001-checker-independent-of-generators.md)).
The dialect is a data file ([ADR 0013](adr/0013-posts-as-data.md)): `gcodile/data/dialects/<id>.toml` with
`schema = 1` and a `[provenance]` table, today only `grbl.toml`, which reproduces the earlier output byte for byte.
A mill profile names it in `mill.dialect` (default `"grbl"`); `settings.change` refuses, and a hand-edited overlay
fails to load with, an id that names no shipped dialect. `gcodile/dialect.py` loads and validates a file (cached per
id); the Rust crate `gcodile-dialect` reads the same TOML text with the same rules and holds a reader in parity
with `gcode.parse`, which `gcode.parse` uses through the native wheel's `parse` kernel when it is loaded
(`tests/test_native.py` compares both on every golden G-code file). The file holds:

- `[format]`: the default decimals (at least 1), `max_line` (at most 70, at least the longest move line the writer
  can form: 48, or 64 when arcs are expressible) and the comment style (`paren` or `semicolon`). `max_line` is also
  the checker's limit for `check.gcode.line_too_long`, whose message names the dialect's title.
- `[program]`: the preamble (must hold G21 and G90; `G21 G90 G17 G94` for Grbl), the postamble (`G0 X0 Y0`) and the
  end word (`M2`).
- `[dwell]` (`G4 P{t}`, unit `s` or `ms`) and `[spindle]` (`M3 S{rpm}`, `M5`, spin-up 3 s); spindle words are only
  written for `spindle_control = "gcode"`; the air frame, when on, also ends with a dwell.
- `[arcs] expressible`: G2/G3 are written only when this is true **and** the profile says `arcs = true`
  ([ADR 0005](adr/0005-optional-arc-output.md)).
- `[read.strict]` (`g = [0, 1, 4, 17, 21, 90, 94]`, `m = [2, 3, 5]`, letters `GMXYZFSP`, P only with G4; never
  G2, G3, I or J) and `[read.lenient]` (`pass_g`, `ignore_letters = "NT"`, never any of G M X Y Z I J K R F S P).

What stays in code in both languages: ASCII, G21/G90 and a vertical `G0 Z<safe>` as the first move; what a word
means for the checker (G0-G3, G20/G21, G90/G91 recorded in `seen`; R arcs and unlisted G-codes are problems; an
unknown letter is a note; `%` is skipped); the tolerances `ARC_TOL` = 0.002 mm (`post.py`) and `CHORD_TOL` =
0.005 mm (`gcode.py`); and one file per tool. `gcode.MAX_LINE`, `STRICT_G` and `STRICT_M` stay as module names that
read `grbl.toml`.

The finding codes (`gcodile/model/findings.py`, `gcodile/data/schemas/findings.schema.json`) are the
machine-readable part of the checker's answer; the finding texts are shown verbatim in Inkscape and asserted by
tests, so they are a contract too.

## Machine, tool and material profiles

`gcodile/data/machines/<id>.toml` (three today), `gcodile/data/tools/mill.toml` and `materials.toml`, package
data read by `config.load_machine`, `load_tools` and `load_materials` ([ADR 0004](adr/0004-data-ships-as-package-data.md),
[ADR 0012](adr/0012-profile-schema-and-provenance.md)). The plain-data dataclasses live in `gcodile/model/types.py`
(re-exported by `config.py`) with JSON Schema `gcodile/data/schemas/model.schema.json`. Every shipped profile
declares `schema = 1` and a top-level `[provenance]` table with quoted dotted keys and optional `flag`
(`VERIFY` or `ESTIMATE`). `config.machine_data()` and `tools_data()` strip `schema` and `provenance` so loaders and
the Settings UI never see them; `config.machine_provenance()` and `tools_provenance()` expose them, and
`settings.py` reads structured provenance first and falls back to inline TOML comments (`settings.notes()`) only
when absent. Local overlays under `private/settings/` stay unversioned (D22). A mill profile's `dialect` field
(default `"grbl"`, additive in `model.schema.json`) names its G-code dialect (above); it is a machine setting like
`mill.arcs`, editable in Machine Settings.

## project.json

The image workflow's state (`workflow/state.py`: `save`, `load`) and the plate's state (`plate.py`: `save`),
edited by the owner in the app and by the skill `image-workflow`. `load` tells the two apart by
`"kind": "plate"`. `save` writes `"version": 1` (`workflow.VERSION`); `workflow.check_version`, used by both
loaders, reads a file without it as version 1 (like `projects/waves/project.json`) and refuses a newer or malformed
version with one sentence. There is no `format` key. Schema: `gcodile/data/schemas/project.schema.json`, one branch
per kind; `tests/test_contract_schemas.py` holds its fields to the dataclasses.

## job.py projects

A code project is a Python program with `job() -> Job` or a `Stack`. `code.py` loads it with
`spec_from_file_location` and `exec_module`, and `project.build_project` builds it. Its contract is the public
API: `gcodile.__all__` (`Job`, `Stock`, `Stack`, `Layer`, `Piece`, `Rotary`, `Linear`, `PinTrack`, `Alignment`,
`build`, `build_stack`, `gcode`, `sim`), the operations in `gcodile.ops` and `gcodile.vcarve`, `gcodile.shapes`,
`gcodile.pieces` and `param()` / `named()` from `gcodile.params`. Changes live in `params.json` and `overrides/`
next to it ([docs/code-projects.md](../code-projects.md)). Not versioned; [hard-to-change.md](hard-to-change.md)
entry 2.

## The .inx files

`inkscape/gcodile_make.inx` and `gcodile_inlay.inx` list the machine (`shapeoko-3-xxl`) and the cutter and V-bit
ids as fixed options (`gcodile_make.inx:8-16`, `gcodile_inlay.inx:15-39`). The engine needs no code change for a
new machine or cutter, but this adapter does: an `.inx` edit and a new extension install (D21). The Set
extension already takes its V-bits from the handshake instead.

## In-process seams

Not external contracts, but the plain-data types every layer shares in `gcodile/model/`
(`gcodile/data/schemas/model.schema.json`, [ADR 0010](adr/0010-plain-data-model-and-finding-codes.md)):
`Machine`, `MillSpec`, `LaserSpec`, `Tool`, `Preset`, `Material`, `StockData`, `Provenance`, `VProfile`,
`Ring2D`, `Polygon2D`, `Region`, `PathSet`, `OperationSpec` (`ProfileSpec`, `PocketSpec`, `TraceSpec`,
`VCarveSpec`, `VEngraveSpec`), `JobSpec`, `PostContext`, `LibraryData`, `Toolpath(tool_id, rpm, moves, label,
findings)` with `Move(x, y, z, feed)` (re-exported by `toolpath.py`), `Finding(level, text, code, value)` and
`InputError` (re-exported by `problems.py`), draft preview/summary structs (`VerifiedFileSummary`, `DrawingPreview`,
`ToolpathPreview`), the operation protocol `generate(job) -> Toolpath` and `job.Progress`, a callable
`(step, cutter)`. They carry no host types or third-party geometry objects.
