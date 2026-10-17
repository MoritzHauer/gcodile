# Roadmap

Goal: a general toolchain for DIY projects on **CNC mills** and **lasers**. The starting point
is an image, a drawing or an AI session. The end point is a file the machine can run, which
the toolchain has checked and previewed before anyone presses start.

## Principles

1. **Machine-agnostic core, machine-specific data.** The code knows *kinds* of machines (mill,
   laser). A concrete machine is only a profile in `machines/`. Adding a machine means adding a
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
image       ─┼► shapely geometry  ───► laser: (planned)       ──►  SVG layers / LightBurn  check.py (rules)
SVG / DXF   ─┘  height maps (planned)  toolpath.py (moves)         (planned)               sim.py (preview)
                                                                                           report.py (SETUP.md)
```

- **Machine profile** = general part (`title`, `kind`, `controller`, `software`, `work_area`, `docs`)
  plus a kind section: `[mill]` (spindle range and control, collets, clamping area, limits) or
  `[laser]` (source co2/fiber/diode, power, gantry/galvo, handoff format).
- **Handoff** depends on the machine, not on the design. Grbl mills get G-code. Lasers run by
  LightBurn or EZCAD get vector files with layers, and the vendor software drives the machine.
- **Tool/material libraries** in `tools/`: `mill.toml` today, later `laser-co2.toml`, `laser-fiber.toml`
  (power and speed per material and thickness).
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
- Put the mill's `$$` output into its profile (real max rates, acceleration, travel). Measure the real flute lengths.
- **Done when:** a heart comes out clean and the run-time estimate is within ±30 %.

### Phase 2 – Inputs and 2.5D
- SVG/DXF import, image vectorization
- Text as paths (`shapes.text`) ✅
- Mill operations: `Pocket` (with islands) ✅, inside `Profile` ✅, `Drill`
- Layered projects (`Stack`): one job per sheet, moving layers (`Rotary`, `Linear`) with derived clearances and axle holes,
  stack preview with an exploded view ✅. Magnet layers (pockets for magnets, steel backing) are still open.
- Checker measures the real depth per pass by simulation ✅
- Project: heart bowl, outside profile plus pocket

### Phase 3 – Laser (vector)
- Starting material: the standalone tools in `laser/`, imported from the Workshop folder (SVG checker, burn simulator,
  web UI, layered shadow-box generators). They are not part of `gcodile` yet; reuse or port them into `gcodile/laser/`.
- Laser operations: cut, score, fill engrave. Output: SVG with colour-coded layers for LightBurn.
- Laser material library (`tools/laser-co2.toml`), seeded from a **material test grid** project (power × speed). That's the classic first laser job.
- Laser checks: fits the work area, closed paths for cuts, minimum feature size vs. kerf. Preview of what gets cut and what gets engraved.
- First targets: CO2 laser via LightBurn; then the fiber laser once its software is clear.

### Phase 4 – Laser (raster) and images
- Photo → grayscale → dithering → bitmap engraving, per material
- Same design, two machines: e.g. a coaster cut on the CO2 laser and engraved on the fiber laser

### Phase 5 – V-carving
- V-bit in the tool library and the simulation. Own medial-axis toolpaths or F-Engrave via its CLI.

### Phase 6 – Reliefs
- `Relief` operation from a height map: roughing with a flat end mill in Z levels, finishing with a ball end mill as a raster
- Image → depth map → relief; STL → height map. Run-time estimates and splitting jobs that take hours.

### Phase 7 – AI session workflow
- A project template or Claude skill: one sentence in ("owl coaster, 90 mm, lime wood, CO2 laser"), a finished project out
- CI renders previews for every project on every push

## Open questions
- **CO2 laser (OMTech MAX1060):** controller (Ruida?), lens, existing material settings
- **Fiber laser (Cloudray MP-60):** EZCAD or LightBurn Galvo? Field lens? MOPA?
- **Mill (Shapeoko 3 XXL):** which cutters exist (ball, V, engraving)? Speed dial scale of the Mafell spindle?

## Safety rules (non-negotiable)
- A file with an **ERROR** on its setup sheet does not run.
- Every new file runs as an **air cut / framing** first.
- No feeds, speeds or laser power above the library without a deliberate decision by the human.
- Someone is always at the machine while it runs.
