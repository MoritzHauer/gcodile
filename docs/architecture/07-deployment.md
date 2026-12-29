# 7. Deployment: the packaging matrix

gcodile has no server deployment. It is installed on the user's computer, so deployment means: which package,
on which platform, with which native wheels, and how the Inkscape extension finds the engine.

```mermaid
flowchart LR
  subgraph pc["User's computer"]
    subgraph inkpy["Inkscape's Python: inkex, lxml"]
      ext["inkscape/gcodile_*.py, copied by install.sh into the Inkscape extension folder"]
      conf[("gcodile.conf: path of the gcodile program")]
    end
    subgraph venv["gcodile's Python 3.11+ environment"]
      eng["gcodile package with its data (gcodile/data/): editable from a checkout, or a wheel"]
      nat[("native wheels: numpy, shapely with GEOS, matplotlib, Pillow, contourpy, pyvoronoi")]
    end
    data[("checkout: projects/, private/")]
    browser(["browser"])
  end
  ext --> conf
  ext -- "subprocess: gcodile engine (handshake), package, inlay or settings" --> eng
  eng --> nat
  eng -- "config.ROOT, the folder above the package (D15)" --> data
  browser -- "127.0.0.1 only" --> eng
```

## How it is installed today

| Piece | How | Where |
|---|---|---|
| Engine | A source checkout and `pip install -e ".[dev]"` into a venv; or a wheel (`pip wheel .`), tested in CI without a Rust build dependency | [README](../../README.md) "Quick start" |
| Optional native wheel | Separate `gcodile-native` wheel (`_gcodile_native`, PyO3 `abi3-py311`) built with `maturin` from `native/crates/gcodile-py/`; not required by `pip install` or `pip wheel .` ([ADR 0014](adr/0014-rust-workspace-and-optional-native-wheel.md)) | `native/crates/gcodile-py/pyproject.toml`, `gcodile/_native.py` |
| Machine, dialect and tool data | Package data under `gcodile/data/`, read with `importlib.resources` (`config.DATA`, `MACHINES_DIR`, `TOOLS_DIR`, `dialect.DIALECTS_DIR`); none found exits 2 ([ADR 0004](adr/0004-data-ships-as-package-data.md)) | `gcodile/config.py`, `gcodile/dialect.py`, `pyproject.toml` package-data |
| Inkscape extension | `inkscape/install.sh` (POSIX shell) copies the extension files into Inkscape's user extension folder and writes `gcodile.conf` with the engine's path | `inkscape/install.sh`, [docs/inkscape.md](../inkscape.md) |
| Engine lookup from the extension | `$GCODILE`, else the path in `gcodile.conf`, else `gcodile` on the `PATH`. The extension and the engine are updated separately: before it writes a `job.json` version 2, Make asks `gcodile engine` which versions it reads and asks the user to update gcodile when 2 is missing ([ADR 0006](adr/0006-job-json-v2-handshake-and-progress.md)); the Settings window opens only for an engine whose handshake names `settings` ([ADR 0008](adr/0008-settings-command-for-the-inkscape-settings-window.md)) | `inkscape/gcodile_common.program()`, `engine()` |
| Web app | Part of the engine: `gcodile app`, bound to 127.0.0.1 | `gcodile/app.py` |

## The wheel

`pip wheel .` builds a pure-Python wheel (no Rust build dependency) with the packages `gcodile`, `gcodile.model`,
`gcodile.laser` and `gcodile.workflow` and the package data `app.html` and `guide.html` plus `gcodile/data/` (machine profiles, the milling guide's facts, the controller dialects `data/dialects/*.toml`
([ADR 0013](adr/0013-posts-as-data.md)), tool
and material libraries, fonts, motifs, icon sets, the `job.json` schema `data/job.schema.json` and the model, finding and
contract schemas `data/schemas/*.json`; `pyproject.toml`, `[tool.setuptools.package-data]`). Installed from the wheel it finds
its data and builds projects; with the data missing it exits 2 with a message instead of listing nothing (R1,
resolved). The CI job `wheel` builds the wheel, installs it into a fresh venv and builds a copy of `projects/heart`
there without a Rust build dependency. User data still follows `config.ROOT`, which points into `site-packages` in a wheel
install (D15).

