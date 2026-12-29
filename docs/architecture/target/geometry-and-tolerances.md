# Geometry backend and tolerance policy

Which geometry library each engine uses, how close a Rust kernel must stay to the Python one before it may replace
it, and the tests that decide. Today's stack is [hard-to-change.md](../hard-to-change.md) entry 5: GEOS through
shapely, and pyvoronoi's integer Voronoi in `gcodile/medial.py` (`SCALE`, `INT_LIMIT`, lines 24-25 at `73adcc6`). The
policy is [ADR 0016](../adr/0016-geometry-backend-and-tolerance-policy.md) (Accepted); where this page and the ADR
differ, the ADR decides.

## The measured numbers

A throwaway Rust spike (outside the repo) timed the candidate libraries on the real B2 geometry exported from
gcodile at `f7f32a3` (2026-12-06), on one thread, best of several runs (shapely best of 7). Agreement was measured
as symmetric difference and Hausdorff distance against shapely's output.

**Time:**

| Step | shapely 2.2 / GEOS 3.14 | geo 0.34 / i_overlay | clipper2-rust 1.3 | Notes |
|---|---:|---:|---:|---|
| pocket offset loop, B2 text (4,933 vertices) | **0.006 s** | 0.076 s (13x slower) | 0.607 s | GEOS simplifies buffer input first; the Rust libraries offset every 0.1 mm text segment |
| the same, scaled x4 | **0.021 s** | 0.189 s (9x slower) | 1.456 s | |
| V-carve reach: buffers plus union (11 radius groups) | 1.015 s | **0.307 s** (3.3x faster) | 0.490 s | about 1 s of a 13.6 s build |
| Voronoi of the B2 outline (4,926 segments) | 0.326 s (pyvoronoi) | - | - | boostvoronoi (Rust): 0.226 s, the same counts of 56,810 edges, 9,852 cells, 18,554 vertices. Only these topology counts were compared so far, not the coordinates |
| medial walk (`_refine`, `_parabola`), Python | about 3.5 s of 3.86 s for `medial_paths` on the unsimplified outline, a worst case | | | in the bench's B2-clear build the outline is simplified first, and `medial_paths` takes 1.14 s of 13.6 s ([roadmap.md](roadmap.md), the kernel ranking) |

**Agreement with shapely (Hausdorff):**

| Case | geo / i_overlay | clipper2-rust | raygeo 2.5 |
|---|---:|---:|---:|
| reach | 0.00017 mm | 0.0033 mm | - |
| pocket, 2 levels | 0.0020 mm | 0.0020 mm | 0.0072 mm |
| pocket, 10 levels, scaled x4 | 0.021 mm | 0.021 mm | **0.130 mm** |

**WebAssembly:** a test module with geo offset and union, boostvoronoi and JSON built to a 683 KB `.wasm` with zero
imports. It ran in Node and matched shapely to 0.004 % in area (797.757 mm² against 797.727 mm² for a -2 mm offset
of a notched 40 x 30 mm rectangle).

