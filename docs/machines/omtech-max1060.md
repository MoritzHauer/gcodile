# OMTech MAX1060 (100 W CO2)

Machine profile: `gcodile/data/machines/omtech-max1060.toml`. Supported by the workflow (`gcodile app`, `gcodile/laser/`): cut and fill
engrave as an SVG for LightBurn, checked and burn-simulated. No laser material library yet (ROADMAP phase 3).

## Facts
- 100 W CO2 laser, work area 1000 × 600 mm, autofocus, dust collection
- Driven by **LightBurn**
- Controller: probably a Ruida DSP (OMTech's usual choice). **Verify** on the machine.

## Planned integration
LightBurn drives the machine, so gcodile hands over **files for LightBurn** instead of G-code:
- **SVG with one colour per operation.** LightBurn maps colours to layers (cut / score / engrave), and the power and speed per layer come from a material library.
- Later maybe **`.lbrn2` project files** (XML), which can also carry the cut settings per layer.

## Open questions
- Controller model and firmware?
- Which lens (focal length)? Is air assist available?
- Existing material settings (power/speed per material and thickness), to seed `gcodile/data/tools/laser-co2.toml`?
