# Cloudray MP-60 (fiber)

Machine profile: `gcodile/data/machines/cloudray-mp60.toml`. **Not yet supported by the pipeline**: the workflow can write its
LightBurn-style SVG, but warns, since the software and the work field are unknown. Most fields still need checking.

## Facts (to be verified)
- Fiber laser for marking and engraving metals (and some plastics). Galvo head: the beam is steered by mirrors, there is no gantry.
- Power: 60 W, assumed from the model name. Is it a MOPA source (adjustable pulse width, needed for colour marking)?
- Work field depends on the field lens (typically 110 × 110 to 300 × 300 mm)

## Open questions
- Which software: EZCAD (2 or 3) or LightBurn Galvo?
- Which field lens is mounted?
- Is there a rotary axis?

## Planned integration
Same idea as the CO2 laser: gcodile produces vector files (SVG/DXF) and, for engraving, prepared bitmaps. The vendor software runs the job.
