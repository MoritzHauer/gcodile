# 0002. Inkscape runs the engine as a separate process over a versioned JSON file contract

- Status: Accepted
- Date: 2026-11-30

## Context

The Inkscape extension (`inkscape/`) runs inside Inkscape's own Python, with inkex and lxml, in whatever version
Inkscape bundles. The engine needs Python 3.11 or newer with numpy, shapely, matplotlib, Pillow and pyvoronoi,
which Inkscape's Python does not have and cannot be expected to get.

Main already works this way: `inkscape/gcodile_make.py` writes a `job.json` (`inkscape/gcodile_common.job_data`)
and runs `gcodile package <job.json> --out <dir>` with `subprocess.run`; `inkscape/gcodile_inlay.py` does the same
with `pair.json` and `gcodile inlay`. Both files carry `"format"` (`gcodile-job`, `gcodile-inlay`) and
`"version": 1`, and the engine refuses any other (`gcodile/package.py`, `gcodile/inlay_model.py`). The engine is
found through `$GCODILE`, the `gcodile.conf` written by `inkscape/install.sh`, or the `PATH`
(`gcodile_common.program()`).

The contract will change: V-carve per shape in Make, an installer, progress for long jobs (R3).

## Decision

The extension and the engine share no code and no Python process. The extension writes a JSON file of plain data
(outlines in mm, depths, ids, stock, cutter, machine) with a `format` and a `version`, runs the engine as a
separate process with that file and an output folder as arguments, and reads back the exit code, one JSON result
on stdout and the files in the output folder. `inkscape/*` never imports `gcodile` (layer rule 4).

The contract is part of [hard-to-change.md](../hard-to-change.md) (entry 3): a change that is not purely additive
bumps the version and gets its own ADR, and both sides change in the same PR.

## Alternatives considered

- **Import gcodile into Inkscape's Python.** No process start, but the user would have to install numpy, shapely
  and pyvoronoi into Inkscape's bundled Python, per platform and per Inkscape release.
- **A long-running local engine service** (HTTP or a socket). Would save the import time per call and allow
  progress, but adds a server, a port and a lifecycle to manage. Worth an ADR of its own if R3 needs it.
- **Pass the SVG to the engine.** Fewer steps in the extension, but the engine would have to understand
  Inkscape's SVG and its attributes; plain outlines in mm keep the engine independent of the editor.

## Consequences

- Easier: the engine can be updated, replaced or run from the shell with the same file; the extension stays
  small and needs only what Inkscape ships; the extension's tests run without gcodile installed.
- Harder: every call pays the engine's start-up (about 0.76 s import in the baseline, [06-runtime.md](../06-runtime.md));
  Inkscape is blocked for the whole run; an installed extension and an installed engine can drift apart, and today
  the extension cannot ask the engine which versions it reads (D10).
- Changes: [03-context.md](../03-context.md), [07-deployment.md](../07-deployment.md), layer rule 4; risks R3 and
  debt D10.
