# V-carve inlay

A V-carve inlay is two boards cut with the same V-bit: a **pocket** in the base board and a **mirrored plug** on
a second board. The plug is glued face down into the pocket and its backing is removed afterwards. Because both
walls have the bit's angle, the joint closes without a visible gap.

`gcodile inlay` makes both boards from one drawing and checks them **as a pair**: it reads the finished router
files back, simulates both boards and pushes the plug into the pocket on a fine grid. Only a pair that fits is
written.

```bash
.venv/bin/gcodile inlay tests/fixtures/inlay-notch.json --out out/notch
```

In Inkscape 1.2 and newer, install with `inkscape/install.sh`, select the filled drawing and choose
**Extensions > G-Codile > V-inlay: make pocket and plug files…**. The dialog has five tabs: enter both measured
thicknesses on **Boards**, choose the V-bit on **V-bit and depths**, clearing and holding on **Clearing and
holding** and the output folder on **Output**, then Apply. Look at every tab once before Apply: Inkscape keeps
their values from the last run. The **Help** tab explains the three gaps and shows a section. The result window
shows both boards, cut order, actual depths, file times and the fit check. The SVG is unchanged.
See [the Inkscape instructions](inkscape.md#v-inlay-pocket-and-mirrored-plug).

This is version one: wood, straight-sided V-bits with a small flat tip, one colour, one side.

## What you get

| File | What it is |
|---|---|
| `<name>_01_pocket_<flat cutter>.nc` | Base board: the flat cutter clears the pocket floor |
| `<name>_02_pocket_<v-bit>.nc` | Base board: the V-bit cuts the walls, the floor's edge and the corners |
| `<name>_03_plug_<flat cutter>.nc` | Inlay board: the flat cutter faces the board (if asked), clears around the plug and cuts its plate out, held by tabs (or clears the whole board outside the drawing) |
| `<name>_04_plug_<v-bit>.nc` | Inlay board: the V-bit cuts the plug's walls and corners |
| `SETUP.md` | The setup sheet: boards, zero point, cutters, order, depths, times, gluing |
| `pair_preview.png` | Both boards after cutting and a cut through the glued pair |
| `pocket_milled.png`, `plug_milled.png` | Each board from above, simulated from its files |
| `fit.png` | The space between the boards with the plug pushed in |
| `result.json`, `checks.json`, `pair.json` | The result with every file's SHA-256, the fit check's numbers, the input |
| `plug_trim.svg` | Only when the plate is not cut out and the board is not cleared all over: the line to saw the plug's plate out along |

Run the files in the order of their numbers. One file per cutter; after the cutter change, **re-zero Z on an
untouched part of this board's original top, never the pocket floor.** A faced inlay board is the one exception:
file 03 is zeroed on its original top and faces it first; file 04 is zeroed on the **faced surface** (with the
whole board cleared, that is the top of the drawing itself, the only part of it left).

Without a flat cutter (`"clear_tool": null`) there are only files 02 and 04, and you saw the plate out yourself.
Facing and clearing the whole board need a flat cutter.

**A pair that fails leaves nothing to cut.** If any check fails, the folder holds no router file, picture or setup
sheet of this run or of an earlier one, only `result.json` with the reason. A new pocket never ends up next to an
old plug. Files in the folder that the command did not make are left alone. The command prints the reason and
returns exit code 1 (0 for a pair that was made). `--json` prints `result.json` instead of the text. Its `setup` field is the same text as `SETUP.md`, so frontends
can display the command's cutter, workholding, zeroing and glue instructions without rederiving them. It is empty
on failure.

## The input: `pair.json`

```json
{
 "format": "gcodile-inlay", "version": 1, "name": "notch", "machine": "shapeoko-3-xxl",
 "stock_xy": [80, 62], "base_thickness": 10, "plug_thickness": 10,
 "vbit": "v-30deg-1f", "clear_tool": "flat-4mm-2f", "cut_carrier": true, "clear_outside": false, "plug_face_depth": 0,
 "pocket_depth": 0, "glue_gap": 0.2, "backing_gap": 1.0,
 "regions": [
  {"label": "Notch", "outer": [[20, 20], [50, 20], [50, 42], [20, 42]], "holes": [[[28, 27], [34, 27], [34, 33], [28, 33]]]}
 ]
}
```

- Units are mm. X0 Y0 is the front-left corner of the board, Z0 its top. Both boards have the size `stock_xy`.
- `regions` are the filled shapes that become the inlay, as closed outlines of straight pieces (curves as many
  short ones), each with optional `holes`. Text must be converted to paths first.
- `base_thickness` and `plug_thickness`: measure both boards. There is no default.
- `vbit` and `clear_tool` are ids from `gcodile/data/tools/mill.toml`. `clear_tool` may be `null` (V-bit only).
- `cut_carrier`: the flat cutter cuts the plug's plate (the drawing plus 6 mm all round) out of its board, 0.8 mm
  into the spoilboard, with four tabs. Default: yes when there is a flat cutter, unless `clear_outside` is on.
- `clear_outside` (default false): instead of the plate being cut out, the flat cutter clears the whole inlay
  board outside the drawing down to the plug's bottom, running past the board's edges by its radius, so no lip
  is left. Nothing is cut out and there are no tabs. It cannot go together with `"cut_carrier": true`. The board
  cannot be clamped on its top: hold it with double-sided tape, or side clamps that stay below the plug's bottom.
- `plug_face_depth` (default 0 = off): file 03 first faces the whole inlay board this many mm below Z0 on its
  original top, then cuts the rest from the same zero, as deep again. File 04 is zeroed on the faced surface.
  `plug_thickness` stays the measured thickness; the backing and the cutters' reach count from the faced surface.
- `pocket_depth`: 0 means automatic, which is 3 mm or the most the bit and the boards allow.
- `glue_gap` (default 0.2): the space left under the plug for glue. `backing_gap` (default 1.0): the space left
  between the two boards, so the plug seats on its walls and not on its backing.

The drawing needs 10 mm of free board around it: the plug is cleared that far. With `clear_outside` only the
plug itself needs room: its widest outline (the drawing at the plug's bottom, widened by its wall) must lie at
least 1 mm inside every edge of the board. The fit is then checked on the whole board.

## The owned V-bits

| Id | Angle | Flutes | Flat tip | Largest cutting diameter | Cutting length | Automatic pocket depth on 10 mm boards |
|---|---|---|---|---|---|---|
| `v-30deg-1f` | 30° | 1 | 0.2 mm (stated by the owner) | 3.175 mm **VERIFY** | 6 mm **VERIFY** | 3.00 mm (plug cut 3.80 mm) |
| `v-45deg-1f` | 45° | 1 | 0.2 mm (assumed; not stated by the owner) | 3.175 mm **VERIFY** | 4 mm **VERIFY** | 2.74 mm (plug cut 3.54 mm) |
| `v-60deg-1f` | 60° | 1 | 0.2 mm (stated by the owner) | 3.175 mm **VERIFY** | 3 mm **VERIFY** | 1.72 mm (plug cut 2.52 mm) |

- The 0.2 mm flat tip is the owner's statement for the 30° and 60° bits and an assumption for the 45° bit. The
  cutting diameter and cutting length are typical values for 1/8" single-flute engraving bits, not measurements:
  **measure the real bits** and correct `gcodile/data/tools/mill.toml`.
  The cutting length limits how deep the plug can be cut, so a shorter real bit means a shallower pocket.
- Speeds are **ESTIMATE**, careful first values: 18,000 rpm, feed 180 mm/min, plunge 50 mm/min, 0.5 mm per pass.
  They are not from the FLKA checklist. Raise nothing before a test cut.
- **The check uses the cutter sizes entered. Measure the actual bits and cut a small wood sample first.** A tip
  that is really 0.3 mm instead of 0.2 mm changes the fit by more than the check allows.

Sources for the typical dimensions and speeds (manufacturer pages, looked up for the plan):
[Makera single-flute engraving bit](https://www.makera.com/collections/cnc-bits/products/single-flute-engraving-bit-for-metal-1-8-shank),
[NestWorks 1-flute 60° V-bit](https://shop.nestworks.ai/products/dlc-1-flute-60-v-bit-1-8-shank),
[Amana Tool catalogue](https://fliphtml5.com/znuv/lwqn/Amana_Tool%C2%AE_Catalog/),
[Amana 30/45/60° engraving speed chart](https://www.amanatool.com/pub/media/productattachments/30-45-60-Degree-Engraving-Speed-Chart-v9.pdf).

Other V-bits work when they are in the tool library with `angle` and `tip_flat`: straight sides, a flat tip of at
most 0.5 mm. Rounded tips are not supported.

## Time

The times in the result are **ESTIMATE**s of the cutting alone, without cutter changes, clamping, zeroing,
spindle start and gluing.

| Public fixture (`tests/fixtures/inlay-notch.json`) | 01 pocket, flat | 02 pocket, V | 03 plug, flat | 04 plug, V | Together |
|---|---|---|---|---|---|
| `v-30deg-1f` | 0.4 min | 12.0 min | 1.7 min | 36.9 min | 51 min |
| `v-60deg-1f` | 0.3 min | 7.7 min | 1.6 min | 25.7 min | 35 min |

There is no reproducible documented method for the fixture time rows, so no 45° estimate is listed.

- A pair of more than **2 hours** is only made with `--allow-long-job`. The flag accepts the time and skips no
  check.
- With the V-bit alone a pair may take at most **90 minutes**; no flag changes that. The fixture would take 2.6 to
  4.7 hours that way, so use a flat cutter for anything but small lines.
- A rapid move never goes below 0.5 mm above the board. Where the V-bit goes down into space that is already cut,
  it does so at plunge feed: on the fixture 1.5 and 3.6 minutes of files 02 and 04 at 30°, 0.9 and 2.2 minutes at
  60°.

## What the fit check proves

After both boards are planned, their files are written, read back with the strict reader (only the commands the
checker knows) and checked one by one like any other router file. Then the pair is checked:

- Both boards are simulated from the files, with the exact shape of each cutter along each move.
- The plug is mirrored back and pushed in to its depth. On a grid of **0.00625 mm** over the plug's plate the check
  looks for places where plug and base board would be in the same place. The largest overlap found, plus a margin
  for what can hide between two grid points, plus the allowance for rounding in the planner, must stay at or below
  **0.05 mm**. A larger number refuses the pair.
- Squares in which both surfaces are flat are judged as one exact value instead of point by point. A square that
  is too close to the limit to decide is split in four, up to three times (down to 0.00078 mm). The result says
  how often that happened. A test proves on the public fixture that this gives the same numbers as evaluating
  every grid point.
- The space under the plug on the pocket's flat floor must be the glue gap within 0.05 mm.
- At every 0.25 mm of depth the outline both boards really have is compared with the outline they should have:
  no wrong spot further than 0.10 mm from the line, and at most 0.5 % of the area wrong. This is what catches a
  missing letter, a plug that is not mirrored, or work left out.
- Nothing may be cut that is not part of the pair: no pocket outside the plate, no cut through the plug.

The result's sentence, "Checked on a grid of 0.00625 mm; maximum overlap including grid margin: … mm.", names the
finest spacing used. "Checked on a grid" is meant literally: it is a very fine sample with a stated margin, not a
proof for every point.

For the public fixture: 0.048 mm at 30° (sampled 0.009 mm, grid margin 0.033 mm, rounding allowance 0.006 mm) and
0.028 mm at 60° (0.009 + 0.015 + 0.004). The space on the floor is 0.18 to 0.20 mm. The check takes about half a
minute.

**The check knows the files, not the machine.** It says the two programs fit when cut by cutters of the entered
size on boards zeroed as the setup sheet says. Backlash, a bent bit, a wrong Z zero and wood that moves are not
in it. Hence the small sample first.

### The largest drawing

The check is never made coarser to fit a larger drawing. It stops, with a plain sentence, when

- more than **100 million** grid points would have to be evaluated one by one (flat squares do not count). If
  every point counted, that would be a plate of about 3,900 mm² (62 × 62 mm); real drawings have large flat areas
  and need far fewer: the fixture, a 34 × 22 mm drawing on a 46 × 34 mm plate, needs 4 to 6 million;
- the files of both boards have more than **500,000 cutter moves** below the board top together (the fixture has
  about 220,000 at 30°);
- the check takes longer than **15 minutes**.

So a drawing about twice the fixture's size is expected to pass and a hand-sized one is refused. Nothing larger
than the fixture has been measured yet.

## Accuracy

- **The common outline.** At every depth both boards are cut to one and the same outline: the drawing, moved
  inward by the wall's slope, with every corner the tip cannot reach rounded by the tip's radius. Outward corners
  of the drawing get extra passes on the plug, inward corners extra passes on the pocket ("Corner matching" in the
  files), so that neither board keeps material the other one cannot make room for. A corner pass that would
  remove less than 0.0003 mm is left out.
- **The flat tip rounds the drawing.** With a 0.2 mm tip a sharp corner of the drawing is rounded by 0.04 mm.
  A change of more than 0.15 mm is refused (`INLAY_CORNER_LOSS`).
- **Thin parts are shallower.** A line narrower than the pocket's full width at depth gets a pocket only as deep as
  its width allows, and the plug is cut down to match ("Thin part clearing"). The result then says "Fine details
  are shallower than the main pocket. Their fit was checked." A line must be at least 0.1 mm wider than the tip.
- **Points closer than 0.02 mm** to the point before them are left out when the drawing is read. A bit whose
  widest cut divided by 100 exceeds that is refused, because the outline could not be kept accurate enough.
- **Rounding allowance.** Curves are cut as short straight moves and coordinates are written with five decimals.
  The planner adds up what that can cost in height (0.006 mm for the fixture at 30°, 0.004 mm at 60°) and the fit
  check adds it to every overlap it reports.
- Through cuts go 0.8 mm into the spoilboard, as everywhere in gcodile.

## When no pair is made

Every refusal is one plain sentence with what to change. The most common ones:

| You read | What to do |
|---|---|
| "Enter the measured thickness of both boards." | Measure them and put both in the file |
| "… has a … mm line. This … mm tip needs at least … mm here." | Widen the line, use a bit with a smaller tip, or let the tip make the outline (below) |
| "This tip would change the outline by … mm of …" | Soften that point, use a smaller tip, or let the tip make the outline (below) |
| "… can cut … mm deep with the entered size and tip. This plug needs … mm." | Depth 0 (automatic), a smaller depth, or another bit |
| "The pocket leaves only … mm below it." / "… of backing." | A thicker board or a smaller depth |
| "The plug needs room for its carrier, cutter and clamps." | Move or shrink the drawing, or use a larger board: 10 mm free all round, or about 1.3 mm with `clear_outside` |
| "This pair is estimated at …" | `--allow-long-job`, or a smaller drawing; 60° is shallower and faster |
| "Using only the V-bit would take about …" | Name a flat cutter in `clear_tool` |
| "The plug may hit the pocket near X…, Y…" | The pair would not fit there. Report it with the pair file: this should not happen for a drawing the planner accepted |
| "This pair needs … fit-check points" / "The fit could not be checked …" | A smaller or simpler drawing |
| "The V-inlay engine is missing." | `pip install -e .` again: the package `pyvoronoi` is missing |

### The outline this tip can make

For a point or line too thin for the tip, `--outline` shows what the tip can make instead. It writes no files
and needs no board thicknesses:

```bash
.venv/bin/gcodile inlay pair.json --outline          # sentences; --json adds the outline per shape
```

The outline is the drawing as both boards would really have it: every part narrower than the tip plus 0.1 mm is
left out, every point too sharp for the tip ends in a round of that width, and inward corners are filled as far
as the tip cannot reach into them. It comes from the same section geometry the pair is planned with, not from a
generic rounding. The answer names where and by how much the outline loses detail ("loses up to 9.99 mm near
X12, Y30") and checks the outline again with the pair's width and corner checks. A shape with no part wide
enough gets no outline and says so. The outline is a preview: a pair made from it runs every check again,
including fit, cutters, stock, machine and holding. In Inkscape the action adds it as a coloured path above the
drawing ([Inkscape](inkscape.md#the-outline-this-v-bit-can-make)).

## Installation

`pip install -e ".[dev]"` installs everything, including `pyvoronoi` (version 1.2.8 or newer), which finds the
middle lines the V-bit follows in thin parts. Without it the command refuses with "The V-inlay engine is
missing."; nothing else in gcodile needs it.

## Not in this version

- Other materials than wood, flat tips above 0.5 mm, rounded tips.
- Known gap: the public fixture with a 0.1 mm tip at 60° is refused, because one floor pass on the plug would take
  0.54 mm at once (the limit is 0.5 mm). The refusal is right; the planner should split that pass. Tips of 0.1,
  0.3 and 0.5 mm at 30° and 0.3 and 0.5 mm at 60° pass, as do all three owned bits (0.2 mm).
- Drawings beyond the limits above, several colours, two-sided inlays.
- Removing the plug's backing by machine. Live control of the mill.

## Tests

- `tests/test_inlay_acceptance.py` runs the command on the public fixture for all three owned bits and measures the
  files it wrote. `GCODILE_SLOW=1` adds the qualification runs: other tip sizes, the plain grid at 30°.
- `tests/test_inlay_package.py`: what the command leaves in the folder, also when it fails.
- `tests/test_inlay_fit.py`: the fit check, and that it refuses every kind of broken pair.
- `tests/test_inlay_outline.py`: `--outline` on a thin-pointed leaf (`tests/fixtures/inlay-thin-point.svg` in
  Inkscape): what it loses, that it reads back unchanged and passes the outline checks.
- `tests/test_inlay_paths.py`, `test_inlay_model.py`, `test_inlay_gcode.py`, `test_medial.py`, `test_vbit_sim.py`: the
  planner and its parts.
