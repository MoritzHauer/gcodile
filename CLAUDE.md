# cnc-gcodile – notes for AI sessions

General, code-first toolchain for DIY mill and laser projects. Vision and phases: `ROADMAP.md`.
The repo language is English (code, comments, docs, setup sheets). The owner often writes in German. Answer them in German.

## Commands
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # once
.venv/bin/gcodile machines                    # list machine profiles
.venv/bin/gcodile build projects/<name>       # writes .nc, .png, .svg, SETUP.md to projects/<name>/out/
.venv/bin/gcodile check file.nc --machine <id> --stock 100x95x6 --tool flat-4mm-2f --preview p.png
.venv/bin/python -m pytest -q                   # without the slow tests; all: -m "not bench" (nightly in CI)
.venv/bin/ruff check gcodile tests projects && .venv/bin/mypy     # lint and types, as in CI
```

## Design rule: keep the core machine-agnostic
- Code may depend on a machine **kind** (`mill`, `laser`) and on profile fields, never on a concrete machine.
- Everything about a concrete machine goes into `gcodile/data/machines/<id>.toml` (data) and `docs/machines/<id>.md` (how to operate it).
  A new machine is a new profile, not a code change. If a profile needs a new field, add it to the kind's spec in `gcodile/config.py`.
- Mark unverified profile values with `VERIFY` (assumption) or `ESTIMATE` (rough number), so they don't pass as facts.

## Conventions
- Units are mm. **Z0 = stock top. X0 Y0 = front-left stock corner** for a plain Job, a plate and a sheet load,
  **front-left corner of the cut's outer edge** for a stack layer (`Stock.origin`, README "Zero point"). Negative Z goes into the material.
- A project is `projects/<name>/job.py` with `job() -> Job` (or a `Stack` for layered projects) that names its machine,
  or a workflow project: `project.json` from `gcodile app` / `gcodile workflow` (`gcodile/workflow/`).
  A job.py declares adjustable values with `param()` and redrawable shapes with `named()` (`gcodile/params.py`).
  Their changes live in `params.json` and `overrides/` next to it (`gcodile code`, the app), never in job.py
  (`docs/code-projects.md`).
  `out/` is generated locally by `gcodile build` and gitignored; only `projects/heart/out/` stays committed as an example. Never edit it by hand.
  Rebuild it with the native wheel installed: its `SETUP.md` names the checker that ran (`gcodile-verify <version>`).
- **Through cuts:** slightly too deep beats not cutting through. Default overcut is 0.8 mm (limit `max_spoilboard_cut`).
- One `.nc` file per tool. Tool changes are manual, and Z gets zeroed again after each one.
- G-code: ASCII only, G21/G90, the first move is a vertical `G0 Z<safe>`. Spindle commands only when the profile says `spindle_control = "gcode"`.

## Data provenance
- `gcodile/data/tools/mill.toml` presets are starting values from the FLKA Shapeoko checklist and the upper limit for now. `flute_length` is estimated, except on the cutters the owner has (`owned = true`).
- The original FLKA course material is third-party and not in the repo; `docs/machines/shapeoko-3-xxl.md` and `mill.toml` hold our own summary of it.
- Never raise a value silently. Feeds, speeds or power above the library only on the owner's explicit request.

## Before saying "done"
1. The build shows no `ERROR`, and `pytest`, `ruff check gcodile tests projects` and `mypy` are green.
2. **Look at the preview `out/*.png`.** Check shape, size, tabs and position on the stock.
3. Check that `SETUP.md` names the right machine, stock thickness and tool.

## Extending
- New mill operation: a class with `generate(job) -> Toolpath` (see `Profile` in `gcodile/ops.py`), plus a test that proves the result through the simulation (see `test_heart_has_tabs_and_cuts_through`).
- New safety rule: in `gcodile/check.py` and into `gcodile-verify` (`native/crates/gcodile-verify/src/check.rs`,
  ADR 0015), with a case in `test_checker_catches`; `tests/test_verify_parity.py` holds the two to the same findings.
- The checker only works on parsed output. Keep it that way, so it can check files from other software too.
- Laser support (ROADMAP phase 3) gets its own modules (`gcodile/laser/`). Don't bolt it into the mill code.
