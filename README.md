# gcodile

A code-first toolchain for DIY projects on CNC mills and lasers. It takes an idea, an image or an
AI session and turns it into a machine-ready file. Before anything runs, it checks the file
independently, simulates a preview and writes a setup sheet for the workshop.

```
idea / image / AI session ──► design (geometry) ──► operations ──► G-code / laser files
                                                                      │
                     setup sheet ◄── preview ◄── simulation ◄── check ┘
                          │
   plan: material, nested sheets, tool changes, time ──► viewer.html (everything, in the browser)
```

The toolchain is machine-agnostic. Each concrete machine is a small profile in `gcodile/data/machines/`, so the same
design can go to any mill or laser that has a profile. Everything is plain text or Python, so an AI
assistant can write, change and verify each step, and git keeps every version.
See [ROADMAP.md](ROADMAP.md) for where this is going.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/gcodile machines                 # list machine profiles
.venv/bin/gcodile build projects/heart     # build a project (--air-frame: trace the outer bound in the air first;
                                           # --arcs: G2/G3 for runs of short cuts on an arc)
.venv/bin/gcodile app projects/waves       # the image workflow in the browser (127.0.0.1)
.venv/bin/gcodile app projects/fish        # a code project in the browser: settings, redraw objects, motion
.venv/bin/gcodile app                      # "New project" -> plate: icons and letters on a board, colours = operations;
                                           # "Milling guide": speeds, depths, cutters, materials, faults, in pictures
