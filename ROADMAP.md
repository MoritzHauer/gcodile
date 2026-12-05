# Roadmap

Goal: a general toolchain for DIY projects on **CNC mills** and **lasers**. The starting point
is an image, a drawing or an AI session. The end point is a file the machine can run, which
the toolchain has checked and previewed before anyone presses start.

## Principles

1. **Machine-agnostic core, machine-specific data.** The code knows *kinds* of machines (mill,
   laser). A concrete machine is only a profile in `gcodile/data/machines/`. Adding a machine means adding a
   profile, not changing code.
2. **Everything is code or text.** A project is a `job.py`. Everything in `out/` is generated and never edited by hand.
3. **Checking is independent of generating.** The checker and the simulator re-read the
   finished output, not our internal data. They verify what the machine will actually
   receive, and they work the same for files from other software.
4. **The AI checks its own work.** Every build renders a preview. An AI session looks at it
   before calling anything done.
5. **The machine stays with the human.** Clamping, zeroing, focusing, framing, air cuts and
   supervision are not automated.
6. **Start small, calibrate on real runs.**

## Architecture

```
inputs          design                 process                     handoff                 verify
─────────       ──────────────         ──────────────────          ─────────────────       ─────────────────
AI session  ─┐  gcodile/shapes.py      mill:  gcodile/ops.py       G-code (Grbl post)      gcode.py (reader)
image       ─┼► trace.py (levels)  ──► laser: gcodile/laser/  ──►  SVG layers for          check.py (rules)
SVG / DXF   ─┘  shapely geometry       toolpath.py (moves)         LightBurn (laser/svg)   sim.py (preview)
                height maps (planned)  nest.py (sheets)                                    milled.py (result vs design)
                stack.py (layers)      plan.py (material, jobs,                            laser/check.py, laser/burn.py
                                       tool changes, time)                                 report.py (SETUP.md)
                                                                                           viewer.py (viewer.html)

workflow/:   image -> shapes -> layers -> material -> process -> simulate -> files, one function per step,
             shared by the web app (app.py, `gcodile app`), the CLI (`gcodile workflow`) and Python (an AI session)
```

- **Machine profile** = general part (`title`, `kind`, `controller`, `software`, `work_area`, `docs`)
  plus a kind section: `[mill]` (spindle range and control, collets, clamping area, limits) or
  `[laser]` (source co2/fiber/diode, power, gantry/galvo, handoff format).
- **Handoff** depends on the machine, not on the design. Grbl mills get G-code. Lasers run by
  LightBurn or EZCAD get vector files with layers, and the vendor software drives the machine.
- **Tool/material libraries** in `gcodile/data/tools/`: `mill.toml` (cutters, with the ones the owner has marked `owned`),
  `materials.toml` (sheet materials and thicknesses in stock, board size); later `laser-co2.toml`, `laser-fiber.toml`
  (power and speed per material and thickness).
- **Plan** (`plan.py`, `nest.py`): a project's parts, grouped by material and thickness, nested onto boards; one job per
  sheet load; bill of materials, tool changes, run time, warnings for what is not in stock or not owned.
- **Geometry** is shapely everywhere. A new shape or importer only has to produce polygons.
- **Operations** have one method, `generate(job) -> Toolpath`. When laser operations arrive,
  mill and laser code split into `gcodile/mill/` and `gcodile/laser/`. Geometry, reports and the CLI stay shared.

## Input pipelines

| From | Via | To |
|---|---|---|
| AI session / description | parametric Python (`job.py`) | any operation (works today) |
| SVG / DXF drawing | importer → polygons | mill profile/pocket, laser cut/score |
| Image (logo, line art) | vectorize (potrace / vtracer) → polygons | laser cut/score, mill profile, V-carve |
| Image (photo) | grayscale + dithering | laser raster engraving (CO2 on wood, fiber on metal) |
| Image (photo, generated art) | depth estimation (e.g. Depth Anything) → height map | mill relief |
| STL | rasterize to height map | mill relief |

## Phases

### Phase 0 – Foundation ✅
- Machine-agnostic core with machine profiles (`gcodile machines`)
- Mill: profile operation with multiple passes, ramping, holding tabs; Grbl post with manual or G-code spindle
- G-code reader, checker, simulation with preview, setup sheet, tests, CI
- First project `projects/heart`: 75 mm heart, 8 mm plywood, 4 mm end mill

### Phase 1 – First real run and calibration
- Mill the heart (air cut first). Record the result in `projects/heart/LOG.md`: photos, real run time, issues.
- Put the mill's `$$` output into its profile (real max rates, acceleration, junction deviation, travel). The run-time
  estimate already plans with acceleration, but from ESTIMATE values. Measure the flute lengths of new cutters
  (the 4 mm end mill: 22 mm).
- **Done when:** a heart comes out clean and the run-time estimate is within ±30 %.

### Phase 2 – Inputs and 2.5D
- SVG/DXF import
- Image vectorization: tone levels traced into shapes (`gcodile/trace.py`) ✅
- Text as paths (`shapes.text`) ✅
- Mill operations: `Pocket` (with islands) ✅, inside `Profile` ✅, `Drill`
- Layered projects (`Stack`): one job per sheet, moving layers (`Rotary`, `Linear`) with derived clearances and axle holes,
  stack preview with an exploded view ✅. A pin track (`PinTrack`: a part rocking along a wavy groove) ✅, one preview
  position per moving layer ✅. Magnet pieces (the magnet closed inside a two-part piece, the alphabet and shapes,
  small-parts check) and pockets in the back face for the steel backing ✅.