An optional native wheel (`gcodile-native`, extension module `_gcodile_native`) is built separately with maturin from
`native/` (`maturin build --release -m crates/gcodile-py/Cargo.toml`; `abi3-py311`, one wheel per platform for Python
3.11 and later; [ADR 0014](adr/0014-rust-workspace-and-optional-native-wheel.md)). So far it holds
`ABI_VERSION` (1), `VERIFY_VERSION` (the version of `gcodile-verify`), the model round-trip, the finding codes and eight
kernels: `check` (`gcodile-verify`'s independent checker, ADR 0015, which `check.check` runs for canonical input and
the setup sheets name as `gcodile-verify <VERIFY_VERSION>`; `GCODILE_NATIVE_DISABLE=check` turns it off), `parse` (`gcodile-dialect`'s G-code
reader, which `gcode.parse` uses for a shipped dialect; `GCODILE_NATIVE_DISABLE=parse` turns it off), `post`
(`gcodile-post`'s G-code writer, which `post.to_gcode` uses; `GCODILE_NATIVE_DISABLE=post` turns it off), `simplify`
(`gcodile-vcarve`'s move simplifier, which `vcarve.simplify` uses; `GCODILE_NATIVE_DISABLE=simplify` turns it off),
`medial_paths` (`gcodile-vcarve`'s medial axis on boostvoronoi, a pure-Rust port of Boost.Polygon's Voronoi, which
`medial.medial_paths_from_rings` uses for V-carve, V-engrave and V-inlay; `GCODILE_NATIVE_DISABLE=medial_paths` turns
it off; with it loaded pyvoronoi is not imported, and the setup sheets and `package.Result.backends` name the engine
that drew the lines, [ADR 0016](adr/0016-geometry-backend-and-tolerance-policy.md)), and
`gcodile-verify`'s array kernels `heightmap` (the heightmap carve with the deepest pass, which `heightmap._carve` uses for
a C-contiguous float64 grid), `sweep_engagement` and `sweep_surface` (the exact V-bit engagement and sweep surface, which
`sweep.engagement` and `sweep.surface` use), each switched off by its name in `GCODILE_NATIVE_DISABLE`. The array
kernels borrow the move arrays through rust-numpy without copying them (`heightmap` also cuts into its grid in place,
`sweep_engagement` returns a new surface) and run without the GIL; a read-only, aliased or non-C-contiguous array is a
`ValueError`. Without the wheel (or with `check` switched off) the checker's rules run in Python, which stay the
oracle of the native ones (`tests/test_verify_parity.py`). The wheel reads the
dialect from the TOML text Python hands it, so it ships no data of its own. CI builds it on Linux x86_64 only, in the
`test-native` job, which uploads it as the workflow artefact `gcodile-native-linux-x86_64` (kept 14 days, never
published yet); the other three platforms of the matrix below are still open (R2). When
installed and ABI-compatible, `gcodile/_native.py` loads it lazily (`GCODILE_NATIVE=auto`); `GCODILE_NATIVE=0` forces
pure Python and `GCODILE_NATIVE=1` requires it. `test-native` installs the wheel and runs the Python suite without
the slow tests, the project builds and the cheap bench guards with `GCODILE_NATIVE=1`; the pure-Python fallback is
the `test` job, which has no wheel. The workspace's `gcodile-geom` (phase 5a's geometry primitives), `gcodile-ops` (phase 5a's milling operations: Profile,
Pocket, Trace), `gcodile-plan` (phase 5a's pure-data job orchestration), `gcodile-render` (phase 5b's PNG previews, on `tiny-skia` 0.12 and `png` 0.18 with their closure, among them `bytemuck`, `arrayref`, `arrayvec`, `strict-num`, `fdeflate`, `flate2`, `miniz_oxide`, `crc32fast`; no I/O), `gcodile-formats` (phase 5b's SVG reader, with `roxmltree`), `gcodile-protocol` (phase 5b's protocol v3 as data: `serde` and `serde_json` only, no I/O) and gcodile-geom's i_overlay closure
(`i_overlay` 9.2, `i_float`, `i_shape`, `i_tree`, `i_key_sort`, `libm`; default features off, so no rayon) are in no
shipped artefact yet: the wheel does not link them, and the headless `gcodile_wasm.wasm` below does (CI only,
never published). Workspace crates are MIT (`gcodile-geom`: MIT AND LGPL-2.1-only, [ADR 0018](adr/0018-licence-mit.md))
and stay `publish = false` until a release is decided (OD7 and the release questions).

