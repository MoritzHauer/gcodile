# cnc-gcodile

A code-first toolchain for DIY projects on CNC mills and lasers: from an idea, an image or
an AI session to a machine-ready file, plus an independent safety check, a simulated preview
and a setup sheet for the workshop.

```
idea / image / AI session ──► design (geometry) ──► operations ──► G-code / SVG
                                                                      │
                     setup sheet ◄── preview ◄── simulation ◄── check ┘
```

Everything is plain text or Python, so an AI assistant can write, change and verify each step,
and git keeps every version. See [ROADMAP.md](ROADMAP.md) for where this is going.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/gcodile build projects/heart
.venv/bin/python -m pytest -q
```

Output in `projects/heart/out/`:

| File | Purpose |
|---|---|
| `heart.nc` | G-code for the machine |
| `SETUP.md` | Setup sheet: stock, tool, zero point, check results |
| `heart.png` | Preview: toolpath and simulated result |
| `heart.svg` | Part outline as SVG (Estlcam, Inkscape, LightBurn) |

Check any `.nc` file, e.g. one made in Estlcam:

```bash
.venv/bin/gcodile check my.nc --stock 100x95x6 --tool flat-4mm-2f --preview preview.png
```

## Layout

| Path | Contents |
|---|---|
| `gcodile/` | The toolchain (geometry, operations, post-processor, G-code reader, checks, simulation) |
| `machines/` | One TOML file per machine (`kind = "mill"` or `"laser"`) |
| `tools/` | Tool libraries with feeds and speeds per material |
| `projects/<name>/` | One project = `job.py`; `out/` is generated and committed |
| `designs/` | Source drawings (SVG, DXF, images) |
| `docs/machines/` | How to operate each machine, troubleshooting |
| `docs/reference/` | Original third-party material (course slides, checklists) |

## Machines

| Id | Machine | Status |
|---|---|---|
| `shapeoko-flka` | Shapeoko 3 XXL at the FLKA makerspace, Grbl + CNCjs | milling works, first real run pending |

## Projects

- [heart](projects/heart/out/SETUP.md): 75 mm heart cut out of 8 mm plywood, 4 mm end mill
