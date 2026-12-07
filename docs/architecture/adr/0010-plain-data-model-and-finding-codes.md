# 0010. Plain-data model package and canonical finding-code registry

- Status: Accepted
- Date: 2026-12-06

## Context

gcodile's domain types, error model and V-bit geometry were spread across modules that also perform file I/O or
belong to generator layers:

- `gcodile/config.py` mixed pure dataclasses (`Machine`, `MillSpec`, `LaserSpec`, `Tool`, `Preset`, `Material`) with
  TOML loading and a `Stock.preset` property that reads the material library on disk (`config.py:187-190`).
- `gcodile/vcarve.py`, `gcodile/package.py` and `gcodile/milled.py` imported `VProfile` (plus `DEPTH_RESERVE` and
  `MIN_BASE_FLOOR`) from `gcodile/inlay_model.py`, a generator-layer module that also pulls in `numpy` and `shapely`.
- Operations (`Profile`, `Pocket`, `Trace`, `VCarve`, `VEngrave`) and `Job` carried live `shapely` geometries and
  profile loading rather than a serializable, cycle-free plain-data representation.
- `gcodile/check.py` set `Finding.code` on only two rules (`UNCHECKED_CODE` and `CUT_TOO_DEEP`); all other checker
  findings were matched by their prose text, and generator/inlay codes (`VCARVE_*`, `inlay_model.MESSAGES`) lived in
  separate uncoordinated namespaces ([contracts.md](../contracts.md)).

To share one canonical data model and machine-readable finding contract across Python modules, host adapters and
future native components without circular imports or third-party geometry types at boundaries, the model and finding
codes need a single, stdlib-only home and JSON Schemas.

## Decision

- **Plain-data `gcodile/model/` package.** Add `gcodile/model/` (`errors.py`, `types.py`, `geometry.py`,
  `vprofile.py`, `operations.py`, `findings.py`, `previews.py`, `schemas.py`) using only the Python standard library.
  It imports none of `config`, `inlay_model`, `problems`, `shapely` or `numpy`, and sits in the bottom layer of the
  `layers` `import-linter` contract (`pyproject.toml`).
  - `errors.py` owns `Finding`, `InputError`, `UnknownName`, `Unsupported` and `finding_of`; `gcodile/problems.py`
    re-exports them for backwards compatibility.
  - `types.py` owns `Provenance`, `MillSpec`, `LaserSpec`, `Machine`, `Material`, `StockData` (I/O-free, with
    `resolve_preset(materials)`), `Preset`, `Tool`, `Move`, `Toolpath`, `PostContext` and `LibraryData`.
    `gcodile/config.py` re-exports these types and keeps `Stock(StockData)` with its library-backed `preset` property;
    `gcodile/toolpath.py` re-exports `Move` and `Toolpath`.
  - `geometry.py` owns plain-data 2D geometry (`Ring2D`, `Polygon2D`, `Region`, `PathSet`) in mm.
  - `vprofile.py` owns the canonical pure-Python `VProfile` (raising `InputError(..., code="VBIT_TIP_UNSUPPORTED")`),
    `MAX_TIP`, `DEPTH_RESERVE`, `MIN_BASE_FLOOR`, `mm()` and `vbit_usable_depth()`. `gcodile/vcarve.py`,
    `gcodile/package.py` and `gcodile/milled.py` import `VProfile` from `gcodile.model.vprofile`;
    `gcodile/inlay_model.py` keeps a thin `VProfile` subclass that translates `VBIT_TIP_UNSUPPORTED` to
    `InlayProblem` and preserves the numpy-vectorized `.kernel(r)` method.
  - `operations.py` owns cycle-free, frozen plain-data operation and job specifications (`TabsSpec`, `ProfileSpec`,
    `PocketSpec`, `TraceSpec`, `VCarveSpec`, `VEngraveSpec`, `OperationSpec`, `JobSpec`).
  - `previews.py` owns draft plain-data summary and preview payloads (`VerifiedFileSummary`, `DrawingPreview`,
    `ToolpathPreview`), to be formally frozen alongside protocol v3.
- **Canonical finding-code registry.** `gcodile/model/findings.py` defines `FINDING_CODES: dict[str, str]` mapping
  every canonical namespaced code (`check.*`, `build.*`, `job.*`, `pair.*`) to its legacy alias (or `""`), plus
  `canonical_code(code)` and `is_known_code(code)`.
  - Every `Finding` emitted by `gcodile/check.py` and `gcodile/vcarve.py` carries its registered canonical code
    (including `check.cut.too_deep` on both V-bit and flat/ball depth checks).
  - Existing internal callers that react to finding codes (`gcodile/inlay_package.py`, `bench/metrics.py`) normalize
    through `canonical_code()`, so both canonical and legacy codes are recognised.
  - Codes are additive only: an existing code is never removed or silently renamed.
- **Shipped JSON Schemas.** `gcodile/model/schemas.py` provides `to_dict()` / `from_dict()` round-trip helpers and
  Draft 2020-12 schema builders matching the shipped package data `gcodile/data/schemas/model.schema.json` and
  `gcodile/data/schemas/findings.schema.json`. `tests/test_model.py` enforces zero forbidden imports in
  `gcodile/model/`, schema validity, round-trips for all model types and shipped profiles, and canonical-code
  coverage on checker and V-carve findings.

## Alternatives considered

- **Keep domain types in `config.py`, `problems.py`, `toolpath.py` and `inlay_model.py`.** Leaves `VProfile` in a
  generator module, leaves `Stock` coupled to disk I/O, and leaves no stdlib-only model package to mirror in native
  code or validate against a single schema.
- **Replace `Stock`, `Job` and `inlay_model.VProfile` in place.** Breaks `job.py` projects, inlay numpy `.kernel()`
  callers and existing tests all at once. Keeping `config.Stock(StockData)` and the `inlay_model.VProfile` subclass
  preserves full backwards compatibility while migrating callers incrementally.
- **Drop legacy finding-code aliases immediately.** Breaks callers or fixtures still passing `CUT_TOO_DEEP` or
  `UNCHECKED_CODE`. Keeping the alias map in `FINDING_CODES` and `canonical_code()` makes the transition safe.

## Consequences

- Easier: every layer and future native crate can share one cycle-free, schema-checked plain-data contract; callers
  and tests can match every checker and V-carve finding by stable code instead of prose; `milled.py` no longer
  imports `inlay_model` for `VProfile`.
- Harder: model field names, units, operation tags and finding codes are now frozen contracts
  ([hard-to-change.md](../hard-to-change.md) entries 9 and 10); adding a new finding to `check.py` or `vcarve.py`
  requires registering its code in `FINDING_CODES` and regenerating `findings.schema.json`.
- Sections, diagrams and layer rules that change with it: [05-building-blocks.md](../05-building-blocks.md),
  [contracts.md](../contracts.md), [hard-to-change.md](../hard-to-change.md),
  [11-risks-and-debt.md](../11-risks-and-debt.md) (D3), `pyproject.toml` (`packages`, `package-data`, `layers`).