### The Rust engine binary (phase 5b)

`gcodile-engine` (`cargo build --release -p gcodile-engine` in `native/`; `native/target/release/gcodile-engine`) is one
native executable with no Python: `gcodile-engine call <method> [--params file] [--out dir]` and `gcodile-engine serve
[--out dir]` (protocol v3 over stdio, [protocol-v3.md](target/protocol-v3.md)); it also takes the host kit's spelling
`gcodile-engine engine call ...`. It reads the library from `gcodile/data` (machines, tools, materials, dialects), which it
does not embed: `--data <dir>`, else `GCODILE_DATA`, else the repository it was built from, else a `gcodile/data` above the
binary. It links `gcodile-geom`, so a binary handed to others meets the LGPL-2.1 of its GEOS ports first (D32); CI's
`test` job builds it (`cargo build --release -p gcodile-engine`) before pytest, so `tests/test_golden_v3_rust.py` and
`tests/test_hostkit_rust.py` run there (owner decision 2026-12-21); `rust-check` lints it with the workspace. It is a leaf crate and not built for `wasm32`.

## Headless WebAssembly and the component smoke

Nothing WebAssembly ships yet: the browser page is deferred under OD1 and SolidCraft's in-app component is phase 5b.
Phase 4 builds two WebAssembly artefacts in CI only (`rust-wasm`, [05-building-blocks.md](05-building-blocks.md#the-headless-webassembly-harness-and-the-component-smoke)),
both `wasm32-unknown-unknown` with zero imports (`scripts/check_wasm_imports.py`):

| Artefact | Size (release) | What runs it |
|---|---|---|
| `gcodile_wasm.wasm` (`native/crates/gcodile-wasm`) | 2,627,366 bytes (2,612,183 before the cheaper generators, 2,591,422 earlier; 1,418,089 before the milling core was wired in, phase 5a) | Node 20, empty import object: `run_goldens.mjs` (kernels) and `run_jobs.mjs` (whole jobs, spec to posted G-code and findings, with the Q3 time gate) |
| `gcodile_component_smoke.wasm` core module (`native/tools/component-smoke`) | 2,303,883 bytes (2,442,552 before the cheaper generators and the LTO profile; 1,029,485 before `build` was exported, phase 5a) | `wasm-tools component new` (1.264.0) |
| its component (`gcodile:smoke/smoke`) | 2,304,194 bytes | Wasmtime 51.0.1 with an empty linker: `native/tools/component-host` |

The early B2 baseline of the component, measured with `gcodile-component-host` (`cargo build --release` in
`native/tools/component-host`, then `target/release/gcodile-component-host <component> <repo root>`). Method: one
fresh instance per call; fuel is Wasmtime's `consume_fuel` (by default one unit per executed WebAssembly operator)
read as the difference of `get_fuel` around the call; peak linear memory is the largest size a `ResourceLimiter`
saw the guest grow its memory to, the initial memory included; the time is the call's wall clock with fuel metering
on. Measured 2026-12-08 on an Intel Core i5-6200U (2.3 GHz), Linux; fuel and memory were the same in two runs, the
times are one machine's (**ESTIMATE** for any other host).

| Call (B2 input) | Answer | Fuel | Peak linear memory | Time |
|---|---|---|---|---|
| `medial-paths` on `medial.json`'s `b2-simplified` shape (xy_error 1e-4) | 2,374 lines, 8,681 points (the recorded counts) | 1,750.2 M (**1,628.5 M** since the cheaper `hypot`, 2026-12-21) | 3.2 MiB (52 pages) | 0.27 s (0.25 s) |
| `check` on `b2-vcarve-plain/expected.nc.gz` (v-60deg-1f, wood preset, 18000 rpm) | the 5 recorded findings | 104,594.2 M (21,770.4 M since the engagement prunes, **8,679.7 M** since the cheaper `hypot`, 2026-12-21) | 21.4 MiB (342 pages) (20.3 MiB, 325 pages) | 14.9 s (3.4 s, 1.4 s) |
| `check` on `b2-vcarve-clear/expected_02_v-60deg-1f.nc.gz`, the end mill's file as `before` (added 2026-12-21) | the 5 recorded findings | 133,332.6 M (17,055.4 M since the engagement prunes, **7,822.7 M** since the cheaper `hypot`) | 24.1 MiB (386 pages) | 2.8 s (1.2 s) |

The figures in brackets are after the checker was made cheaper (2026-12-21, the same machine and method; the fuel
repeated exactly in two runs, the times of the first runs were taken on a loaded machine and are not comparable). The
engagement (`sweep::engagement`) skips a (move, cell) pair when a bound proves the cell stays above the move's
lowest surface (the cone's lowest height is at least `min(az, bz) + max(distance to the move's segment - r, 0) /
tan`, with 1e-6 mm of margin) and evaluates the others with the move's constants hoisted and the cone's end terms
skipped when a `sqrt` bound rules them out; every float that reaches a finding is the one the Python operations give
(`tests/test_verify_parity.py` and the Rust kernel tests unchanged). Natively, B2-plain's file went from 4.5 s to 0.9 s
(22.8 M pairs evaluated, 8.0 M after the pruning; 95 % of those lower their cell, so the pruning is close to tight).

A second round (phase 5b, cheaper generators, 2026-12-21, the same machine and method; every answer, G-code byte and
finding unchanged, the parity tests and goldens as before) started from a profile of the component, since neither perf
nor valgrind is installed here: a Wasmtime epoch tick every 2 ms with a backtrace per tick (it lands on the next
function entry or loop head, so a small function that is called often is over-counted), and a native frame-pointer
sampler on the same job. About 70 % of B2-clear's generators is `i_overlay` (the offsets and booleans of
`gcodile-geom`), which these changes leave as it is; the 128-bit cross products of its segment tests are a quarter of
the samples. What changed instead:
- `f64::hypot` on `wasm32` is `compiler_builtins`' correctly rounded one, a software `fma` and a 128-bit multiply,
  several hundred operators a call. Replacing it by `sqrt(x * x + y * y)` as an experiment took the V-bit file's checker
  from 16.3 G to 5.9 G. `gcodile_model::numeric::Hypot::hypot_exact` gives the same float from a few dozen operators
  (Dekker's exact squares, the root of the rounded sum and the exact residual: the root's float or its neighbour when
  the residual is 1e-9 of a spacing clear of a rounding boundary; the std `hypot` otherwise). It is used on `wasm32`
  only: elsewhere it is `f64::hypot`, since glibc's is not correctly rounded (1 ulp off in about 1 of 10^5 pairs),
  and the native results stay what they were. On `wasm32` the std one is correctly rounded: 24 M random pairs in three
  shapes (Node, 2026-12-21) gave no difference, and a unit test holds the function to exact integer arithmetic.
  Where only a comparison needs a distance, the coordinates settle it before any `hypot` is taken.
- `gcodile-vcarve`'s `Rings` (point and segment tests on a grid) sorted and de-duplicated the segments of every query;
  it now visits each segment once, in the cell where its box first meets the query's.
- The floor clearing builds the 1e-6 rings of an inside-corner level only when the ladder asks for them, the pocket's
  first offset reuses the one it already made, and the test for parallel segments takes no `hypot` for clear cases.
- The component's release profile has `lto = "fat"` and one codegen unit.

Fuel with `check: false` on B2-clear, in the order the steps were measured (each on the one before; the first step is
without LTO): 95.57 G, the lazy rings 95.19 G, LTO 93.61 G, `Rings` 88.45 G, `hypot` kept out of the tests 82.93 G,
the pocket and the parallel test 79.78 G, `hypot_exact` 78.54 G (and the checker from 16.3 G to 7.0 G).

The checker's cost is the exact V-bit sweep (`check.cut.too_deep` and the engagement), not the reading. The Node
run on the same machine: the default golden set in 7.1 s wall, `--all` in 111 s, ending with 8.3 MiB and 65.3 MiB of
linear memory in its one long-lived instance (linear memory never shrinks, so these are the peaks of the whole run,
not of one case).

Whole jobs in the headless `gcodile_wasm.wasm` under Node (`run_jobs.mjs`, phase 5a): B1 0.06 s, B2-plain 12.8 s and
B2-clear 24.2 s, the last of them 14.4 s of it the checker (before the checker was made cheaper, see the table; the figures after it, and after the cheaper generators of phase 5b, are in geometry-and-tolerances.md); the table, method and machine are in
[geometry-and-tolerances.md](target/geometry-and-tolerances.md#whole-job-times-in-webassembly).

### Whole jobs in the component (phase 5a)

The component also exports `build` (`gcodile-wasm`'s whole-job kernel, the request `run_jobs.mjs` sends: a `JobSpec`,
the library as TOML, `check?`). `gcodile-component-host` runs it on the five golden whole jobs of `run_jobs.mjs`, each
twice (the checker on, as recorded, and `check: false`), with **no fuel or memory cap**, and holds every answer to the
golden before it reports (same files, tools and rpm; the posted G-code byte for byte for every file of strict
toolpaths, the checker's findings and run time as recorded; the carved result within the gates for the V carvings
and the findings for the pocket exception, as `run_jobs.mjs` pins them). Method as above (fresh instance per call,
`get_fuel` difference, `ResourceLimiter` peak with the initial memory, wall time with fuel metering on). Measured
2026-12-21 in release builds on an Intel Core i5-6200U (2.3 GHz, 4 threads), Linux 6.12, rustc 1.100.1, Wasmtime
51.0.1, wasm-tools 1.264.0; fuel and peak memory were identical in three runs (the times differ a little between
runs; **ESTIMATE** for any other host). The last two columns are SolidCraft's plugin limits
([adapters.md](target/adapters.md#solidcraft-new-external-in-phase-3-in-app-in-phase-5b)): default 10 M fuel and
64 MiB, ceiling 100 G fuel and 128 MiB.

| Case (`build`) | Checker | Fuel | Peak linear memory | Time | Within default | Within ceiling |
|---|---|---:|---:|---:|---|---|
| `heart-profile` (B1) | on | 143.2 M | 2.9 MiB | 0.02 s | no (fuel) | yes |
| | off | 116.3 M | 2.2 MiB | 0.02 s | no (fuel) | yes |
| `pocket-and-trace` | on | 1,102.2 M | 4.5 MiB | 0.13 s | no (fuel) | yes |
| | off | 964.5 M | 2.8 MiB | 0.11 s | no (fuel) | yes |
| `star-clear` (V carving with floor clearing) | on | 40,327.8 M | 97.9 MiB | 4.56 s | no | yes |
| | off | 39,242.7 M | 88.1 MiB | 4.42 s | no | yes |
| `b2-vcarve-plain` (B2-plain) | on | **15,306.7 M** | 24.5 MiB | 2.22 s | no | yes |
| | off | 7,384.0 M | 24.5 MiB | 0.96 s | no | yes |
| `b2-vcarve-clear` (B2-clear) | on | **85,584.2 M** | 52.4 MiB | 10.16 s | no | **yes (85.6 % of the fuel ceiling)** |
| | off | 78,543.5 M | 47.8 MiB | 9.01 s | no | yes (78.5 %) |

Read this way: **with the checker on, every case is within the fuel ceiling, B2-clear at 85.6 G (14.4 G, 14 %, under
it)**; its 10.16 s is within SolidCraft's 30 s command ceiling on this CPU. Measured on 2026-12-21 after the cheaper
generators (above); the same commit's parent gave (same machine and method, 2026-12-21, the component built without
LTO) B1 148.5 M / 121.0 M, `pocket-and-trace` 1,184.9 M / 1,046.2 M, `star-clear` 45,254.4 M / 42,990.7 M, B2-plain
32,306.5 M / 11,313.7 M and B2-clear **111,822.7 M** / 95,569.5 M with the checker on / off, and B2-clear's 14.46 s.
Before the checker was made cheaper at all, B2-plain took 115.1 G / 17.0 s and B2-clear 228.0 G / 30.7 s with the
checker on. The checker is now 7.9 G of B2-plain and 7.0 G of B2-clear (the difference of the two runs), the
generators 78.5 G of B2-clear. Memory is within the 128 MiB ceiling in every case; only star-clear (97.9 MiB with the
checker, 88.1 MiB without) is over the 64 MiB default, and no case is within the 10 M default fuel (B1 itself takes
143.2 M). The in-app route can run B2-clear in one call; the two-call route (`build` with `check: false`, then `check`)
stays the fallback for jobs larger than B2-clear
([adapters.md](target/adapters.md#solidcraft-new-external-in-phase-3-in-app-in-phase-5b)). The fuel repeated exactly
in two runs; the times are the first run's, on a machine that was loaded by other work (ESTIMATE).

## Platform matrix

The engine's runtime dependencies are numpy, shapely, matplotlib, Pillow, contourpy and pyvoronoi
(`pyproject.toml`). numpy, shapely, matplotlib, Pillow and contourpy publish wheels for every platform below *(inferred from their PyPI file
lists)*. pyvoronoi 1.2.8 publishes wheels for cp311 to cp314 on `win_amd64`, `macosx_11_0_arm64` and
`manylinux_2_28` (x86_64, aarch64) only *(PyPI file list, checked 2026-11-22)*. Elsewhere pip builds it from the
sdist, which needs a C++ compiler and the Boost headers. pyvoronoi is imported only by `gcodile/medial.py`, on
first use, but it is a required dependency, so without a wheel the whole install fails, not only V-carve (R2).
With the native wheel loaded, the medial axis runs on boostvoronoi inside it and pyvoronoi is not imported at all, but
it stays a required dependency: it is the Python fallback for every platform without the native wheel, and
`GCODILE_NATIVE=0` needs it (ADR 0016).

| Platform | pyvoronoi wheel | Engine install | Inkscape extension | Tested in CI |
|---|---|---|---|---|
| Linux x86_64, glibc 2.28 or newer | yes | works (editable checkout or wheel) | `install.sh` | yes: Ubuntu, Python 3.12 |
| Linux aarch64, glibc 2.28 or newer | yes | expected to work *(inferred)* | `install.sh` | no |
| Linux with glibc older than 2.28 | no: compiler and Boost needed | fails without them | `install.sh` | no |
| macOS 11+ on Apple silicon | yes | expected to work *(inferred)* | no installer; `install.sh` is untested there | no |
| macOS on Intel | no: compiler and Boost needed | fails without them | no installer | no |
| Windows x64 | yes | expected to work *(inferred)* | no installer (`install.sh` is a shell script) | no |
| Windows on ARM | no | fails without a compiler | no installer | no |

The extension itself runs in Inkscape's bundled Python and needs only inkex, which Inkscape ships; CI tests it
with inkex 1.2.2 in a separate venv (`.github/workflows/ci.yml`).

## Trust boundaries

- Everything runs as the local user. Apart from the web app listening on 127.0.0.1, neither the engine nor the
  extension opens a network connection (`scripts/fetch_bundled.py` and the opt-in bench comparison fetch files, on
  request only).
- The web app runs `job.py` of any project it opens, without authentication; binding to 127.0.0.1 is the only
  protection. Publishing it beyond the local machine (issue #13 in the former private repo)
  would change this boundary (R5).
- Inkscape passes data to the engine only as a JSON file and argv, and gets back stdout and files
  ([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md)).
