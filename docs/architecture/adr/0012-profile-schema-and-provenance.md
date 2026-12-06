# 0012. Profile schema version and structured provenance fields

- Status: Proposed
- Date: 2026-12-06

## Context

gcodile ships machine profiles (`gcodile/data/machines/*.toml`), tool libraries (`gcodile/data/tools/mill.toml`) and
the material library (`gcodile/data/tools/materials.toml`) as package data
([ADR 0004](0004-data-ships-as-package-data.md)). Before this change:

- None of the TOML files carried a schema version key, so future format changes would have to guess from present
  keys (debt D22, [11-risks-and-debt.md](../11-risks-and-debt.md)).
- `VERIFY` and `ESTIMATE` flags and per-field explanations lived only in inline `#` TOML comments.
  `gcodile/settings.py:59-69` (`settings.notes()`) scraped those comments line by line to feed the app's Machine
  settings tab and the Inkscape Settings window ([ADR 0008](0008-settings-command-for-the-inkscape-settings-window.md)).
- Standard TOML parsers—including Python's `tomllib` and Rust's `toml` crate—discard comments, so any parser other
  than `settings.notes()` lost provenance data. Single-line scraping also silently dropped multi-line continuation
  comments such as `shapeoko-3-xxl.toml:28` (`mill.arcs` `$12` `VERIFY` note).

## Decision

- **Explicit schema version.** Every shipped machine, tool and material TOML declares top-level `schema = 1`.
- **Structured `[provenance]` table.** Every shipped profile TOML carries a top-level `[provenance]` table mapping
  quoted dotted field keys (such as `"mill.max_feed"`, `"mill.arcs"`, `"v-60deg-1f.diameter"`,
  `"v-60deg-1f.presets.wood"`, `"mdf.thicknesses"`) to `{ note = "...", flag = "VERIFY" | "ESTIMATE" }` (with `flag`
  omitted when neither applies). Quoting the keys prevents TOML from splitting dots into nested tables, and keeping
  `[provenance]` at the top level avoids mixing metadata into tool or material entry tables. Continuation comments
  such as `shapeoko-3-xxl.toml`'s `mill.arcs` note are folded into their structured entry.
- **Clean stripping in `gcodile/config.py`.** `config.machine_data()` and `config.tools_data()` strip top-level
  `"schema"` and `"provenance"` before returning profile dicts, so `load_machine()`, `load_tools()`,
  `load_materials()` and the Settings UI never see metadata keys as machine fields or tool entries.
- **Provenance accessors and Settings fallback.** `config.machine_provenance(name)` and
  `config.tools_provenance(library)` return `dict[str, Provenance]`. `gcodile/settings.py` (`machine()` and
  `_entries()`) reads structured provenance first and falls back to `settings.notes()` only when a key has no
  structured provenance entry.
- **Agreement test.** `tests/test_profiles_provenance.py` verifies `schema = 1`, checks that `settings.overview()`
  leaks no `schema` or `provenance` keys, and asserts that shipped inline comments agree with `[provenance]` entries
  while both exist.

## Alternatives considered

- **Keep scraping TOML comments.** Fails for any parser that drops comments (including `tomllib` and Rust's `toml`
  crate) and misses multi-line continuation comments.
- **Place `provenance` inside each `[tool]` or `[mill]` subtable.** Pollutes every tool/material dict with a nested
  metadata key that `load_tools()`, `load_materials()`, `settings._flat()` and `settings.change()` would each have
  to special-case, and risks colliding with future domain fields.
- **Put provenance in separate sidecar `.toml` or `.json` files.** Doubles the number of shipped profile files and
  makes it easy for a profile edit to forget its sidecar.

## Consequences

- Easier: any standard TOML reader in Python or Rust reads both values and provenance without comment scraping;
  `shapeoko-3-xxl.toml`'s `mill.arcs` `VERIFY` note now reaches the Settings UI; future profile schema changes can
  dispatch on `schema`.
- Harder: editing a shipped profile's inline comment requires keeping its `[provenance]` entry in sync (enforced by
  `tests/test_profiles_provenance.py`). Local overlays under `private/settings/` and `project.json` remain
  unversioned (rest of D22).
- Sections, diagrams and layer rules that change with it: [contracts.md](../contracts.md),
  [hard-to-change.md](../hard-to-change.md) (entry 6), [11-risks-and-debt.md](../11-risks-and-debt.md) (D22).
  Extends [ADR 0004](0004-data-ships-as-package-data.md).
