# 0016. Geometry backend and tolerance policy: GEOS stays the native reference, pure Rust for WebAssembly, the cut decides

- Status: Accepted
- Date: 2026-12-06

## Context

The geometry stack is [hard-to-change.md](../hard-to-change.md) entry 5: GEOS through shapely, pyvoronoi's
integer Voronoi in `gcodile/medial.py` (`SCALE`, `INT_LIMIT`, `medial.py:24-25` at `73adcc6`: Boost.Polygon on 32-bit
integers), and text outlines from matplotlib's `TextPath`. 38 of the 66 engine modules (the `.py` files under
`gcodile/` other than `__init__.py`, at `73adcc6`) import shapely, and every tolerance in
the generators and the checker is tuned against GEOS's offsets, unions and `buffer(0)` repairs. Entry 5 already
says that byte-equal G-code is not a usable oracle for a library change; the bench surface metric
(`bench/metrics.py`) is.

Phase 4 brings Rust kernels into the Python engine, and phase 5a a pure-Rust milling core for WebAssembly hosts
([target/roadmap.md](../target/roadmap.md)). GEOS and Boost cannot build for WebAssembly without C++
([ADR 0014](0014-rust-workspace-and-optional-native-wheel.md)). A Rust spike on the B2 geometry at `f7f32a3`
measured the candidates ([target/geometry-and-tolerances.md](../target/geometry-and-tolerances.md)):

- geo / i_overlay was 9-13x slower than GEOS on the pocket offset loop (0.076 s against 0.006 s) and 3.3x faster on
  the V-carve reach step (0.307 s against 1.015 s); boostvoronoi gave the same topology counts as pyvoronoi on the
  B2 outline, 0.226 s against 0.326 s. The absolute times fit quality goal Q3.
- Against shapely, geo / i_overlay and clipper2-rust drift by 0.00017-0.021 mm, growing with the offset distance;
  on the largest case both Rust libraries agree with each other better than with GEOS, which points at GEOS's own
  simplification of the buffer input. raygeo 2.5 drifted 0.130 mm with its default settings, and as a dependency it
  pulls in tokio, serialport, fontdb, lopdf, qrcodegen, rayon and getrandom's JS backend.

Phase 1a froze the golden corpus on `main` (`tests/golden/`, 9 cases, recorded by `scripts/record_goldens.py` and
verified by `tests/test_goldens.py`, `e007273`), with comparison tolerances of its own
([04-solution-strategy.md](../04-solution-strategy.md), golden fixtures). This policy has to say how they relate to
the gates for Rust code.

Without a written policy each kernel port would pick its own library and its own limit, and a failing comparison
could be fixed by widening a test tolerance. Goal entry T5 makes the policy hard to change once phase 4 lands.

## Decision

**Backends.**

| Engine | Geometry | Voronoi |
|---|---|---|
| Python code of the Python engine (CLI, app, Inkscape, FreeCAD), and its fallback for every kernel | shapely / GEOS, the native reference; no phase removes it | pyvoronoi, with the same integer scaling as today |
| Rust code: kernels in the Python engine through PyO3, the Rust engine, WebAssembly builds | geo / i_overlay, only inside `gcodile-geom` (from phase 5a) | boostvoronoi, only inside the crate that needs it: `gcodile-vcarve` in phase 4, `gcodile-geom` from phase 5a |

So in phase 4 (R3) a V-carve build in the Python engine runs pyvoronoi when the medial walk falls back to Python, and
boostvoronoi inside the native `medial_paths` kernel when the wheel is present; the kernel takes the region and
returns paths, and no Voronoi diagram crosses the PyO3 boundary.

- Not used: the C++ Clipper2 wrapper, GEOS or OpenCASCADE through FFI in Rust (C/C++ dependencies, not
  WebAssembly-clean), and raygeo as a backend.
