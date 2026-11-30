# How to adjust a code project

A code project is a folder with a `job.py` that builds a `Job` or a `Stack`. You can change it in four ways.
The first three leave `job.py` as it is:

| You want to | Do this | Kept in |
|---|---|---|
| change a number, a text or a choice the design is built from ("the water line a bit higher") | a **setting** | `params.json` |
| choose a cutter and its rpm, feed, plunge and stepdown | **Cutter and speeds** | `params.json` (`machining`) |
| redraw one shape ("move some lines of the fish") | a **named object**, redrawn in Inkscape | `overrides/<name>.svg` |
| change how it is built | edit `job.py` | `job.py` |

After a setting, cutter or drawing change, job.py runs again with the new values and shapes. So everything derived from them is made
again: cut-outs for moving layers, pin holes, tracks, pockets, G-code, the checks and the previews.
The example is [projects/fish](../projects/fish/job.py): a fish that rides two pins in a wavy track behind a
framed window. It has six settings and three objects (`fish`, `track`, `window`).

## In the app

```bash
.venv/bin/gcodile app projects/fish
```

1. **Design and settings.** The front view, with a slider per moving layer ("see through" shows the pins,
   tracks and pockets behind the front), the settings as fields and sliders, the checks of the design, the layers
   and the 3D stack. A change runs job.py again straight away. With "simulate and check after each change" on,
   all machine files are built and checked again too.
2. **Redraw objects.** Each named object, shown in red over the rest of the picture.
   - **Download SVG for Inkscape** gives the object in mm. The page is the picture's frame. Grey is the rest of the
     picture, for reference.
   - In Inkscape, change only the red path. Use the node tool (N) to move, add or delete nodes, or draw the shape
     again with a red (`#ff0000`) stroke. An outline stays closed, and a hole is a closed path inside it. A line,
     such as a track, stays one open path. Keep the page as it is. Path > Simplify (Ctrl+L) gives fewer nodes.
   - **Load the edited SVG.** The project now uses your drawing. The blue dashed line shows the generated shape,
     for comparison.
   - **Back to the generated shape** deletes the drawing.
3. **Simulate and check**, **Machine files**: these work as for image projects. You get the files of every layer,
   the milled results, the nested sheet loads, `PLAN.md`, `viewer.html`, `STACK.md` and a zip. A plain one-part
   `Job` is milled from its own stock: it has no sheet loads (`gcodile build <project> --sheet` nests it).

