---
name: mill-project-create
description: Take a mill project from idea to checked G-code with gcodile - goals, design choice, vector artwork, layer stack and moving parts, operations, build, milled-result and preview review, nested sheets, plan and viewer, setup sheets. Use when asked to design, plan or make anything to be milled, including layered pictures, gifts, signs and parts.
---

# From idea to G-code on the mill

The road has eight stops. Do them in order; each one ends with something written down or looked at.
Commands run from the repo root with `.venv/bin/...`.

Starting from an image (a picture to turn into layers, some on the laser, some on the mill)? Use the
`image-workflow` skill: `gcodile workflow` and the browser app (`gcodile app`) do the tracing, layers, material,
process, simulation and files, on a `project.json` the owner can open too. This skill is for projects written
as `job.py`.

## 1. Where the project lives

- Normal projects: `projects/<name>/job.py`. Their `out/` is generated and gitignored.
- **Personal projects** (gifts, real names, dates, family photos): `private/<name>/`. The whole of `private/` is
  gitignored. Nothing from it goes into commits, PRs, issues or chat summaries; describe it generically there.
  If `private/` does not exist yet, create it with a `.gitignore` containing `*` before writing anything else.
- Use a placeholder (`Name`) for text you were not given. Never invent names, dates or other personal details.

## 2. Goals before shapes

Write a `README.md` next to `job.py` first, with:
- **What it should achieve:** who it is for, where it goes, what makes it delightful, how long it must last.
- **Safety for the user:** children mean no small parts (anything that fits the 31.7 mm small-parts cylinder; a flat
  piece whose `shapes.min_width` is above that never fits), no protruding rods or knobs, rounded corners
  (`shapes.soften`), toy-safe finish (EN 71-3). No magnets unless the owner asks for them; then only closed inside
  pieces too big to swallow (`pieces.magnet_piece`), glued with epoxy, and the README says to hang it out of reach.
- **What the machine can do:** read `gcodile/data/machines/<id>.toml` (work area, clamping area, spindle) and
  `gcodile/data/tools/<library>.toml` (feeds, stepdowns; only cutters with `owned = true` are in the workshop). Only 2.5D:
  profiles, pockets, holes, from the top. Side holes, undercuts and back-face features need a different design.
- **What material is there:** `gcodile/data/tools/materials.toml` lists the sheet materials, the thicknesses in stock and the board
  size. Design with those thicknesses and the owned cutters; anything else makes the build warn and is a purchase.
- If there are several candidate designs, compare them against these goals in a table and say why one wins.

## 3. Geometry and artwork (shapely, picture coordinates)

- mm, X right, Y up, origin at the bottom-left of the finished piece, seen from the front.
- Build shapes in Python: `Point(x, y).buffer(r)`, `box(...)`, `shapes.cubic_bezier` for smooth lines,
  `shapes.text(s, cap_height, font=path)` for lettering (counters become holes), unions and differences.
- **Design for the cutter:** a pocket cannot reach corners tighter than the tool radius, and an inside cut leaves them
  rounded. Run `shapes.soften(shape, r)` with r a little above the tool radius on small motifs (stars, crescents),
  and keep webs and strokes at least 1.5 x the tool diameter. The milled preview of the build shows in red what the
  cutter still cannot reach.
- Keep every artwork parameter (sizes, positions, text, sheet thicknesses) as a named constant at the top of `job.py`,
  with `VERIFY` / `ESTIMATE` on anything that is not measured.
- **Make it adjustable without code** (see `docs/code-projects.md`, example `projects/fish/job.py`):
  - Declare the constants the owner may want to change as settings, with a unit, a range and a short description:
    `WATER_LINE = param("water_line", 58.0, "mm", 45, 80, "top edge of the water band", step=1)`
    (`from gcodile.params import named, param`). Pick ranges where the design still works.
  - Name each shape the owner may want to redraw, where it is made: `named("fish", shape, "the fish, seen from the
    front")`. This works for outlines and windows (polygons, holes allowed) and for paths such as a track's centre
    line (`LineString`). Derive cut-outs, offsets and unions after the call, so a redrawn shape gets them too.
  - Derive mechanism parts from what they serve, so a redrawn shape keeps working: pins where the (named) track
    crosses their x positions, a keel or carrier built from the pins.
  - The owner then changes them in the app (`gcodile app projects/<name>`) or you do it with
    `gcodile code set|export|import|revert`. The changes go to `params.json` and `overrides/`, never into `job.py`.
    Use `by="agent"` from Python.

## 4. Layers and moving parts (`gcodile.stack`)

A layered piece is a `Stack` of planes, back to front. A plane is a `Layer` or a tuple of layers that sit side by side
at the same depth (a disc and the spacer around it).

```python
from gcodile import Layer, Rotary, Linear, Stack
from gcodile.ops import Pocket

Stack("name", "shapeoko-3-xxl", [
    Layer("back", 6, outline),
    (Layer("disc", 4, disc, motion=Rotary(center, axle=6, seat="back")),
     Layer("spacer", 5, outline)),                       # its opening is derived from the disc
    Layer("front", 3, outline.difference(window),
          pockets=[Pocket(text_shape, "flat-2mm-2f", 1.2, label="name")],
          paint=[(text_shape, "#f7f4ec")]),
], stepdown=2.5, feed=800, plunge=300, positions=(0, 0.25, 0.5))
```

- Every full-size layer should carry the frame band, so the stack glues solid all round and each sheet is one piece.
- `Stack(material="multiplex")` names the sheet material from `gcodile/data/tools/materials.toml` for every layer;
  `Layer(material=...)` overrides it for one layer.
