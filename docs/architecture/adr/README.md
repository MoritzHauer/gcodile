# Decision records

One decision per record, numbered `NNNN-short-title.md`, from [template.md](template.md).

| # | Decision | Status |
|---|---|---|
| [0001](0001-checker-independent-of-generators.md) | The checker stays independent of the generators and works on parsed G-code only | Accepted |
| [0002](0002-inkscape-runs-the-engine-as-a-process.md) | Inkscape runs the engine as a separate process over a versioned JSON file contract | Accepted |
| [0003](0003-native-code-through-maintained-wheels.md) | Native code only through maintained wheels; optional native features degrade with a message | Accepted |
| [0004](0004-data-ships-as-package-data.md) | Machine, tool and library data ship as package data, read with importlib.resources | Accepted |
| [0005](0005-optional-arc-output.md) | Optional G2/G3 arc output, refused without `arcs = true` in the profile; the checker parses arcs to a 0.005 mm chord tolerance | Accepted |
| [0006](0006-job-json-v2-handshake-and-progress.md) | job.json version 2 for V-carve, written only when needed; one schema for both sides; an engine handshake; progress lines on stderr | Accepted |
| [0007](0007-laser-scripts-retired.md) | The `laser/` scripts are retired in favour of `gcodile.laser`: `gcodile laser check \| burn \| stack`, the scripts archived unchanged | Accepted |
| [0008](0008-settings-command-for-the-inkscape-settings-window.md) | `gcodile settings` (show, set, reset; one JSON line) and the handshake key "settings" for the Inkscape Settings window; Make warns about raised presets | Accepted |
| [0009](0009-reusable-core-with-thin-host-adapters.md) | One reusable core behind one versioned host protocol, adapters with no CAM logic, Rust growing behind that boundary kernel by kernel against the Python version, `job.py` not a priority front end ([target/](../target/README.md)) | Accepted |
| [0010](0010-plain-data-model-and-finding-codes.md) | Stdlib-only `gcodile/model/` plain-data package (including `OperationSpec`, `JobSpec`, `VProfile`), canonical finding-code registry, and shipped JSON Schemas | Accepted |
| [0011](0011-protocol-v3-on-the-python-engine.md) | Protocol v3 on the Python engine: JSON-RPC 2.0 as NDJSON over stdio, one-shot `gcodile engine call` (exit codes 0-4) and session `gcodile engine serve` (a worker thread and cancel token per request, `$/progress`, `$/cancel`, EOF ends it); cancel in one-shot by stdin EOF; `gcodile engine` without arguments unchanged | Proposed |
| [0012](0012-profile-schema-and-provenance.md) | Shipped machine, tool and material TOML profiles declare `schema = 1` and structured `[provenance]` tables, stripped by `config.py` and read first by `settings.py` | Accepted |
| [0013](0013-posts-as-data.md) | Controller dialects are TOML data read by `gcodile-dialect` (parser, strict and lenient readings) and `gcodile-post` (writer); tolerances, arcs, spindle and precision stay with code and profile; goldens per dialect, byte-identical with arcs off and with arcs on the same path within `ARC_TOL` + 10^-precision of the arcs-off golden and the same verdict; `grbl`'s set starts from the frozen `tests/golden/` corpus | Accepted |
| [0014](0014-rust-workspace-and-optional-native-wheel.md) | A `native/` cargo workspace (edition 2024, resolver 3, MSRV 1.90, committed `Cargo.lock`, `publish = false` until a release is decided) with WebAssembly-clean core crates, `cargo deny` and the `scripts/check_rust_layers.py` graph check, and an optional PyO3 `abi3` wheel (`gcodile-native`, extra `gcodile[native]`, built by maturin only) behind `gcodile/_native.py`; plain `pip install gcodile` stays complete without gcodile's own compiled code, with every Python kernel kept green in CI; CI jobs `rust-check`, `rust-msrv`, `rust-wasm`, `rust-deny`, `rust-layers`, `test-native`, each check landing with the first crate that needs it; amends 0003 | Accepted |
| [0015](0015-verifier-independence-across-two-languages.md) | `gcodile-verify` depends only on `gcodile-model` and `gcodile-dialect` (a `cargo metadata` check in `scripts/check_rust_layers.py`); the Python checker stays the oracle; parity on every finding code, severity and `Finding.value`, and on the refused lines of the parsed program; every new safety rule in both checkers; extends 0001 | Accepted |
| [0016](0016-geometry-backend-and-tolerance-policy.md) | GEOS stays the native reference, geo / i_overlay and boostvoronoi behind `gcodile-geom` for Rust; the golden comparison rules of `tests/test_goldens.py` (`1e-6`, `CURVE_TOL` = `2e-4` mm, metrics `1e-4` / `1e-3` / `1e-2`, SHA-256 manifest) adopted as the frozen Python baseline; hard gates on the cut, the verdict, the G-code text and time; toolpath shape only a diagnostic; looser limits only by ADR | Accepted |
| [0018](0018-licence-mit.md) | gcodile's own code is under the MIT License (`LICENSE`, `pyproject.toml`, `native/Cargo.toml`); the GEOS ports in `gcodile-geom` keep LGPL-2.1-only, so a published binary that links them meets LGPL first (D32); bundled assets keep their licences | Accepted |
| [0021](0021-cut-direction-names.md) | `direction` says what the cutter does: `conventional` is the default and keeps today's G-code, `climb` reverses the walls that stay, for profiles and pockets | Accepted |

## Rules

- An ADR is `Proposed` in its PR and becomes `Accepted` when the owner merges it. For new work, the ADR is
  approved before the implementation is built.
- Accepted ADRs are not edited. A changed decision gets a new ADR that supersedes the old one; the only edit to
  the old one is its status.
- An ADR lands in the same PR as the arc42 sections, diagrams, [hard-to-change](../hard-to-change.md) entries and
  layer rules it changes.

## Does this change need an ADR?

Yes when it touches an entry in [hard-to-change.md](../hard-to-change.md); adds or replaces a store, a protocol,
an external or native dependency at a seam, a deployment or packaging path, or a trust boundary; changes a layer
rule; or contradicts an accepted ADR.
No for anything in the easy-to-extend table, a bug fix inside a module, or an additive field on an existing
contract. When reviewing, answer exactly this question and name the entry or ADR concerned.