What this means:
- **The ratios look bad, but the absolute times fit the budgets.** A 9-13x slower pocket offset is 0.08-0.19 s, far
  inside quality goal Q3 ([01-introduction-and-goals.md](../01-introduction-and-goals.md): at most 5 s for profiles
  and pockets, 30 s for a V-carved line). The pure-Rust backend is acceptable for WebAssembly hosts. Whole-job times
  on it are measured: [Whole-job times in WebAssembly](#whole-job-times-in-webassembly).
- **The largest case drifts most.** geo and clipper2-rust both reached 0.021 mm against GEOS on the scaled pocket
  with 10 levels. Both Rust libraries agree with each other better than with shapely there, which points at GEOS's own
  simplification of the buffer input. That error grows with the offset distance, so the distance to GEOS is a
  reported diagnostic with a bound that grows with the offset, not a hard gate ([Tolerance gates](#tolerance-gates)).
  raygeo, at 0.13 mm with its default settings, drifts furthest.
- **GEOS stays the native reference.** The Python engine keeps shapely through phase 4. No phase removes it.

## Backend policy

| Engine | Geometry | When |
|---|---|---|
| Python engine (CLI, app, Inkscape, FreeCAD) | shapely/GEOS and pyvoronoi, with optional Rust kernels through PyO3 (kept for now under OD8) for the checker (the engagement check first) and the medial walk | phases 1-4, and after them while it passes its benches |
| Rust engine and WebAssembly builds | geo / i_overlay and boostvoronoi behind `gcodile-geom` | phase 5a (core), phase 5b (transports) |
| Not used | the C++ Clipper2 wrapper (not WebAssembly), raygeo as a backend (see below), OpenCASCADE (no B-rep need), GEOS through FFI in Rust (a C dependency, not WebAssembly) | - |

**raygeo.** geo / i_overlay stays the default. raygeo is not a backend today: as a dependency it pulls in tokio,
serialport, fontdb, lopdf, qrcodegen and rayon unconditionally, and getrandom with the `wasm_js` feature on
`wasm32`, which no WebAssembly-clean core crate may carry. Its 0.13 mm drift came from default settings: its
`offset_exact` takes a tolerance. Before phase 5a a spike of raygeo's Rust API (ESTIMATE 1-2 pd) measures
`plan_clearing`, `plan_profile` and a configurable arc tolerance against geo / i_overlay
([roadmap.md](roadmap.md), phase 5a's entry gate). Only a clear result on both drift and dependencies reopens the
choice, by ADR.

**Spike result (2026-12-08).** Step 1 of the entry gate on raygeo 2.9.0 (latest on crates.io, MIT), in a scratch
crate outside the repo with `default-features = false` and no features; the crate, the commands and the full output
are in [spikes/raygeo-2026-12.md](../spikes/raygeo-2026-12.md). That empty set is the minimal one and still exposes
`cnc::plan::clearing::plan_clearing`, `cnc::plan::profile::plan_profile` and `geo::algo::offset_exact::offset_exact`;
no raygeo feature (`net`, `mdns`, `serial`, `remote-daemon`, `m2`, `tls-*`, `browser`/`web-serial`, `python`) can
remove a banned crate, because all of them are non-optional dependencies, so every other feature set is a superset.
The `wasm32-unknown-unknown` build with `native/.cargo/config.toml` succeeds, but its closure
(`cargo tree -e normal,build --target wasm32-unknown-unknown -i <crate>`) holds tokio 1.54.1, serialport 4.10.1,
fontdb 0.24.0, lopdf 0.47.0, qrcodegen 1.8.0, rayon 1.12.0 (each `raygeo -> <crate>`), rayon-core 1.13.0 with a
`links` key (`raygeo -> rayon -> rayon-core`), getrandom 0.4.4 with `wasm_js` (`raygeo -> getrandom`, feature set by
raygeo; also through lopdf and rand 0.10) and wasm-bindgen 0.2.130 (`raygeo -> getrandom -> wasm-bindgen`), plus
libc (`raygeo -> libc`). No js-sys, web-sys, pyo3, wasi, cc, cmake, bindgen or `-sys` crate on `wasm32`; on host
targets windows-sys (through serialport and zbus), linux-raw-sys, core-foundation-sys and io-kit-sys appear.
Licences: serialport is `MPL-2.0`, outside the allow-list. `cargo deny --config native/deny.toml check` exits 4:
`advisories ok, bans ok, licenses FAILED, sources ok`, one licence error (serialport) and six non-fatal duplicate
warnings. **Decision: stays closed.** Step 1 fails on every feature set, so step 2 (the drift measurement) did not run.

A host never picks the backend. The engine names it in `engine.hello` (`capabilities.geometry`), and the setup sheet
names it. The pure-Rust backend exists for WebAssembly hosts and is in scope under OD1's confirmation of the SolidCraft
in-app plugin ([README.md](README.md#open-decisions)).

## Tolerance gates

The gates answer two questions per operation kind, on every golden fixture and bench case that uses the kernel:
(A) may the Rust kernel replace the Python one inside the Python engine, and (B) may the operation kind be offered in
a Rust-only build. Speed against GEOS decides only (A). Next to them, the golden corpus' own comparison rules
(`tests/test_goldens.py`: `1e-6` on coordinates, feeds and finding values, `CURVE_TOL` = `2e-4` mm for
Douglas-Peucker ties, `1e-4` / `1e-3` / `1e-2` on the bench metrics, byte-identical posted G-code, a SHA-256
manifest) are the frozen Python baseline that ADR 0016 adopts as they are.
Since the V-carve canonical rules, Douglas-Peucker keeps the first point within `TIE` = `1e-9` of the largest
error (measured in the kernel's tan-scaled coordinates), so an ULP of libm noise no longer shifts a feed run; only a
difference across `TIE` itself still does, and that is what the `CURVE_TOL` rule still covers.

| Gate | Kind | Applies to | Limit | Measured by |
|---|---|---|---|---|
| removed material | hard | A, B | the accuracy against the engine-free ideal surface no worse than the Python engine's: `wall_rms`, `max_gouge`, `max_left`, `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2`, `parts_lost` (`bench/metrics.py:148-160`) and `worst_bite`, within the bench's existing tolerance per guard. the bench's ideal surface covers V-carve only; phase 5a holds the Rust milling core to Python with interim Rust-only gates for flat cutters and V-bits (below); a ball end mill has no ideal surface yet | `pytest -m bench` |
| checker verdict | hard | A, B | the same findings (codes, severities, values) from the Python checker on the Rust output | golden fixtures, bench cases |
| G-code text | hard | A, B | the dialect writer byte-identical for the same toolpath with arcs off; with arcs on, each writer's parsed path within `ARC_TOL` + 10^-precision of the arcs-off golden, and the same verdict ([ADR 0013](../adr/0013-posts-as-data.md)) | golden `.nc` |
| time | hard | A | each B1-B7 case no more than 5 % slower with the native kernel than with the Python one, in the same bench run | bench |
| time | hard | B | the whole job within the Q3 budget in the Rust build that offers it | bench in that build |
| toolpath shape | diagnostic | - | Hausdorff distance per cutter against the GEOS toolpath, reported, and flagged above **max(0.02 mm, 0.002 x the offset distance)** | golden fixtures, differential test |

**Why the shape is a diagnostic with a growing bound:**
- GEOS simplifies its buffer input and approximates round joins with chords, so its own error grows with the offset
  distance. On the spike's scaled pocket both geo and clipper2-rust were 0.021 mm from GEOS while agreeing with each
  other more closely. A fixed limit against GEOS would measure GEOS, not the cut.
- What decides is the cut: the removed-material metrics compare each engine with the ideal surface, and the checker
  must reach the same verdict.
- 0.02 mm, the bound's floor, is four times the checker's chord tolerance (`CHORD_TOL` = 0.005 mm,
  `gcodile/gcode.py:151`) and ten times the arc-fit tolerance (`ARC_TOL` = 0.002 mm, `gcodile/post.py:83`), and well
  under what a hobby router holds (about 0.1 mm).

### Removed material for flat cutters: the interim Rust-only gate

ADR 0016 asks for a flat and ball ideal surface in `bench/metrics.py` and guards on B1 and the pocket cases before a
`gcodile-ops` kernel can pass gate A or B. Those do not exist yet. **Owner decision 2026-12-14 (option B):** until
they do, the gate is implemented Rust-only, as an interim form of the ADR's bench gate. It adds no Python metric, no
`bench/baseline.json` row and no guard, and it does not replace them: gate A (the PyO3 kernel) stays blocked until
the bench gate exists. The ADR's decision text is unchanged.

- **Where:** `removed_material_no_worse_than_python` in `native/crates/gcodile-ops/tests/profile_parity.rs`,
  `pocket_parity.rs` and `trace_parity.rs` (shared code in `tests/removed_material/mod.rs`), on every non-refusal case
  of the recorded fixtures: all Profile cases (B1 is `heart-profile`, from `projects/heart`), all Pocket cases and all
  Trace cases. `removed_material_gate_catches_a_shallow_cut` shows the gate fails on a worse toolpath.
- **How:** the recorded Python toolpath and the Rust toolpath of a case are swept with the real flat cutter on one grid
  (`gcodile-verify`'s exact sweep, 0.1 mm cells) and compared with one ideal surface made from the drawing and the
  cutter radius `r` alone (distance fields; neither engine's offset is used). Cells within two cells of an edge of the
  ideal cut are not judged.
- **Ideal surface (flat cutters; a ball end mill is not covered: the exact sweep does not support it and no fixture
  uses one):** height `-depth` where the cutter can reach, 0 elsewhere.
  - Profile: every point within `r` of the contour the centre follows, at distance `r` from the part's outer ring
    (outside: the unbounded side; inside: the part; on: the ring). A corner or notch the disc cannot enter stays
    standing and counts as expected leftover. In a straight tab span the cells whose whole reach lies inside the span
    are at the tab top; the zone around a tab end or a bent tab is not judged. Parts with holes are not judged.
  - Pocket: the opening of the cutting shape (shape plus clearance, islands standing) by the cutter disc.
  - Trace: every point within `r` of a drawn line.
- **Metrics:** `max_gouge`, `max_left`, `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2`, `parts_lost` as in
  `bench/metrics.py`; `floor_rms` (the RMS error over the cells that should be cut) stands in for `wall_rms`, because
  the walls of a flat cut are vertical; `worst_bite` is the checker's deepest-cut value (`check.info.cut_depth` and
  its siblings) on each posted toolpath.
- **Rule per metric:** Rust <= Python + max(1e-3, 1 % of Python).
- **Measured (2026-12-14):** the rule holds on every judged case, and Rust and Python are equal to four digits on every
  metric, as the toolpaths agree to 1e-6 mm on all but three pockets. `max_gouge`, `max_left`, `floor_uncut_mm2`,
  `parts_lost` and `floor_rms` are 0 on all Profile and Trace cases. The ideal surface leaves these residuals, equal in
  both engines and not diagnosed: `outside_cut_mm2` 3.28 on the sail pocket and the right stock-edge relief pocket
  (two cases with relief polygons), 31.92 on `b2-vcarve-clear`'s floor clearing; `gap-stays` (the seam test, a gap the
  seam must not close) 1.84 `floor_uncut_mm2`, `max_left` 2.0, `floor_rms` 0.122. The gate holds Rust to Python, so
  these do not fail it; they show where the ideal surface is coarser than the generators' own rules.
- **Run time:** about 12 s (Profile), 15 s (Pocket) and 3 s (Trace) in a debug test build.

A looser hard gate or a looser diagnostic bound is a new ADR, never a test edit. A kernel that fails its gates after
one fix round (one follow-up PR that changes the kernel, never a gate) stays Python, and the decision is written down
([roadmap.md](roadmap.md), phase 4's kill criterion).

### Removed material for V-bits: the interim Rust-only gate

The same owner decision (2026-12-14, option B) and the same form as the flat-cutter gate above, for `gcodile-vcarve`:
no Python metric, no `bench/baseline.json` row, no guard; the ADR's decision text is unchanged.

- **Where:** `native/crates/gcodile-vcarve/tests/removed_material.rs`. It includes the flat gate's code
  (`gcodile-ops/tests/removed_material/mod.rs`, by `#[path]`: grid, exact sweep, metrics, rule) and adds the V-bit's
  ideal surface. `removed_material_no_worse_than_python` covers all 17 non-refusal recorded cases of
  `tests/fixtures/carve.json` that are no B2 case: the golden `medial-and-geos-edge` and `sign-vengrave` (letters and
  border) and the synthetic V-carvings and V-engravings. `removed_material_no_worse_than_python_b2` (`#[ignore]`)
  covers `b2-vcarve-plain`, and `b2-vcarve-clear` and `star-clear` with their floor clearing (the Python result is the
  golden `toolpaths.json.gz`, the Rust one is `plan`). `removed_material_gate_catches_a_shallow_cut` shows the gate
  fails on a Rust toolpath cut 0.5 mm too shallow or too deep.
- **How:** as for flat cutters, with the V-bit's own sweep (`gcodile-verify` supports a V-bit with an angle). For
  floor clearing every cutter of the case (the end mills and the V-bit) is swept and the lowest height of any is the
  case's surface. The grid is 0.1 mm cells (0.12 mm on the B2 text, where the 500,000-cell limit makes it larger).
- **Ideal surface** (from the drawing and the cutter alone: exact distances to the drawn outline, no offset and no
  medial axis of either engine): a V-bit of half angle `a` (`t = tan a`) and flat tip radius `r0` meets the outline at
  `reference_z` and cuts `z(p) = clamp(reference_z + (r0 - M(p)) / t, -depth, 0)`; `M(p)` is the largest signed
  distance to the outline (inside > 0) within `r0` of `p`. Where the distance grows at unit rate from `p` for `r0` (a
  straight wall), `M = s(p) + r0` and `z = reference_z - s(p) / t`, the sharp cone's surface; along the medial axis
  the flat tip is a ridge of up to `r0 / t` that no sharp-cone formula has (without it every case shows 0.10 to 0.64
  mm `max_left` in both engines). A centre outside the region is no cut position, but the formula holds for the
  cells outside it that a `reference_z` below 0 cuts.
  - V-carving: the drawn polygons with their holes; `depth` is `max_depth`. With floor clearing the surface is the
    same, the floor at `-depth` included. Without `clear_floor` the V-bit cuts the walls and the cap contour only, so
    the floor inside the cap contour is the stock top and the groove's flank, and the gate does not judge it (nor a
    margin around the floor's edge).
  - V-engrave: `VEngrave.region` as `gcodile/vcarve.py` defines it: the drawn polygons together with each open line
    widened to a groove of `width / 2` each side (`s = width / 2 - distance`, an exact distance field of the lines);
    `depth` is `VEngrave.depth_limit` (`max_depth`, else the bit's usable depth less `DEPTH_RESERVE` and the stock
    less `MIN_BASE_FLOOR`).
  - Not judged: a cell within two cells of the region's edge (where the surface reaches 0); in a union of shapes, a
    cell whose winning shape's nearest outline point lies inside another shape or, for a groove, within its half
    width of another of its lines (two grooves that cross at an acute angle: the union is wider there than either
    says, and no closed form is used).
- **Metrics and rule:** the flat gate's; `floor_rms` is `height_rms` here, the RMS height error over the judged cut
  cells, and `worst_bite` is taken over the V-bit's files only, as in `bench/metrics.py:worst_bite` (a clearing end
  mill's normal 2.5 mm bite would mask a V-bit cutting far deeper than its stepdown). Rust <= Python + max(1e-3, 1 % of
  Python) per metric. A case the gate cannot measure fails it, and a gate run that judges no case fails.
- **Measured (2026-12-21, ESTIMATE for any other host):** All 20 cases hold the rule (19 at first; `vengrave-zigzag-stepdown` after the one fix round below). Rust and Python are equal
  to four digits on most metrics, and the plain V-carvings are within 0.016 mm of the ideal (`max_gouge`), with
  `max_left` 0 and `height_rms` at most 0.0035 mm (`no-floor`; B2 plain 0.0021). The V-engravings have `max_left` at
  most 0.017 and `height_rms` at most 0.012, and 0.020 on the zigzag. `floor_uncut_mm2`, `outside_cut_mm2`, `area_symdiff_mm2` and `parts_lost` are 0 on every case. The ideal
  leaves residuals, equal in both engines and not diagnosed: `max_left` 0.025 (B2 plain), 0.049 (`b2-vcarve-clear`)
  and 0.049 (`star-clear`); `max_gouge` 0.071 (`groove-engrave`), 0.137 (`vengrave-mixed`) and 0.170
  (`vengrave-zigzag-stepdown`), at crossings of grooves the closed form above does not judge exactly; the outline
  simplification (up to `OUTLINE` = 0.02 mm inward) shows in the rest.
- **Fix round (2026-12-21): `vengrave-zigzag-stepdown` now holds the rule.** `max_left` was Rust 0.0153 mm against
  Python 0.0132 mm (limit 0.0142); it is 0.0132 / 0.0132 now, every other metric equal as before. Cause: the region
  (two crossing grooves) is the same ring of 561 vertices as GEOS's, but runs the other way round from another start,
  and the outline simplification keeps a ring's first two points, so it took other vertices at the groove's round end.
  `vengrave_region` now starts the shell of a lines-only region where GEOS's buffer does (the lowest-leftmost
  crossing of the offset curves, shell clockwise); the case's moves equal Python's and it left `REGION_DIFFERS`. No
  gate, tolerance or golden changed.
- **Run time** (ESTIMATE; Intel Core i5-6200U, Linux, 2026-12-21): about 53 s for `removed_material_no_worse_than_python`
  in a debug test build (13 s in release), and about 54 s in release for the B2 test, which is why that one is
  `#[ignore]` (run it with `cargo test --release -p gcodile-vcarve --test removed_material
  removed_material_no_worse_than_python_b2 -- --ignored`). CI does not run the ignored tests (owner decision
  2026-12-21: they stay manual).

### Whole-job times in WebAssembly

Time gate B of the table above, measured in the release `gcodile_wasm.wasm` (2,627,366 bytes, zero imports) under
Node 20 by `native/crates/gcodile-wasm/node/run_jobs.mjs --all --runs 3`. The nightly Bench workflow's `wasm-jobs` job
runs it without `--runs` as the hard time gate; CI's `rust-wasm` job runs it on every push with `--time-warn`, so parity
fails a push but a case over its budget only warns there (owner decision 2026-12-14: runner speed varies).
A case is one call of the `build` kernel from the recorded `input.json` (a `JobSpec`): the operations (`gcodile-ops`,
`gcodile-vcarve` with floor clearing), one file per tool (`gcodile-plan`), the posted G-code (`gcodile-post`) and the
checker on every file after the earlier ones (`gcodile-verify`), including the request's and the answer's JSON. It
leaves out what `build_job` also does and the bench's whole job therefore includes: the simulation previews (PNG),
the milled-result analysis, the SVG and `SETUP.md`. One warm instance, the best of three runs (the instance has
cut the case before), measured **2026-12-14** (all rows re-measured **2026-12-21**, `--runs 3`, after the checker and the generators were made cheaper, phase 5b) on an Intel Core i5-6200U (2.3 GHz, 4 threads, one used), Linux, Node
v20.19.2. **ESTIMATE** for any other host: CI's runners differ and a case near its budget can fail there.

| Case | Kind | Moves | Whole job | Of it without the checker | Budget (Q3) | Verdict |
|---|---|---:|---:|---:|---:|---|
| B1, `heart-profile` | profile | 2,251 | 0.06 s | 0.04 s | 5 s | within |
| `pocket-and-trace` | 5 pockets, profile, trace | 4,374 | 0.11 s | 0.10 s | 5 s | within |
| `star-clear` | V-carve with floor clearing | 8,257 | 4.13 s | 4.01 s | 30 s | within |
| B2-plain, `b2-vcarve-plain` | V-carved text | 44,934 | 1.77 s | 0.88 s | 30 s | within |
| B2-clear, `b2-vcarve-clear` | V-carved text, floor clearing | 49,719 | 8.90 s | 8.26 s | 30 s | within, 30 % of the budget |

The same five cases through the module of the commit before the cheaper generators, run back to back on the same
machine the same day (the best of three): 0.06 s / 0.04 s, 0.12 s / 0.11 s, 4.39 s / 4.20 s, 3.63 s / 1.32 s and
11.41 s / 9.86 s, so B2-clear is 22 % and B2-plain 51 % faster here; the time of a run varies by a few percent with the
other work on the machine (a second pass gave 8.90 s, 4.19 s and 1.78 s for the new module, 11.37 s, 4.28 s and 3.65 s
for the old).

- **The budget is 5 s for profiles and pockets and 30 s for V-carved text** (01-introduction-and-goals.md, Q3;
  ADR 0016's gate B), not 5 s for every job. Read as a flat 5 s, B2-plain and B2-clear and `star-clear` would miss it.
- **Where the time goes in B2-clear:** 0.6 s of 8.9 s is the checker (the exact V-bit sweep behind
  `check.cut.too_deep` and the engagement, on the V-bit's 48,753 moves, with the end mill's file as `before`), 8.3 s is
  the generators and the writer; the floor clearing and the medial walk are in the latter, and about 70 % of it is the
  offsets and booleans of `gcodile-geom` (`i_overlay`). A host that shows the toolpath first and checks after it
  (`check: false` on the kernel) has the toolpaths and G-code after 8.3 s. The checker was 14.4 s of 24.2 s until
  2026-12-21, when the engagement was made cheaper (pairs that cannot lower a cell are skipped, findings identical), and
  1.9 s of 11.3 s after that; the rest of the drop is the cheaper `hypot` of `wasm32`
  ([07-deployment.md](../07-deployment.md#whole-jobs-in-the-component-phase-5a)), which also took B2-plain's
  generators from 1.3 s to 0.9 s.
- Linear memory after the five cases, one instance: 190.6 MiB (the peak: it never shrinks).
- For comparison, bench B2-plain takes 11.1 s through `gcodile build` in Python
  ([01-introduction-and-goals.md](../01-introduction-and-goals.md)), and that includes the previews and the sheet the
  Node run leaves out, so the two are not a like-for-like pair.

## Test oracles

| Oracle | What it guards | Phase |
|---|---|---|
| **The 744 tests** (at `f7f32a3`: 554 in the default run, 143 slow, 47 bench; `pytest --collect-only`) | behaviour through the Python engine and API. Even though `job.py` is not a priority front end (OD2), keeping the PyO3 binding for now (OD8; may be revisited later) lets these tests run directly against the Rust kernels unchanged as the cheapest test oracle | all |
| **Bench B1-B7, G1, `bench/baseline.json`** | speed, and the accuracy metric against an engine-free ideal surface | all; a Rust kernel adds its own rows, and the baseline is re-measured after each phase |
| **Golden fixtures** (recorded in phase 1a) | `tests/golden/<case>/` (9 frozen cases covering profiles, V-engrave, pockets/trace, B2 plain/clear V-carve, star clearing, precision-5 inlay `.nc` strict checking, adversarial checker inputs, and medial/GEOS edge cases): plain JSON `input.json`, `parsed.json`, `findings.json`, `metrics.json`, and `manifest.json`, with `expected*.nc.gz`, `toolpaths.json.gz`, and `medial_paths.json.gz` stored using deterministic gzip (`mtime=0`, no embedded filename, level 9); protocol v3 message fixtures follow in phase 2 | recorded from the Python engine via `scripts/record_goldens.py` with `GCODILE_SETTINGS` isolated to an empty temporary directory and repo-only source checks; `manifest.json` stores SHA-256 checksums of decompressed content; `tests/test_goldens.py` verifies byte-identical G-code posted from recorded toolpaths plus exact finding codes/levels/texts on recorded G-code (numerics within `1e-6`), and checks regenerated toolpaths and medial paths within `1e-6 mm` on coordinates/`rho` (never exact float equality or float-byte hashes); frozen; changed only via `--record` in a PR that says why |
| **The Python checker** | every generator's output, Python or Rust | all |
| **Differential tests** | the Python kernel against the Rust kernel on the same inputs, plus a property test on random polygons | phase 4 on |
| **WebAssembly smoke** | the same golden cases run in Node from the headless `gcodile-wasm` build, plus zero-WASI component smoke checks | phase 4 (verifier and medial walk), phase 5a (full milling core: `run_jobs.mjs` runs whole jobs from the spec, tiers as the Rust parity tests, and measures gate B) |
| **gcarve** | a black-box comparison only, never read as source (its licence forbids redistribution; risk K5) | bench comparison, as today |

## Entry tests for GEOS-dependent behaviour

Phase 5a's entry gate ([roadmap.md](roadmap.md)) asks for tests, written against the Python engine, at the places
where the Python result depends on GEOS's own behaviour. They are in `tests/test_geos_entry.py`, with recorded
reference geometries (WKT, and how each was produced) in `tests/fixtures/geos_entry/references.json`. Each test calls
the gcodile function the engine calls and pins the result in backend-neutral terms: areas, part and hole counts,
whether a gap closed, the chord deviation from the true arc, and the Hausdorff distance to a reference within the
diagnostic bound above, max(0.02 mm, 0.002 x the offset distance). None compares vertices. `gcodile-geom` must pass
the same assertions. Line numbers are at the commit that added the tests.

| Behaviour or site | Input | Property pinned |
|---|---|---|
| round caps, `QUAD = 64` (`gcodile/vcarve.py:37`) | `cap_region` of an L-shaped region, reflex corner | the cap covers the exact offset, its chords cut toward the corner by at most d x (1 - cos(pi / 256)) |
| round caps, `REACH_QUAD = 16` (`vcarve.py:45`) | `reached` of one feed move; two crossing rows | the exact stadium covers the result, Hausdorff at most r x (1 - cos(pi / 64)); crossing rows give one part |
| mitre seam, `SEAM = 1e-4` (`gcodile/ops.py:160`) | `Pocket.cutting_shape` with a relief | a gap or hole narrower than 0.2 µm closes, a wider one stays; the area; a 10 degree tip stays put (mitre, not round) |
| `pieces.py:102` | `plain_letter("I")`, the bars | valid single polygon, at least `min_size` wide, Hausdorff to the reference. The repair is a no-op: `rounded_box` is always valid |
| `trace.py:130` | `trace_array`, pixels on the threshold (a zero-width spike) | 3 valid shapes, the largest 12.01 mm² (11.64 without the repair), Hausdorff to the reference |
| `trace.py:145` | `_clean` with a self-touching ring and a pinhole | the inverted triangle becomes a hole, the pinhole goes, valid. From `trace_array` its input is already valid |
| `shapes.py:106` | `text("g")` in matplotlib's cmss10, whose ring crosses itself | one polygon, two holes, area and Hausdorff to the reference; without the repair the even-odd fill raises |
| `motifs.py:95`, `:121`, `:135` | `parse` (closed cut), `parts` (fill), `parts` (closed stroke) | bow-tie: GEOS keeps one lobe (the clockwise one, half the area), not both; self-touching: one polygon with one hole |
| `milled.py:309` | `_polys` of diagonal and saddle masks | part and hole counts, area in cells. The repair is a no-op: no binary mask gave an invalid ring |
| `drawing.py:163` | `parse` of a drawn area | as for `motifs.py` |
| `laser/check.py:201` | `check_svg` of a cut path | thin bow-tie: one neck warning, in the kept lobe; self-touching: one slit warning; without the repair the check raises |
| `formats/svg.py:87`, `:96` | `SvgFile.engrave()`, `SvgFile.parts()` | as for `motifs.py` |

The bow-tie result is the one a port is most likely to miss: a non-zero or even-odd fill keeps both lobes, GEOS's
`buffer(0)` keeps one.

Vertex and component order is GEOS-dependent too, and no backend reproduces it. `Pocket.generate` used to start
at the first vertex of GEOS's first region and enter each ring at the first of equally near points in GEOS's
vertex order; the golden `pocket-and-trace` had exact ties there (a mirror-symmetric pocket), and other choices fell
on 1e-14 mm differences. Since phase 5a's Pocket slice its start and order are canonical, rules of the geometry
alone: regions left-top first (left-most, top-most point), each ring read from its left-top point, the first nearest
point in that order, of equally near rings the one entered left-top first, and of rings entered at the same point
the one whose own left-top point comes first, all with ties within `TIE` = 1e-9 mm on every distance and on both
axes (`gcodile/ops.py`'s Pocket docstring; `tests/test_pocket_order.py` pins it on vertex rotations, windings and a
mirror-symmetric pocket with islands). The toolpaths then no longer change with GEOS's vertex order or version, and
`gcodile-ops` follows the same rules. Trace's order is canonical the same way, since a plate's strokes come from
`unary_union`, which nodes them and returns the pieces in its own order and direction: a closed line counter-clockwise
from its left-top point, an open line entered at its nearer end (the left-top one of equally near ends), the first
move to the left-top entry point, then the nearest line, of equally near ones the one entered left-top first, and of
lines entered at the same point the one whose first step goes left-top first (`tests/test_trace_order.py`); no golden
changed for it. The goldens `pocket-and-trace`, `b2-vcarve-clear` and `notch-inlay-nc` were
re-recorded for it (ADR 0016: determinism, never to make a kernel pass): the same pockets in the new order, the
same findings but the run-time estimate and the deepest cut's line, the same simulated result but one heightmap
cell; `notch-inlay-nc`'s V floor rows, rest machining after its pockets, moved by up to 1.4e-4 mm.

### Known gaps of `gcodile-geom` against GEOS

Measured against shapely 2 / GEOS 3.14.1 on random inputs (300 polygons offset round and mitre by +-d, 200 open
lines). Neither is a gate failure: the first is a path the engine never takes, the second only concerns invalid
input. The first is pinned by an ignored test in `tests/geos_entry.rs`.

| Gap | Size | Why | Scope |
|---|---|---|---|
| `buffer_paths` with flat caps and mitre joins, when a line's end segment is shorter than the distance and turns sharply | up to 0.59 mm (random line 122, d = 2.5, mitre limit 5; an ignored test keeps it reproducible) | at an inside turn GEOS joins the offset segments at their intersection (`OffsetSegmentGenerator::addInsideTurn`); `gcodile-geom` runs through the corner and leaves the loop to the positive winding, which the flat cap does not cover | the engine uses mitre joins only on polygon buffers (`inlay.py`, `plate.py`, `ops.py:160`) and no flat caps; round caps agree to 6e-15 mm |
| `buffer` of a self-crossing ring (a bow-tie) by a positive distance | 0.12-0.63 mm in the cases tried | `gcodile-geom` repairs the region first (as `buffer(0)` would); GEOS offsets the crossing ring as it stands and puts an outside join at the crossing point | only invalid input: every valid region, and any region at a negative distance, agree (worst 5.5e-10 mm on the random set) |

## Verifier independence across two languages

[ADR 0001](../adr/0001-checker-independent-of-generators.md) keeps the checker independent of the generators. The goal
keeps it and makes it stronger ([ADR 0015](../adr/0015-verifier-independence-across-two-languages.md), Accepted;
where this page and the ADR differ, the ADR decides):

1. **Structure.** `gcodile-verify` depends only on `gcodile-model` and `gcodile-dialect`, with no path to `post` or to
   any generator (`geom`, `ops`, `vcarve`, `inlay`, `plan`); a `cargo metadata` check enforces it. In Python the
   `independence` contract loses its two ignores (debt D3) once `milled` gets the design as data.
2. **Two implementations, one oracle.** The Python checker stays the reference. The Rust checker must give the same
   findings, with the same codes, severities and values, on the whole golden corpus and the test suite. A parity test fails
   when a code exists in only one of them.
3. **Cross-checking in CI.** On every PR the Python checker judges the output of the Rust generator kernels and the
   Rust checker the output of the Python generators, on the whole corpus. In production the Python engine uses
   whichever checker passed its gate, and in WebAssembly-only hosts the Rust checker judges Rust output. They are
   separate crates with no shared geometry crates; the Python verdict is available on request
   (`GCODILE_NATIVE_DISABLE`), and the setup sheet names the checker. Same-language checking is weaker, and it is a
   named risk (K9).
4. **Every new safety rule lands in both checkers in the same PR**, with the same code, once the Rust checker exists.
   CLAUDE.md's rule "a new safety rule goes into `check.py` with a case in `test_checker_catches`" then gains "and
   into `gcodile-verify`".