- `Rotary(center, axle, seat, play, fit, clearance)` and `Linear(travel, clearance)`: the stack cuts the swept area plus
  clearance out of the other layers in the plane, and makes the axle's glue hole (seat), running hole (moving layer)
  and clearance holes in between. A push rod is drawn as part of the sliding layer; its sweep cuts the channel.
- `PinTrack(path, pins, travel, seat, pin, depth)`: two dowels glued into the layer ride a groove (`depth`) or slot
  along `path` in the plane just behind or in front, so a wavy path rocks a pushed boat. The stack drills the pin
  holes, cuts the track and warns when the track shows, when a push levers the pins too hard (keep below 1.4) or the
  track is steeper than about 25 degrees. Draw the moving layer with its pins on the path.
- `positions` takes numbers (every motion) or `{layer name: position}` for independent motions (a wheel and a boat).
- Layers beside a moving layer must be 0.5–1.5 mm thicker than it (axial play). The stack warns otherwise.
- `pockets` are recesses in the front face (painted motifs, lettering). `paint` is colour for previews and templates.
- Each layer is milled front face up, so no mirroring is needed. A layer with `back_pockets` instead (recesses in the
  back face, e.g. for iron plates behind a magnet board) is milled back face up and mirrored; not both on one layer.
- `Layer(machine="omtech-max1060", engrave=areas)` makes a layer on the laser: its outline and holes are cut, `engrave`
  is burned dark (fill). The build makes it a laser job like the image workflow's (`gcodile/laser/`): the SVG for
  LightBurn, read back and checked, a simulated burn preview (`*_burn.png`) and SETUP.md.
- Loose pieces (`Stack(pieces=[...])`) are milled on the nested sheets with the layers: e.g. magnetic letters from
  `gcodile.pieces` (`letter`, `shape`, `magnet_piece`, `row`). `Piece.at` shows a piece in the picture previews.

Single-sheet projects use a plain `Job` with `Profile` / `Pocket` operations instead (see `projects/heart/job.py`).

## 5. Operations and values

- The stack makes them: pockets first, then holes and windows (inside profiles, tabs on loose waste),
  the outline last (outside profile with tabs). One `.nc` file per tool.
- Through cuts go `overcut` (0.8 mm) into the spoilboard; never more than the profile's `max_spoilboard_cut`.
- **Never above the library:** feeds, plunge rates and stepdowns at or below `gcodile/data/tools/mill.toml`. For first runs use the
  cautious values the heart uses (2.5 mm stepdown, 800 mm/min, plunge 300 with the 4 mm cutter).
  Only the owner may ask for more.

## 6. Build and check

```bash
.venv/bin/gcodile build private/<name>        # or projects/<name>
```

- The build must show no `ERROR` and no `WARNING`. The checker re-reads every `.nc`: limits, rapids in the material,
  feeds, spindle, and the real depth per pass measured by simulation. The milled result warns when a detail is lost
  (more than a rounded corner), the plan when a sheet thickness is not in stock or a cutter is not owned.
- Besides the per-layer files the build nests all parts onto boards (`out/sheets/`, one job per sheet load) and writes
  `out/PLAN.md` and `out/viewer.html`. `--sheet WxH` plans for an offcut instead of the library's board size.
  A plain one-part `Job` is milled from its own stock and not nested unless `--sheet` is given.
- Re-check any file on its own: `.venv/bin/gcodile check file.nc --machine <id> --stock WxDxT --tool <tool>`.
- `gcodile code show <project>` prints the settings, objects, layers and the design checks without building.
  After you change a setting or redraw an object, read its warnings: a track that shows, pins off their track,
  pin holes without material around them, a part outside the frame, inside corners tighter than the cutter.
- Code changes to gcodile itself need `.venv/bin/python -m pytest -q` green.

## 7. Look at every preview

Open each image with the Read tool. Do not call anything done before you have looked at all of them.

- `out/<name>_stack.png`: front views at every motion position (does the motion show what it should, is anything
  hidden that should show, or visible that should hide, like an axle or a window edge?) and the exploded view
  (order, thicknesses, what goes where).
- `out/<name>_pieces.png`: every loose piece, its relief and the magnet inside; `out/NN-<layer>/NN-<layer>_burn.png`
  of a laser layer: what is engraved and cut.
- `out/NN-<layer>/*.png`: toolpath and the simulated stock after each file. Shape and size right, tabs present,
  holes and windows through, nothing outside the stock.
- `out/NN-<layer>/*_milled.png`: the milled layer, top view and 3D, compared with the design. Red is what no cutter
  reaches: pockets complete (no missing letter parts), no notch or slit lost.
- `out/sheets/S<n>-*/`: the nested sheet loads, same previews. Parts inside the margin, apart from each other.
- `out/viewer.html`: open it (or screenshot it with a headless browser) and go through every tab.
- `out/<name>.svg` and `out/NN-<layer>/NN-<layer>.svg`: render them
  (`inkscape f.svg --export-type=png --export-dpi=60 --export-background=white --export-filename=f.png`) and look.
- Fix the design and rebuild until all of it looks right.

## 8. Hand-off

- `out/STACK.md` (layers, stock sizes, derived features, assembly) and one `SETUP.md` per sheet: check that each names
  the right machine, sheet thickness and tool.
- `out/PLAN.md`: boards to buy or take, sheet loads in milling order, tool changes, milling time (ESTIMATE). Put the
  numbers the owner asked for into the project README.
- The project README lists the `VERIFY` items (sheet thicknesses, axle diameter, fits) and the open questions for the
  owner, plus test cuts to make first (e.g. a scrap piece with the axle holes).
- Every new file runs as an air cut first (see the setup sheet). The machine stays with the human.
