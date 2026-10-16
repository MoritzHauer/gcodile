---
name: laser-svg-review
description: Review an SVG or image for laser cutting/engraving problems before it goes to the machine. Use when asked to check, review or validate a laser file, and as the last step of laser-svg-create.
---

# Reviewing laser files

## 1. Automated check

```
cd laser                                                     # from the repo root
.venv/bin/python laser_check.py FILE.svg --bed WxH            # vectors
.venv/bin/python laser_check.py FILE.png --width-mm W          # images (final engraved width)
```

Options: `--cut-color` (default `#ff0000`), `--spot` beam mm (0.1), `--min-gap` (1.0), `--min-feature` (1.0),
`--min-text` (1.5), `--cut-speed` mm/s for the time estimate. Exit code 1 = at least one ERROR.
Tests: `.venv/bin/python test_laser_check.py`. Missing venv: `python3 -m venv --system-site-packages .venv && .venv/bin/pip install svgelements`.

It finds: invalid XML, non-mm units, bed overflow, text not converted, hidden/clipped elements, open cut
paths, duplicate/overlapping cuts, cut lines too close (incl. thin necks within one outline), tiny cut
shapes, cuts outside the page, sub-beam engrave lines, open filled shapes, tiny text; for images:
resolution, transparency, contrast, dark coverage, grey share (→ dither), non-white background,
detail thinner than the beam, noise specks. Locations are in mm from the top-left.

## 2. Visual check (the tool can't judge looks)

Render and **look** at it: `inkscape FILE --export-type=png --export-dpi=300 --export-background=white --export-filename=out/preview/x.png`.
Check the cut layer separately if colors are mixed.

## 2b. Burn simulation (does it survive the beam?)

```
.venv/bin/python laser_sim.py FILE.svg --area x0,y0,x1,y1 --mode jarvis,gray,line --beam 0.08,0.15 --out out/preview/sim.png
.venv/bin/python laser_sim.py FILE.png --width-mm W --dpi 254,318
```

Always simulate the **smallest detailed region at 1:1** (`--area`, mm) and look at the PNG. Watch for:
near-white fills turning into random dot "sand" (dither modes), gradients dissolving into noise, outlines
breaking into dashes, stripes when beam < line interval (25.4/dpi), line mode burning hidden lines,
outlined text and white strokes. The similarity score is a coarse hint only; judge the picture.
Use the user's real layer power: `--max-power 0.5` (comma list to compare), `--min-power`, and the machine's
firing threshold `--fire` (default 0.05). "below fire" = share of greys that never burn. Similarity ignores
overall darkness; read it together with "black->". `--burn` is uncalibrated until compared with one real test burn on the user's material.

## 2c. Layered projects

`.venv/bin/python stack_check.py out/layers/<name>`: every sheet must be one piece (FAIL = floating part →
`connect.py out/layers/<name>` adds hidden struts). Then look at it in the UI (*Layered preview*, tilted + exploded).

## 3. Manual checklist (not automated)

- Fits: slots/tabs sized for real material thickness + kerf; press fit tested on scrap?
- Inner parts cut before outer outline (LightBurn: *Cut inner shapes first*), parts not left floating.
- Small parts: will they fall through the honeycomb? Add tabs/bridges or cut on a sacrificial sheet.
- Double-sided / flipped jobs: back side mirrored, alignment jig planned.
- Grain direction on long thin wooden parts; living hinges bend across the grain.
- Material safety: no PVC/vinyl/ABS-chlorinated (chlorine gas), no polycarbonate (burns).
- Precision parts (rulers, scales): calibration step documented (cut 100 mm, measure, correct).
- Trademarks / logos: fine for a private gift; flag if it's for sale.

## 4. Report

One line per finding: severity, problem, location (mm), concrete fix. Say which WARNs are accepted and why
(e.g. "white fills: OK, engraving as image"). End with the go / no-go and the scrap test to run first.
