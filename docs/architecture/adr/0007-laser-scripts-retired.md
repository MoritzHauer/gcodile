# 0007. The `laser/` scripts are retired in favour of `gcodile.laser`

- Status: Proposed
- Date: 2026-12-05

## Context

The standalone scripts in `laser/` came in from the Workshop folder: an SVG and image checker (`laser_check.py`),
a burn simulator (`laser_sim.py`), a stack checker and strut generator for layered shadow boxes
(`stack_check.py`, `connect.py`), a web UI (`laser_ui.py`) and one-off generators (`ruler.py`, `farewell.py`,
`layered.py`, `burn_test.py`). The checker's cut and engrave rules and the burn model were later ported into
`gcodile/laser/` for the workflow, but the scripts stayed, and the skills `laser-svg-create` and
`laser-svg-review` still ran them.

That left two debts ([11-risks-and-debt.md](../11-risks-and-debt.md)):

- **D7.** Two implementations of the same rules, one of them outside lint, types, tests and CI.
- **D8.** The scripts need svgelements and scipy, which `pyproject.toml` does not declare. They ran from a
  separate, hand-made venv. Under numpy 2, `connect.py` crashes (`np.cross` on 2-D vectors).

## Decision

- `gcodile laser check | burn | stack` (`gcodile/laser/cli.py`) replace the scripts, on the package's modules:
  - `check`: `check_svg` and `check_image` (`gcodile/laser/check.py`), with all rules of `laser_check.py`.
  - `burn`: `gcodile/laser/burn.py`.
  - `stack` and `stack --connect`: `gcodile/laser/stack.py`, on shapely geometry instead of a 5 px/mm raster.
- The scipy functions the scripts used are replaced by numpy-only helpers in `gcodile/raster.py` (`label`,
  `erode`). They give the same results as scipy on random and large grids. svgelements is replaced by the
  package's own SVG reader (`gcodile/laser/svg.py`), which now also records text sizes and clip paths.
- The skills call only `gcodile laser ...`, `inkscape` and `boxes`. Generated and art files go to the gitignored
  `private/laser/`.
- `laser/` moves unchanged to `archive/laser/`. Its README says it is not run, linted, type-checked, tested or
  packaged, and names the replacing command per script. Ruff excludes `archive/laser`. Nothing outside
  `archive/` imports from it.
- No new dependency: neither scipy nor svgelements is declared.

## Alternatives considered

- **Declare scipy and svgelements as an optional extra and keep the scripts.** This settles D8 on paper, but it
  keeps two implementations of every rule (D7), and the scripts still break under numpy 2.
- **Delete `laser/`.** This loses the generators and the web UI, which are useful reading examples for future
  layered or ruler projects. The archive costs nothing at run time.
- **Port the generators and the web UI too.** They are one-off generators for the owner's own pieces, and the
  app covers the UI. Out of scope until a project needs them.

## Consequences

- Easier: one implementation of the laser rules, tested in CI (`tests/test_laser_cli.py`, `tests/test_laser.py`);
  the skills work from a plain `pip install -e .`; no undeclared dependency.
- Harder: a folder of loose SVGs has no 3D preview any more (the app shows its own layered projects). The
  generators in `archive/laser/` do not run without their old venv.
- Sections, diagrams and layer rules that change with it: [05-building-blocks.md](../05-building-blocks.md)
  (legacy row removed), [07-deployment.md](../07-deployment.md) (legacy row removed),
  [11-risks-and-debt.md](../11-risks-and-debt.md) (D7, D8 resolved). No layer rule changes: the new modules
  `laser/cli.py` (called only by `__main__`) and `laser/stack.py` import only `gcodile.laser` and the model layer
  (`config`, `problems`, `raster`), and import-linter keeps all contracts.
