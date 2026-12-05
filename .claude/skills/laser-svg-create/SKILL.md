---
name: laser-svg-create
description: Create SVG (and engrave images) for a CNC laser cutter/engraver — parametric parts, boxes, rulers, signs, line-art. Use when asked to design, generate or modify anything to be laser cut or engraved.
---

# Creating laser files

Every command runs from the repo root: `gcodile laser check | burn | stack` (or `.venv/bin/python -m gcodile
laser ...`), plus plain `inkscape` and `boxes`. All generated and art files live in the gitignored
`private/laser/`: `art/` (input art), `out/` (finished files), `layers/<name>/` (one folder per layered piece),
`preview/` (PNGs). Never commit SVGs or PNGs.

## Pick the tool (what DIY laser people actually use)

| Need | Use |
|---|---|
| Box, tray, drawer, living hinge, gears, organiser | **boxes.py** (`pip install boxes` → `boxes ABox --x 100 ...` or festi.info/boxes.py). Don't hand-draw finger joints. |
| Parametric flat part with maths (scales, dials, patterns, grids) | **Python script writing SVG strings** in mm (`archive/laser/ruler.py` is a reading example of the house style; it is archived and not run). No dependency needed. |
| 3D object split into flat plates | OpenSCAD `projection()` → SVG, or the `lasercut` OpenSCAD module |
| Illustration / logo / art | Hand-written SVG file (`private/laser/art/art_*.svg`), previewed and iterated; or Inkscape by the user |
| Photo | Raster: grayscale, contrast stretch, 250–320 dpi, dithered by the laser software (Jarvis/Stucki) |
| Existing bitmap logo → vector | `gcodile workflow` traces it into tone levels and layers, with laser files, checks and a burn preview (`image-workflow` skill); or Inkscape *Trace Bitmap* (tell the user; don't try to hand-trace) |

## House conventions (LightBurn-style layers by color)

- Document `width`/`height` in **mm**, `viewBox` in mm → 1 unit = 1 mm. Never px.
- **Cut** = `stroke="#ff0000" stroke-width="0.1" fill="none"`, closed paths only.
- **Engrave (line/score)** = black strokes ≥ 0.2 mm. **Engrave (fill)** = closed black-filled shapes.
- Extra layers = other pure colors (blue `#0000ff` score, etc.); tell the user which color means what.
- Text ≥ 1.5 mm cap height (≥ 2 mm on plywood); convert to paths before handing off
  (`inkscape in.svg --export-text-to-path --export-plain-svg --export-filename=out_paths.svg`).
- Keep ≥ 1 mm between cut lines, no cut feature < 1 mm, no duplicated cut lines.
- Leave a calibration knob for dimensions that must be exact (e.g. `CAL` in `archive/laser/ruler.py`) and for press fits (kerf, typically 0.1–0.2 mm, compensated by the user's test cut — never assume).

## Occlusion trap

Vector engraving burns every path, including those hidden behind white fills. For semi-realistic art with
overlap/shading: draw with white fills + grays, then export the **engrave layer as a 1000 dpi PNG**
and the **cut layer as a separate SVG**, both the same page size so they align at 0,0:

```
inkscape engrave.svg --export-type=png --export-dpi=1000 --export-background=white --export-filename=engrave.png
```

Useful tricks: outlined tube = black stroke w, then white/gray stroke w−1.5 on the same path (arms, hoses, tie bars).
Design for the medium: in dither modes near-white fills (#f0–#fa) become scattered dot noise and soft
gradients dissolve; prefer pure white, flat mid-tones or hatching, outlines ≥ 0.2 mm. Verify with
`gcodile laser burn FILE --mode jarvis,gray,line --beam 0.1,0.2` and look at the picture it writes.

## Layered shadow boxes

- One cut SVG per sheet, file order = stack order (00 = back), `data-layer-name` / `data-layer-color` on the root.
- **Every sheet carries the frame ring and is ONE connected piece** — no floating parts. Floating objects
  (sun, gear, board face) get straight struts hidden behind the layers in front:
  `gcodile laser stack private/laser/layers/<name> --connect` finds the shortest fully hidden one and rewrites
  the sheet's cut paths (it reports an ERROR if none exists → move the object so something covers it).
  Top-layer objects (a name) can't hide a strut: make them part of the design, e.g. letters on a bar
  joining the frame rims.
- Complex silhouettes: union overlapping shapes into one evenodd cut path (Inkscape *Path > Union*, or shapely in
  a script). Strip thin details (wires, hoses, chalk) first. `archive/laser/layered.py` and `farewell.py` are
  archived generators of such boxes, reading examples only.
- Verify: `gcodile laser check` per sheet and `gcodile laser stack private/laser/layers/<name>` (exit 0 = every
  sheet one piece). Preview each sheet with `inkscape` as in the workflow below; there is no 3D preview for a
  folder of loose SVGs.

## Workflow

1. Clarify material + thickness, bed size, final size, what is cut vs engraved. Default: 3 mm birch ply, 0.1 mm spot.
2. Generate the SVG (script or hand-written art file).
3. Preview: `inkscape X.svg --export-type=png --export-dpi=300 --export-background=white --export-filename=private/laser/preview/X.png`, then **look at the PNG** (Read tool). Zoom with `--export-area=x0:y0:x1:y1` (px at 96 dpi) for details. Iterate until it looks right.
4. Run the `laser-svg-review` skill (checker + checklist). Fix every ERROR; justify or fix WARNs.
5. Hand-off: list files, which is cut / engrave, layer modes (line / fill / image+dither), and a scrap test for the smallest detail.
