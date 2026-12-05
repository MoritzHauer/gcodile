# 0006. job.json version 2 for V-carve, an engine handshake, and progress lines on stderr

- Status: Proposed
- Date: 2026-12-01

## Context

[ADR 0002](0002-inkscape-runs-the-engine-as-a-process.md) set the contract between the Inkscape extension and
the engine: a versioned `job.json`, `gcodile package <job.json> --out <dir>` as a separate process, one JSON
result on stdout. It is entry 3 of [hard-to-change.md](../hard-to-change.md): a change that is not purely additive
bumps the version, and the extension must be able to notice an engine that does not read it (D10).

Phase 3 of Inkscape Path A puts V-carve into Make, per shape, with a V-bit chosen per shape and the floor cleared
with the job's flat cutter (`gcodile/vcarve.py`, `VCarve(clearing=..., clear_floor=...)`). That changes the contract
in three ways:

- A new operation, `vcarve`. A version 1 engine refuses an unknown operation, so it is not additive.
- A job can now need more than one cutter, so the result names several router files, one per cutter, in order.
- A V-carved word takes tens of seconds to minutes (R3, B2 in [06-runtime.md](../06-runtime.md)), and Make blocks
  Inkscape for that time without any sign of life.

The extension and an installed engine are updated separately, so a new extension will meet an old engine.

## Decision

**Version 2.** `job.json` version 2 is version 1 plus the operation
`{"kind": "vcarve", "id", "label", "depth", "bit", "clear", "open", "rings"}`: `depth` is the deepest the V-bit
goes, `bit` the V-bit's tool id, `clear` whether the job's cutter clears the floor, `rings` every closed ring of
the shape (even-odd). The extension (`inkscape/gcodile_common.job_data`) writes version 2 **only** for a job that
holds a V-carving; every other job stays version 1, byte for byte the same file, so an older engine keeps reading
it. The engine (`gcodile/package.py`, `READS = (1, 2)`) reads both; in version 1 `vcarve` stays an unknown
operation. A version 1 job gives the same G-code as before.

**One schema.** `gcodile/data/job.schema.json` (JSON Schema 2020-12) describes both versions. It is shipped as
package data and validated by the engine's tests and by the extension's tests (on what `job_data` writes), so the
two sides cannot drift silently. It checks structure only; whether a value makes sense stays the engine's plain
sentence.

**The handshake.** `gcodile engine` prints one JSON line: `{"format": "gcodile-job", "reads": [1, 2],
"progress": true, "vbits": [...]}`; `vbits` lists the V-bits of the mill machines' libraries with the depth each
cuts at most. The extension asks it:

- in "1 Set machining", for the V-bits to offer and their usable depth (no tool data is copied into the extension);
- in "2 Make", before it writes a version 2 file. An engine that does not answer, or does not list 2 in `reads`, is
  too old: Make says one plain sentence, "This gcodile is too old for V-carve: update gcodile ...", and runs
  nothing. An older engine has no `engine` command, which is exactly how it is recognised.

For a version 1 job Make asks too, only to learn whether it may pass `--progress`; an engine that does not
answer gets the call it always got.

**The result.** For a version 2 job the result JSON gains `router`: every router file in the order to run it,
`[{"nc", "cutter", "minutes", "preview"}]`. The files are `<name>_<n>_<cutter id>.nc` and `.png`; the flat cutter
comes first (engraves, pockets, V-carve floor clearing, cut-outs, as Make always ordered them), then each V-bit in
library order. A version 1 result has no `router` key and keeps the one `<name>.nc`.

**Progress.** `gcodile package --progress` writes one line per step to stderr:
`gcodile-progress {"step", "cutter", "seconds"}`. Progress is never on stdout, so the result line stays the only
thing there and a run with progress gives the same files and the same result as one without. The extension
(`inkscape/gcodile_progress.py`) passes the lines to a small GTK window that shows the step, the cutter and the
elapsed time and has Cancel. Cancel ends the engine's process group, removes what the run wrote, and Make reports
that nothing was made. Without a display the engine runs as before, without the window.

## Alternatives considered

- **Keep version 1 and add `vcarve` as an optional operation.** An old engine would refuse the file with
  "Unknown machining", a sentence that tells the user nothing about updating.
- **Write every job as version 2.** Simpler for the extension, but every drawing, not only V-carved ones, would
  stop working with an engine that has not been updated.
- **Ask the version by running `package` and parsing its refusal.** Needs a job file and an output folder first,
  and turns "too old" into parsing an error text.
- **A long-running engine service with a progress API** (ADR 0002's alternative). Solves the start-up cost too,
  but adds a server, a port and a lifecycle; stderr lines on the process we already run are enough for progress.
- **Progress on stdout, mixed with the result.** Breaks every caller that reads stdout as one JSON result.
- **A background run that leaves Inkscape usable.** Inkscape's extension model returns the drawing at the end of
  the run; Make does not change the drawing, but Inkscape still waits for the extension. Out of reach without a
  second program outside Inkscape.

## Consequences

- Easier: an extension can find out what the installed engine reads before it writes; the contract has one
  machine-checked description; long runs show what they do and can be stopped.
- Harder: one more command (`gcodile engine`) and one more output channel (progress on stderr) are part of the
  contract; adding a field to the handshake is additive, removing one is not. A job with several cutters has
  several files, and the setup sheet has to say the cutter change and the re-zero before each.
- Inkscape is still blocked during Make (R3 stays open in part): the window shows progress and allows Cancel,
  it does not free Inkscape.
- Sections that change with it: [hard-to-change.md](../hard-to-change.md) entry 3,
  [03-context.md](../03-context.md), [07-deployment.md](../07-deployment.md), [06-runtime.md](../06-runtime.md)
  (Make), [11-risks-and-debt.md](../11-risks-and-debt.md) R3 and D10. No layer rule changes: the extension still
  never imports gcodile.
