# 0004. Machine, tool and library data ship as package data, read with importlib.resources

- Status: Accepted
- Date: 2026-11-30

## Context

gcodile reads machine profiles, tool and material libraries, fonts, the shared motif library and icon sets at
run time. They lived in `machines/` and `tools/` at the top of the repository, and `gcodile/config.py` found them
through `config.ROOT`, the folder above the package. A wheel did not contain them: installed from it,
`gcodile machines` printed nothing and exited 0 and every build failed (R1, [11-risks-and-debt.md](../11-risks-and-debt.md)).
Only an editable install from a checkout worked, which rules out the Inkscape plugin's beginner install (Q2,
[01-introduction-and-goals.md](../01-introduction-and-goals.md)).

## Decision

- The data lives in the package, under `gcodile/data/machines/` and `gcodile/data/tools/` (libraries, `fonts/`,
  `motifs/`, `icons/`), and is listed as package data in `pyproject.toml`. The fetch script for icons and fonts
  is a dev script in `scripts/`, not shipped.
- `gcodile/config.py` reads it with `importlib.resources` (`config.DATA`, `MACHINES_DIR`, `TOOLS_DIR`). Readers
  that need a real file (fonts, the motif libraries in `gcodile/motifs.py`) go through `config.data_path`, which
  refuses a zipped package.
- Finding no machine profiles or no tool libraries is `config.MissingData`; the CLI exits 2 with a message that the
  install has no data. A broken install never succeeds with an empty list.
- The CI job `wheel` builds the wheel, installs it into a fresh venv outside the source tree and builds a copy of
  `projects/heart` with it.

## Alternatives considered

- **Data next to the checkout** (as before, found through `config.ROOT`). Only works from a checkout; a wheel is
  unusable, which is R1.
- **A separate data package** (for example `gcodile-data`). Lets data change without an engine release, but adds a
  second package to version, publish and keep compatible, for files that change together with the code that
  reads them.
- **A user data folder** (for example under the platform's config directory), filled on first run. Right for data
  the user changes, but the shipped profiles would then need an install or copy step and a migration when they
  change; the shipped defaults belong with the code. It stays the candidate for user data (D15).

## Consequences

- Easier: the wheel is a working install; a source checkout, an editable install and a wheel read the same files;
  a broken install is visible at once.
- Harder: shipped data and user data are now in different places. The local overlay `private/settings/`, the
  private motif library, the app's project list and writes to the shared motif library still follow
  `config.ROOT`, which points into `site-packages` in a wheel install. Where user data lives outside a checkout is
  open (D15).
- Changes: [07-deployment.md](../07-deployment.md) (installation table, the wheel, platform matrix),
  [05-building-blocks.md](../05-building-blocks.md), [03-context.md](../03-context.md),
  [04-solution-strategy.md](../04-solution-strategy.md), [hard-to-change.md](../hard-to-change.md) paths; R1 and
  D8 (contourpy) resolved, D15 added.
