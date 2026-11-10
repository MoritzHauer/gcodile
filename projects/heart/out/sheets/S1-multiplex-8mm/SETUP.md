# Setup sheet: S1-multiplex-8mm

_Generated - do not edit by hand. Change `job.py` and rebuild._

**Status:** all checks passed

**Machine:** Shapeoko 3 XXL (`shapeoko-3-xxl`)

## Stock
- multiplex, **600 x 820 mm**, thickness **8 mm** (measure it!)
- Clamp outside the toolpath (see the preview)

## Zero point
- **X0 Y0 = front-left corner** of the stock
- **Z0 = top surface** of the stock (touch off with a sheet of paper)

## File 1: `S1-multiplex-8mm.nc`
- Tool: **flat-4mm-2f** (D 4 mm, 2 flutes, flat)
- Spindle: **24000 rpm** (**set by hand**)
- Estimated run time: **1.5 min** (ESTIMATE, with acceleration)
- Preview: `S1-multiplex-8mm.png`

Checks:

- [INFO] Extents X 0.0..92.0  Y 0.0..83.8  Z -8.80..5.00 mm
- [INFO] Feeds 300..800 mm/min
- [INFO] Deepest cut per pass 2.20 mm (recommended max 4 mm)
- [INFO] Estimated run time 1.5 min (ESTIMATE, with acceleration)

## Milled result
Simulated stock after all files: `S1-multiplex-8mm_milled.png` (left: top view, design cut lines in blue, red where no cutter reaches; right: 3D view).

- [INFO] Milled result: 0 mm² of the design no cutter reaches (rounded inside corners and details narrower than the cutter)
- [INFO] Outline comparison tolerance: 0.75 mm XY (1.5 simulation cells), 0.05 mm Z; drawn pocket edges include the cutter radius

## Notes
- Sheet load 1 of the project 'heart': Multiplex (birch plywood) 8 mm, saw the 600 x 1000 mm board to 600 x 820 mm first. See ../../PLAN.md.
- Parts on this sheet: heart.
- Mill it FRONT FACE UP: the face that is seen in the finished piece.
- Screw or clamp the sheet in its outer 15 mm only: the parts start there.

## At the machine
Procedure and troubleshooting: `docs/machines/shapeoko-3-xxl.md`.

**First run of a new file:** set Z zero 10 mm above the stock and run it as an air cut, then zero Z again.
