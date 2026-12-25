# Plan: a short milling guide in gcodile

Status: **concept, waiting for the owner's choice.** Nothing in `gcodile/` has changed.
The three concepts work: open [`milling-guide.html`](milling-guide.html) in a browser, straight from disk.
Delete `docs/concepts/` once the guide is built.

Goal: someone at the mill understands in five minutes why a cut goes wrong and what to change first.

## Concepts

| | A Field guide | B Test bench | C Fault finder |
|---|---|---|---|
| Starts from | a topic | one cut with sliders | what you see on the part |
| Best for | understanding | "what if I turn this down?" | fixing it now, on a phone |
| Weak at | how effects add up | looks like a calculator, so unverified ranges get trusted | says nothing until something went wrong |
| Effort | medium | medium to high | low |

**Recommendation: A, with C as its last chapter.** A covers every topic asked for. Each fault in C opens the matching
picture of A in its broken state. B waits until the chip ranges are checked on the real machine: its verdict would read
as permission, and the library values are the upper limit.

## Where it goes

| Place | What |
|---|---|
| `gcodile/guide.html`, served at `/guide` by `app.py` | The guide. Own file, because `app.html` already has 1580 lines. Uses the app's colours. |
| Button "Milling guide" in the app header, next to "Machine settings" | Entry. Works without an open project. |
| Machine settings, cutter presets | Chip thickness per preset, linked to `/guide#chip`. |
| Findings in the app | "why?" on five codes, see below. |
| `gcodile/data/guide/milling.toml` | General facts, chip ranges, faults. `schema = 1` and `[provenance]` like the other data files. |
| README | One line with the link. |

Not in the setup sheets or `viewer.html`, and no second copy in `docs/`.

| Finding | Opens |
|---|---|
| `check.feed.above_preset` | Chip size |
| `check.cut.too_deep`, `check.depth.flute_length` | Depth and stick-out |
| `check.plunge.above_preset`, `check.spindle.out_of_range` | Chip size |

The app's findings carry only level and text today (`workflow/build.py`), so the code has to be passed through first.

## What goes in

Per topic: one moving picture, at most 60 words, one rule, one number from the owner's cutter.

| Topic | Question | Picture | Rule | Information needed |
|---|---|---|---|---|
| Chip size and speeds | How fast to spin and move? | cutter from above, one enlarged edge, sliders for rpm and feed | Dust or burn marks: speed down before you touch the feed. | presets (have); chip range per material and diameter (VERIFY) |
| Depth and stick-out | How deep, how long out of the collet? | cutter bending from the side | Clamp short, never on the flutes. | stepdown, flute length (have); bending only as a ratio |
| Cutters | Which one for which edge? | plywood section: upcut, downcut, compression; outlines of flat, ball, V | The clean face is the one the spiral pushes against the sheet. | type, teeth, owned (have); spiral direction (missing) |
| Materials | What is different about this sheet? | the same cut in each material | one line per material, below | text only |
| Direction | Climb or conventional? | cutter from above, chip thick to thin or thin to thick | depends on decision 3 | what gcodile really cuts |
| Wear | When is a cutter done? | edge getting rounder against the same chip | Same settings, worse edge: change the cutter. | signs (general); edge roundness (ESTIMATE) |
| Faults | What went wrong, what first? | the same pictures, broken and fixed | first fix that costs nothing | seven faults, drafted in concept C |

Materials, first draft (general shop knowledge, VERIFY):

| Material | What the cutter meets |
|---|---|
| Multiplex (in stock) | Layers alternate along and across the grain. Top veneer tears. Glue lines wear the edge. |
| MDF (in stock) | No grain, clean edges. Always makes fine dust, so dust is no warning sign here. Extraction and mask. |
| Solid wood | Tears against the grain, fuzzy when soft. |
| Rigid foam | Almost no force. Melts if the cutter rubs. |
| Plastics | Melt and weld to the edge. Low speed, one tooth. No preset in the library. |
| Aluminium | Sticks to the edge. 0.2 mm per pass, one tooth, no tape, no extraction. |

Left out on purpose: cutting speed in m/min, power and torque formulas, chip thinning. Pockets step over 40 % of the
cutter, where thinning changes the chip by 2 %.

## How the pictures work

