# Roadmap

Goal: a toolchain for cool DIY projects in the workshop, on a **CNC mill** and a **laser**.
The starting point is an image, a drawing or an AI session. The end point is a file the
machine can run, which the toolchain has checked and previewed before anyone presses start.

## Principles

1. **Everything is code or text.** A project is a `job.py`. Everything in `out/` is generated and never edited by hand.
2. **Checking is independent of generating.** The checker and the simulator re-read the
   finished G-code, not our internal data. They verify what the machine will actually receive,
   and they work the same for files from Estlcam, FreeCAD, LightBurn or F-Engrave.
3. **The AI checks its own work.** Every build renders a preview. An AI session looks at it
   before calling anything done.
4. **The machine stays with the human.** Clamping, zeroing, air cuts and supervision are not
   automated.
5. **Start small, calibrate on real runs.** A new capability is confirmed on the machine
   before the next one builds on it.

## Architecture

```
inputs          design                 process                    output            verify
─────────       ──────────────         ─────────────────          ──────────        ─────────────────
AI session  ─┐  gcodile/shapes.py      mill: gcodile/ops.py       post.py (Grbl)    gcode.py (reader)
image       ─┼► shapely geometry  ───► laser: (planned)       ──► SVG layers    ──► check.py (rules)
SVG / DXF   ─┘  height maps (planned)  toolpath.py (moves)        (planned)         sim.py (preview)
                                                                                    report.py (SETUP.md)
```

- **Machines** live in `machines/<id>.toml` with `kind = "mill" | "laser"`. A job names its
  machine, so the same design can target the lab mill, a workshop mill or a laser.
- **Tools and materials** live in `tools/<library>.toml`. Each machine names its library.
- **Geometry** is shapely everywhere. A new shape or importer only has to produce polygons.
- **Operations** have one method, `generate(job) -> Toolpath`. Everything after that is shared.
- **When the laser arrives,** mill- and laser-specific code moves into `gcodile/mill/` and
  `gcodile/laser/`. Geometry, the G-code reader, reports and the CLI stay shared.

## Input pipelines

| From | Via | To |
|---|---|---|
| AI session / description | parametric Python (`job.py`) | any operation (works today) |
| SVG / DXF drawing | importer → polygons | profile, pocket, laser cut |
| Image (logo, line art) | vectorize (potrace / vtracer) → polygons | laser cut/score, mill profile, V-carve |
| Image (photo) | grayscale + dithering | laser raster engraving |
| Image (photo, generated art) | depth estimation (e.g. Depth Anything) → height map | mill relief |
| STL | rasterize to height map | mill relief |

## Phases

### Phase 0 – Foundation ✅
- Package `gcodile/`, FLKA Shapeoko machine and tool data
- Profile operation: multiple passes, ramping, holding tabs
- G-code reader, checker, simulation with preview, setup sheet, tests, CI
- First project `projects/heart`: 75 mm heart, 8 mm plywood, 4 mm end mill

### Phase 1 – First real run and calibration
- Mill the heart (air cut first). Record the result in `projects/heart/LOG.md`: photos, real run time, issues.
- Copy the machine's `$$` output into `machines/shapeoko-flka.toml` (real max rates, acceleration, travel).
- Measure real flute lengths for `tools/mill.toml`.
- **Done when:** a heart comes out clean and the run-time estimate is within ±30 %.

### Phase 2 – Inputs and 2.5D
- SVG/DXF import, text as paths, image vectorization
- Operations: `Pocket` (with islands), inside `Profile`, `Drill`
- Project: heart bowl, outside profile plus pocket, like `designs/schalen.svg`

### Phase 3 – Laser
- Machine file for the workshop laser (see open questions)
- Laser operations: cut, score, fill engrave, raster engrave from an image
- Outputs: SVG with colour-coded layers (for LightBurn) and/or G-code for Grbl laser mode (`M4`, `S` power)
- Material test grid generator (power × speed), the classic first laser job
- Laser checks (power range, speeds, work area) and a burn preview

### Phase 4 – V-carving
- V-bit in the tool library and the simulation
- Decide after a trial: own medial-axis toolpaths or F-Engrave via its command line
- Project: sign with lettering

### Phase 5 – Reliefs
- `Relief` operation from a height map: roughing with a flat end mill in Z levels with stock to leave, then finishing with a ball end mill as a raster (drop cutter on the height map)
- Image → depth map → relief; STL → height map
- Run time matters (hours): estimates and splitting into several files

### Phase 6 – AI session workflow
- A project template or Claude skill: one sentence in ("owl coaster, 90 mm, lime wood, laser"), a finished project out
- CI renders previews for every project on every push

## Open questions
- **Workshop machines:** which laser (diode or CO₂, power, work area, controller)? Is it driven by LightBurn or plain G-code? Is there also a mill in the workshop?
- **FLKA lab:** which cutters really exist (ball, V, engraving)? What scale does the spindle speed dial use? What stock and board thicknesses are available?

## Safety rules (non-negotiable)
- A file with an **ERROR** on its setup sheet does not run.
- Every new file runs as an **air cut** first (mill: Z zero 10 mm above the stock; laser: framing at low power).
- No feeds or power above the tool library without a deliberate decision by the human.
- Someone is always at the machine while it runs.
