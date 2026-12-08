# Setup sheet: heart

_Generated - do not edit by hand. Change `job.py` and rebuild._

**Status:** all checks passed

**Machine:** Shapeoko 3 XXL (`shapeoko-3-xxl`)

**Checked by:** `gcodile-verify 0.1.0`

## Stock
- multiplex, **99 x 91 mm**, thickness **8 mm** (measure it!)
- Clamp outside the toolpath (see the preview)

## Zero point
- **X0 Y0 = front-left corner** of the stock
- **Z0 = top surface** of the stock (touch off with a sheet of paper)

## File 1: `heart.nc`
- Tool: **flat-4mm-2f** (D 4 mm, 2 flutes, flat)
- Spindle: **24000 rpm** (**set by hand**)
- Estimated run time: **1.5 min** (ESTIMATE, with acceleration)
- Preview: `heart.png`

Checks:

- [INFO] Extents X 0.0..89.0  Y 0.0..80.9  Z -8.80..5.00 mm
- [INFO] Feeds 300..800 mm/min
- [INFO] Deepest cut per pass 2.20 mm (recommended max 4 mm)
- [INFO] Estimated run time 1.5 min (ESTIMATE, with acceleration)

## Milled result
Simulated stock after all files: `heart_milled.png` (left: top view, design cut lines in blue, red where no cutter reaches; right: 3D view).

- [INFO] Milled result: 2 mm² of the design no cutter reaches (rounded inside corners and details narrower than the cutter)
- [INFO] Outline comparison tolerance: 0.3 mm XY (1.5 simulation cells), 0.05 mm Z; drawn pocket edges include the cutter radius
- heart outside profile: 2 mm² not reached

## Notes
- First run: feed 800 mm/min and 2.2 mm stepdown (preset: 1000 / 4 mm). If it runs smoothly, raise the feed override during the run.
- Cuts 0.8 mm into the spoilboard so the heart is surely through. If the board is thicker than 8.8 mm, change THICKNESS!
- Cut the holding tabs with a knife or saw afterwards and sand them flush.
- The top notch gets a 2 mm radius (tool radius) - that is expected.

## At the machine
Procedure and troubleshooting: `docs/machines/shapeoko-3-xxl.md`.

**First run of a new file:** set Z zero 10 mm above the stock and run it as an air cut, then zero Z again.