Four canvas drawings, no library, no build step, offline. All of them stand still under "reduce motion".

| Drawing | Exact | Only illustrative |
|---|---|---|
| Cutter from above | path of the teeth, chip shape, turning direction | chip drawn much too thick, slow motion |
| One edge, enlarged | chip thickness to scale (paper as reference) | edge roundness, heat, when it starts to rub |
| Bending | bending ratio: force x length³ / diameter⁴ | size of the bend, start of the ripples |
| Spiral in plywood | direction of chips and torn face | everything else |

The page says which is which. It never suggests a feed or depth above the library.

## What the presets show

Chip thickness = feed / (rpm x teeth), from `mill.toml`:

| Cutter | Library | Chip | Same feed at 16 000 rpm |
|---|---|---|---|
| 2 mm | 500 mm/min, 24 000 rpm | 0.010 mm | 0.016 mm |
| 4 mm (owned) | 1000 mm/min, 24 000 rpm | 0.021 mm | 0.031 mm |
| 6 mm | 1000 mm/min, 24 000 rpm | 0.021 mm | 0.031 mm |
| 8 mm | 700 mm/min, 20 000 rpm | 0.018 mm | 0.022 mm |

All sit at the thin end of the ranges below. With the feed capped by the library, the speed dial is the only way to a
thicker chip. A thicker chip also pushes harder, so this is the owner's decision. The guide shows it and changes nothing.

## Chip ranges found so far (all VERIFY)

Read only as search excerpts: the pages themselves were not reachable from the session. Open them before the numbers
go into `milling.toml`.

| Value | Where |
|---|---|
| Lower limit 0.025 mm, for 1/4" and larger; aluminium with 1/8": 0.013 to 0.025 mm | [Shapeoko CNC A to Z](https://shapeokoenthusiasts.gitbook.io/shapeoko-cnc-a-to-z/feeds-and-speeds-basics) |
| Down to 0.013 mm for 1/8" and smaller | [Carbide 3D forum](https://community.carbide3d.com/t/tutorial-on-feeds-and-speeds/5114/70) |
| 4 mm: hardwood 0.055, softwood 0.060, MDF 0.150 mm | [Stepcraft table](https://oldjoomla.stepcraft-systems.com/images/SC-Service/SC_Fraesparameter.pdf) |
| 1/8" compression: wood and plywood 0.079, MDF 0.157 mm | [Amana](https://cdn.shopify.com/s/files/1/1558/5651/files/Solid-Carbide-Compression-Spirals-v12.pdf) |
| Too thin a chip does not carry the heat away and dulls the edge | [Freud](https://www.freudtools.com/public/assets/freud/downloadables/freudtools-router-bit-feed-and-speed-for-cnc-20170822.pdf) |

The maker tables may assume stiffer machines than a Shapeoko, so the upper end needs a test cut.

## Decisions for the owner

1. **Which concept?** Recommended: A with C as the last chapter.
2. **Is the 4 mm cutter an upcut?** `mill.toml` does not say. A new tool field would touch the model, its schemas and
   the Rust twin, and no check would use it. So the answer goes into `milling.toml`.
3. **`direction="climb"` cuts conventional.** `Profile._ring` runs outside contours counter-clockwise and `Pocket` runs
   walls clockwise (`ops.py`, `gcodile-ops`; `projects/heart/out/heart.nc` shows it). With a clockwise spindle (M3) the
   chip then starts at zero thickness on the finished wall and ends thick: conventional milling. Climb is the reverse:
   outside clockwise, pocket walls counter-clockwise. Either fix it (separate change: Python, Rust, goldens, a test cut)
   or rename it. The direction topic waits for this.

## Build steps after the choice

1. `milling.toml` with sources and provenance, a loader in `config.py`, `GET /api/guide`, package data in `pyproject.toml`.
2. `guide.html` with chip size, depth, cutters, wear. Then materials and faults.
3. Header button, chip thickness in Machine settings, finding codes in the app's view with their "why?" links.
4. Direction, once decision 3 is made.

Tests: the data file loads and every range has a source; `/guide` and `/api/guide` answer; every finding code linked to
a topic exists; the chip thickness shown equals feed / (rpm x teeth) of the preset; no text names a feed above the library.
Then look at the page at phone and desktop width, light and dark.
