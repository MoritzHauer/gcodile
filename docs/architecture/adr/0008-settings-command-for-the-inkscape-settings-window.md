# 0008. `gcodile settings` and the handshake key "settings" for the Inkscape Settings window

- Status: Accepted
- Date: 2026-12-05

## Context

Phase 4 of Inkscape Path A adds **Extensions > G-Codile > Settings**: a window beside Inkscape where the owner
looks at and changes the machine profile, the owned cutters (measurements and speeds per material) and the
materials, each with its shipped value, its VERIFY or ESTIMATE note and a reset.

The values already have one store: the local overlay in `config.settings_dir()` (`$GCODILE_SETTINGS` or
`private/settings/`), which `gcodile/settings.py` writes for the app's Machine settings tab. Only the changed keys
are stored there, and the shipped files in `gcodile/data/` are never written. Every build, Make, V-inlay and the
Machining window's V-bit depths (the handshake's `vbits`) read the shipped data with the overlay on top.

The extension runs in Inkscape's Python and never imports gcodile
([ADR 0002](0002-inkscape-runs-the-engine-as-a-process.md), the import-linter contract `inkscape`). So the window
needs a way through the engine to read the settings and to change one value, with the same checks as the app.
That is a new command in the Inkscape-engine contract, entry 3 of [hard-to-change.md](../hard-to-change.md). As in
[ADR 0006](0006-job-json-v2-handshake-and-progress.md), the extension and an installed engine are updated
separately, so the new window will meet engines that do not have the command.

## Decision

**The command.** `gcodile settings [show]`, `gcodile settings set <scope> <name> <key> <value>` and
`gcodile settings reset <scope> <name> <key>` print one JSON line on stdout:

- `{"ok": true, "settings": <overview>}` with exit code 0. The overview is `settings.overview()`, the same
  structure the app's `GET /api/settings` returns.
- `{"ok": false, "error": <one sentence>, "scope", "name", "key"}` with exit code 2 for a value that is refused.
  Nothing is written then.

The scopes are `machine` (a machine id), `tool` (`<tool id>@<library>`, e.g. `v-60deg-1f@mill`) and `material`
(a material id of `gcodile/data/tools/materials.toml`, kept in the overlay's `tools/materials.toml`). The value is
text, and the engine reads it as the shipped field's type (`settings._coerce`). A list that is a size (a board's
2 numbers, a work area's 3) carries `size` in the overview, so both the window and the app show `600 x 1000`
rather than `600, 1000`. Every check stays in the engine; the window shows the engine's sentence under the field.

**The handshake key.** `gcodile engine` gains `"settings": 1`, the version of this command. Before it opens the
window, Extensions > G-Codile > Settings asks the handshake. An engine that does not answer, or answers without
`settings`, gets one plain sentence ("This gcodile is too old for the Settings window: update gcodile ...") and no
window. The handshake's `vbits[].usable_depth` already follows the overlay, so a measured cutting length entered
in the window reaches the next Machining window.

**Raised presets in Make.** `gcodile package` now adds a WARNING to its result for every preset of a cutter it
used that the overlay raises above the shipped library, the same finding builds already give
(`settings.findings`). A raise stays possible, because the owner may set it on purpose, but it is never silent.

**The window.** `inkscape/gcodile_settings.py` (the effect) starts `inkscape/gcodile_settings_window.py` as its
own process in a new session and returns once the window says it is on screen, so Inkscape stays usable and the
drawing is never changed. A per-user record in `XDG_RUNTIME_DIR` keeps it to one window; a second run brings
that window to the front. The window reads the settings again when it gets the focus, so a change made in the app
shows up there too.

## Alternatives considered

- **The window imports gcodile.** It would run in Inkscape's Python, which does not have gcodile's dependencies,
  and it would break ADR 0002 and the `inkscape` layer rule.
- **The window writes the overlay TOML itself.** It would duplicate the type and range checks in a second
  language-level copy, the two would drift, and an old engine could not read what a newer window wrote.
- **Open the app in a browser instead of a window.** It needs a running server and a port. The app stays the
  second door to the same values, and the window names it when it cannot open.
- **Detect the command by running it and parsing argparse's refusal.** That turns "too old" into parsing an error
  text. ADR 0006 made the handshake the place to ask what an engine can do.

## Consequences

- Easier: the Inkscape user changes the same values as the app, through the same checks, without the
  extension knowing the data format; an old engine is recognised before the window opens.
- Harder: `gcodile settings`, its JSON answer, its exit codes and the overview's field structure (`key`, `type`,
  `base`, `value`, `local`, `note`, `label`, `unit`, `range`, `allowed`, `flag`, `raised`, `warning`, `size`;
  a tool's `type`, `owned`, `usable_depth`) are now part of the contract. Adding a field is additive; removing or
  renaming one needs `settings` to go to 2.
- Sections that change with it: [hard-to-change.md](../hard-to-change.md) entry 3, [03-context.md](../03-context.md)
  (the Inkscape row), [07-deployment.md](../07-deployment.md) (engine lookup). No layer rule changes: the
  extension still never imports gcodile.