- Checker measures the real depth per pass by simulation ✅
- Material and tool library with what the owner has (sheets in stock, owned cutters); builds warn about the rest ✅
- Milled result: the simulated stock after all files, top view and 3D, compared with the design (what the cutter
  cannot reach) ✅
- Nesting planner: all parts onto standard boards or an offcut, one job per sheet load ✅
- Project plan (`PLAN.md`): boards, sheet loads, tool changes, run time per job; `viewer.html` with every step ✅
- Nesting: also fill the free rest of a sheet with parts of the next project; respect the grain direction
- Project: heart bowl, outside profile plus pocket

### Phase 3 – Laser (vector)
- Starting material: the standalone tools in `laser/`, imported from the Workshop folder (SVG checker, burn simulator,
  web UI, layered shadow-box generators). The checker's cut and engrave rules and the burn model are ported into
  `gcodile/laser/` (with tests) ✅, and so are the stack check and hidden struts, as `gcodile laser check | burn | stack`;
  the scripts are archived in `archive/laser/` (ADR 0007) ✅. The shadow-box generators and the web UI are not ported.
- Laser operations: cut and fill engrave, SVG with colour-coded layers for LightBurn, read back and checked, burn
  preview, nesting onto sheets ✅ (from the workflow). Score lines and `.lbrn2` files are open.
- A laser layer in a mill stack (`Layer(machine=<laser>, engrave=...)`): built with the same writer, checker
  and burn preview, next to the milled layers ✅
- Laser material library (`gcodile/data/tools/laser-co2.toml`), seeded from a **material test grid** project (power × speed). That's the classic first laser job.
- Laser checks: fits the work area, closed paths for cuts, minimum feature size vs. kerf. Preview of what gets cut and what gets engraved.
- First targets: CO2 laser via LightBurn; then the fiber laser once its software is clear.

### Phase 4 – Laser (raster) and images
- Photo → grayscale → dithering → bitmap engraving, per material
- Same design, two machines: e.g. a coaster cut on the CO2 laser and engraved on the fiber laser

### Phase 5 – V-carving
- ✅ V-carve inlay: `gcodile inlay pair.json --out <folder>` makes the pocket and the mirrored plug for a V-bit with a
  flat tip and checks the finished files as a pair ([docs/inlay.md](docs/inlay.md)). V-bits in the tool library and
  the simulation, own medial-axis toolpaths (`gcodile/medial.py`, with `pyvoronoi`).
- ✅ Inkscape whole-job action for the checked inlay pair, with all three owned V-bits ([instructions](docs/inkscape.md#v-inlay-pocket-and-mirrored-plug)).
- ✅ Plain V-carving (signs, letters, line grooves) as an operation of a job: `VEngrave` in `gcodile/vcarve.py`,
  example [projects/sign](projects/sign/job.py). Also `VCarve`: the floor of wide parts cleared by
  end mills, largest first, each only where it fits and the ones before could not reach, then by the V-bit in rows
  within a ridge limit and in the inside corners ([README](README.md#v-carving)).
- Next: a test cut with the three owned bits, then measured values instead of VERIFY and ESTIMATE.

### Phase 6 – Reliefs
- `Relief` operation from a height map: roughing with a flat end mill in Z levels, finishing with a ball end mill as a raster
- Image → depth map → relief; STL → height map. Run-time estimates and splitting jobs that take hours.

### Phase 7 – AI session workflow
- The workflow app (`gcodile app`): image → shapes → layers → material → process → simulation → machine files, each step
  suggested and decided by the owner, the decisions in a readable `project.json` that an AI session continues with
  `gcodile workflow` or Python (skill `image-workflow`) ✅
- Code projects in the app: settings declared in `job.py` (`param`) as fields, named objects (`named`) redrawn in
  Inkscape and loaded back, kept in `params.json` and `overrides/`. Every change re-derives the mechanics and re-runs
  the checks. The CLI (`gcodile code`) and Python share it ✅. Next: editing nodes in the browser
- Image projects: layers moved within the frame and redrawn in Inkscape ✅; objects on the layers (motifs from a
  shared and a private library, text, detached traced shapes) with position, scale, rotation, mirror and a
  combination of effects ✅
- Next, in the browser (faster than the round trip through Inkscape): drag, scale and turn objects and layers with
  handles, snapping to the frame band, the centre and other objects; undo and redo from the history; a "fit to the
  cutter" button per object (thicken thin parts, round tight corners, before and after)
- A project template or Claude skill: one sentence in ("owl coaster, 90 mm, lime wood, CO2 laser"), a finished project out
- CI renders previews for every project on every push

## Vision
- An Inkscape extension: draw and edit in Inkscape, and the project follows live (layers, objects, checks), instead
  of exporting and loading SVGs by hand.

## Open questions
- **CO2 laser (OMTech MAX1060):** controller (Ruida?), lens, existing material settings
- **Fiber laser (Cloudray MP-60):** EZCAD or LightBurn Galvo? Field lens? MOPA?
- **Mill (Shapeoko 3 XXL):** only a 4 mm 2-flute flat end mill is in the workshop so far. Which others come next
  (2 mm or smaller for fine pockets and lettering, ball, V)? Speed dial scale of the Mafell spindle?
- **Material:** sizes of the MDF pieces (thicknesses and board size are VERIFY in `gcodile/data/tools/materials.toml`).

## Safety rules (non-negotiable)
- A file with an **ERROR** on its setup sheet does not run.
- Every new file runs as an **air cut / framing** first.
- No feeds, speeds or laser power above the library without a deliberate decision by the human.
- Someone is always at the machine while it runs.
