# 6. Runtime

## Where the numbers come from

All times below are from `bench/baseline.json`, measured with

```bash
.venv/bin/python -m bench.run --repeat 3 --out bench/baseline.json
```

on commit `14f4e6a` (2026-12-01), on an AMD Ryzen 7 PRO 4750U (16 threads, 30 GB), Python 3.12, shapely 2.2 with
GEOS 3.14. `bench.run` runs every case in its own process with `GCODILE_WORKERS=1` and the stage timer
(`bench/stages.py`), and keeps the best of 3 runs. Stage times are inclusive and summed over all calls. One case
alone: `.venv/bin/python -m bench.run --cases B2-plain --repeat 1`. The cases are described in
[bench/README.md](../../bench/README.md).

| Case | What | Wall | CPU | Peak RSS | Output |
|---|---|---:|---:|---:|---|
| B1 | `gcodile build projects/heart` | 1.4 s | 4.7 s | 182 MB | 1 file, 2 261 lines |
| B2-plain | "GCODE", 30 mm, V-carved 2.5 mm deep, no floor clearing | 11.1 s | 13.6 s | 201 MB | 44 936 lines, est. 71 min |
| B2-clear | the same with a 4 mm end mill clearing the floor | 13.6 s | 16.0 s | 247 MB | 49 793 lines, est. 122 min |
| B3 | `gcodile inlay tests/fixtures/inlay-notch.json` | 34.5 s | 36.9 s | 606 MB | 4 files, 75 059 lines |
| B4 | `gcodile build projects/fish` (layered stack) | 9.7 s | 16.1 s | 406 MB | 6 files |
| B5 | `projects/waves` as a laser workflow: trace, simulate, export | 4.6 s | 6.8 s | 1 078 MB | 19 files |
| B6 | Inkscape Make on `tests/fixtures/inkscape/heart.svg`, headless | 2.3 s (Make 1.6 s, engine 1.3 s) | 10.8 s | 73 + 180 MB | 1 file |
| B7 | `gcodile check` alone on B2-plain's file | 10.5 s (check 7.2 s) | 12.8 s | 156 MB | |
| import | `import gcodile.__main__` in a fresh interpreter, best of 5 | 0.23 s | | | |

## 6.1 `gcodile build` of a plain V-carve job (B2-plain)