.venv/bin/gcodile inlay tests/fixtures/inlay-notch.json --out /tmp/notch   # V-carve inlay: pocket and plug
.venv/bin/python -m pytest -q                     # without the slow tests; all: -m "not bench" (nightly in CI)
```

Output in `projects/heart/out/`:

| File | Purpose |
|---|---|
| `viewer.html` | Everything below with pictures, in one page: open it in a browser, straight from disk |
| `heart.nc` | G-code for the machine, the heart on its own piece of stock |
| `SETUP.md` | Setup sheet: machine, stock, tool, zero point, check results, milled result |
| `heart.png` | Preview: toolpath and simulated stock |
| `heart_milled.png` | The milled result simulated from the G-code (top view and 3D), red where the cutter cannot reach the design |
| `heart.svg` | Part outline as SVG (Estlcam, Inkscape, LightBurn) |
| `PLAN.md` | Plan: material, the files in milling order, tool changes, run time, what is not in stock |

The heart is one part on its own stock, so it is not nested. `gcodile build projects/heart --sheet` also nests it
onto a standard sheet: `sheets/S1-multiplex-8mm/`, one job per sheet load with G-code per tool and its own SETUP.md,
and PLAN.md then lists the sheets and sheet loads.

A build uses all CPU cores: the layers of a stack, the sheet loads and the laser files are made side by side in
worker processes, while the main process draws the previews. The files are the same as one after the other;
`GCODILE_WORKERS=1` builds them that way (`GCODILE_WORKERS=4` sets the number of workers). A script that calls
the build from Python needs the usual `if __name__ == "__main__":` guard to use the workers; without it, it builds
one after the other.

Check any `.nc` file, e.g. one made in Estlcam or Fusion:

```bash
.venv/bin/gcodile check my.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f --preview preview.png
```

`--origin X,Y` says where X0 Y0 lies, in mm from the stock's front-left corner (default `0,0`), e.g. `11,11` for
a stack layer with a 15 mm margin whose outline a 4 mm cutter cuts (its setup sheet names the numbers).
Any move below X0 or Y0 is an error: with GRBL soft limits on, a zero near the machine's front-left limit stops
such a job with an alarm before it moves.

### Zero point and air frame

Z0 is the stock top. X0 Y0 depends on what is milled:

- a plain `Job`, a plate and a nested sheet load: the front-left corner of the stock (sheet loads keep their margin
  to the sheet edge);
- a layer of a stack, and the layers of the workflow app: the front-left corner of the cut's outer edge, where the
  cutter reaches furthest left and front (for an outside outline: two cutter radii left of and in front of the part).
  Every file of the layer, one per cutter, shares it, and no move goes below X0 or Y0. The margin only sizes the
  board, the part sits in its middle.

The setup sheet and the G-code header name the zero of each file.

The **air frame** (off by default) makes the start of a mill file trace the outer bound of its cuts once,
3 mm above the stock (nothing is cut; a spindle switched on by hand keeps running, one set by the G-code starts
after the frame), then wait 3 s before the job: watch that it stays on the stock and clear
of the clamps, and press stop if not. It is `Job.air_frame` / `Stack.air_frame` in code, `gcodile build
--air-frame` for code projects, and the "air frame" box in the mill settings of the workflow app and of a plate.

**Arc output** (off by default, not yet run on a machine) writes runs of short cutting moves that lie on an arc as
G2/G3: each arc stays within 0.002 mm of the moves it replaces (plus the 0.001 mm the coordinates are written to),
turns at most a quarter circle, and keeps Z linear along it; everything else stays lines. The B2 lettering drops
from 45 000 to 16 000 lines. It is `Job.arcs` / `Stack.arcs` in code and `gcodile build --arcs` for code projects,
and only for a machine whose profile has `arcs = true`. The checker reads arcs in pieces whose chords stay within
0.005 mm of the arc (`gcode.CHORD_TOL`).

## From an image: the workflow app

`gcodile app` opens a local web app (127.0.0.1, nothing leaves the machine) that walks from an image to machine files.
Every step shows what the tools suggest; you decide, change it, run it again and see the result:

1. **Image and shapes.** The image is traced into tone levels (`gcodile/trace.py`): level k covers everything at least
   as dark as its threshold, so darker levels lie inside lighter ones. Thresholds, smoothing and size are yours to set.
2. **Layers.** How many sheets, back to front, and which levels go on which sheet, in a role: `sheet` (cut out),
   `top` (mill: stays, the rest of the sheet is pocketed, so one sheet shows two levels, like two layers of waves),
   `pocket`, `engrave`. Click single shapes to move them; details too thin to cut are suggested as engraving.
   A layer can be **moved** up, down or sideways inside the picture's frame. What leaves the frame is cut off. A band
   that touched the frame's edge keeps reaching it; anything else leaves the uncovered strip empty. A layer can be
   **redrawn**: download it as an SVG in mm (red = sheet, blue = top level, green = pocket, black = engrave), edit it
   in Inkscape and load it back. The drawing (`overrides/` next to `project.json`) then replaces the layer's shapes,
   until you go back to the shapes. A 3D view of the stack turns and explodes.
   **Objects** are placed on a layer on top of its shapes: a motif from the shared library (`gcodile/data/tools/motifs/`: cloud,
   star, heart, moon, bird, sun, tree, flower, drop) or the private one (`private/motifs/`, never committed), text, or a
   traced shape taken out of its level ("Make objects") to move it freely. Each one has a position, scale, rotation
   and mirror. Each also has its own combination of effects: on the sheet it is added, cut out, or leaves the sheet as
   it is; on the face it can also be a top level, a pocket, engraved, or an engraved outline. The checks say when an
   object is too fine for the cutter.
3. **Material** and thickness per layer, from `gcodile/data/tools/materials.toml`, with what is in stock.
4. **Process.** The machine per layer: the laser cuts and engraves (an SVG for LightBurn: red hairline = cut, black
   fill = engrave), the mill cuts with tabs, pockets and engraves (G-code per cutter). Mill and laser settings.
5. **Simulate and check.** All files are written and read back: G-code checker and milled result for the mill,
   laser checker and burn simulation for the laser (`gcodile/laser/`), nesting onto boards, plans, a front and
   exploded view of the whole stack. Problems are listed per layer and sheet load.
6. **Machine files.** Sheet loads in order with their files and setup sheets, `PROJECT.md`, and a zip of everything.

The project is a folder (`projects/<name>/`, or `private/<name>/` for personal ones) with a readable `project.json`
that holds every decision and a history of them. The app is a thin layer over `gcodile/workflow/`: the same steps run
from the shell (`gcodile workflow new|trace|suggest|layer|assign|settings|simulate|export|show ...`) and from Python,
so an AI assistant can plan and continue the same project (skill `image-workflow`), and `gcodile build` builds it like
any other project. Example: [projects/waves](projects/waves/project.json), sun and two layers of waves; the waves share
one 8 mm mill sheet with two levels, the back and the sun layer are laser cut.

## Adjusting a code project: settings and redrawn objects

A `job.py` can declare what may be changed without editing it (`gcodile/params.py`):
settings with `param("water_line", 58.0, "mm", 45, 80, "top edge of the water band")`, and named objects with
`named("fish", shape, "the fish")`. The app opens code projects too (`gcodile app projects/fish`). It shows the
settings as fields and sliders, the front view with a slider per moving layer, the 3D stack, the checks, the
simulation, the plan and the files. A named object can be downloaded as an SVG in mm, redrawn in Inkscape and loaded
back. Every change runs `job.py` again, so cut-outs, pin holes, tracks, pockets, G-code and checks follow. The
checks warn when a change breaks something: a track that shows, pins off their track, a part outside the frame,
inside corners tighter than the cutter.
Values and drawings are kept next to `job.py` in `params.json` (with a history of who changed what) and
`overrides/<name>.svg`. The same operations run from the shell (`gcodile code show|set|reset|export|import|revert|simulate`)
and from Python (`gcodile.code`), and `gcodile build` uses them too.
See [docs/code-projects.md](docs/code-projects.md). It also says how to make an existing project adjustable.

## Plates: the workbench

A plate is one board with icons, letters and shapes on it (a door sign, a name plate). The app's workbench works
like LightBurn's layers: every colour is one operation for the whole plate (pocket, top level, engrave line, hole,
cut out with tabs, laser fill, laser line, laser cut, off) with its depth or LightBurn layer. Place objects from the
library by click or drag, move them on the plate, and see the result, the checks (with one-click fixes for letters too fine for the cutter) and the job steps in order.
Import your own SVG, and each of its colours becomes a plate colour. Bundled icon sets (game-icons.net, Phosphor; offline,
licences in `gcodile/data/tools/icons/`) and three fonts (bold sans, stencil, single stroke) are built in.
Through cuts follow the measured board thickness. The same operations run from the shell (`gcodile plate
new|show|set|colour|place|object|simulate|export`) and from Python (`gcodile.plate`), and `gcodile build` builds a
plate. Laser colours go to LightBurn in a hand-off SVG, one colour per layer; with both machines, alignment marks in
the waste line the laser up on the mill (mill first) or the mill on the laser (laser first, squared board).
Mode "Layered piece" stacks several plates back to front with moving parts (turning, sliding, riding a track),
on the same stack as layered code projects: one setup per layer, the axles, pins and tracks worked out.
See [docs/plates.md](docs/plates.md).

The **Machine settings** tab shows and changes the machine profiles, the cutter library and the materials, with
their VERIFY and ESTIMATE marks, and the LightBurn layer of each laser colour. Changes are a gitignored local overlay
in `private/settings/` (or the folder `GCODILE_SETTINGS` names); the shipped files stay as they are, and a feed above
the library warns on every build. Inkscape's **Extensions > G-Codile > Settings** shows and changes the same values.

## Inkscape extension (first version)

Draw in Inkscape, mark each shape as cut out, hole, pocket or engraved line (Extensions > G-Codile), and make a
checked router file with a preview and a setup sheet. The page is the board. Install with `inkscape/install.sh`;
the extension calls `gcodile package <job.json> --out <dir>`. See [docs/inkscape.md](docs/inkscape.md).

## Laser files from the shell

Any SVG or engrave image, from gcodile or from other software (LightBurn convention: red hairline = cut,
everything else = engrave, mm). Locations are in mm from the top-left corner, as Inkscape shows them; exit 1 on an
`ERROR`.

```bash
gcodile laser check design.svg --machine omtech-max1060     # or --bed 400x300: open/duplicate cuts, gaps, tiny parts, text
gcodile laser check photo.png --width-mm 80                  # resolution, contrast, background, detail vs. the beam
gcodile laser burn design.svg --area 6,14,96,42 --mode jarvis,gray,line --beam 0.08,0.15 --max-power 0.5
gcodile laser stack private/laser/layers/<name>              # layered sheets (00 = back): is every sheet one piece?
gcodile laser stack private/laser/layers/<name> --connect    # hidden struts for floating pieces, SVGs rewritten
```

`check` also takes `--cut-color`, `--spot`, `--min-gap`, `--min-feature`, `--min-text` and `--cut-speed`;
`burn` takes comma lists for `--mode`, `--beam`, `--dpi`, `--max-power` and `--burn`, plus `--min-power`, `--fire`
and `--out` (default `private/laser/preview/sim.png`). These replace the scripts that were in `laser/`
([archive/laser/README.md](archive/laser/README.md)). Keep your own laser files in the gitignored `private/laser/`.

## V-carving

`VCarve(region, "v-60deg-1f", max_depth, clearing=("flat-6mm-2f", "flat-2mm-2f"))` in a job.py carves a region
with a V-bit: walls at the bit's angle, as deep as the region is wide, down to `max_depth`. Where the region is
wider than that, the floor is cleared at `max_depth`. Each flat end mill in `clearing` (largest first, optional)
works only where the larger ones before it left floor it fits into, a little off the V-bit's walls.
The V-bit comes last and cleans the rest in rows close enough that no ridge stands more than `ridge` (0.05 mm)
high, worked out from its real shape, flat tip included. It also cleans inside corners its flat tip reaches by
rising toward them. Every cutter cuts no more than its stepdown at once. The build makes one file per cutter in
that order, each with a tool change and a new Z zero. The setup sheet notes how much floor is still more than
0.05 mm high and where, and names apart the corners a flat tip cannot reach. `clear_floor=False` leaves the floor
standing as before. The V-bit's file is checked against the stock the end mills left.

## V-carve inlay

One drawing, two boards: a pocket in the base board and a mirrored plug on a second board, cut with the same
V-bit and glued together. `gcodile inlay pair.json --out <folder>` makes the router files for both boards, a setup
sheet and pictures, and writes them only if the simulated plug fits the simulated pocket. Try it with
`tests/fixtures/inlay-notch.json`. For a drawing too thin or too pointed for the bit's tip, `--outline` shows the
outline the tip can make instead (Inkscape adds it as a path above the drawing). See [docs/inlay.md](docs/inlay.md).

## Plain V-carving

Signs and letters in a job: `VEngrave(shape, "v-60deg-1f")` (`gcodile/vcarve.py`) carves closed shapes, such as
`shapes.text(...)`, with the V-bit alone, each place as deep as it is wide. Open lines, such as
`shapes.stroke_text(...)`, become grooves `width=` mm wide. The depth follows the V-inlay's `depth_for_width`, flat
tip included. A shape wider than the bit carves at its depth limit is refused and the widest place is named. Example:
[projects/sign](projects/sign/job.py).

## Layout

| Path | Contents |
|---|---|
| `gcodile/` | The toolchain: geometry, operations, post-processor, G-code reader, checks, simulation, reports; image tracing, the workflow (`workflow/`: state, geometry, suggestions, checks, steps, build, views), code projects' settings and redrawn objects (`params.py`, `code.py`), plates (`plate.py`), local machine settings (`settings.py`) and the web app for all of them (`app.py`, `app.html`), with the milling guide (`guide.py`, `guide.html`) |
| `gcodile/laser/` | Laser: hand-off SVG for LightBurn and its reader, checker, burn simulation, laser jobs and nesting |
| `gcodile/data/machines/` | Machine profiles: general part + `[mill]` or `[laser]` section |
| `gcodile/data/guide/` | `milling.toml`: the facts behind the milling guide (chip ranges with their sources, materials, faults) |
| `gcodile/data/tools/` | `mill.toml`: cutters (feeds, speeds, which ones the owner has); `materials.toml`: sheet materials and thicknesses in stock, board size; `motifs/`: the shared motif library; `icons/` and `fonts/`: bundled icon sets and fonts with their licences (fetched by `scripts/fetch_bundled.py`) |
| `projects/<name>/` | One project = `job.py` (with `params.json` and `overrides/` once something is adjusted), or `project.json` for a workflow project; `out/` is generated locally and gitignored (only the heart example is committed) |
| `private/<name>/` | Personal projects (gifts, names, dates), built the same way; the whole folder is gitignored |
| `archive/laser/` | The retired standalone laser scripts, kept as reading examples; not run, linted, tested or packaged ([archive/laser/README.md](archive/laser/README.md), ADR 0007) |
| `.claude/skills/` | Claude skills `image-workflow` (image to laser and mill files), `mill-project-create` (idea to checked G-code), `laser-svg-create` and `laser-svg-review` |
| `bench/` | Benchmark: fixed jobs B1-B7 with speed budgets and accuracy guards (`pytest -m bench bench`), and the opt-in comparison with other CAM engines ([bench/README.md](bench/README.md)) |
| `docs/architecture/` | Architecture docs: quality goals, building blocks and layer rules, runtime with measured times, packaging matrix, risks and debt, decision records ([docs/architecture/README.md](docs/architecture/README.md)) |
| `docs/machines/` | Operating notes and troubleshooting per machine |

## Supported machine kinds

| Kind | Status | Output |
|---|---|---|
| Mill (Grbl) | ✅ profile cuts with tabs, pockets with islands (front or back face), text, layered stacks with moving layers, loose magnet pieces, checks, simulation of the milled result, nesting, project plan, viewer | G-code |
| Laser (LightBurn / galvo) | 🛠 workflow layers and laser layers of a stack: cut and fill engrave, checks, burn simulation, nesting (`gcodile/laser/`); no laser material library yet; any SVG or image from the shell with `gcodile laser check/burn/stack` | SVG with colour layers for LightBurn |

Current profiles: `gcodile machines`.

## Layered projects

A project's `job()` can return a `Stack` instead of a `Job`: sheets listed back to front, each milled on its own.
A layer can move (`Rotary`, `Linear`, `PinTrack`), and the stack derives what the motion needs: the swept area plus
clearance is cut out of the layers beside it, an axle gets its glue and running holes, two pins get their holes and
a wavy groove or slot to ride in (checked for showing, for jamming and for slope). `gcodile build` then writes one
folder per sheet (G-code per tool, previews, SVG, SETUP.md), `STACK.md` with the layer table, parts to buy and
assembly, a preview with front views at several motion positions (one position per moving layer) plus an exploded
view, and the whole picture as a colour SVG.

- A layer with `back_pockets` (e.g. for an iron plate behind a magnet board) is milled back face up, mirrored.
- A layer with `machine=<a laser>` is cut and engraved on the laser instead (`engrave` = areas burned dark):
  the same laser job as the workflow's (`gcodile/laser/`): SVG for LightBurn, read back and checked, burn preview,
  setup sheet.
- Loose pieces (`Stack.pieces`), such as magnetic letters, are nested and milled with the layers and shown on their
  own preview sheet. `gcodile/pieces.py` makes the alphabet and a few shapes as two-part magnet pieces: the magnet
  closed inside, every piece wider than the small-parts cylinder.

See `gcodile/stack.py`, `gcodile/pieces.py` and the `mill-project-create` skill.

Pocket drawings describe the finished boundary: tool centres are offset inward by the cutter radius.
At open edges the build can use the kerf of a later through-cut, or space outside the stock, to reach sharp
tips. Retained parts and holding tabs remain protected. Feed connections between pocket rings lift 0.2 mm
above the current floor; rapid travel still uses the machine's safe Z. `Stack.alignments` declares edges
that must match across layers. See [machining accuracy](docs/machining-accuracy.md) for controls and tolerances.

## Plan, nesting and the viewer

Every build also answers the workshop questions before the mill runs:

- **What comes off the machine.** The G-code of each job is simulated on the stock, file after file, and rendered from
  the top and in 3D (`*_milled.png`): rounded inside corners, pocket floors, tabs. It is compared with the design;
  red marks what the cutter cannot reach (a pocket corner, a slit or a letter stroke narrower than the cutter, a notch),
  and the build warns when a real detail is lost, not just a corner rounded.
- **Material.** `gcodile/data/tools/materials.toml` lists the sheets in stock (material, thicknesses, board size, default
  600 x 1000 mm). The planner nests all parts of a layered project (a plain one-part job only with `--sheet`),
  grouped by material and thickness, onto as few boards as it can (`gcodile/nest.py`: real outlines, rotations 0/90/180/270, small parts may go into another part's window,
  cutter plus web between parts so the tabs hold). A board larger than the machine is first sawn to what fits.
  `--sheet WxH` nests onto an offcut instead.
- **Jobs.** Each sheet load is one job in `out/sheets/` with G-code per tool, so the number of jobs is the number of
  times a sheet is clamped. `PLAN.md` lists the boards, sheet loads, parts, tool changes and the milling time per job
  and in total (ESTIMATE, with the acceleration values of the machine profile). It warns when a project needs a sheet
  thickness that is not in stock or a cutter the owner does not have (`owned` in `gcodile/data/tools/mill.toml`).
- **viewer.html** shows all of it, step by step: the design, every layer as drawn and as milled, the nested sheet
  layouts, toolpaths per file, the stack with its exploded view and a slider for the motion, and the plan.
  One self-contained file, no server and no network.

## Projects

- [heart](projects/heart/out/SETUP.md): 75 mm heart cut out of 8 mm plywood, 4 mm end mill
- [sign](projects/sign/job.py): code project, a 98 x 42 mm door sign V-carved into 8 mm plywood with the 60° V-bit,
  letters and a border groove. Settings: the text and its height.
- [waves](projects/waves/project.json): workflow project from an image, 240 x 160 mm, laser and mill layers
- [fish](projects/fish/job.py): code project, 220 x 150 mm, four sheets. A fish rides two pins in a wavy groove behind a
  framed window. It has six settings and three objects to redraw (`fish`, `track`, `window`).

## License & third-party assets

The code is under the [MIT License](LICENSE).

One exception in the code: the ports of GEOS code in `native/crates/gcodile-geom` stay under GEOS's license, the
GNU LGPL 2.1 (`native/crates/gcodile-geom/LICENSE-LGPL-2.1.txt`): `src/simplify.rs` (`BufferInputLineSimplifier`)
and the files in `src/geos/` (TopologyPreservingSimplifier, InteriorPointArea, IsValidOp and predicates,
MaximumInscribedCircle), except `src/geos/stl.rs`, which is MIT. Each such file says so in its SPDX header.

The bundled assets keep their own licenses:

- **Phosphor icons** (`gcodile/data/tools/icons/phosphor/`): MIT, see the `LICENSE.txt` there.
- **game-icons.net icons** (`gcodile/data/tools/icons/game-icons/`): CC BY 3.0, a few CC0. They are by Lorc, Delapouite
  and the other authors listed in that folder's `LICENSE.txt`.
- **Hershey fonts** (`gcodile/data/tools/fonts/futural.jhf`): free to use under the acknowledgement terms in
  `gcodile/data/tools/fonts/HERSHEY-NOTICE.txt`.
- **Allerta Stencil** (`gcodile/data/tools/fonts/AllertaStencil-Regular.ttf`): SIL Open Font License 1.1, see
  `gcodile/data/tools/fonts/OFL-AllertaStencil.txt`.
