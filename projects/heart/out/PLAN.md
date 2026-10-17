# Plan: heart

_Generated - do not edit by hand. Change `job.py` and rebuild. Open `viewer.html` for all of it with pictures._

**Status:** ready: everything in stock, all checks passed

**Machine:** Shapeoko 3 XXL (`shapeoko-3-xxl`)

## At a glance

- **1 part** on **1 sheet load** (each load is one job: clamp a sheet, zero, mill), **1 kind of sheet** (material and thickness)
- **1 G-code file**, **0 tool changes**, Z zeroed 1 time
- Milling time **1.5 min** (ESTIMATE, with acceleration; air cuts, clamping and zeroing come on top)

## Material

| Material | Thickness | In stock | Boards | Blank on the machine | Parts | Parts area | Waste of the blanks | Free on the last sheet |
|---|---|---|---|---|---|---|---|---|
| Multiplex (birch plywood) | 8 mm | yes | 1 x 600 x 1000 mm | 600 x 820 mm | 1 | 0.003 m² | 99 % | 600 x 723 mm strip |

## Sheet loads, in milling order

| Load | Material | Parts | Files (cutter) | Milling time |
|---|---|---|---|---|
| 1 `S1-multiplex-8mm` | Multiplex (birch plywood) 8 mm | heart | `sheets/S1-multiplex-8mm/S1-multiplex-8mm.nc` (flat-4mm-2f) | 1.5 min |

## Parts

| Part | Material | Size | Area | Load | Turned |
|---|---|---|---|---|---|
| heart | multiplex 8 mm | 75 x 67 mm | 33 cm² | 1 | - |

## Cutters

| Cutter | Owned | Used for |
|---|---|---|
| flat-4mm-2f (D 4 mm, flute 22 mm) | yes | heart |

## Findings

- [INFO] Multiplex (birch plywood) 8 mm: a 600 x 1000 mm board does not fit the machine; saw it to 600 x 820 mm first

## How the sheets were planned

Parts are nested by their real outline (rotations 0/90/180/270, never mirrored, grain ignored), 15 mm from the sheet edge, and at least both cutters plus a 4 mm web apart, so the holding tabs hold. Smaller parts are cut first. A greedy heuristic, not an optimum: try `gcodile build <project> --sheet WxH` for an offcut.
