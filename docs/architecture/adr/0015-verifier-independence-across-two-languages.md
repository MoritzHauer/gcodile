# 0015. Verifier independence across two languages: a structural crate boundary, the Python checker as oracle, parity on every finding code

- Status: Accepted
- Date: 2026-12-06

## Context

[ADR 0001](0001-checker-independent-of-generators.md) keeps the checker independent of the generators: what goes to
the machine is checked by code that did not make it, working on the parsed file only. In Python this is the
`import-linter` contract `independence` (`pyproject.toml:44-54`), with `milled` still on its ignore list (debt D3),
and CLAUDE.md's rule that a new safety rule goes into `gcodile/check.py` with a case in `test_checker_catches`.

Phase 4 ([target/roadmap.md](../target/roadmap.md), R2) ports the checker, sweep (the engagement check, 6.6 s of B7's
10.5 s) and heightmap to Rust in `gcodile-verify`, and R3 ports a generator kernel, the medial walk, to
`gcodile-vcarve` ([ADR 0014](0014-rust-workspace-and-optional-native-wheel.md)). From then on there are two checkers
and two sets of generator kernels, in two languages. That raises three questions ADR 0001 did not have to answer:

- `import-linter` does not see Rust. Without a rule of its own, `gcodile-verify` could link `gcodile-post` or a
  generator crate, or share a geometry library with them, and a bug in the shared code would pass both sides at once.
- Two checkers can disagree. A rule added to one and forgotten in the other gives a host a different verdict on the
  same file, and the owner trusts the verdict at the machine (Q1).
- A WebAssembly-only host (the SolidCraft component, OD1) has no Python, and the Python engine with native kernels
  on runs Rust generators and a Rust checker side by side. There the Rust checker judges Rust output: independent
  by structure, but no longer by language (risk K9).

## Decision

**The boundary is structural (goal entry T4).** `gcodile-verify` depends, among the workspace crates, only on
`gcodile-model` and `gcodile-dialect`. It has no path to `gcodile-post` or to a generator crate (`gcodile-geom`,
`gcodile-ops`, `gcodile-vcarve`, `gcodile-inlay`, `gcodile-plan`), and shares no third-party crate with them
beyond the shared base. A CI script, `scripts/check_rust_layers.py` (CI job `rust-layers`,
[ADR 0014](0014-rust-workspace-and-optional-native-wheel.md)), reads `cargo metadata` and fails the build, from the
first Rust commit:

- It walks `resolve.nodes` from `gcodile-verify`, following only the edges whose `deps[].dep_kinds` contain a
  normal (`kind` null) or build (`kind` "build") entry, for every target (unfiltered `cargo metadata`), and again
  in the `--filter-platform wasm32-unknown-unknown` resolve ([ADR 0014](0014-rust-workspace-and-optional-native-wheel.md)).
  Dev-dependencies of `gcodile-verify`'s own tests may reach the generators to make test input.
- It fails when that closure contains `gcodile-post` or a generator crate.
- It fails when that closure shares any third-party crate with the closure of a generator crate, unless the crate is
  in the **shared base**: the closure of `gcodile-model` and `gcodile-dialect`, plus a short allow-list in the
  script (`scripts/check_rust_layers.py`, for utility crates such as `thiserror`), which grows only by a reviewed PR
  that names the crate and says why it holds no geometry.
- It also fails, whatever the shared base says, on a fixed deny-list of geometry crates in the verifier's closure:
  `geo`, `geo-types`, `i_overlay` (and its `i_float`, `i_shape`, `i_tree`), `clipper2-rust`, `raygeo`, `boostvoronoi`.

The ban list is derived, not maintained by memory: a geometry crate that `gcodile-geom` or `gcodile-vcarve` adds
later (in phase 4 boostvoronoi lives in `gcodile-vcarve`, [ADR 0014](0014-rust-workspace-and-optional-native-wheel.md);
it moves to `gcodile-geom` in phase 5a) is banned from the verifier the moment it is added, without editing the
script. The fixed deny-list only catches the known ones before a generator crate depends on them. It is the Rust twin
of the `independence` contract. The pair check (`inlay_fit`) belongs to `gcodile-verify` when it is ported, not to
`gcodile-inlay`; the Python pair check uses shapely today (`gcodile/inlay_fit.py`), so its port (phase 6) either does
without the generators' geometry crates or justifies the exception in its own ADR.

