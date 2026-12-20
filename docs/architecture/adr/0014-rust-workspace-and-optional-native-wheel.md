# 0014. A Rust workspace in `native/`, WebAssembly-clean core crates, and an optional native wheel with a Python fallback

- Status: Accepted
- Date: 2026-12-07

## Context

[ADR 0009](0009-reusable-core-with-thin-host-adapters.md) lets Rust grow behind the Python engine, kernel by kernel,
with the Python version as the oracle. Phase 4 ([target/roadmap.md](../target/roadmap.md)) brings the first Rust into
the repo: the model, the dialect and post ([ADR 0013](0013-posts-as-data.md)), the verifier kernels, the medial walk
and `vcarve.simplify`. Its entry gate is this ADR.

[ADR 0003](0003-native-code-through-maintained-wheels.md) allows native code only through packages that publish
maintained binary wheels, ships no code the user would have to compile, and already foresees a native kernel of
gcodile's own: built as wheels for every supported platform in CI, optional, with the Python implementation kept as
the fallback and the reference (`0003:22-30`). It does not say how the code is
laid out, which dependencies the Rust code may take, or how the Python side finds it. Three constraints shape that:

- **Reach.** The SolidCraft in-app plugin is in scope (OD1, [target/README.md](../target/README.md#open-decisions)),
  and it can only be a WebAssembly component without WASI. A core crate that pulls in C code, files, threads or a
  clock cannot follow it there later. boostvoronoi pulls in `getrandom` 0.3, which on `wasm32-unknown-unknown` needs a
  custom backend, defined once per build (risk K13).
- **Beginners (Q2).** `pip install gcodile` must keep working on every platform without a compiler, with or without
  the native wheel (risk K6).
- **The licence is open (OD6).** Nothing may be published before the owner decides, and no dependency may decide it
  for the owner by its own terms (risk K5). *(Answered since: MIT, [ADR 0018](0018-licence-mit.md).)*

Phase 1a built the Python side of the seam and the oracle it is measured against:

- `gcodile/_native.py` loads an optional module `_gcodile_native` lazily, checks its `ABI_VERSION` against
  `EXPECTED_ABI = 1` (`_native.py:18, 66-70`), and hands out kernels by name (`kernel(name)`, `_native.py:85-102`),
  falling back to Python under the switches `GCODILE_NATIVE=auto|0|1` and `GCODILE_NATIVE_DISABLE`
  (`_native.py:3-9, 27-40`), tested in `tests/test_native.py`. No module calls it yet.
- `tests/golden/` holds the frozen corpus of 9 cases recorded from the Python engine by `scripts/record_goldens.py`
  and verified by `tests/test_goldens.py` (on `main` since `e007273`). Its comparison rules are the Python baseline of
  [ADR 0016](0016-geometry-backend-and-tolerance-policy.md); every Rust kernel and the Node harness below are held to
  the same files.

## Decision

**One cargo workspace in `native/`.** `native/Cargo.toml` uses `resolver = "3"` and sets, for every member through
`[workspace.package]`, `edition = "2024"`, `rust-version = "1.90"` (the MSRV, checked in CI) and `publish = false`
until a release is decided (the licence is MIT since [ADR 0018](0018-licence-mit.md); OD7 and the release questions remain). `native/Cargo.lock` is committed, so CI and a
contributor build the same graph. The root `pyproject.toml` stays on setuptools with no Rust build dependency, so
`pip install .`, `pip install -e .`, the Inkscape extension and the existing Python CI jobs need no Rust toolchain.
Phase 4 creates these crates and no others:

| Crate | Holds | Depends on (gcodile crates) | Kind |
|---|---|---|---|
| `gcodile-model` | plain data mirroring `gcodile/model/` and its JSON Schemas ([ADR 0010](0010-plain-data-model-and-finding-codes.md)) | - | core |
| `gcodile-dialect` | dialect data, the strict and lenient parser, the allow-lists ([ADR 0013](0013-posts-as-data.md)) | model | core |
| `gcodile-post` | toolpath to G-code text, the arc fit | model, dialect | core |
| `gcodile-verify` | checker, sweep (the engagement check), heightmap | model, dialect only ([ADR 0015](0015-verifier-independence-across-two-languages.md)) | core |
| `gcodile-vcarve` | in phase 4 only the medial walk (behind `medial`'s public API, with boostvoronoi until `gcodile-geom` takes it in phase 5a, [ADR 0016](0016-geometry-backend-and-tolerance-policy.md)) and `simplify` | model | core |
| `gcodile-py` | the PyO3 binding, module `_gcodile_native` (kept for now under OD8) | model, dialect, post, verify, vcarve | leaf |
| `gcodile-wasm` | the headless Node.js harness: a `cdylib` for `wasm32-unknown-unknown` that exports the phase 4 core crates' entry points to the golden tests run in Node; its JSON handlers (`api`) build on every target, so the host jobs below (`rust-check`, `rust-msrv`) lint and test them; only its `extern "C"` exports and its `getrandom` hook sit under `#[cfg(target_arch = "wasm32")]` | every phase 4 core crate | leaf |
| `gcodile-component-smoke` | the zero-WASI Component Model smoke guest (`wit-bindgen`, then `wasm-tools component new`), its own `cdylib` in `native/tools/component-smoke/`, listed in the workspace's `exclude` so the workspace build and `cargo test` never build it | verify, vcarve | leaf |

The rest of the goal's crate graph ([target/README.md](../target/README.md#crate-graph)) is added in its phase by its
own PR; `gcodile-geom` and `gcodile-ops` arrive in phase 5a.

**The WebAssembly-clean rule for core crates.** Every core crate:

- builds for `wasm32-unknown-unknown` in CI;
- has no C or C++ dependency and uses no files, network, processes, threads or clock (`std::fs`, `std::net`,
  `std::process`, `std::thread`, `std::time::Instant`, `std::time::SystemTime`); the engine layer does I/O and hands
  the core data (unit tests read shipped data with `include_str!`; host integration tests may read `tests/golden/`
  from disk, see the static ban below);
- uses `rayon` only behind a `parallel` feature, off by default, which only leaf crates turn on (`gcodile-py` now,
  `gcodile-engine` later);
- exposes no third-party type in its public API (`geo::Polygon` and the like stay inside the crate that uses them;
  the model has its own types), so a library can be swapped without touching the callers;
- never defines the `getrandom` backend (K13).

Each part of that rule has its own check, because no single one sees everything:

- **The `wasm32` build.** `native/.cargo/config.toml` sets `rustflags = ["--cfg", 'getrandom_backend="custom"']` for
  `[target.wasm32-unknown-unknown]`, so every `wasm32` build, in CI and locally, of core `rlib`s and leaf binaries
  alike, selects the custom backend, provided cargo runs with `native/` as its working directory (cargo looks for
  `.cargo/config.toml` from the current directory upward, not from `--manifest-path`; from anywhere else pass
  `--config native/.cargo/config.toml`): getrandom 0.3 (through boostvoronoi in `gcodile-vcarve`) refuses to compile for
  that target without a backend cfg. The cfg only selects the backend; the hook itself, one
  `__getrandom_v03_custom` function, is defined by the leaf WebAssembly binaries only (`gcodile-wasm`,
  `gcodile-component-smoke`, later `gcodile-component`), never by a core crate. It is a deterministic PRNG with a
  fixed seed, never all zeros, so results do not depend on the run. If a dependency ever pulls in getrandom 0.2, it
  needs its own `custom` feature and hook, and that dependency needs a reviewed exception first.
- **Zero imports on the linked artefacts.** A core `rlib` has no import table; only a linked `.wasm` does. CI lists
  the imports of the leaf artefacts (`gcodile-wasm`, and `gcodile-component-smoke` before it is made a component) with
  `wasm-tools print` and fails on any import, so a missing hook or a JS or WASI shim shows up as an `env`, `wbg` or
  `wasi_*` import.
- **A static ban for what zero imports cannot see.** On `wasm32-unknown-unknown`, `std::fs`, `std::net`,
  `std::process`, `std::thread` and `Instant` / `SystemTime` compile without any import and fail only at run time.
  `native/clippy.toml` lists them as `disallowed-types` and `disallowed-methods`, and CI runs clippy on the core
  crates with `-D warnings` and `--all-targets`. The ban is meant for library code, which is what reaches a
  WebAssembly host. A host-only integration test under a core crate's `tests/` that reads `tests/golden/` (the
  corpus is walked by directory and holds `.gz` files, which `include_str!` cannot do) opens with
  `#![allow(clippy::disallowed_types, clippy::disallowed_methods)]`, and so does a leaf crate's file that needs one;
  such an `allow` in a core crate's `src/` is not accepted in review.
- **No C, no JS randomness, no outside path dependencies, in the dependency graph.** `scripts/check_rust_layers.py`, the `cargo metadata` script
  that also enforces the verifier boundary of [ADR 0015](0015-verifier-independence-across-two-languages.md), fails
  when the normal or build closure of a core crate contains `pyo3`, `wasm-bindgen`, `wasi`, a default (non-optional,
  not feature-gated) `rayon`, a `*-sys` crate, `cc`, `cmake`, `bindgen`, getrandom with its `wasm_js` feature, or a
  crate with a `links` key. Leaf crates are not held to it (`gcodile-py` links Python). For every crate, leaf or
  core, it also fails on a package without a `source` (a path dependency) that is not a workspace member, a check
  `cargo deny` does not make. The script reads
  `cargo metadata` twice: unfiltered (every target's dependencies, for the verifier boundary and these bans across all
  platforms) and with `--filter-platform wasm32-unknown-unknown`, whose resolve is exactly the WebAssembly build's
  graph and features, so a ban on a crate or feature enabled only under `cfg(target_arch = "wasm32")` (as raygeo
  enables getrandom's `wasm_js`, [target/geometry-and-tolerances.md](../target/geometry-and-tolerances.md)) does not
  depend on how the unfiltered resolve unifies per-target features. Dev-dependencies are not followed.

**Licences and sources by `cargo deny`.** `native/deny.toml` allows only permissive licences (MIT, Apache-2.0,
Apache-2.0 WITH LLVM-exception, BSD-2-Clause, BSD-3-Clause, ISC, Zlib, BSL-1.0, Unicode-3.0; the exact list lives in
the file and grows only by a reviewed PR, and until ADR 0018 is accepted only by another permissive licence), refuses
every copyleft licence, weak copyleft such as MPL-2.0 or LGPL included, until ADR 0018 says otherwise, allows the
crates.io registry only and no git sources (`[sources]` with `unknown-registry` and `unknown-git` denied; path
dependencies are the layer script's check above), denies wildcard versions, and fails on
known advisories and yanked crates. The workspace's own crates carry `license = "MIT"` (`gcodile-geom`: `MIT AND LGPL-2.1-only`, ADR 0018) and stay
unpublished, so `[licenses.private] ignore = true` skips them, and only them.

**The optional native wheel.** `gcodile-py` (`crate-type = ["cdylib", "rlib"]`, `[lib] name = "_gcodile_native"`)
is built with maturin (`>=1.8,<2.0`) from its own `native/crates/gcodile-py/pyproject.toml` as an `abi3` wheel (one
wheel per platform for Python 3.11 and later, matching `requires-python`). The PyO3 features `extension-module` and
`abi3-py311`, and the crate's own `parallel`, are turned on only in `[tool.maturin] features`, never as default Cargo
features, so `cargo test` and `cargo clippy` on the crate link against a normal Python. It ships as its own
distribution, **`gcodile-native`**, with the top-level module `_gcodile_native`, and is reached through the optional
extra **`gcodile[native]`**. `pip install gcodile` stays free of gcodile's own compiled code and complete: it needs
only the third-party wheels it needs today (numpy, shapely, matplotlib, Pillow, pyvoronoi, contourpy,
`pyproject.toml`). Until a release is decided the wheel is a CI artefact only (licence: MIT, ADR 0018).

- **Platforms.** The wheel is built for the platforms on which the engine itself installs from wheels today
  ([07-deployment.md](../07-deployment.md), platform matrix, bounded by pyvoronoi): `manylinux_2_28` x86_64 and
  aarch64, `macosx_11_0_arm64` and `win_amd64`. On any other platform `gcodile[native]` finds no wheel and pip would
  build from source, so the extra is documented for those four only; plain `pip install gcodile` is unaffected. The
  test job with `GCODILE_NATIVE=1` runs on Linux x86_64; the other wheels get an import-and-`ABI_VERSION` smoke test.
- **Arrays across PyO3.** Large numeric inputs and outputs (point arrays, the sweep's cut list, height grids) cross
  as numpy arrays through the buffer protocol (`rust-numpy`, `PyReadonlyArray` on contiguous `float64`), read in place
  without a copy, and come back as new numpy arrays. Lists of Python floats and JSON are for small plain data only
  (model records, findings).
- The module exports `ABI_VERSION`. It is raised, together with `EXPECTED_ABI` in `gcodile/_native.py`, whenever a
  kernel's signature or the plain data it takes changes incompatibly. A mismatch falls back to Python with one
  `RuntimeWarning` under `auto` and fails under `GCODILE_NATIVE=1`, as `_native.py` does today.
- A kernel's name is a flat Python identifier: the attribute of `_gcodile_native` that `_native.kernel(name)` looks
  up with `getattr` (`_native.py:93`), and the word `GCODILE_NATIVE_DISABLE` takes (`parse`, `post`, `check`,
  `sweep_engagement`, `heightmap`), never a dotted path.
- Python callers reach a kernel only through `_native.kernel(name)` and keep the Python implementation in place, so
  `GCODILE_NATIVE=0` and `GCODILE_NATIVE_DISABLE=<name>` restore the reference for one kernel or all of them.
- A kernel takes and returns plain data (the model types, numpy arrays of floats as above), never shapely objects.

**The Python fallback stays green in CI.** The existing `test` and `wheel` jobs run without Rust and without the
wheel. Every cargo step of the Rust jobs in `.github/workflows/ci.yml` runs with `working-directory: native`, so
cargo reads `native/.cargo/config.toml` and `cargo deny` finds `native/deny.toml` without extra flags;
`--manifest-path native/Cargo.toml` from the repo root is not equivalent and is not used. All Rust jobs run
unfiltered on every PR and every push to `main`: the core crates' tests read `gcodile/data/` and `tests/golden/`,
`test-native` runs the Python suite (a Python change can break a kernel's caller), and a workflow-level `paths:`
filter would leave a required check waiting forever. A later path filter, once the jobs' run time justifies it, is a
CI change for the owner to approve: job-level, on `pull_request` only, covering at least `native/**`,
`gcodile/data/**`, `tests/golden/**`, `scripts/check_rust_layers.py` and the workflow, and never on `test-native`:

| Job | Runs |
|---|---|
| `rust-check` | `cargo fmt --check`; `cargo clippy --workspace --exclude gcodile-py --all-targets -- -D warnings` with `native/clippy.toml`; `cargo test --workspace --exclude gcodile-py` |
| `rust-msrv` | `cargo +1.90.0 check --workspace --exclude gcodile-py` |
| `rust-wasm` | `cargo build --target wasm32-unknown-unknown --release` of every core crate; from phase 4 step 4 also the leaf `.wasm` artefacts, their zero-import check, the golden cases in Node through `gcodile-wasm` and the `gcodile-component-smoke` component |
| `rust-deny` | `cargo deny check` with `native/deny.toml` |
| `rust-layers` | `python scripts/check_rust_layers.py` (both `cargo metadata` passes) |
| `test-native` | clippy on `gcodile-py`; builds the `gcodile-native` wheel with maturin, installs it next to `gcodile`, and runs the Python test suite (the golden tests included), the project builds and the cheap bench guards with `GCODILE_NATIVE=1`, so a missing or broken kernel fails instead of falling back silently; from R2 also the checker cross product of [ADR 0015](0015-verifier-independence-across-two-languages.md) |

**Each check lands with the first crate that needs it**, so nothing is built before it has something to check:

| Lands in | What |
|---|---|
| R1, the first workspace PR | `native/Cargo.toml` and `native/Cargo.lock`, `native/.cargo/config.toml` (the getrandom cfg), `gcodile-model`, the `gcodile-py` skeleton (`ABI_VERSION`, no kernel yet), `native/clippy.toml`, `native/deny.toml`, `scripts/check_rust_layers.py`, and the jobs `rust-check`, `rust-msrv`, `rust-wasm` (core `rlib`s only), `rust-deny`, `rust-layers` and `test-native`. The crate sets in the layer script already name the later crates, so each one is fenced the moment it appears |
| R1, later PRs | `gcodile-dialect`, `gcodile-post`, and their kernels `parse` and `post` in `gcodile-py`, which the Python engine uses when present; each new core crate joins the `rust-wasm` build |
| R2, the first kernels that pass arrays (`heightmap`, `sweep_engagement`) | `gcodile-verify`; `rust-numpy` and the buffer-protocol array passing; the checker cross product in `test-native`; the wheel builds and import-and-`ABI_VERSION` smoke tests on the other three platforms, since from here the wheel carries the kernels that pay for a wheel (B7's check, 7.2 s of 10.5 s); R1's `parse` and `post` are small plain-data calls that a user on those platforms loses nothing by running in Python |
| R3, the first crate that pulls in `getrandom` (`gcodile-vcarve` through boostvoronoi) | `gcodile-vcarve`, built as a core `rlib` for `wasm32` under the cfg already set in R1 |
| Phase 4 step 4, the first leaf WebAssembly binaries | `gcodile-wasm` and `gcodile-component-smoke` with the deterministic `getrandom` hook, the zero-import check on the linked `.wasm`, the golden cases in Node, the component build. **Built**: `native/crates/gcodile-wasm`, `native/tools/component-smoke` and its Wasmtime measuring host `native/tools/component-host` |

The CI changes themselves land in those PRs, with the owner's approval.

This amends ADR 0003: its rule "no C, C++ or Rust code that the user would have to compile" still holds, because the
user installs a prebuilt, optional wheel or nothing; gcodile's own native code is the case its last bullet foresaw,
and this ADR fixes how it is built and fenced.

## Alternatives considered

- **No Rust in the repo; native kernels only from third-party wheels.** Keeps ADR 0003 as it is, but leaves no path
  to a WebAssembly host (ADR 0009).
- **One crate instead of a workspace.** Simpler to build, but the verifier boundary would be a convention, not a
  dependency graph a CI check can read (T4), and every WebAssembly build would carry the PyO3 code.
- **maturin as the root `[build-system]` in `pyproject.toml`.** One package, but every source install
  (`pip install .`, `pip install -e .`) would need a Rust toolchain, against ADR 0003 and Q2.
- **Rust kernels reached only over the JSON protocol, no PyO3.** Saves about 4-6 pd (**ESTIMATE**) but loses the 744
  tests (at `f7f32a3`) as a direct oracle and reaches users only once a Rust engine replaces the Python one. The owner kept PyO3 for
  now (OD8).
- **A version-specific CPython wheel per Python release.** Slightly faster calls, a larger build matrix for no measured
  gain; `abi3` is enough for coarse kernel calls.
- **`extension-module` and `abi3` as default Cargo features of `gcodile-py`.** Shorter maturin config, but `cargo test`
  and `cargo clippy` on the crate would then fail to link against libpython.
- **Every check from the first commit, the leaf WebAssembly binaries included.** Catches nothing earlier, because
  until R3 no crate pulls in getrandom and until step 4 there is no linked `.wasm` to inspect; it only builds
  harnesses with nothing to export.
- **Defer `wasm32`, MSRV, `cargo deny` and the layer check until later crates arrive.** Lets a host assumption or an
  unwanted licence slip into the first crates, where it is most expensive to take out again.
- **Let core crates use WASI or `getrandom`'s JS backend.** Easier dependencies, but SolidCraft plugins run without
  WASI and the browser route is open (OD1); a hook in a core crate would collide with the leaf's hook (K13).
- **Make the wheel a required dependency.** One code path, but beginners on a platform without a wheel could not
  install gcodile at all (Q2, R2).

## Consequences

- Easier: Rust can start on one kernel without a rewrite; the dependency graph itself shows the verifier boundary;
  every core crate stays reusable in a SolidCraft component or a browser later; the Python engine and the Inkscape
  extension gain speed where a kernel passes its gate, and lose nothing where it does not; pure-Python users and the
  existing Python CI jobs need no Rust toolchain.
- Harder: two toolchains in CI (Python and Rust 1.90 or later, plus the `wasm32` target, maturin, `cargo-deny`, and
  from step 4 Node.js, `wasm-tools` and `wit-bindgen`), and the native wheel built on four platforms; every kernel
  lives twice until an ADR removes the Python one (risk K8); `ABI_VERSION` must be raised by hand on every
  incompatible change; `gcodile/model/`, its JSON Schemas and `gcodile-model` must be kept in step; some crates are
  off limits because of their dependencies (raygeo, the C++ Clipper2 wrapper,
  [ADR 0016](0016-geometry-backend-and-tolerance-policy.md)).
- Sections, diagrams and layer rules that change with it, when phase 4 R1 lands: [07-deployment.md](../07-deployment.md)
  (the optional wheel and its platforms), [05-building-blocks.md](../05-building-blocks.md) (the `native/` crates),
  [02-constraints.md](../02-constraints.md), [hard-to-change.md](../hard-to-change.md) (goal entry T4 with ADR 0015),
  `.github/workflows/ci.yml`, `scripts/check_rust_layers.py`, risks K5, K6 and K13 in
  [target/roadmap.md](../target/roadmap.md). Amends [ADR 0003](0003-native-code-through-maintained-wheels.md); ADR
  0003 itself is not edited.
