---
name: image-workflow
description: Turn an image into layered laser and mill parts with the gcodile workflow - trace shapes, decide layers, material, process, simulate and check, export machine files - with `gcodile workflow` or Python, on the same project.json the owner edits in the browser (`gcodile app`). Use when asked to make something from an image or picture, or to continue, check or explain a workflow project.
---

# From an image to machine files

The owner can do every step in the browser app; you do the same steps with the CLI or Python. Both call the
functions of `gcodile.workflow` (the package `gcodile/workflow/`) and change the same `project.json`, so you can continue what the owner
started and the other way round. Your work is the planning, running the tools and checking that the result
fits. Commands run from the repo root with `.venv/bin/...`.

## The project

- `projects/<name>/` for shareable work, `private/<name>/` for anything personal (gifts, names, family photos):
  nothing from `private/` goes into commits, PRs, issues or chat summaries.
- `project.json` holds every decision: image, trace settings, layers (back to front) with their levels per role,
  material, thickness, machine and depths, single shape moves (`shapes`, with `why` when the tool suggested
  them), mill and laser settings, and a `history` of who changed what (`by`: app, cli, python or your name).
  Read it, or print it as text: `gcodile workflow show <project>`.
- `out/` is generated. Never edit it.
- The owner sees your changes in the app (they show up in its Decisions list). Say what you changed and why.

## The six steps

```bash
G=.venv/bin/gcodile
$G workflow new private/sea --image photo.jpg --width 240     # 1: copies the image, traces it, suggests layers
$G workflow trace private/sea --levels 4 --blur 0.8           # 1: other tone levels or smoothing (--thresholds 0.2,0.45,0.7)
$G workflow suggest private/sea layers --count 3              # 2: fewer layers: the front levels share a two-level sheet
$G workflow assign private/sea 3,4,5 back --role engrave      # 2: single shapes onto a layer in a role ("none" = leave out)
$G workflow layer private/sea 2 --sheet 2 --top 3             # 2: which levels a layer takes, per role
$G workflow layer private/sea 2 --offset 0,8                  # 2: move it 8 mm up within the picture's frame
$G workflow export-layer private/sea 2                        # 2: out/layers/<layer>.svg to redraw in Inkscape
$G workflow import-layer private/sea 2 edited.svg             # 2: the drawing replaces the layer's shapes
$G workflow revert-layer private/sea 2                        # 2: its shapes again
$G workflow motifs                                            # 2: the shared and the private motif library
$G workflow object-add private/sea shared/cloud back --x 60 --y 130 --sheet none --face engrave   # 2: place a motif
$G workflow object-add private/sea "text:Name" 2 --size 20 --sheet none --face engrave           # 2: text
$G workflow detach private/sea 7                              # 2: a traced shape becomes an object (shape-7)
$G workflow object private/sea shape-7 --x 40 --y 90 --scale 0.8 --rotate 15                     # 2: move it
$G workflow motif-add private kite kite.svg                   # 2: an SVG into the private library
$G workflow layer private/sea 1 --material multiplex --thickness 4      # 3
$G workflow layer private/sea 2 --machine shapeoko-3-xxl --pocket-depth 3   # 4
$G workflow settings private/sea --laser power=0.4            # 4: burn preview; --mill feed=... (never above the library)
$G workflow simulate private/sea                              # 5: build, check, simulate; exit 1 on errors
$G workflow export private/sea                                # 6: the files and a zip
```

Python: `from gcodile import workflow as wf; p = wf.load("private/sea"); wf.assign(p, [3, 4, 5], "back", "engrave")`,
the same names as in the app's API (`gcodile/app.py`: `OPS`).

- **Shapes** are tone levels: level k covers everything at least as dark as threshold k, so level k+1 lies inside
  level k. Shape 0 is the board (backing). Look at `out/trace.png` (image and shapes with ids) before deciding.
- **Roles**: `sheet` = the layer's material, cut out; `top` = mill only, stays at full height while the rest of the
  sheet is pocketed (two picture levels on one sheet); `pocket` = mill only; `engrave` = laser fill engrave, or a
  shallow mill pocket. Details narrower than 3 mm or smaller than 1 cm² are suggested as engraving on the layer
  behind them.
- **Moving a layer** (`offset`, mm right and up) keeps the picture's frame. What leaves the frame is cut off. In the
  strip the move uncovers, a band that touched that edge keeps reaching it (waves along the bottom); a shape away from
  the edge (a sun) leaves it empty.
- **Redrawing a layer:** the exported SVG has one stroke colour per role (red sheet, blue top, green pocket, black
  engrave). The imported drawing is kept in `overrides/` and replaces the layer's shapes, including the move it was
  drawn with, so the offset goes back to 0. Retracing does not change a redrawn layer; `revert-layer` brings the
  shapes back.
- **Objects** sit on a layer on top of its shapes, each with its own effects. `--sheet add|cut|none`: material
  added, cut out, or the sheet left as it is. `--face`: any of `top`, `pocket`, `engrave`, `outline` that fit
  together (not with a cut-out; top and pocket exclude each other). x and y are the object's centre in mm. Motifs come
  from `gcodile/data/tools/motifs/` (shared) or `private/motifs/` (personal). Use `private/` for anything personal, and placeholder
  text (`Name`) unless the owner gave you the words. A detached shape is copied to `objects/` and leaves its level
  until its object is removed.
- **Machines** decide the process: lasers get a LightBurn SVG (red hairline cut, black fill engrave), mills get
  G-code per cutter. Material comes from `gcodile/data/tools/materials.toml`; a thickness not in stock is a warning.

## Code projects in the same app

`gcodile app` also opens projects written as `job.py` (see the `mill-project-create` skill). Their steps are
different: design and settings, redraw objects, simulate, files. A job.py declares its settings with
`param("name", default, "mm", min, max, "what it does")` and its redrawable shapes with
`named("name", geometry, "what it is")` (`gcodile/params.py`). The owner changes them in the app. You do it with
`gcodile code show|set|reset|export|import|revert|simulate <project>` or `gcodile.code` from Python
(`by="agent"`). Changes are kept in `params.json` and `overrides/` next to job.py, with a history, like
`project.json`. See `docs/code-projects.md`.

## Check before saying done

1. `gcodile workflow show` lists ERROR and WARNING per layer before anything is built: fix the errors.
2. `simulate`: no ERROR. Read `out/PROJECT.md`, then look at every picture with the Read tool:
   `out/<name>_stack.png` (front and exploded: is it the picture the owner wants?), each mill layer's
   `*_milled.png` (red = the cutter cannot reach it), each laser layer's `*_burn.png`, the sheet loads.
   For a mill machine there is also `out/<machine>/viewer.html` with everything.
3. Every new file runs as an air cut (mill) or frame (laser) first. The machine stays with the human.
