# 0005. Optional G2/G3 arc output, checked to a chord tolerance

- Status: Accepted
- Date: 2026-11-30

## Context

gcodile writes every cut as straight `G1` moves (`gcodile/post.py`). V-carved lettering is mostly long runs of
tiny moves along curves, so the files are large: B2-plain, the word "GCODE" 30 mm high, is 44,964 lines and
899 kB (`bench.cases.b2_job(False)` through `post.to_gcode`, on 53d6923). Short moves can also starve Grbl's planner buffer, so the machine slows down on curves. G2/G3 arcs would
carry the same path in far fewer lines.

Arcs are a change to the G-code dialect, [hard-to-change](../hard-to-change.md) entry 1. Under
[ADR 0001](0001-checker-independent-of-generators.md), the parser and the checks must support a G-code feature
before a generator may emit it. That was debt D14 ([11-risks-and-debt.md](../11-risks-and-debt.md)):
`gcode._arc` cut arcs into fixed 0.5 mm pieces, which put the chords up to 0.1 mm inside a 0.3 mm radius. That
is much coarser than the generators' tolerances. The checker also did not know whether a machine runs arcs at
all.

## Decision

- **Parsing.** `gcode._arc` (`gcodile/gcode.py`) linearises G2/G3 so that every chord lies within `CHORD_TOL`
  = 0.005 mm of the arc. That is a quarter of the checker's `ENGAGE_TOL`. `sweep`, `sim` and `check` keep working
  on straight pieces. Results on files without arcs do not change.
- **Profile.** `MillSpec.arcs` (`gcodile/config.py`), default `false`, records whether the controller runs
  G2/G3 in the XY plane (G17) with I J centres. The Shapeoko profile sets it to `true` (Grbl), marked `VERIFY`.
- **Checker.** `check.check` gives an ERROR for a file with G2/G3 on a machine whose profile does not say
  `arcs = true`.
- **Output.** Arc output is opt-in, through `Job.arcs`, `Stack.arcs` or `gcodile build --arcs`.
  - `post.to_gcode` refuses it with a `ValueError` when the profile does not have `arcs = true`.
  - `post.fit_arcs` replaces a run of at least three cutting moves at one feed with one G2/G3. Every point must lie within
    `ARC_TOL` = 0.002 mm of the arc, which equals Grbl's default `$12`. The run turns one way through at most a
    quarter circle, and Z is linear along the angle.
  - Only G17 arcs with I J centres are written, never R.
  - An arc that no longer holds once its coordinates are rounded is written as its lines.
  - With the option off, the output is byte-identical to the output before.

## Alternatives considered

- **Arcs on by default.** Smaller files at once, but no gcodile arc has run on the machine yet.
- **R-format arcs.** Shorter lines, but R is ambiguous near half circles and loses precision on small sweeps.
  I J is what Grbl checks for a consistent radius.
- **Teach `sweep` exact arc geometry.** Exact, but it would add a second motion primitive to the checker's
  hardest code, for a gain below the machine's repeatability. A 0.005 mm chord tolerance is enough.
- **Leave dense lines and rely on the controller.** Costs nothing, but the files stay large and the planner
  starvation stays.

## Consequences

- Easier:
  - V-carve files shrink to about a third: B2-plain goes to 15,639 lines and 379 kB, with the path within
    0.003 mm of the lines. Measured on 53d6923 with `post.to_gcode(job, toolpaths, arcs=True)` on
    `bench.cases.b2_job(False)`, against the same call with arcs off; the measurement is in
    [#38](https://github.com/MoritzHauer/cnc-gcodile/pull/38).
  - The checker judges arcs from any software to 0.005 mm.
- Harder:
  - Files from other software that contain arcs now fail the check on a profile without `arcs = true`. Such a
    profile has to be checked first and then given `arcs = true`.
  - Plates and workflow projects do not take the option yet.
  - Arcs stay off by default until they have run on the machine.
- Sections, diagrams and layer rules that change with it: [hard-to-change.md](../hard-to-change.md) entry 1;
  debt D14 is resolved. Layer rule 1 is unchanged: the parser and checker learned arcs without importing
  generator code.
