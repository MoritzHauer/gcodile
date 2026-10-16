# cnc-gcodile

A code-first toolchain for DIY projects on CNC mills and lasers. It takes an idea, an image or an
AI session and turns it into a machine-ready file. Before anything runs, it checks the file
independently, simulates a preview and writes a setup sheet for the workshop.

```
idea / image / AI session ──► design (geometry) ──► operations ──► G-code / laser files
                                                                      │
                     setup sheet ◄── preview ◄── simulation ◄── check ┘
```

The toolchain is machine-agnostic. Each concrete machine is a small profile in `machines/`, so the same
design can go to any mill or laser that has a profile. Everything is plain text or Python, so an AI
assistant can write, change and verify each step, and git keeps every version.
See [ROADMAP.md](ROADMAP.md) for where this is going.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/gcodile machines                 # list machine profiles
.venv/bin/gcodile build projects/heart     # build a project
.venv/bin/python -m pytest -q
```

Output in `projects/heart/out/`:

| File | Purpose |
|---|---|
| `heart.nc` | G-code for the machine |
| `SETUP.md` | Setup sheet: machine, stock, tool, zero point, check results |
| `heart.png` | Preview: toolpath and simulated result |
| `heart.svg` | Part outline as SVG (Estlcam, Inkscape, LightBurn) |

Check any `.nc` file, e.g. one made in Estlcam or Fusion:

```bash
.venv/bin/gcodile check my.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f --preview preview.png
```

## Layout

| Path | Contents |
|---|---|
| `gcodile/` | The toolchain: geometry, operations, post-processor, G-code reader, checks, simulation, reports |
| `machines/` | Machine profiles: general part + `[mill]` or `[laser]` section |
| `tools/` | Tool and material libraries (feeds, speeds, later laser power/speed) |
| `projects/<name>/` | One project = `job.py`; `out/` is generated locally and gitignored (only the heart example is committed) |
| `designs/` | Source drawings and images |
| `laser/` | Standalone laser tools imported from the Workshop folder: checker, burn simulator, web UI, generators; their output goes to the gitignored `laser/out/` ([laser/README.md](laser/README.md)) |
| `.claude/skills/` | Claude skills `laser-svg-create` and `laser-svg-review` |
| `docs/machines/` | Operating notes and troubleshooting per machine |
| `docs/reference/` | Original third-party material (course slides, checklists) |

## Supported machine kinds

| Kind | Status | Output |
|---|---|---|
| Mill (Grbl) | ✅ profile cuts with tabs, checks, simulation | G-code |
| Laser (LightBurn / galvo) | 🛠 planned in `gcodile`; standalone tools in `laser/` | SVG with layers, LightBurn files |

Current profiles: `gcodile machines`.

## Projects

- [heart](projects/heart/out/SETUP.md): 75 mm heart cut out of 8 mm plywood, 4 mm end mill