`gcodile-dialect` is shared by the writer and the reader on purpose ([ADR 0013](0013-posts-as-data.md)): it is data
(the dialect file) and the parser, not a generator, as `gcodile/gcode.py` is shared by `post.py` and `check.py` today
(`MAX_LINE`, `post.py:11`, `check.py:12`). `gcodile-post` is not a generator kernel either, but it writes the bytes
the checker reads, so the verifier never links it.

**The Python checker stays the independent reference oracle.** `gcodile/check.py`, `gcodile/sweep.py`,
`gcodile/heightmap.py` and `gcodile/gcode.py` are kept, and CI runs them over every golden fixture even after the
Rust checker passes its gate. Removing them needs an ADR that supersedes this one; ADR 0009's "a Python kernel is
removed only by its own ADR" does not cover the checker.

**Parity is total and tested.**

- On every golden fixture and bench case, both checkers give the same findings: the same multiset of
  (code, severity) pairs, and for every finding that carries a `Finding.value`, the same value within 0.001 mm for a
  length (the G-code's own resolution at 3 decimals) or 0.01 mm² for an area. Message wording may differ; the code, the severity and the value may not.
- Every finding whose rule measures a number carries it in `Finding.value`, not only in its text. Today only
  `check.cut.too_deep` does (`check.py:219, 228`), and `bench/metrics.py:163-177` (`bite_of`) scrapes the depth of
  `check.info.vbit_cut_depth` and `check.info.cut_depth` out of the message. The R2 PR adds the value to both (and to
  `check.floor.too_thin`, its area), and `bite_of` reads only `value`, so the bench's `worst_bite` guard cannot pass on
  a Rust message that words the number differently.
- Problems of the parsed program (strict and lenient readings, [ADR 0013](0013-posts-as-data.md)) count as findings
  here, compared as the **set of refused line numbers** that carry at least one `check.gcode.unchecked` finding,
  plus an end-of-file marker for the problems that have no line (today the strict reading's missing `M2`, "the file
  does not end with M2", `gcode.py:146-147`), not as a count. Today one bad word in a strict reading can give two problems on one line (`_strict` and the main loop of
  `gcode.parse`, `gcode.py:85-113`, for example `G99`); neither parser has to reproduce the other's multiplicity, but
  both must refuse the same lines.
- Every checker code registered in `FINDING_CODES` (`gcodile/model/findings.py`,
  [ADR 0010](0010-plain-data-model-and-finding-codes.md)) is emitted by both checkers. A parity test fails when a code
  exists in only one of them.
- Differential and property tests run both checkers on the same input: generated G-code programs (moves, arcs,
  comments, unknown words, both readings), generated polygons cut by the Python generators, and the golden `.nc`
  files from other software. Property tests run with a fixed seed recorded in the test, so a failure replays. A
  disagreement is a failure, never a skipped case, with one exception: when the quantity a rule compares lies within
  1e-6 of its limit in both checkers (for example a depth at `preset.stepdown + ENGAGE_TOL`, or a thin-floor area at
  1.0 mm²), the two readings of that one rule are reported as a boundary case and counted, and the generator moves
  its inputs off such limits. A boundary case on a golden fixture or bench case is a failure.
- The Rust checker judges no file in any engine until it reaches full parity on the golden corpus.

**The cross-language check lives in CI; production uses the checker that passed its gate.** The checker is a kernel
like any other: the Python engine reaches the Rust verifier kernels through `_native.kernel(name)` (`check`,
`sweep_engagement` for `sweep.engagement`, `heightmap`; flat names, [ADR 0014](0014-rust-workspace-and-optional-native-wheel.md)) once they pass parity, and falls back to Python otherwise. `gcodile/check.py` stays
blind to who made the file (ADR 0001): it gets a parsed program, never the name of the generator kernel, and the job
does not track kernel provenance.

- On every PR, the native CI job (ADR 0014) runs the **cross product**: the Python checker judges every golden and
  bench output made with the Rust generator kernels, and the Rust checker judges every output made with the Python
  generators, with the parity rules above on both. That is where generator and checker never share a language, and
  where a bug in a common toolchain, numeric convention or model translation shows up.
- On request a user gets the Python reference verdict on any file: `GCODILE_NATIVE_DISABLE=parse,check,sweep_engagement,heightmap`
  (the parser too, once `gcode.parse` dispatches to `gcodile-dialect`'s reader), or simply `GCODILE_NATIVE=0`, with
  the existing switches of `gcodile/_native.py:3-9`. No new switch is needed.
- `gcodile-post` is not a generator kernel for this rule. It and `gcodile-verify` share `gcodile-model` and
  `gcodile-dialect`; a bug there is caught by the golden `.nc` of [ADR 0013](0013-posts-as-data.md) (both writers
  against one file recorded from Python, byte-identical with arcs off) and by the Python checker in the cross product, not by keeping the
  languages apart in production.

Why not force the Python checker on Rust-generated files in production: on the measured kernels it would make R3
slower than R2 on the V-carve cases it exists for. The engagement check is 4.61 s in B2-clear and 5.81 s in B2-plain,
the medial walk plus `vcarve.simplify` 2.13 s and 2.10 s ([target/roadmap.md](../target/roadmap.md), phase 4, at
`f7f32a3`). Forcing the Python checker as soon as R3 lands gives back the engagement check's speedup to keep the
generators' (about 2.5-3.5 s net loss against R2), which works against Q3 and risk R3 (Inkscape blocked for the whole
run), and it would need the job to tell a generator-blind checker which kernels ran.

**Same-language checking is the production case for Rust output, and the result says so.** In a host without Python
(SolidCraft's component, later a browser), and in the Python engine once both a Rust generator kernel and the Rust
verifier are on, `gcodile-verify` judges the output of Rust code. That is weaker than a cross-language check. It is
accepted as risk K9, mitigated by the structural boundary above, the cross product in CI and the Python reference on
request. The engine names the checker that judged a file (`gcodile.check` or `gcodile-verify`, with its version) on
the setup sheet from the R2 PR on, and in `package.Result` as an additive field in the same PR
([contracts.md](../contracts.md), Result); `engine.hello` reports it once protocol v3 (phase 2) exists.

**Every new safety rule is implemented twice.** Once `gcodile-verify` exists (phase 4 R2), a new check rule lands in
`gcodile/check.py` and in `gcodile-verify` in the same PR, with one registered code, a case in
`test_checker_catches` and its Rust twin. CLAUDE.md's "New safety rule" line gains "and into `gcodile-verify`" in
that PR. A rule may not be added to the Rust checker alone.

## Alternatives considered

- **A Rust checker only, the Python one retired.** One implementation to maintain, but no oracle outside the language
  of the generators, and the checker of files from other software would change under the owner's hands.
- **No Rust checker; the Python checker everywhere.** Strongest independence, but WebAssembly hosts would get no check
  at all, and the largest measured Python stage (the engagement check) stays.
- **A convention or code review instead of the `cargo metadata` check.** Free today, but a dependency added for
  convenience goes unnoticed; ADR 0001 is enforced by a tool in Python and should be in Rust.
- **Let `gcodile-verify` use the same geometry crates as the generators.** Less code, and exactly the shared helper
  ADR 0001 rejected: a bug in the shared crate would pass both sides.
- **Always the Python checker on files made by a Rust generator kernel in the Python engine.** Generator and checker
  would never share a language in production, but R3 would be about 2.5-3.5 s slower than R2 on B2 (see above), and
  the generator-blind checker would need kernel provenance passed in. The CI cross product keeps the language split
  where it finds bugs, on the corpus, at no cost to the user.
- **A fixed, hand-kept list of banned geometry crates only.** Simple, but a crate added to a generator later and not
  to the list passes; the derived ban catches it without anyone remembering.
- **Parity on codes only, not severities.** Easier to reach, but a WARNING in one host and an ERROR in another is a
  different verdict.

## Consequences

- Easier: the verifier boundary is visible in `Cargo.toml` and checked by a tool; every host gets the same verdict on
  the same file; hosts and tests match findings by code in both languages.
- Harder: every safety rule costs two implementations and a parity case; numeric findings must carry their value;
  the native CI job runs the checker cross product on every PR; Rust output is judged by the Rust checker in
  production wherever both are on (K9), and the cross-language check covers the corpus, not every user's file.
- Sections, diagrams and layer rules that change with it, when phase 4 R2 lands: [hard-to-change.md](../hard-to-change.md)
  entry 1 and the new entry T4, [05-building-blocks.md](../05-building-blocks.md) (layer rule 1 for both languages),
  [contracts.md](../contracts.md) (`package.Result` names the checker), CLAUDE.md "Extending", risk K9 in [target/roadmap.md](../target/roadmap.md). Extends
  [ADR 0001](0001-checker-independent-of-generators.md); ADR 0001 itself is not edited.
