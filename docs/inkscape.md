# Router files from Inkscape

A first version of the G-Codile extension for Inkscape 1.2 and newer (Linux). You draw your part in Inkscape, say
what the router should do with each shape, and get a router file (G-code) that is checked and simulated before it
goes to the machine. It only needs what Inkscape ships, plus the gcodile program from this repository.

## Install

1. Install gcodile (see the README): `python3 -m venv .venv && .venv/bin/pip install -e .`
2. Run `inkscape/install.sh`. It copies the extension into your Inkscape extension folder and remembers where
   the gcodile program is. Pass another program path as the first argument if yours lives elsewhere.
3. Restart Inkscape. The menu **Extensions > G-Codile** appears.

## 1. Draw

- **The page is your board.** Set the page size to the board size in millimetres: File > Document Properties.
  The bottom-left corner of the page is the zero point at the machine.
- Draw closed shapes for everything that is cut out, cut as a hole or pocketed. Lines for engraving may be open.
- Leave room between a cut-out shape and the page edge: at least half the cutter width (2 mm for a 4 mm cutter),
  more where clamps or screws hold the board.
- Text, images and clones must become paths first: select them, then Path > Object to Path.

## 2. Set the machining

Select one or more shapes and open **Extensions > G-Codile > 1 Set machining for selection**. The G-Codile
**Machining** window opens. At the top it lists the selected shapes and what each one is set to now, for example
"Frame pocket: Pocket, 3 mm deep". A new shape shows as **Not set**. Pick what the router should do and press
**Apply**:

