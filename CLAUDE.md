# cnc-gcodile – notes for AI sessions

Code-first toolchain for DIY mill and laser projects. Vision and phases: `ROADMAP.md`.
The repo language is English (code, comments, docs, setup sheets). The owner often writes in German. Answer them in German.

## Commands
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # once
.venv/bin/gcodile build projects/<name>      # writes .nc, .png, .svg, SETUP.md to projects/<name>/out/
.venv/bin/gcodile check file.nc --stock 100x95x6 --tool flat-4mm-2f --preview p.png
.venv/bin/python -m pytest -q
```

## Conventions
- Units are mm. **X0 Y0 = front-left stock corner, Z0 = stock top.** Negative Z goes into the material.
- A project is `projects/<name>/job.py` with `job() -> Job`, naming its machine (`machines/<id>.toml`).
  `out/` is generated and committed, so the owner can grab files from GitHub in the workshop. Never edit it by hand.
- **Through cuts:** slightly too deep beats not cutting through. Default overcut is 0.8 mm (limit `max_spoilboard_cut`).
- One `.nc` file per tool. Tool changes are manual, and Z gets zeroed again after each one.
- Grbl G-code: ASCII only, G21/G90, no M3 on the FLKA Shapeoko (spindle switched by hand), and the first move is a vertical `G0 Z<safe>`.

## Where data comes from (don't mix these up)
- `tools/mill.toml` presets come from the FLKA checklist and are the upper limit. `flute_length` is estimated.
- `machines/shapeoko-flka.toml`: work area and gantry height come from the course slides. `max_feed` and `rapid_feed` are estimates.
- Original sources: `docs/reference/flka-shapeoko/`. Operating notes: `docs/machines/shapeoko-flka.md`.
- Never raise a value silently. Feeds above a preset only on the owner's explicit request.

## Before saying "done"
1. The build shows no `ERROR`, and `pytest` is green.
2. **Look at the preview `out/*.png`.** Check shape, size, tabs and position on the stock.
3. Check that `SETUP.md` names the right stock thickness, tool and machine.

## Extending
- New operation: a class with `generate(job) -> Toolpath` (see `Profile` in `gcodile/ops.py`), plus a test that proves the result through the simulation (see `test_heart_has_tabs_and_cuts_through`).
- New safety rule: in `gcodile/check.py`, with a case in `test_checker_catches`.
- The checker only works on parsed G-code. Keep it that way, so it can check files from other software too.
- New machine: add `machines/<id>.toml` and a `docs/machines/<id>.md`. Laser support is planned (ROADMAP phase 3). Don't bolt it into the mill code.