- **raygeo has an entry gate.** Before phase 5a starts, a spike (counted in phase 5a) decides in two steps:
  1. **Dependencies first, about one hour.** Build raygeo for `wasm32-unknown-unknown` with its default features off
     and run `cargo deny` with `native/deny.toml` on a scratch crate. If any feature set still pulls in tokio,
     serialport, fontdb, lopdf, qrcodegen, rayon (outside a feature), getrandom's JS backend, a `-sys` crate or a
     licence outside the allow-list, the spike stops there and the choice stays closed.
  2. **Only then measurement, ESTIMATE 1-2 pd.** `plan_clearing`, `plan_profile` and a configurable arc tolerance
     against geo / i_overlay on the golden fixtures and B1-B7. raygeo passes when it meets every core-crate rule of
     [ADR 0014](0014-rust-workspace-and-optional-native-wheel.md), every hard gate below, and the diagnostic bound
     below on every fixture.
  A pass reopens the choice, and only by an ADR superseding this one.
- No third-party geometry type leaves `gcodile-geom`; the rest of the workspace sees the model's `Region` and
  `PathSet` (ADR 0014), so the backend can be swapped behind one crate.
- Text to outlines stays matplotlib's `TextPath` in Python; the Rust core does no font shaping.
- A host never picks the backend. The engine names the geometry and Voronoi backends it used on the setup sheet and
  in `package.Result` (an additive field, [contracts.md](../contracts.md)) from the PR that lands the first Rust
  generator kernel (phase 4 R3), together with the checker of
  [ADR 0015](0015-verifier-independence-across-two-languages.md); `engine.hello` reports them once protocol v3
  (phase 2) exists (`capabilities.geometry`).

**The frozen Python baseline.** The comparison rules of `tests/test_goldens.py` at `e007273` are adopted as they
are. They hold the Python engine to its own recorded output on every PR, and they stay in force after any Rust kernel
lands (the Python fallback must keep passing them):

| What | Rule |
|---|---|
| corpus integrity | `tests/golden/manifest.json` stores the SHA-256 and the size of every file's decompressed bytes; `.gz` files use deterministic gzip (`mtime` 0, no embedded file name, level 9); the corpus stays under 10 MiB |
| writer | posting each case's recorded `toolpaths.json.gz` gives `expected*.nc.gz` byte for byte, arcs off and arcs on, at the recorded precision (3, or 5 for `notch-inlay-nc`) |
| parsed program | `strict`, the segment, rapid, cut and line counts, `seen`, `max_line_length`, `lengths_sha256`, `problems` and `notes` exact; `bounds` and `spindle` within `1e-6` |
| checker | per finding, `level`, `code` and `text` exact, `value` within `1e-6`; `minutes`, `worst_bite` and the heightmap's `res`, `extent`, `min_z`, `max_z`, `mean_z` within `1e-6`, its `shape` and `below_zero_cells` exact; `doc_line` exact when it is `None` or `0` or when `check.cut.too_deep` is emitted, otherwise a positive value only has to stay positive, since moves that share a vertex can tie on `worst_bite` within one ULP |
| regenerated toolpaths | tool order, labels, rpm, notes and the toolpaths' findings exact, the rapid and feed structure exact, every coordinate and feed within `GEOM_TOL` = `1e-6` mm; only where a Douglas-Peucker tie shifts a feed run: its end points within `1e-6`, the same set of feeds, a move count within max(2, 1 % of the recorded run), and a bidirectional 3D point-to-polyline distance within `CURVE_TOL` = `2e-4` mm (2 × `vcarve.SIMPLIFY`, 0.0001 mm) |
| pockets, medial walk, GEOS edges | prepared clearance areas within `1e-6`; medial junctions, point counts and Voronoi topology counts exact, `xy` and `rho` within `1e-6`; buffer, mitre-seam and `buffer(0)` areas and perimeters within `1e-6`, polygon counts and validity exact |
| bench metrics (`metrics.json`) | `parts` and `parts_lost` exact; `wall_rms`, `max_gouge`, `max_left`, `floor_mm2`, `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2` within `1e-4`; files, bytes, lines, arcs and entries exact; `cut_m` and `rapid_m` within `1e-3`; `minutes` within `1e-2` |