| Choice | What the router does | Colour hint |
|---|---|---|
| Cut out | cuts along the outside of the shape, through the board | red |
| Cut hole | cuts along the inside of the shape, through the board | orange |
| Pocket | clears the inside of the shape down to the depth | blue |
| Engrave along the line | follows the line with the middle of the cutter, to the depth | green |
| V-carve with a V-bit | carves the filled area with a V-bit, deeper where the shape is wider ([V-carve](#v-carve-letters-and-shapes-with-a-v-bit) below) | purple |
| Not machined | nothing (removes the setting) | grey |

The depth (mm) is used for Pocket and Engrave, from 0.1 to 100 mm, and for V-carve as its deepest point. A pocket shape with a hole in it
(Path > Combine, or Path > Difference) leaves the hole standing as an island. The colour is only a hint; the
setting is stored in the shape itself, so you can recolour shapes without losing it.

- **The window opens on the shapes' own setting.** With one pocket selected, Pocket and its depth are already
  chosen. With a new shape selected, no choice is marked until you pick one.
- **Several shapes with different settings** show as mixed: no choice is marked, and when the depths differ a
  line under the depth field lists them. Apply changes only what you change. Change only the depth, and every
  Pocket and Engrave shape gets the new depth while each shape keeps its kind. Pick only a kind, and each shape
  keeps its own depth (a shape that had none gets the number in the depth field).
- **Apply** stays grey until you change something. **Cancel**, Escape or closing the window leaves the drawing
  as it was.
- **Inkscape waits while the window is open**, because the window writes into the drawing. Close it to go on
  drawing.
- V-inlay is not a setting of one shape: it makes two boards. Use its own entry, **Extensions > G-Codile >
  V-inlay: make pocket and plug files** ([V-inlay](#v-inlay-pocket-and-mirrored-plug) below).
- The **Help** tab of the window repeats the short version of this section.

If nothing is selected or a shape is a text, the same G-Codile window as in step 3 says what to fix.

### V-carve: letters and shapes with a V-bit

**What it does.** A V-bit is pointed like a pencil. V-carve moves it along the middle of the shape and lets it go
deeper where the shape is wider, so the carved walls follow the outline exactly and inside corners stay sharp. It
is made for lettering, logos and ornaments. It carves the **filled area** of a **closed** shape, so a text
converted to paths is just right.

**Set it.** Select the shapes, open **1 Set machining for selection**, pick **V-carve with a V-bit**, then:

- **V-bit**: pick one of the V-bits of the cutter library. A pointier bit (30 degrees) carves deeper and finer; a
  wider one (60 degrees) is shallower and wider at the same depth. Each shape keeps its own V-bit, so different
  shapes may use different bits.
- **Depth**: the deepest the V-bit may go, in mm. Next to the field the window says how deep the chosen V-bit cuts
  at most (for example "this V-bit: at most 2.5"); the field does not go deeper. Narrow parts of a shape stay
  shallower on their own: the V-bit only goes as deep as the shape is wide.
- **Clear the wide floor with the flat cutter of Make** (on by default): where a shape is wider than the V-bit
  reaches at that depth, the flat cutter you choose in Make clears the floor first, and the V-bit then only cuts
  the sloped walls. Switch it off only for shapes that are narrow everywhere; without it a wide shape keeps a
  rough floor.

V-carve cannot be chosen for an open path or a shape that is only a line (no fill): the window says why in one
sentence. Use Engrave along the line for those, or close the path and give it a fill. The mixed rules above hold
for the V-bit and the floor clearing too: with shapes that use different V-bits, no V-bit is marked, and Apply
changes the V-bit only when you pick one.

**Several files, cutter changes.** A drawing with V-carve needs two cutters, so Make writes **one router file per
cutter**, numbered in the order to run them: first the flat cutter's file (engravings, pockets, the V-carve floor
clearing, then the cut-outs), then one file for each V-bit, for example `sign_1_flat-4mm-2f.nc` and
`sign_2_v-60deg-1f.nc`. Before each further file you change the cutter and **zero Z again on an untouched part of
the board's original top**, never on a pocket or carved floor; X and Y stay. The setup sheet lists every file
with its cutter change. When the drawing has a cut-out, it is cut in the flat cutter's file, before the V-bit:
during the V-bit file the part is held only by its holding tabs. The result and the setup sheet say so; check
that the part sits firm, and do not knock it while you change the cutter.

V-carve needs a gcodile that knows it. With an older one, Make says "This gcodile is too old for V-carve: update
gcodile ..." and makes nothing: update it (`git pull`, then `pip install -e .` in its folder).

## 3. Make the router file

Open **Extensions > G-Codile > 2 Make and check router file**. The dialog has four tabs: **Board and cutter**,
**Holding**, **Output** and **Help**.

On **Board and cutter**:

- **Board thickness**: measure the board and enter what you measured. The field starts empty, and Inkscape
  remembers the last value, also for another drawing: measure every new board. The result names the thickness the
  file was made for. Through cuts go 0.8 mm deeper so the parts are surely free.
- **Cutter**: the flat cutters of the cutter library.
- **Machine**: the machine profile.

On **Holding**:

- **Holding tabs**: small bridges keep cut parts in the board so they do not fly around. Recommended.
- **Air frame**: the router first traces the outline 3 mm above the board (nothing is cut), then waits 3 s, so you
  can see that it fits and press stop if it does not. On the Shapeoko the spindle is switched by hand: it turns
  during the frame if you switched it on.

On **Output**:

- **Output folder**: choose a folder, or leave it empty to put the files into a folder beside the drawing
  (`<drawing>-router/`; save the drawing first).

**Help** has the steps in short. Inkscape keeps every tab's values from the last run, so look at each tab once.

"Make and check" does not change the drawing.

**The progress window.** While gcodile works, a small G-Codile window shows what it does now (for example
"Planning the cutter's path: Lettering" or "Checking file 2 of 2"), with which cutter, and how long it has been
running. A V-carved word can take a minute or more. Inkscape waits until it is done. **Cancel** stops gcodile;
then nothing is made, and what it had written so far is removed. Without a display (for example when Inkscape
runs from a script) Make runs without the window.

## 4. Read the result

The result opens in its own window. Inkscape stays usable while it is open: close it when you are done reading.
A new result, from any G-Codile action, closes the earlier window, so the window on screen always shows the latest run.

- **Router file ready**: the picture of the simulated board (`<drawing>_milled.png`), the board size and the
  thickness the file was made for, the cutter, one line per machined shape (what is done, how deep), where to set
  the zero point, about how long it runs, the warnings (read them), and the files, with a button that opens the
  folder: the router file (`<drawing>.nc`, this one goes to the machine), the setup sheet (`SETUP.md`, read it at
  the machine), the simulated board (`<drawing>_milled.png`) and the cutter's path (`<drawing>.png`). Look at the
  picture before you go to the machine.
- **Router files ready** (a drawing with V-carve): the same, with every router file in the order to run it, its
  cutter and about how long it runs, the total time, the cutters in order, and the reminder to re-zero Z after
  each cutter change. Each file has its own picture of the cutter's path (`<drawing>_<n>_<cutter>.png`).
  V-carve warnings (for example a part of a shape too narrow for the V-bit's tip) name their shape.
- **Not made. Fix these and try again:** each reason, with the name of the shape it concerns (the shape's label
  in Objects, or its id), and the picture of what went wrong when there is one. Nothing is made when a check finds
  an error, and the router file, pictures and setup sheet of an earlier run of this drawing are removed, so nothing
  old looks current. Other files in the folder are left alone. A folder this run made is removed again when
  nothing is left in it. Common reasons: an open shape set to cut or pocket, a shape that
  crosses itself, a pocket as deep as the board, a shape too close to the page edge, a part narrower than the
  cutter, a page without a size in mm.

## V-inlay: pocket and mirrored plug

For an inlay, use the separate **Extensions > G-Codile > V-inlay: make pocket and plug files…** action.
Select a filled closed drawing (a group or compound path works). Its filled area becomes contrasting wood;
its holes remain base wood. Ordinary machining settings from action 1 are ignored. The page is the size of
both boards, with XY zero at the front-left corner. Leave 10 mm around the drawing for clearing and holding,
unless the whole board is cleared (below).
The action leaves the source drawing unchanged and mirrors the plug automatically.

The dialog has five tabs. Its values are kept from the last run, so look at every tab once before Apply.

On **Boards**, choose **Apply** (make the files, or add the outline this V-bit can make, see below) and the
**Machine**, and:

- Measure and enter **both board thicknesses**. They start at 0 (missing), never a sample-board thickness.
  Inkscape remembers the last entries: measure every new pair.

On **V-bit and depths**:

- Choose the **V-bit for both boards**: the owned single-flute 30° bit is the default; 45° and 60° are shallower
  alternatives. The 30° and 60° bits have the owner's stated 0.2 mm flat tip; it is assumed for the 45° bit.
  **VERIFY** cutting diameter, shank and cutting length against the
  actual bits; the displayed dimensions are library assumptions. Enter what you measured in
  **Extensions > G-Codile > Settings** ([Settings](#settings-your-machine-cutters-and-materials)). Cut a small wood
  sample first.
- Leave **Pocket depth** at 0 for automatic depth, up to 3 mm. **Space for glue** starts at 0.2 mm and
  **Gap for cutting away the backing** at 1 mm. The result shows the actual depths the command used.

On **Clearing and holding**:

- **Flat-cutter clearing** starts on, with the 4 mm flat cutter.
- **Face the inlay board's top first** (mm below Z0; 0 = off) starts at 0. File 03 then faces the whole
  inlay board first, from its original top; the V-bit's file 04 is zeroed on the faced surface.
- **Around the plug** chooses one of three:
  - **Cut it out with holding tabs** (the default): the plate is cut out, 0.8 mm into the spoilboard.
  - **Clear 10 mm around only**: you trim by hand along `plug_trim.svg`. Without flat clearing the cut-out
    is disabled and this is what you get.
  - **Clear the whole board outside the drawing (no cut-out)**: the whole inlay board outside the drawing is
    cleared to the plug's bottom. The drawing then only needs its plug's widest outline 1 mm inside the
    board's edges, and the board is held with double-sided tape or side clamps below the plug's bottom.
  Facing and clearing the whole board need flat clearing; without it the command refuses. The controls stay
  visible because Inkscape's standard dialogs do not change controls in response to another field.

On **Output**:

- Choose an **Output folder**, or save the drawing and leave it empty to use `<saved-name>-inlay/` beside it.
  An unsaved drawing needs an explicit folder.
- **Make a job longer than 2 hours** starts off. If the command refuses a long estimate, read it and enable
  this checkbox to retry with the same settings. V-bit-only jobs still have a hard 90-minute limit.

The Help tab shows the pocket/glue/surface gaps in a section and the rounding caused by a flat tip. Apply
writes the command's `pair.json` input from the selection and runs the configured program as
`gcodile inlay <temporary-pair.json> --out <folder> --json`, adding `--allow-long-job` only when requested.
The extension does no toolpath, depth, time or fit calculation.

**Inlay pair made and checked** shows the composite preview, pocket and mirrored plug file order, individual
and total estimated times, actual depths, thicknesses and backing, cutters, tabs or hand trimming, zeroing,
gluing and the command's grid-check sentence and floor-gap range. Use **Open the folder** and read `SETUP.md`.
Run the numbered pocket files, then the plug files. Re-zero Z on an untouched part of the board's original top
after every cutter change, never on the pocket floor; on a faced inlay board, on the faced surface. Remove tabs
or hand-trim before gluing (nothing to do on a board cleared all over), turn the plug face down left-to-right,
dry-fit it, glue and let it cure fully before removing the backing.

**Inlay pair not made** shows the command's refusal sentences unchanged, labelled with the affected shape,
with no stale success picture. Earlier generated pair files are removed; unrelated files stay. Text needs
**Path > Object to Path**; open or crossing paths need closing or simplifying. The action uses the same result
window as actions 1 and 2. See [V-carve inlay](inlay.md) for the files, limits and accuracy.

### The outline this V-bit can make

When the pair is refused because a line or point is too thin for the tip ("… has a 0.12 mm line. This 0.2 mm
tip needs at least 0.3 mm here." or "This tip would change the outline …"), set **Apply** on the **Boards** tab
to **Add the outline this V-bit can make** and apply with the same selection and V-bit. Board thicknesses are not
needed.

- The drawing stays unchanged. A magenta, half-transparent path is added directly above each selected shape in
  the same group, named `<shape> (V-inlay outline, 0.2 mm tip)`. It is the outline both boards would really
  have: thin parts are gone, points too sharp for the tip are round, inward corners are filled as far as the tip
  cannot reach. It is computed by `gcodile inlay --outline` from the pair's own geometry, not by rounding the
  stroke ([V-carve inlay](inlay.md#the-outline-this-tip-can-make)).
- The result window first repeats why the drawing is refused, then where and by how much the outline loses
  detail, and whether the outline passes the tip's width and corner checks. A shape too thin everywhere gets
  no outline; the window says so.
- Applying again replaces the outline (also when the group holding both is selected). An outline selected on
  its own is not outlined again.
- To make the pair from the outline, select **only the outline**, set **Apply** back to **Make and check the
  pocket and plug files** and apply: every check runs then, including fit, cutters, stock and holding.
  Selecting the outline together with its drawing (or the group holding both) is refused, so the two are never
  combined. Hide or delete the drawing if you like; the outline does not need it.

## 5. At the machine

1. Clamp the board outside the cutter paths (see the picture).
2. Put in the cutter named on the setup sheet (with several files: the cutter of file 1).
3. Zero X and Y on the **front-left corner of the board** (the bottom-left corner of the Inkscape page) and Z on
   the **top of the board**.
4. Run the file. With several files, run them in the order of their numbers: change the cutter before each and
   zero Z again on an untouched part of the board's original top (X and Y stay).
5. Afterwards cut the holding tabs with a knife or saw and sand them flush.

## Settings: your machine, cutters and materials

**Extensions > G-Codile > Settings** opens the G-Codile **Settings** window beside Inkscape. It never changes your
drawing, and Inkscape stays usable while it is open: keep it open while you draw. Running Settings again brings
the open window to the front.

The window has three tabs:

- **Machine**: the router's profile (work area, safe heights, the deepest cut into the spoilboard, ...).
- **Cutters and speeds**: the cutters you have. Each one has its **measurements** (cutting diameter, cutting
  length, shank, flutes; for a V-bit also the V angle and the flat tip) and its **speeds per material** (spindle
  speed, feed, plunge feed, stepdown). Tick **Also show the cutters you do not have** to see the whole library.
  When you select a V-bit, a drawing on the right shows it to scale with the deepest V-carve it can cut.
- **Materials**: the boards you have, with their thicknesses, board size and which speeds they use.

### Where the values come from

Every value starts as gcodile's **shipped value**, the value in gcodile's own files. Under each field a line says
where its value comes from: "Shipped value." or "Yours (shipped: 3 mm)." When you change a value, gcodile keeps
your value in your **local settings** (the folder named at the top of the window), never in its own files. Your
values are laid over the shipped ones, so an update of gcodile keeps them.

The gcodile app's **Machine settings** tab shows and changes the same values. A change in one shows up in the
other: the window reads the values again when you click into it.

### What VERIFY and ESTIMATE mean

- **VERIFY**: an assumption. Nobody has measured it on your cutter or board yet. Measure it and enter
  what you measured.
- **ESTIMATE**: a rough number, for example careful first speeds. Replace it once you know better.

### Entering a measured cutter

1. Measure the cutter with calipers: the cutting diameter (for a V-bit: across the widest part of the cutting
   edges), the cutting length (how far the cutting edges reach up from the tip), and the shank.
2. Open **Cutters and speeds**, select the cutter, click into a field and type the value in mm.
3. Press **Enter** or click into another field: that saves it. A blue bar at the top says it was saved.

For a V-bit, the drawing and the line "Deepest V-carve with these values" follow at once. A short cutting length
can be what limits the depth; the drawing says which. The next **1 Set machining** window offers that depth.

A value that does not fit is refused with one sentence under the field in red, for example "Cutting length must
be a number, like 3 mm; not 'two'." Nothing is saved then: fix the value or press **Reset to shipped**.

### Raised speeds

The shipped speeds are the upper limit gcodile knows for each cutter. You may set a feed, plunge feed, stepdown or
spindle speed above it, for example after testing on your machine. The field then shows a **Warning** that the
value is raised above the shipped one, and every Make with this cutter lists the same warning in its result.
gcodile never raises a value for you.

### Going back to the shipped value

Every field has **Reset to shipped**. It removes your value, and the field shows the shipped one again. Typing the
shipped value does the same.

### When does a change count?

The next **Make**, **V-inlay** or **1 Set machining** run uses it. A G-Codile dialog that is already open does not
change; it picks the change up when you run it again. Router files you made before stay as they are: make them
again.

If the window says "This gcodile is too old for the Settings window", update gcodile (`git pull`, then
`pip install -e .` in its folder). Without a screen for windows, use the gcodile app's Machine settings tab.

## What this version does not do yet

- Several layers, moving parts, the laser, other materials than wood, nesting,
  Windows and macOS installers. For those, use the code projects, plates and the workflow app (README).