A plain job is built once, on its own stock (`project.build_project` in `gcodile/project.py`). Only with
`gcodile build --sheet` is it built a second time, as sheet load S1, the same single part nested on a board
(`plan.parts_of_job`); with the default workers S1 then runs in a worker beside the own build. The baseline
is measured after [#39](https://github.com/MoritzHauer/cnc-gcodile/pull/39) (D1), so B1, B2-plain and B2-clear build once, and the times in the diagram are
those of that one build.

```mermaid
sequenceDiagram
  autonumber
  participant U as Owner or CI
  participant M as __main__
  participant P as project.build_project
  participant J as job.build_job
  participant V as VCarve.plan
  participant C as check and sweep
  participant S as sim
  U->>M: gcodile build
  M->>P: build_project(job)
  P->>P: make_plan, the whole job as one part, under 1 ms
  loop own stock, and a second time as sheet load S1 only with --sheet
    P->>J: build_job
    J->>V: plan 2.75 s: carve_lines 1.4 s (medial 1.15 s), cut_in_levels 0.33 s, simplify of the moves 0.95 s
    V-->>J: moves
    J->>J: to_gcode 0.11 s, parse 0.28 s
    J->>S: simulate_files 0.08 s
    J->>C: check 6.1 s, of which sweep.engagement 5.8 s
    J->>S: render 0.70 s, milled.analyse 0.35 s
  end
  P-->>U: out/ with PLAN.md and viewer.html, 11.1 s wall
```

The exact V-bit check (`sweep.engagement`) costs about twice as much as generating the path. Every stage after
planning scales with the number of moves; see the sensitivity points in
[01-introduction-and-goals.md](01-introduction-and-goals.md).

With floor clearing (B2-clear) planning grows to 6.0 s, of which `vcarve.reached` takes 1.1 s (two calls, merged
per cutter radius since [#34](https://github.com/MoritzHauer/cnc-gcodile/pull/34)).

## 6.2 Inkscape Make (B6)

```mermaid
sequenceDiagram
  autonumber
  participant I as Inkscape
  participant E as gcodile_make.py in Inkscape's Python
  participant G as gcodile package, separate process
  participant R as result window
  I->>E: effect() on the SVG
  E->>E: job_data writes job.json, a temporary file
  E->>G: gcodile engine: the versions it reads (ADR 0006)
  E->>G: gcodile package job.json --out dir --progress
  Note over G: import of gcodile.__main__ 0.23 s (the import row)
  G->>G: to_job, toolpaths, to_gcode, simulate, check, milled, render
  G-->>E: progress lines on stderr, shown in the progress window
  G-->>E: exit code, result as JSON on stdout, files in dir (engine 1.3 s)
  E->>R: parse_result, then the window (skipped with GCODILE_PLAIN)
  Note over I,R: Inkscape is blocked for the whole run, 2.3 s wall
```

Make builds the job once, with no sheet plan. Inkscape waits for the extension to return, so every second of the
engine is a second Inkscape cannot be used (R3).

## 6.3 V-inlay (B3)

```mermaid
sequenceDiagram
  autonumber
  participant E as gcodile_inlay.py or CLI
  participant G as inlay_package.make_inlay_package
  participant P as inlay.plan_pair
  participant F as inlay_fit.verify_pair
  E->>G: gcodile inlay pair.json
  G->>P: pocket and mirrored plug, 7.8 s
  G->>G: check each of 4 files 3.9 s (sweep 3.0 s), parse 0.7 s
  G->>F: fit of the simulated boards 19.0 s
  Note over F: gives up after TIME_LIMIT 900 s, which a slow CPU could reach (R4)
  G->>G: pictures (savefig) 1.4 s
  G-->>E: files and report only if the plug fits, 34.5 s wall
```

## 6.4 Image-to-laser workflow (B5)

```mermaid
sequenceDiagram
  autonumber
  participant U as Owner, browser or CLI
  participant A as app.py or __main__
  participant T as workflow.steps.trace
  participant B as workflow.build.build
  U->>A: trace the image
  A->>T: tone levels to shapes, 0.40 s
  U->>A: simulate
  A->>B: build every layer, check and simulate, 3.7 s
  Note over B: the state hash only marks a result stale, so a second simulate repeats all work
  U->>A: export
  A-->>U: files, setup sheets and zip, 0.01 s after simulate. Peak 1.08 GB
```

## 6.5 Settings window (ADR 0008)

No bench case: each call is one short engine process, not measured.

```mermaid
sequenceDiagram
  autonumber
  participant I as Inkscape
  participant S as gcodile_settings.py
  participant W as gcodile_settings_window.py, its own process
  participant G as gcodile settings, one process per call
  I->>S: effect()
  S->>G: gcodile engine: is the key settings there?
  S->>W: open the window, then return: Inkscape stays usable
  W->>G: settings show
  G-->>W: {"ok": true, "settings": overview}
  W->>G: settings set machine|tool|material name key value
  G->>G: settings.change: coerce and check the value, write only the changed keys to private/settings/
  G-->>W: the fresh overview, or {"ok": false, "error"} with exit 2 and nothing written
```

The app does the same through `GET/POST /api/settings` in its own process. Every later load merges the local
file over the shipped profile (`config.merge`), so a change reaches the next build, Make or app call.

## 6.6 `gcodile laser check | burn | stack` (ADR 0007)

No bench case. Each is one CLI call in the engine's process (`laser/cli.py`), with no build or G-code:
- **check**: `read_svg`, then `check_svg` with the cut and engrave limits (and the machine's bed with
  `--machine`); an image instead goes to `check_image`. Findings are printed, exit 1 on an `ERROR`.
- **burn**: reads the SVG or image, simulates the burn of each setting (`burn_line` or `burn_image`) and writes
  one comparison picture with Pillow. Exit 0.
- **stack**: reads one cut SVG per sheet (`laser/stack.sheets`); with `--connect`, `connect` adds hidden struts
  for floating pieces and rewrites those SVGs in place; then `check` reports pieces that are not held. Exit 1
  on an `ERROR`.

## 6.7 `gcodile plate` (plate projects)

No bench case. The CLI, the app and Python call the same functions in `plate.py` on `project.json` with
`"kind": "plate"`.

```mermaid
sequenceDiagram
  autonumber
  participant U as Owner, browser or CLI
  participant P as plate.py
  participant L as plate_layers.build
  participant J as job.build_job
  participant X as laser: write_layers, check_svg, burn
  U->>P: create, set, add or import, each saved to project.json
  U->>P: simulate
  alt mode layers: a layered piece
    P->>L: build, a Stack through project.build_project (plate_layers imports plate back, D4)
  else mode plate: one board
    P->>J: build_job of the mill colours, one file per tool
    P->>X: the laser colours: SVG with LightBurn layers, read back and checked
  end
  P-->>U: report, also out/report.json with the state hash
  U->>P: export
  P->>P: build again only if the state hash changed, then a zip of out/
```
