# 0001. The checker stays independent of the generators and works on parsed G-code only

- Status: Accepted
- Date: 2026-11-30

## Context

gcodile's safety (quality goal Q1) rests on one property: what goes to the machine is checked by code that did
not make it. A bug in a generator must not be able to hide itself by also bending the check. The checker must also
work on `.nc` files from other CAM software, which have no gcodile objects behind them.

This is already a principle ([ROADMAP](../../../ROADMAP.md), "Checking is independent of generating") and a rule
in `CLAUDE.md` ("The checker only works on parsed output"). Main follows it in `gcodile/gcode.py`,
`gcodile/check.py`, `gcodile/sweep.py` and `gcodile/sim.py`. Two modules on the verification side do not:
`gcodile/milled.py` imports `ops`, `vcarve` and `inlay_model` to rebuild the design (D3), and
`gcodile/inlay_fit.py` imported `inlay` and `medial` (D13); since S8 it takes its constants from `model.inlay_budget` and is under the contract.

## Decision

The verification modules `gcode`, `check`, `sweep` and `sim` read only the written file, parsed by
`gcode.parse` into a `Program`, plus the machine profile, the tool library and the stock (`gcodile/config.py`).
They do not import the generator modules `ops`, `passes`, `vcarve`, `medial`, `inlay`, `stack` or `plate`, not
even inside a function. `gcodile check` runs the same code on any `.nc` file.

This is layer rule 1 in [05-building-blocks.md](../05-building-blocks.md). It is enforced with `import-linter`
by `tests/test_import_rules.py`; `milled` stayed on an explicit, commented ignore list until D3 was paid (seam S7: `milled.analyse` takes the design as data).

## Alternatives considered

- **Check the toolpath objects before writing.** Faster and simpler, but it trusts the post-processor and the
  writer, and cannot check files from other software.
- **Share geometry helpers between generator and checker.** Less code, but a bug in a shared helper would pass
  both sides at once, which is exactly what the independence is for.
- **Let the checker import generator constants** (for example tolerances). Convenient, but a change to a
  generator constant would silently change what the checker accepts.

## Consequences

- Easier: trusting a file at the machine; checking files from Estlcam, Fusion and other software; replacing a
  generator without touching the checker.
- Harder: the checker re-derives what it needs from the file and the profile, which costs time (the exact V-bit
  check is a large share of a V-carve build, [06-runtime.md](../06-runtime.md)). New G-code features such as arcs
  must be supported in the parser and the checks before a generator may emit them (D14).
- Changes: [hard-to-change.md](../hard-to-change.md) entry 1; layer rule 1; debt D3, D13 and D14.
