# Laser workshop (archived)

> **Archived, not run.** This folder is not run, linted, type-checked, tested or packaged: ruff excludes it, mypy,
> pytest and the package build never look at it, and nothing outside `archive/` imports from it. It keeps the
> standalone scripts as they were when `gcodile laser` replaced them (ADR 0007,
> `docs/architecture/adr/0007-laser-scripts-retired.md`), as reading examples. They need svgelements, scipy and
> contourpy, which gcodile does not depend on. Use the commands instead, from the repo root:
>
> | Script | Now |
> |---|---|
> | `laser_check.py` | `gcodile laser check FILE.svg [--machine ID] [--bed WxH]`, `gcodile laser check FILE.png --width-mm W` |
> | `laser_sim.py` | `gcodile laser burn FILE [--area ...] [--mode ...] [--beam ...] [--dpi ...]` |
> | `stack_check.py` | `gcodile laser stack FOLDER` |
> | `connect.py` | `gcodile laser stack FOLDER --connect [--width 3]` |
> | `test_laser_check.py`, `test_laser_sim.py` | `tests/test_laser_cli.py`, `tests/test_laser.py` |
> | `laser_ui.py` | not ported: replaced by the commands above and the app (`gcodile app`, which shows its own layered projects in 3D). A folder of loose SVGs has no 3D preview any more. The *Calibrate* button becomes `gcodile laser burn --burn 1,2,3,4,6` beside a real test burn |
> | `ruler.py`, `farewell.py`, `layered.py` | not ported: one-off project generators for the owner's own pieces (they need the hand-drawn art from the Workshop folder) |
> | `burn_test.py` | not ported: a one-off generator for the calibration strip |
>
> Everything below describes the scripts as they were, run from `laser/` (now `archive/laser/`).

Generators, checks and a burn simulator for a CNC laser (LightBurn-style: **red hairline = cut**, black = engrave, all units mm).

> Scripts imported from the owner's Workshop folder (`Workshop/Laser/`). They are standalone, not part of the
> `gcodile` package. Run every command below from this `laser/` folder. The burn model and the checker's cut and engrave
> rules are also ported into the package (`gcodile/laser/`, used by the workflow app `gcodile app`); these scripts stay
> as they are, for SVGs and images from anywhere. A laser layer in a gcodile stack
> (`Layer(machine="omtech-max1060", engrave=...)`) is built by the same package.
> The Claude skills are at the repo root: `.claude/skills/laser-svg-create`, `.claude/skills/laser-svg-review`.

## Files are not tracked: `out/`

Only code and docs are in git. Every generated file goes to `out/` (gitignored), so regenerated SVGs, PNGs
and previews can't be committed:

| Path | Contents |
|---|---|
| `out/` | `burn_test*.svg`, `ruler_*.svg`, `sim.png` and your own exports |
| `out/layers/<name>/` | layered projects (one SVG per sheet), read by the UI and `stack_check.py` |
| `out/preview/` | rendered previews |
| `out/art/` | **input**: hand-drawn `art_machine.svg`, `art_teacher.svg`, needed by `ruler.py` and `farewell.py` |

The hand-drawn art, the LightBurn file and the original renders stay in the Workshop folder. To use the art,
copy it in: `mkdir -p out/art && cp <Workshop>/Laser/art_*.svg out/art/`.

## Setup (once)

Needs `python3`, `inkscape` (≥ 1.2) and the system packages numpy, scipy, Pillow, contourpy.

```
python3 -m venv --system-site-packages .venv
.venv/bin/pip install svgelements
```

## Start the web UI

```
.venv/bin/python laser_ui.py
```

Open <http://127.0.0.1:8000>. Stop with `Ctrl+C`.

- **Simulate / check**: upload an SVG/PNG, compare engrave modes, beam width, dpi, power, and check the file.
  *Calibrate with test strip* matches the simulator to a real burn (see below).
- **Layered preview**: 3D view of layered projects in `out/layers/` (drag to rotate, explode, colors).
  Direct links: `#layers=farewell`, `#layers-tilt=mountains`.

If it says *port 8000 busy*, it is already running: just open the link.

## Make things

| Command | Output |
|---|---|
| `python3 farewell.py --name "Name" --date 25.09.2026` | farewell shadow box, 8 layers → `out/layers/farewell/` (needs `out/art/`) |
| `python3 layered.py --seed 7` | mountain shadow box, 7 layers → `out/layers/mountains/` |
| `python3 ruler.py` (set `NAME` inside) | rulers → `out/ruler_*.svg` (needs `out/art/`) |
| `python3 burn_test.py` | calibration strip → `out/burn_test*.svg` |

The moulding ruler engraves as an image; after changing it, export the PNG:
`inkscape out/ruler_moulding_engrave.svg --export-type=png --export-dpi=1000 --export-background=white --export-filename=out/ruler_moulding_engrave.png`

## Check before lasering

```
.venv/bin/python laser_check.py FILE.svg --bed 400x300      # open/duplicate cuts, gaps, tiny parts, text …
.venv/bin/python laser_check.py FILE.png --width-mm 80      # resolution, contrast, detail vs. beam
.venv/bin/python laser_sim.py FILE.svg --area x0,y0,x1,y1 --mode jarvis,gray --max-power 0.5
.venv/bin/python stack_check.py out/layers/farewell         # layered: every sheet one piece
```

Tests: `.venv/bin/python test_laser_check.py && .venv/bin/python test_laser_sim.py`
(standalone, not part of the repo's pytest run; they build their inputs in a temp dir and need nothing in `out/`).

## Calibrate the simulator

1. Run `python3 burn_test.py`, then export the engrave PNG:
   `inkscape out/burn_test_engrave.svg --export-type=png --export-dpi=1000 --export-background=white --export-filename=out/burn_test_engrave.png`.
   Engrave `out/burn_test_engrave.png` (image mode, your usual settings), cut `out/burn_test_cut.svg`, write the settings on it.
2. In the UI enter the same mode / beam / dpi / power / fire threshold, *Burn factor* `1,2,3,4,6`, press **Calibrate**.
3. Use the burn factor whose row matches your real strip.

## Layered projects

One cut SVG per sheet, file order = stack order (`00` = back). Every sheet includes the frame ring and is one piece;
floating parts get struts hidden behind the layers in front (`connect.py`, run automatically by the generators).
Laser each file on its own sheet, stain/paint, glue in order.

## Files

`laser_ui.py` web UI · `laser_check.py` checker · `laser_sim.py` burn simulator · `connect.py` tracing + hidden struts ·
`stack_check.py` layer check · `out/` generated files and inputs (gitignored) · `../.claude/skills/` Claude skills for creating/reviewing laser files.