The Decisions list shows every change and who made it (`app`, `cli`, `python` or an agent's name).

| Design and settings | A setting that breaks the mechanism | A redrawn fish |
|---|---|---|
| ![design](images/app-code-design.jpg) | ![warning](images/app-code-setting-warns.jpg) | ![redrawn](images/app-code-objects-redrawn.jpg) |

### Cutter and speeds

On **Design and settings**, the **Cutter and speeds** card has one row per mill cutter used by job.py.
Choose a library cutter (owned cutters are marked **(owned)**), or one defined by the job. Set rpm,
feed (mm/min), plunge (mm/min) and maximum stepdown (mm). Empty fields keep the job's own values;
where job.py leaves a value unset, the selected cutter's library preset applies. Placeholders show the
values in use. **Clear overrides** restores the whole row to job.py's settings. Laser-only jobs have no card.

Changes persist after reload, appear in Decisions, and rerun job.py. The choices apply to every operation
using that original cutter, including pockets, outlines, layer files and nested sheet files. Selecting a
cutter changes its diameter for planning, offsets, simulations and checks before files are made. The G-code
header and setup sheets show the rpm in use, including when the spindle is set by hand.

The library preset is never edited by a project override. Feed, plunge and stepdown above it still warn;
machine feed limits, spindle limits and flute length checks still report errors.

The state is keyed by the cutter id **as declared by job.py**, even when another cutter is selected:

```json
{"machining": {"flat-4mm-2f": {"tool": "flat-6mm-2f", "rpm": 18000, "feed": 1000, "plunge": 250, "stepdown": 4}}}
```

Only explicitly set fields are stored. Existing params.json files without `machining` keep their behavior.
Python callers use `code.set_machining(cp, "flat-4mm-2f", values={...}, by="python")`; an empty
`values` object clears that row. There is no machining CLI command.

### Pockets with their own depth

A pocket whose depth is a setting can name it, and can ask for an engraved label:

```python
DEEP = param("pocket_left", 8.0, "mm", 2, 14, "depth of the left pocket")
pocket = Pocket(shape, "flat-4mm-2f", DEEP, label="left", setting="pocket_left", label_at=(40, 90))
Layer("plate", 18, sheet, pockets=[pocket], depth_labels=5)  # capitals 5 mm tall
```

On page 1 such a pocket can be clicked, or reached with Tab and picked with Enter: its depth setting moves under
the front view with the pocket's size and the floor it leaves. Pointing at a pocket, its slider or field, or
moving the keyboard focus to one of them, highlights both. Esc or a click beside the pocket ends the selection. The
sketch shows the current depths and follows a slider while it moves; job.py runs when the change is made.

A pocket set so deep that it goes through belongs in `Layer.holes`, cut out of the layer's shape. It stays selectable
and linked to its setting, reads "hole" on the sketch, gets no label, and is named as a through cut on the setup sheet.

`depth_labels` writes `<layer>-depth-labels.svg` next to the G-code. The group `depth-labels` is the text as outlines,
for the laser; `milled-reference` holds the outline and pockets for lining up and is not a cut. Without `label_at`
the label sits on the pocket's floor. The labels are made from the same pockets as the G-code, so a changed depth
changes both. The SVG comes with the machine files of "Simulate and check" and in the export's zip.

## From the shell or Python

```bash
G=.venv/bin/gcodile
$G code show projects/fish                          # settings with ranges, objects, layers, what the checks find
$G code set projects/fish water_line=62 travel=50   # refused outside the declared range
$G code reset projects/fish water_line              # back to job.py's value (all without names)
$G code export projects/fish fish                   # out/objects/fish.svg (-o elsewhere.svg)
$G code import projects/fish fish fish-edited.svg   # use the redrawn fish
$G code revert projects/fish fish                   # the generated fish again
$G code simulate projects/fish                      # build and check, like `gcodile build`
$G build projects/fish                              # uses params.json and overrides/ too
```

```python
from pathlib import Path
from gcodile import code
cp = code.load("projects/fish")
code.set_params(cp, {"water_line": 62}, by="agent")
code.import_object(cp, "fish", Path("fish-edited.svg"), by="agent")
print(code.summary(cp)); code.simulate(cp)
```

## Declaring settings and objects in job.py

```python
from gcodile.params import named, param

WATER_LINE = param("water_line", 58.0, "mm", 45, 80, "top edge of the water band", step=1)
TITLE = param("title", "Name", help="text on the board")            # a text
SHEET = param("sheet", 4.0, "mm", options=[3.0, 4.0, 8.0])          # a choice
ROUND = param("round", True, help="round corners")                  # yes/no

def window():
    shape = ...                                                      # built from the settings as before
    return named("window", shape, "the window in the front")       # Polygon/MultiPolygon, or a LineString
```

- `param(name, default, unit, min, max, help, options=, step=)` returns the value to use: the default, or the value
  in `params.json`. A float default makes a number, an int a whole number, a bool yes/no, a str a text.
- `named(name, geometry, help)` returns the geometry to use: the generated one, or the redrawn one. Call it where the
  shape is made, before anything is derived from it: cut it out, offset it or union it after the call.
- Outside a code-project load (a plain import, a test) both return their defaults, so `job.py` still works on its own.
- Settings are applied while `job.py` is executed. So constants declared with `param()` at the top, and anything
  computed from them later, all see the set value.
- Keep mechanism parts derived from what they serve, so a redrawn shape keeps working. In the fish, the pins sit
  where the track crosses two x positions, and the keel that carries them is built from the pins. A redrawn track
  moves the pins, and a redrawn fish keeps its keel.

## What the checks say about a change

On every change, the design checks run (stack, motion and objects). The simulation then checks the machine files.
They warn, for example, when:
- the track shows through the window (`the track for fish shows from the front`)
- the pins are drawn off their track, or the pin holes are not inside the moving layer with 1 mm of material around them
- a layer reaches outside the frame (the outline of the back plane)
- a layer falls apart into separate pieces, or a push levers the pins too hard
- a redrawn object in a stack has inside corners or gaps tighter than the cutter radius
  (`fish (redrawn): 2 inside corners ... tighter than the 2 mm radius of flat-4mm-2f`). Round them in the drawing.
- `job.py` fails with a value. You see the error and the line, and the settings stay editable, so set the value back.

## Applying it to an existing project (also a private one)

A project in `private/<name>/` works the same way. Its `params.json` and `overrides/` stay in the gitignored folder.
To make an existing `job.py` adjustable:

1. Import the helpers: `from gcodile.params import named, param`.
2. Turn the constants you want to change into settings. Keep the name, and add a range and a short description:
   `BOARD_EDGE = 90.0` becomes
   `BOARD_EDGE = param("board_edge", 90.0, "mm", 70, 110, "top edge of the name area")`.
   Nothing else changes. Code that reads `BOARD_EDGE` gets the set value.
3. Name the shapes you want to redraw, where they are made. Change `return Polygon(pts)` in `boat()` to
   `return named("boat", Polygon(pts), "the boat, seen from the front")`. A track's centre line is
   `named("track", LineString(...))`.
4. If a shape carries a mechanism (pins, an axle), compute those positions from the named geometry, or check them
   with the warnings above after redrawing.
5. Open it: `gcodile app private/<name>`, or `gcodile code show private/<name>`.
