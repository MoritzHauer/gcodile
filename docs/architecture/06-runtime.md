# 6. Runtime

## Where the numbers come from

All times below are from `bench/baseline.json`, measured with

```bash
.venv/bin/python -m bench.run --repeat 3 --out bench/baseline.json
```

on commit `1d32abd` (2026-11-29), on an AMD Ryzen 7 PRO 4750U (16 threads, 30 GB), Python 3.12, shapely 2.2 with
GEOS 3.14. `bench.run` runs every case in its own process with `GCODILE_WORKERS=1` and the stage timer
(`bench/stages.py`), and keeps the best of 3 runs. Stage times are inclusive and summed over all calls. One case
alone: `.venv/bin/python -m bench.run --cases B2-plain --repeat 1`. The cases are described in
[bench/README.md](../../bench/README.md).

The baseline predates the speed changes of [#34](https://github.com/MoritzHauer/cnc-gcodile/pull/34) (lazy imports, `vcarve.reached()` merged per cutter radius, outline
simplification before the medial axis, the numpy simulation). Those touch the import, `reached`, medial and
simulation stages below, so the V-carve numbers are upper bounds until the baseline is measured again.

| Case | What | Wall | CPU | Peak RSS | Output |
|---|---|---:|---:|---:|---|
| B1 | `gcodile build projects/heart` | 3.8 s | 6.8 s | 321 MB | 2 files, 4 522 lines |
| B2-plain | "GCODE", 30 mm, V-carved 2.5 mm deep, no floor clearing | 68.6 s | 70.0 s | 432 MB | 87 547 lines, est. 334 min |
| B2-clear | the same with a 4 mm end mill clearing the floor | 135.4 s | 137.3 s | 899 MB | 92 345 lines, est. 385 min |
| B3 | `gcodile inlay tests/fixtures/inlay-notch.json` | 46.6 s | 48.6 s | 604 MB | 4 files, 75 059 lines |
| B4 | `gcodile build projects/fish` (layered stack) | 15.8 s | 21.8 s | 403 MB | 6 files |
| B5 | `projects/waves` as a laser workflow: trace, simulate, export | 5.7 s | 7.7 s | 1 087 MB | 19 files |
| B6 | Inkscape Make on `tests/fixtures/inkscape/heart.svg`, headless | 3.0 s (Make 2.1 s, engine 1.7 s) | 10.5 s | 74 + 169 MB | 1 file |
| B7 | `gcodile check` alone on B2-plain's file | 27.0 s (check 16.9 s) | 29.0 s | 193 MB | |
| import | `import gcodile.__main__` in a fresh interpreter, best of 5 | 0.76 s | | | |

## 6.1 `gcodile build` of a plain V-carve job (B2-plain)

A plain job is built once, on its own stock (`project.build_project` in `gcodile/project.py`). Only with
`gcodile build --sheet` is it built a second time, as sheet load S1, the same single part nested on a board
(`plan.parts_of_job`); with the default workers S1 then runs in a worker beside the own build. The baseline
numbers (B1, B2-plain, B2-clear) were measured before [#39](https://github.com/MoritzHauer/cnc-gcodile/pull/39), when every plain build did both (D1), so
their wall time, CPU time and memory include the second build. The times in the diagram are per build (half of
the summed stage time).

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
  P->>P: make_plan, the whole job as one part, 0.1 s
  loop own stock, and a second time as sheet load S1 only with --sheet
    P->>J: build_job
    J->>V: plan 11.6 s: carve_lines 5.6 s (medial 3.3 s), cut_in_levels 2.5 s, simplify of the moves 3.5 s
    V-->>J: moves
    J->>J: to_gcode 0.45 s, parse 1.1 s
    J->>S: simulate_files 7.1 s
    J->>C: check 11.4 s, of which sweep.engagement 10.4 s
    J->>S: render 1.2 s, milled.analyse 0.5 s
  end
  P-->>U: out/ with PLAN.md and viewer.html, 68.6 s wall
```

The exact V-bit check (`sweep.engagement`) costs about as much as generating the path. Every stage after
planning scales with the number of moves; see the sensitivity points in
[01-introduction-and-goals.md](01-introduction-and-goals.md).

With floor clearing (B2-clear) planning grows to 43.4 s per build, of which `vcarve.reached` takes 30.4 s; [#34](https://github.com/MoritzHauer/cnc-gcodile/pull/34)
replaced that code after the baseline.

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
  Note over G: import of gcodile.__main__ 0.76 s
  G->>G: to_job, toolpaths, to_gcode, simulate, check, milled, render
  G-->>E: progress lines on stderr, shown in the progress window
  G-->>E: exit code, result as JSON on stdout, files in dir (engine 1.7 s)
  E->>R: parse_result, then the window (skipped with GCODILE_PLAIN)
  Note over I,R: Inkscape is blocked for the whole 2.1 s of Make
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
  G->>P: pocket and mirrored plug, 11.7 s
  G->>G: check each of 4 files 4.9 s (sweep 4.0 s), parse 0.9 s
  G->>F: fit of the simulated boards 25.2 s
  Note over F: gives up after TIME_LIMIT 900 s, which a slow CPU could reach (R4)
  G->>G: pictures (savefig) 1.7 s
  G-->>E: files and report only if the plug fits, 46.6 s wall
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
  A->>T: tone levels to shapes, 0.48 s
  U->>A: simulate
  A->>B: build every layer, check and simulate, 4.5 s
  Note over B: the state hash only marks a result stale, so a second simulate repeats all work
  U->>A: export
  A-->>U: files, setup sheets and zip, 0.01 s after simulate. Peak 1.09 GB
```
