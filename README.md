# cnc-gcodile

A code-first toolchain for DIY projects on CNC mills and lasers. It takes an idea, an image or an
AI session and turns it into a machine-ready file. Before anything runs, it checks the file
independently, simulates a preview and writes a setup sheet for the workshop.

```
idea / image / AI session ──► design (geometry) ──► operations ──► G-code / laser files
                                                                      │
                     setup sheet ◄── preview ◄── simulation ◄── check ┘
                          │
   plan: material, nested sheets, tool changes, time ──► viewer.html (everything, in the browser)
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
| `viewer.html` | Everything below with pictures, in one page: open it in a browser, straight from disk |
| `heart.nc` | G-code for the machine, the heart on its own piece of stock |
| `SETUP.md` | Setup sheet: machine, stock, tool, zero point, check results, milled result |
| `heart.png` | Preview: toolpath and simulated stock |
| `heart_milled.png` | The milled result simulated from the G-code (top view and 3D), red where the cutter cannot reach the design |
| `heart.svg` | Part outline as SVG (Estlcam, Inkscape, LightBurn) |
| `PLAN.md` | Plan: material and sheets needed, sheet loads, tool changes, run time, what is not in stock |
| `sheets/S1-multiplex-8mm/` | The part nested onto a standard sheet: one job per sheet load, G-code per tool, its own SETUP.md |

Check any `.nc` file, e.g. one made in Estlcam or Fusion:

```bash
.venv/bin/gcodile check my.nc --machine shapeoko-3-xxl --stock 100x95x6 --tool flat-4mm-2f --preview preview.png
```

## Layout

| Path | Contents |
|---|---|
| `gcodile/` | The toolchain: geometry, operations, post-processor, G-code reader, checks, simulation, reports |
| `machines/` | Machine profiles: general part + `[mill]` or `[laser]` section |
| `tools/` | `mill.toml`: cutters (feeds, speeds, which ones the owner has); `materials.toml`: sheet materials and thicknesses in stock, board size |
| `projects/<name>/` | One project = `job.py`; `out/` is generated locally and gitignored (only the heart example is committed) |
| `private/<name>/` | Personal projects (gifts, names, dates), built the same way; the whole folder is gitignored |
| `laser/` | Standalone laser tools imported from the Workshop folder: checker, burn simulator, web UI, generators; their output goes to the gitignored `laser/out/` ([laser/README.md](laser/README.md)) |
| `.claude/skills/` | Claude skills `mill-project-create` (idea to checked G-code), `laser-svg-create` and `laser-svg-review` |
| `docs/machines/` | Operating notes and troubleshooting per machine |
| `docs/reference/` | Original third-party material (course slides, checklists) |

## Supported machine kinds

| Kind | Status | Output |
|---|---|---|
| Mill (Grbl) | ✅ profile cuts with tabs, pockets with islands, text, layered stacks with moving layers, checks, simulation of the milled result, nesting, project plan, viewer | G-code |
| Laser (LightBurn / galvo) | 🛠 planned in `gcodile`; standalone tools in `laser/` | SVG with layers, LightBurn files |

Current profiles: `gcodile machines`.

## Layered projects

A project's `job()` can return a `Stack` instead of a `Job`: sheets listed back to front, each milled on its own.
A layer can move (`Rotary`, `Linear`), and the stack derives what the motion needs: the swept area plus clearance
is cut out of the layers beside it, an axle gets its glue and running holes. `gcodile build` then writes one folder
per sheet (G-code per tool, previews, SVG, SETUP.md), `STACK.md` with the layer table and assembly, a preview with
front views at several motion positions plus an exploded view, and the whole picture as a colour SVG.
See `gcodile/stack.py` and the `mill-project-create` skill.

## Plan, nesting and the viewer

Every build also answers the workshop questions before the mill runs:

- **What comes off the machine.** The G-code of each job is simulated on the stock, file after file, and rendered from
  the top and in 3D (`*_milled.png`): rounded inside corners, pocket floors, tabs. It is compared with the design;
  red marks what the cutter cannot reach (a pocket corner, a slit or a letter stroke narrower than the cutter, a notch),
  and the build warns when a real detail is lost, not just a corner rounded.
- **Material.** `tools/materials.toml` lists the sheets in stock (material, thicknesses, board size, default
  600 x 1000 mm). The planner nests all parts of a project, grouped by material and thickness, onto as few boards as
  it can (`gcodile/nest.py`: real outlines, rotations 0/90/180/270, small parts may go into another part's window,
  cutter plus web between parts so the tabs hold). A board larger than the machine is first sawn to what fits.
  `--sheet WxH` nests onto an offcut instead.
- **Jobs.** Each sheet load is one job in `out/sheets/` with G-code per tool, so the number of jobs is the number of
  times a sheet is clamped. `PLAN.md` lists the boards, sheet loads, parts, tool changes and the milling time per job
  and in total (ESTIMATE, with the acceleration values of the machine profile). It warns when a project needs a sheet
  thickness that is not in stock or a cutter the owner does not have (`owned` in `tools/mill.toml`).
- **viewer.html** shows all of it, step by step: the design, every layer as drawn and as milled, the nested sheet
  layouts, toolpaths per file, the stack with its exploded view and a slider for the motion, and the plan.
  One self-contained file, no server and no network.

## Projects

- [heart](projects/heart/out/SETUP.md): 75 mm heart cut out of 8 mm plywood, 4 mm end mill
