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

Select one or more shapes and open **Extensions > G-Codile > 1 Set machining for selection**:

| Choice | What the router does | Colour hint |
|---|---|---|
| Cut out | cuts along the outside of the shape, through the board | red |
| Cut hole | cuts along the inside of the shape, through the board | orange |
| Pocket | clears the inside of the shape down to the depth | blue |
| Engrave along the line | follows the line with the middle of the cutter, to the depth | green |
| Not machined | nothing (removes the setting) | grey |

The depth (mm) is used for Pocket and Engrave. A pocket shape with a hole in it (Path > Combine, or
Path > Difference) leaves the hole standing as an island. The colour is only a hint; the setting is stored in the
shape itself, so you can recolour shapes without losing it.
If nothing is selected, the depth is 0 or a shape is a text, the same G-Codile window as in step 3 says what
to fix.

## 3. Make the router file

Open **Extensions > G-Codile > 2 Make and check router file** and fill in:

- **Board thickness**: measure the board and enter what you measured. The field starts empty, and Inkscape
  remembers the last value, also for another drawing: measure every new board. The result names the thickness the
  file was made for. Through cuts go 0.8 mm deeper so the parts are surely free.
- **Cutter**: the flat cutters of the cutter library.
- **Machine**: the machine profile.
- **Holding tabs**: small bridges keep cut parts in the board so they do not fly around. Recommended.
- **Air frame**: the router first traces the outline 3 mm above the board (nothing is cut), then waits 3 s, so you
  can see that it fits and press stop if it does not. On the Shapeoko the spindle is switched by hand: it turns
  during the frame if you switched it on.
- **Output folder**: choose a folder, or leave it empty to put the files into a folder beside the drawing
  (`<drawing>-router/`; save the drawing first).

"Make and check" does not change the drawing.

## 4. Read the result

The result opens in its own window. Inkscape stays usable while it is open: close it when you are done reading.
A new result, from either dialog, closes the earlier window, so the window on screen always shows the latest run.

- **Router file ready**: the picture of the simulated board (`<drawing>_milled.png`), the board size and the
  thickness the file was made for, the cutter, one line per machined shape (what is done, how deep), where to set
  the zero point, about how long it runs, the warnings (read them), and the files, with a button that opens the
  folder: the router file (`<drawing>.nc`, this one goes to the machine), the setup sheet (`SETUP.md`, read it at
  the machine), the simulated board (`<drawing>_milled.png`) and the cutter's path (`<drawing>.png`). Look at the
  picture before you go to the machine.
- **Not made. Fix these and try again:** each reason, with the name of the shape it concerns (the shape's label
  in Objects, or its id), and the picture of what went wrong when there is one. Nothing is made when a check finds
  an error, and the router file, pictures and setup sheet of an earlier run of this drawing are removed, so nothing
  old looks current. Other files in the folder are left alone. A folder this run made is removed again when
  nothing is left in it. Common reasons: an open shape set to cut or pocket, a shape that
  crosses itself, a pocket as deep as the board, a shape too close to the page edge, a part narrower than the
  cutter, a page without a size in mm.

## 5. At the machine

1. Clamp the board outside the cutter paths (see the picture).
2. Put in the cutter named on the setup sheet.
3. Zero X and Y on the **front-left corner of the board** (the bottom-left corner of the Inkscape page) and Z on
   the **top of the board**.
4. Run the file. Afterwards cut the holding tabs with a knife or saw and sand them flush.

## What this version does not do yet

- **Dialog 1 does not show a shape's current setting.** Inkscape's extension dialogs cannot read the selection
  before they open, so the dialog always opens on the last choice (the dialog says so under the choice). Look at
  the colour hint before you press Apply.
- V-carving and inlays, several layers or boards, moving parts, the laser, other materials than wood, nesting,
  Windows and macOS installers. For those, use the code projects, plates and the workflow app (README).