Never exact float equality and never a hash of float bytes on regenerated geometry (`lengths_sha256` hashes integer
line lengths). The recorder rounds the scalars it stores to 9 decimals and counts a height cell as below zero under
`-1e-9`; those are recording rules, not comparison tolerances.

These rules compare the Python engine with itself: same code, same libraries. Rust code is held to the gates below
and to the parity rules of [ADR 0013](0013-posts-as-data.md) (the writer: the same bytes with arcs off) and
[ADR 0015](0015-verifier-independence-across-two-languages.md) (the checker: codes and severities exact, values
within 0.001 mm or 0.01 mm², wording free), on the same corpus. A Rust generator kernel on another geometry backend
is not expected to reproduce the recorded toolpaths within `1e-6`; where it does not, the removed-material and
checker gates decide and the toolpath shape is reported as below.

**Hard gates.** The gates answer two separate questions per operation kind, on every golden fixture and bench case
that uses the kernel:

- **(A) May the Rust kernel replace the Python one inside the Python engine (through PyO3)?** Only when all four
  gates below hold.
- **(B) May the operation kind be offered in a Rust-only build (the Rust engine, WebAssembly hosts)?** When the
  accuracy, checker and text gates hold and the whole job is within the Q3 budget. Losing to GEOS on speed in the
  Python engine (A) does not decide (B): the pocket offset is 9-13x slower on geo / i_overlay than on GEOS
  (0.076 s against 0.006 s), and that kernel alone still uses under 2 % of Q3's 5 s.

