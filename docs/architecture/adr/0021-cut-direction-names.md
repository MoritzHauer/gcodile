# 0021. Cut direction: the names say what the cutter does

- Status: Accepted
- Date: 2026-12-29

## Context

`Profile.direction` had the default `"climb"`, but its paths ran outside contours counter-clockwise and holes clockwise.
With a spindle that turns clockwise (M3) that is conventional milling: the tooth starts at zero thickness on the wall
that stays. `"conventional"` gave climb. `Pocket` cut conventionally too and called it climb, without a choice. The names
stand in the plain-data model (`ProfileSpec`, `model.schema.json`), which [hard-to-change](../hard-to-change.md) entry 10
protects.

No project, job.json, pair.json or saved setting holds the field: only the golden inputs and the Rust fixtures do.

## Decision

The owner decided on 2026-12-29 to correct the names and keep the G-code.

- `direction` is `"conventional"` (the default, the same paths as before) or `"climb"` (the walls that stay the other
  way round), in `gcodile/ops.py` (`DIRECTIONS`) and in `gcodile-ops`. Any other value is refused.
- `Pocket` and `PocketSpec` get the field too, an additive one with the same default, so a part's outline and its pocket
  walls can both climb.
- `Stack.direction` and the mill settings of image projects and plates pass it on. The setup sheet of a climb job asks
  for firm clamping and a test cut.
- Both names assume a clockwise spindle. A machine that turns the other way would need a profile field first.

## Alternatives considered

- **Keep the names, reverse the paths.** The default would change every part's G-code without a test cut.
- **A new schema version.** Nothing outside the repository stores the field, so there is nothing to migrate.

## Consequences

- Easier: the option can be trusted, and the milling guide and the code say the same.
- Harder: a private `job.py` that wrote `direction="climb"` or `"conventional"` itself now gets the other path. Its setup
  sheet says so for climb.
- `tests/test_guide.py` holds the names to the paths; the goldens hold the default G-code.
- The Inkscape extension and `job.json` do not offer the choice yet: they cut conventionally, as before.
