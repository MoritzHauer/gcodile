# Plan: heart

_Generated - do not edit by hand. Change `job.py` and rebuild. Open `viewer.html` for all of it with pictures._

**Status:** ready: everything in stock, all checks passed

**Machine:** Shapeoko 3 XXL (`shapeoko-3-xxl`)

## At a glance

- **1 part**, milled from its own stock as `SETUP.md` says (one job: clamp the stock, zero, mill); not nested onto a board
- **1 G-code file**, **0 tool changes**, Z zeroed 1 time
- Milling time **1.5 min** (ESTIMATE, with acceleration; air cuts, clamping and zeroing come on top)

## Material

| Material | Thickness | In stock | Own stock |
|---|---|---|---|
| Multiplex (birch plywood) | 8 mm | yes | 99 x 91 mm |

## Files, in milling order

| File | Cutter | Milling time |
|---|---|---|
| `heart.nc` | flat-4mm-2f | 1.5 min |

## Parts

| Part | Material | Size | Area |
|---|---|---|---|
| heart | multiplex 8 mm | 75 x 67 mm | 33 cm² |

## Cutters

| Cutter | Owned | Used for |
|---|---|---|
| flat-4mm-2f (D 4 mm, flute 22 mm) | yes | heart |

## On a board

Not nested: this job is milled from its own stock. `gcodile build <project> --sheet` also nests it onto a board of the material library (`--sheet WxH` for an offcut) and adds that sheet load in `sheets/`.