| Gate | Applies to | Limit |
|---|---|---|
| removed material | A and B | against the engine-free ideal surface, no worse than the Python engine on `wall_rms`, `max_gouge`, `max_left`, `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2`, `parts_lost` (`bench/metrics.py:148-160`) and the checker's `worst_bite` (`bench/test_budgets.py:46-63`), within the bench's existing absolute and relative tolerance per guard (`pytest -m bench`) |
| checker verdict | A and B | the Python checker gives the same findings on the Rust output as on the Python output, by the parity rules of [ADR 0015](0015-verifier-independence-across-two-languages.md) (codes, severities, values) |
| G-code text | A and B | for the same toolpath, the Rust post writes the same bytes as the Python post, as far as [ADR 0013](0013-posts-as-data.md) gates it (byte-identical with arcs off; with arcs on, each writer's parsed path within `ARC_TOL` + 10^-precision of the arcs-off golden, and the same verdict). Where the backends give different toolpaths, the text is not compared; the two gates above decide |
| time | A | on B1-B7, each case's wall time with the native kernel no more than 5 % above its wall time with the Python kernel, both measured in the same bench run on the same machine (so the calibration of `bench/test_budgets.py` cancels out). Failing keeps the Python kernel in the Python engine and blocks nothing in (B) |
| time | B | the whole job within the Q3 budget ([01-introduction-and-goals.md](../01-introduction-and-goals.md): 5 s for profiles and pockets, 30 s for V-carved text), measured on B1-B7 in the Rust build that offers it (Node for WebAssembly) |

**The removed-material metric covers V-carving only today.** `bench/metrics.py`'s `quality()` asserts a V-bit
(`:121-127`) and compares with the ideal V surface, and `bench/test_budgets.py` guards it on G1, B2-plain and
B2-clear only. Phase 4's generator kernels (the medial walk, `vcarve.simplify`) are V-carve kernels and covered. For
flat and ball operations (`Profile`, `Pocket`, `Trace`; B1 has no accuracy guard today) an engine-free ideal surface
for flat and ball cutters, and guards on B1 and the pocket cases, are a prerequisite of phase 5a: no `gcodile-ops`
kernel of those kinds passes gate A or B before they exist.

**A diagnostic, not a gate: the toolpath shape.** The Hausdorff distance per cutter between the Rust and the GEOS
toolpath is measured on every golden fixture by the differential tests and reported. It is flagged above
**max(0.02 mm, 0.002 × the offset distance)**. A flag does not fail the build, but the PR that brings it states the
case and why the cut is still right. The bound grows with the offset because GEOS's own error does; a fixed limit
against GEOS would measure GEOS, not the cut. Its floor of 0.02 mm is four times the checker's `CHORD_TOL` = 0.005 mm
(`gcodile/gcode.py:151`), ten times `ARC_TOL` = 0.002 mm (`gcodile/post.py:83`), and well below what a hobby router
holds (about 0.1 mm).

**Loosening only by ADR.** A looser hard gate, a looser diagnostic bound, a widened bench tolerance, a looser rule of
the frozen Python baseline (`GEOM_TOL`, `CURVE_TOL`, the metric tolerances, the move-count allowance) or a changed
`CHORD_TOL` or `ARC_TOL` is a new ADR superseding this one, never a test edit. Re-recording a golden fixture
(`scripts/record_goldens.py --record`) is allowed only in a PR that says why, and never to make a kernel pass.

**Kill criterion per kernel.** The PR that brings a kernel runs its gates. If one fails, **one fix round** follows:
a single follow-up PR that names the failing gate and case, diagnoses the cause and changes the kernel (never a
gate, a tolerance or a golden), after which the gates run again. If a gate still fails:

- a failed gate A keeps the Python kernel in the Python engine for that operation kind;
- a failed accuracy, checker or text gate, or the Q3 budget, also means the operation kind is not offered in a
  Rust-only build (from phase 5).

The decision is written down in the PR and in [target/roadmap.md](../target/roadmap.md). Each kernel is judged on its
own: one failing kernel stops neither the others nor the phase.

## Alternatives considered

- **Byte-identical G-code against the Python engine as the gate.** Exact, but no other geometry library gives GEOS's
  vertices; every port would fail on differences far below what the machine can cut (entry 5).
- **A fixed Hausdorff limit against GEOS as a hard gate.** Simple, but it measures GEOS's own simplification, which
  grows with the offset; on the spike's scaled pocket both Rust libraries were 0.021 mm from GEOS while agreeing with
  each other more closely.
- **GEOS or Clipper2 through FFI in Rust.** The same results as today in native builds, but C/C++ dependencies that
  cannot reach a WebAssembly-only host, and two backends to keep in step in Rust.
- **raygeo now.** It plans clearings and profiles directly, but its default drift (0.130 mm) and its dependency tree
  disqualify it as a WebAssembly-clean core dependency until the spike says otherwise.
- **Replace GEOS in the Python engine too.** One backend everywhere, but it re-tunes every tolerance of today's
  engine for no measured gain; the pocket offset is 9-13x faster on GEOS.

## Consequences

- Easier: every kernel port has written gates before it starts; a failing port stops at one kernel, not at a phase;
  the backend can change behind `gcodile-geom` without touching the rest of the workspace.
- Harder: two backends live side by side for as long as the Python engine exists; the bench and the golden fixtures
  become the arbiter of every geometry change in both languages; loosening anything costs an ADR; phase 5a first
  needs a flat and ball ideal-surface metric in `bench/metrics.py` and guards on B1 and the pocket cases.
- Sections, diagrams and layer rules that change with it, when phase 4 lands: [hard-to-change.md](../hard-to-change.md)
  entry 5 and the new entry T5, [07-deployment.md](../07-deployment.md), [contracts.md](../contracts.md)
  (`package.Result` names the backends, R3), risk K1 in
  [target/roadmap.md](../target/roadmap.md); [target/geometry-and-tolerances.md](../target/geometry-and-tolerances.md)
  then points here as its authority. Nothing changes before then.
