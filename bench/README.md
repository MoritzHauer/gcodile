# bench: speed budgets, accuracy guards and the engine comparison

Fixed jobs that time the engine and check that it keeps cutting what it should, built from repo files only
(nothing from `private/`, no owner design; text is DejaVu Sans Bold from matplotlib).
Results, `.nc` files and pictures go to the gitignored `bench/results/`; fetched tools go to `bench/.cache/`.
Only code, `bench/baseline.json` and this file are committed.

## Cases

| id | what | covers |
|---|---|---|
| B1 | `gcodile build projects/heart` | the small everyday build: profile with tabs, checker, pictures, setup sheet |
| B2-plain | "GCODE", 30 mm, V-carved 2.5 mm deep with `v-60deg-1f` on 200 × 60 multiplex, no floor clearing | the V-carve engine (medial axis, levels), its file size |
| B2-clear | the same with the 4 mm end mill clearing the floors | floor clearing on top of B2-plain |
| B3 | `gcodile inlay` on `tests/fixtures/inlay-notch.json` with `v-60deg-1f` | the V-inlay pair: both boards, the fit check |
| B4 | `gcodile build projects/fish` | a layered project: stack, sheets, plan |
| B5 | `projects/waves` as a laser workflow: trace, simulate, export | the image workflow's steps |
| B6 | the Inkscape Make extension on `tests/fixtures/inkscape/heart.svg`, headless | the extension round trip; skipped without a Python that has inkex |
| B7 | `gcodile check` alone on B2-plain's file | the checker on a large file, as with one from other software |
| G1 | the comparison's star with the owner's bit and end mill clearing | small accuracy guard, cheap enough for every push |

Each case runs in its own process with `GCODILE_WORKERS=1` and the stage timer (`stages.py`): inclusive time
and calls of the engine's main functions, wall and CPU time, peak memory. The accuracy guards are worked out
afterwards and not timed. They use the shared metric (`metrics.py`): the files are swept with the real cutter
and compared with the ideal V surface z = -min(d / tan(half angle), max depth).

## Budgets

```bash
.venv/bin/python -m pytest -m "bench and cheap" bench -rs   # every push in CI: line counts and G1's guards, ~1 min
.venv/bin/python -m pytest -m bench bench -rs               # everything, ~10 min (nightly in CI, .github/workflows/bench.yml)
```

The default `pytest` run leaves these out. The budgets are in `test_budgets.py`, next to the review's targets
they ratchet towards. Times are scaled by the machine's calibration against the baseline's, and only ever
loosened. A guard fails when a value gets worse than `baseline.json` beyond its tolerance.

## A run and its delta

```bash
.venv/bin/python -m bench.run                          # all cases, best of 3: bench/results/<git-sha>.json
.venv/bin/python -m bench.run --cases B1 G1 --repeat 1
.venv/bin/python -m bench.compare bench/results/<git-sha>.json   # delta against baseline.json
```

Times depend on what else runs on the machine. The results file notes the `uptime` load before and after.
It also notes the native wheel (`native`: the effective `GCODILE_NATIVE` mode, whether `_gcodile_native` loaded,
its ABI and verify version) and, per case, the kernels the case got from it (`native_kernels`); `bench.compare`
shows both when they differ. `GCODILE_NATIVE=1 .venv/bin/python -m bench.run --out bench/results/native-<sha>.json`
measures the native run; compare it with `--baseline` set to a pure-Python run on the same machine.

## Updating the baseline

When a change makes the engine faster or more accurate (or changes it on purpose), measure on a quiet machine
and commit the new baseline in the same PR:

```bash
GCODILE_NATIVE=0 .venv/bin/python -m bench.run --repeat 3 --out bench/baseline.json
```

The baseline stays a pure-Python measurement (`GCODILE_NATIVE=0`): the nightly bench installs no native wheel.
Measure it on the same machine as the previous baseline, or on one at least as fast: the calibration only ever
loosens budgets, so a baseline from a slower machine would loosen the nightly budgets in CI. Then tighten the
budgets in `test_budgets.py` towards the review's targets where the new numbers allow it.

## The engine comparison (opt-in, slow)

```bash
.venv/bin/python -m bench.run --compare        # B1-B7, then the comparison
.venv/bin/python -m bench.comparison           # the comparison alone: bench/results/compare-<sha>/comparison.md
.venv/bin/python -m bench.comparison --engines gcodile gcarve --conditions sharp60 --cases text star --cell 0.05
```

The comparison runs 11 shapes (`cases.comparison_shapes`) × 2 conditions on every engine that can run here.
`sharp60` is a pointed 60° bit of 12.7 mm, 3 mm deep. `owner60` is the owner's `v-60deg-1f`, 3.175 mm with a
0.2 mm flat tip, 2.5 mm deep. Every engine gets the same feed, plunge and stepdown. It also adds an inlay fit
row for the notch fixture (`fit.py`). It takes an hour or more and never runs in pytest or CI.

| engine | how it runs | fetched into `bench/.cache/` |
|---|---|---|
| gcodile | this checkout, generation only | - |
| gcarve | v0.1.35 (commit f4937d4), `gcarve-core` driven by our own Rust harness (`engines/gcarve_harness/main.rs`), built with cargo | the source, cloned at the pinned commit |
| F-Engrave | 1.78, its own batch mode (`-b`) on Xvfb, settings as its `fengrave_set` lines, our own DXF | the source zip, SHA-256 checked |

A missing tool, cargo, Xvfb or network skips that engine with the reason.

**Licences:** nothing of either tool is committed or redistributed.
- gcarve is proprietary: it may be built for your own use, not redistributed. Only the runner and our own
  harness are in this repo.
- F-Engrave is GPL-3.0-or-later. It runs only as an external program; none of its code is copied or ported.
- F-Engrave's batch mode does no V clean-up, so its floors stay uncleared here, unlike the lab run of
  2026-11-19, which used its V clean-up.

**F-Engrave's runner is untested.** It was written against F-Engrave 1.78's batch mode and settings format, but
it has never run: the machine the comparison was built on has no Xvfb, so F-Engrave was skipped there. Treat its
first results with care and check them against a run by hand.
