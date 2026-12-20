# 1. Introduction and goals

## Purpose

gcodile turns an idea, an image, a drawing or an AI session into a file a DIY CNC mill or laser can run, and
checks that file independently before anyone presses start: it re-reads the written G-code, checks it against
rules that do not share the generator's code, simulates it, and writes a preview and a setup sheet
([README](../../README.md), [ROADMAP](../../ROADMAP.md) "Principles").

Projects are Python (`projects/<name>/job.py`) or a readable `project.json` from the workflow app. Everything in
`out/` is generated. Concrete machines are data (`gcodile/data/machines/<id>.toml`, shipped in the package), never code.

## Stakeholders

| Who | Wants |
|---|---|
| The owner (maker, developer) | Safe files for the workshop's mill and lasers; projects as code in git; short build times |
| AI agents working in the repo (skills in `.claude/skills/`) | Plain text and Python they can read, change and verify, with previews to look at before saying done |
| A beginner using the Inkscape extension (planned audience, [docs/inkscape.md](../inkscape.md)) | Draw, press Make, get a checked router file, without a terminal |
| People running files from other CAM software | `gcodile check` on any `.nc` file |

## Quality goals

ISO 25010 names in brackets. Each goal is a scenario: source, stimulus, environment, response, measure.

| Id | Scenario | Status on main |
|---|---|---|
| Q1 Safety [functional correctness] | The owner builds any job in normal use. Every written `.nc` is re-parsed and checked by rules that do not share the generator's code. A through cut past the spoilboard limit, or a V-bit bite over its limit, is an `ERROR`. Measure: no known false pass in `test_checker_catches` (`tests/test_pipeline.py`). | Met for `gcode`, `check`, `sweep` and `sim`. The milled-result verifier `milled.py` compares against a `Design` given as data and imports no generator (D3, resolved by S7). |
| Q2 Beginner install [installability, portability] | A new user on Windows 11, macOS 14 (Intel and ARM) or Ubuntu 24.04 installs the Inkscape extension without a terminal and builds the sample in under 10 minutes. | Not met. Install is a source checkout or a locally built wheel, plus `inkscape/install.sh` on Linux; nothing is published, and there is no licence yet (R2, R10, D15; [07-deployment.md](07-deployment.md)). |
| Q3 Make responsiveness [time behaviour] | The user presses Make on a typical sign; Inkscape is blocked. The result window shows in at most 5 s for profiles and pockets, and in at most 30 s for a V-carved line of text, with progress shown. | Profiles met: bench B6, the heart through the Make extension, takes 2.3 s (engine 1.3 s, [06-runtime.md](06-runtime.md)). V-carve is offered in Make since [ADR 0006](adr/0006-job-json-v2-handshake-and-progress.md), with a progress window and Cancel. There is no bench case for V-carve through Make; B2-plain, a V-carved word through `gcodile build`, takes 11.1 s. Inkscape stays blocked for the whole run (R3). |
| Q4 Understandable failure [user error protection] | The user asks for something the bit cannot do. The message names the shape and the fix, with no traceback. | Met for input the generators refuse: one `[ERROR]` line, or the JSON answer on the Make path, with no traceback (`gcodile/problems.py`). V-carve also warns about strokes it leaves uncut. |
| Q5 Changeability [modifiability] | The owner or an AI agent adds an operation. It touches one class and one test, and CI is green in at most 10 minutes. | The class is easy (the `Profile` pattern in `gcodile/ops.py`). The default `pytest` run leaves out the slow tests and took about 4 minutes (2026-11-30); all tests take about 25 minutes (2026-11-22) and run nightly (D6). |

Sensitivity points, where one constant trades accuracy against time and memory in every later stage:
- `vcarve.SIMPLIFY`, `vcarve.QUAD`, `vcarve.LADDER`, `sweep.CHUNK` and `check.ENGAGE_CELL`;
- `inlay_fit.TIME_LIMIT` turns a time into a correctness verdict (R4);
- the worker count (`parallel.workers()`: `GCODILE_WORKERS`, default the CPU cores, at most 8) multiplies peak
  memory, since every worker holds its own height maps.

Q1 and Q3 have fitness functions in [bench/](../../bench/README.md): line counts and accuracy guards on every
push, time budgets nightly (`bench/test_budgets.py`).
