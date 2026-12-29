# Plates: the workbench

A plate is one board with icons, letters and simple shapes on it: a door sign, a name plate, a tool board.
Like LightBurn's layers, **every colour is one operation for the whole plate**. You place objects, give each one a
colour, and set per colour what the machine does with it and how deep it goes. The workbench then shows the result,
the checks and the job steps in order.

```bash
.venv/bin/gcodile app                      # "New project", kind "plate"; or open one: gcodile app projects/sign
```

## The screen

| Part | What it does |
|---|---|
| **Plate** (left) | Mill, material, nominal and **measured** thickness, stock size, cutter. Under "Overcut, tabs, feeds, direction, air frame": the overcut into the spoilboard, the tab spacing, rpm, feed, plunge and stepdown (empty = the cutter's preset), the cutting direction, and the **air frame** (each mill file first traces the outer bound of its cuts 3 mm above the board, nothing is cut, then waits 3 s: time to press stop). |
| **Laser** (left) | Shown once a colour is a laser operation: the laser (the first that takes LightBurn files, or one you pick), and when both machines work the plate the order, the alignment marks and whether the board has a squared edge. See "Mill and laser" below. |
| **Library** (left) | Icons (the motif libraries `gcodile/data/tools/motifs/` and `private/motifs/`, and the bundled icon sets, with a search and a "fits the cutter" filter), "Import an SVG…", letters (a font and the cap height in mm) and shapes (rectangle, circle, ellipse, hexagon, slot). Click one to place it in the middle, or drag it onto the plate. A new object gets the colour marked ● in the colour table. |
| **Plate view** (middle) | Design: the objects in their colours, on a 10 mm grid, with the origin. Drag an object to move it (1 mm steps). Red hatching shows details narrower than the cutter, which are lost. Result: what the colours mill, worked out from the shapes. 3D: the same, tilted. |
| **Job steps** (below) | The setups in order: clamp and zero, one step per cutter file with its operations, then break the tabs. |
| **Colours = settings** (right) | Per colour: made or not, the colour, a name, the operation and the depth (with quick depths 0.5, 1, 2 and 4 mm), or for a laser colour its LightBurn layer. The last column counts the objects. |
| **Selection** (right) | Position (centre), scale, turn, mirror and colour of the selected object, plus the text and font or the size of a shape. An SVG with several colours lists them under "Colours in this SVG", each with the plate colour it goes to. |
| **Checks** (right) | The quick checks, with a one-click fix where there is one (e.g. "Scale tiny to 470 %" for letters too fine for the cutter). |

"Simulate and check" (step 2) writes the files and reads them back, as for every other project: the G-code checker
and the milled-result simulation. Step 3 has the files and a zip.

## Operations

| Operation | Depth | What the mill does |
|---|---|---|
| Pocket | per colour | clears the inside of the shapes |
| Top level (pocket around) | per colour | clears the plate around the shapes inside the outline, so they stand up |
| Engrave line (groove) | per colour | the cutter runs along the outline of the shapes |
| Hole | through | clears the shape through the board |
| Cut out, tabs | through | cuts around the outside, with tabs; shapes of this colour combine even-odd, so one inside another is a hole |
| Laser: engrave area (Fill) | – | the laser scans the shapes (LightBurn layer 00 by default) |
| Laser: engrave line | – | the laser follows the outlines, or the strokes of single-stroke letters (layer 01) |
| Laser: cut | – | the laser cuts along the outlines (layer 02) |
| Off | – | kept in the design as a guide, not made |

Single-stroke letters are lines, not areas: they can be a pocket or an engrave line, and both run the cutter centre
along the strokes to the colour's depth (a groove as wide as the cutter). Any other operation on them is an error.

Through depth = the measured thickness (the nominal one until you measure) + the overcut (0.8 mm by default, at most
the mill's `max_spoilboard_cut`). A depth that leaves less than 1 mm of board is an error.

The order in a file: pockets shallow to deep, raised areas, grooves, holes, the outline last, so the plate stays
whole until the end. One `.nc` file per cutter; give a colour its own cutter (Python or the CLI: `tool=...`) and the
plate gets one file per cutter, detail cutters first.

## Mill and laser

Laser colours are not made here: the build writes `out/<plate>_laser.svg` for LightBurn, the size of the board (X0 Y0
= its front-left corner), **one colour per LightBurn layer**. Power and speed stay in LightBurn, set per layer; the
setup sheet lists which plate colours land on which layer. LightBurn's tool layers are never burnt: T2 holds the
board's outline, T1 the alignment marks (mill first). The layer colours are LightBurn's defaults (VERIFY in yours).
A layer does one thing, so a Fill and a Line colour on the same layer is an error, and so are laser cuts on two
layers. The build reads the SVG back like any other laser file and simulates the burn (`<plate>_laser_burn.png`).

A plate on both machines runs in one of two orders:

| Order | How the two line up |
|---|---|
| **Mill first** (default) | The mill cuts two shallow marks A and B (0.6 mm, ESTIMATE) in the waste, in opposite corners, along with the plate. The plate stays in the board (tabs), the board goes to the laser, and LightBurn's Print and Cut aims the red dot at the two milled marks (T1 has them at the same coordinates). |
| **Laser first** | Only with a squared board edge. The laser burns marks A and B (layer 09) with the art; the mill then zeroes X Y on mark A (Grbl `G10 L20 P1 X.. Y..`) and checks on mark B that the board lies square. Laser cuts before the mill are warned about: pieces can shift. |

The marks need about 4 mm of waste plus the cutter's clearance from the outline; with too little, the checks say so
and offer to turn them off. Without marks the laser is placed by the board's front-left corner, as exact as the board
is square. A laser burn on a pocket floor is warned about: the laser is focused on the top.

## Your own SVG, icons and letters

**An SVG of your own** ("Import an SVG…", or `gcodile plate import`) is copied into the project (`objects/`) and
split by colour, painted in order like the picture: a later fill covers the colours under it, and a **white** fill
covers everything under it (white = untouched board, e.g. the middle of a ring). Closed outlines count as shapes too.
The largest colour gets the colour marked ●. Each other colour goes to the plate colour with the same rgb, or to a new
plate colour that is "Off" until you give it an operation. Change the mapping under "Colours in this SVG" (CLI:
`object <project> <id> part:#ff0000=C03`). Use mm in the SVG (`width="60mm"`); Inkscape files work as they are.

**Icon sets** are bundled, read-only and offline: `game-icons/<name>` (game-icons.net, CC BY 3.0) and
`phosphor/<name>` (Phosphor Icons, MIT), a curated subset in `gcodile/data/tools/icons/`, each set with its licence file, and
author and source of every icon in `gcodile/data/tools/icons/index.json`. They are 40 mm across at scale 1; the library marks
those that are too fine for the cutter at that size (⚠). A plate that uses a CC BY icon gets the credit line on its
SETUP.md (and in the library). `scripts/fetch_bundled.py` fetches the icons and fonts again from pinned commits.

**Fonts**, by purpose:

| Font | For | |
|---|---|---|
| `sans` | pocketed or raised letters | DejaVu Sans Bold (ships with matplotlib) |
| `stencil` | letters cut through: bridges keep the middles of o, a, e | Allerta Stencil (OFL, `gcodile/data/tools/fonts/`) |
| `stroke` | small text: single-stroke lines, a groove as wide as the cutter | Hershey Simplex (`gcodile/data/tools/fonts/futural.jhf`) |

With the 4 mm cutter, sans letters for a pocket want about 14 mm cap height (ESTIMATE). When letters are too fine,
the checks offer both fixes: scale up to the size that fits, or single-stroke letters.

## Layered pieces

Mode **Layered piece** (Plate card) turns the plate into a picture of several sheets back to front, with moving
parts: a boat that rides on the waves, a wheel that turns, a slider. It uses the same stack as layered code
projects (`gcodile/stack.py`, see [code-projects.md](code-projects.md)), so the motions get the same derived parts.

- The plate's X and Y become the **frame** that all layers share (X0 Y0 front-left). Each layer's G-code is
  zeroed on the front-left corner of that layer's cut (where the cutter reaches furthest left and front), not of its board; the job steps say where that lies. The first switch makes the plate
  the back layer, every object on it.
- **Layers** (left, front on top): name, thickness, laser, "beside" (in the same plane as the layer behind it, like a
  disc turning in its frame), what it does (⟳ turns, ↔ slides, ⤳ rides a track) and how many objects are on it.
  The radio button picks the layer you edit: new objects go onto it, objects on other layers are faded. Below the
  table: measured thickness, material, ↑ front / ↓ back, remove (only empty layers), and the motion with its values.
- Every layer is made like a plate of its own from its objects, with the same colours = operations. The cut-out
  colour gives its outline; a layer without one has the back layer's (the back layer itself is the whole frame).
  A laser layer is cut on the laser: laser cuts and the cut-out colour make its outline, laser fills and lines are
  engraved. Grooves and single-stroke lines are not made on a layer yet (an ERROR says so).
- Motions: **rotary** (axle at X, Y, a dowel glued into the seat layer), **linear** (travel dX, dY), **pintrack**
  (two pins in the layer ride a track in the seat: a groove of the given depth, or a slot when empty). New motions
  start from the layer's objects: the axle at their centre, the pins on the widest run through the material, a
  3 mm groove (ESTIMATE). The stack works out the rest: the cut-outs the parts sweep, the axle and pin holes, the
  track, the dowels to buy.
- **3D** shows the stack, with a slider per moving layer and "see through" for pins, tracks and pockets. Result shows
  the active layer.
- "Simulate and check" builds one folder per layer (`01-back/`, `02-boat/`, ...) with its G-code or laser SVG and
  SETUP.md, nests them on boards (PLAN.md) and writes STACK.md with the assembly. The job steps end with an assembly
  step.

Going back to one plate works while all objects sit on one layer.

## From the shell and Python

The app is a thin layer over `gcodile/plate.py`. The same operations run from the shell and from Python, on the same
`project.json` (with `"kind": "plate"`):

```bash
.venv/bin/gcodile plate new private/sign --width 250 --length 120 --thickness 8
.venv/bin/gcodile plate set private/sign measured=8.15
.venv/bin/gcodile plate place private/sign text:WORKSHOP size=30 y=60
.venv/bin/gcodile plate place private/sign shared/star x=40 y=90 colour=C02
.venv/bin/gcodile plate place private/sign "text:Lia" font=stroke size=8 x=200 y=20
.venv/bin/gcodile plate place private/sign game-icons/anchor x=210 y=80 scale=1.2
.venv/bin/gcodile plate import private/sign logo.svg x=60 y=60            # split by colour
.venv/bin/gcodile plate object private/sign logo part:#ff0000=C03         # its red goes to colour C03
.venv/bin/gcodile plate colour private/sign C02 depth=3
.venv/bin/gcodile plate add-colour private/sign op=laser-fill name=burn rgb=#5d4037
.venv/bin/gcodile plate colour private/sign C07 layer=03                  # its LightBurn layer
.venv/bin/gcodile plate set private/sign order=mill-first marks=yes
.venv/bin/gcodile plate show private/sign
.venv/bin/gcodile plate layer-add private/toy name=boat thickness=4    # layered mode, one more layer in front
.venv/bin/gcodile plate place private/toy game-icons/sailboat layer=L2
.venv/bin/gcodile plate layer private/toy L2 motion=pintrack depth=3 seat=L1
.venv/bin/gcodile plate layer-remove private/toy L3                    # only an empty layer
.venv/bin/gcodile build private/sign        # = gcodile plate export
```

Personal plates (names, gifts) go under `private/`, which is never committed.

## Machine settings

The **Machine settings** tab (in the header, and as the last step of every project) shows the machine profiles
(`gcodile/data/machines/*.toml`) and the cutter library (`gcodile/data/tools/mill.toml`) with the note each value has in the file. **VERIFY**
and **ESTIMATE** mark values nobody has measured yet. For a laser, it shows which SVG colour lands on which
LightBurn layer. Power, speed and passes stay in LightBurn.

A change is kept as a **local settings overlay**, the same way the app keeps other local things (`private/`):

- `private/settings/machines/<id>.toml` and `private/settings/tools/<library>.toml` hold only the changed keys. The
  folder is gitignored and gets its own `.gitignore`.
- The shipped files stay as they are. Every load of a machine or tool library lays the overlay over them, so builds,
  checks, the CLI and the app all use it. `GCODILE_SETTINGS` points at another folder (the tests use an empty one).
- "reset", an empty number field, or the shipped value again removes the key. Deleting the file goes back to the
  shipped profile.
- Every build that uses a changed value says so (INFO). A feed, plunge, stepdown or rpm above the shipped library
  is allowed, because the owner set it on purpose, but every build that uses it warns.

To make a change for everybody, edit the shipped file in a commit instead.

### Project spindle speed

Under **Overcut, tabs, feeds, direction, air frame**, set **RPM** alongside the feeds. An empty RPM uses the selected
cutter's library preset. The value is saved in the project's mill settings and applies to every mill operation,
including alignment marks and files for layers and nested sheets. The G-code header and setup sheets
state the rpm actually used. Existing projects without this field keep the library rpm.

These project settings leave the library unchanged. Above-preset feed, plunge and stepdown warnings and
machine spindle/feed limits and flute length errors remain active. Image projects offer the same RPM
field in the **Process** step's mill settings.

### Conventional or climb

**Direction** in the same place says how the walls that stay are cut: outlines, holes and pockets, not grooves (a groove
is cut both ways at once, one on each wall). `conventional` is the default. `climb` often leaves a cleaner edge, but the
cutter can grab the part: clamp firmly and make a test cut first; the setup sheet says so too. Image projects have the
same setting. In `job.py` it is `direction="climb"` on a `Profile` or a `Pocket`; on a `Stack` it covers the outlines,
holes and motion tracks, and your own pockets keep theirs. The app's milling guide shows the difference.
