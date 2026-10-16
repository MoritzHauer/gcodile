# Setup sheet: heart

_Generated - do not edit by hand. Change `job.py` and rebuild._

**Status:** all checks passed

**Machine:** Shapeoko 3 XXL (FLKA) (`shapeoko-flka`)

## Stock
- wood, **99 x 91 mm**, thickness **8 mm** (measure it!)
- Clamp outside the contour; screws max. 18 mm into the spoilboard

## Zero point
- **X0 Y0 = front-left corner** of the stock
- **Z0 = top surface** of the stock (touch off with a sheet of paper)

## File 1: `heart.nc`
- Tool: **flat-4mm-2f** (D 4 mm, 2 flutes, flat)
- Spindle (by hand): **24000 rpm**
- Estimated run time: **1.4 min** (ignores acceleration, expect longer)
- Preview: `heart.png`

Checks:

- [INFO] Extents X 0.0..89.0  Y 0.0..80.9  Z -8.80..5.00 mm
- [INFO] Feeds 300..800 mm/min
- [INFO] Estimated run time 1.4 min (ignores acceleration)

## Notes
- First run: feed 800 mm/min and 2.2 mm stepdown (FLKA table: 1000 / 4 mm). If it runs smoothly, raise the feed override during the run.
- Cuts 0.8 mm into the spoilboard so the heart is surely through. If the board is thicker than 8.8 mm, change THICKNESS!
- Cut the holding tabs with a knife or saw afterwards and sand them flush.
- The top notch gets a 2 mm radius (tool radius) - that is expected.

## At the machine
See `docs/machines/shapeoko-flka.md` for the full procedure.

**First run of a new file:** set Z zero 10 mm above the stock and run it as an air cut, then zero Z again.
