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
| [0010](0010-plain-data-model-and-finding-codes.md) | Stdlib-only `gcodile/model/` plain-data package (including `OperationSpec`, `JobSpec`, `VProfile`), canonical finding-code registry, and shipped JSON Schemas | Proposed |
| [0012](0012-profile-schema-and-provenance.md) | Shipped machine, tool and material TOML profiles declare `schema = 1` and structured `[provenance]` tables, stripped by `config.py` and read first by `settings.py` | Proposed |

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
