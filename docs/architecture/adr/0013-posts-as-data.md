# 0013. Posts as data: controller dialects are TOML files read by `gcodile-dialect` and `gcodile-post`

- Status: Accepted
- Date: 2026-12-06

## Context

gcodile has one post-processor, and it is code: `gcodile/post.py` writes Grbl G-code. Everything a controller
dialect consists of is spread over two modules as constants and string literals:

- **The writer** (`gcodile/post.py`). The header comments and `G21 G90 G17 G94`, then a vertical `G0 Z<safe>` as the
  first move (`post.py:235-244`); numbers with 3 decimals by default, trailing zeros stripped and `-0` written as `0`
  (`_num`, `post.py:19-21`), or more on request (`to_gcode(..., precision=...)`, `post.py:221`; the V-inlay pair
  writes 5, `PRECISION` in `gcodile/inlay.py:72`); comments wrapped to `MAX_LINE` = 70 characters
  (`_short`, `post.py:24-33`; `gcodile/gcode.py:13`); the optional air frame, `FRAME_Z` = 3 mm above the stock and a
  `G4 P3` pause (`post.py:36-80`); the spindle either named in a comment to switch on by hand, or `M3 S<rpm>`,
  `G4 P3` and `M5` when the profile says `spindle_control = "gcode"` (`post.py:231, 239, 251, 281`); the closing
  `G0 X0 Y0` and `M2` (`post.py:281`).
- **Arcs** ([ADR 0005](0005-optional-arc-output.md)). `fit_arcs` writes G17 G2/G3 with I J centres, never R, within
  `ARC_TOL` = 0.002 mm (`post.py:83`; the fit's other limits `ARC_MAX_SWEEP`, `ARC_MIN_MOVES`, `ARC_MAX_R`,
  `ARC_RADIUS_MISMATCH` and `ARC_MIN_CHORD` follow at `:84-88`), only when the profile says `arcs = true` (`post.py:232-234`;
  `MillSpec.arcs`, `gcodile/model/types.py:38-40`). The parser linearises arcs to `CHORD_TOL` = 0.005 mm
  (`gcode.py:151`), and the checker refuses G2/G3 on a profile without `arcs = true` (`gcodile/check.py:113-115`).
- **The reader** (`gcodile/gcode.py`). It has two readings. The strict one, for files that must be checkable to the
  last word (the V-inlay pair, `gcodile/inlay_package.py:215`, `gcodile/inlay.py:411`), allows only
  `STRICT_G = (0, 1, 4, 17, 21, 90, 94)` and `STRICT_M = (2, 3, 5)` (`gcode.py:41-42`), the words X Y Z F S (P only
  with G4), G21 and G90 before the first move, and exactly one M2 at the end (`gcode.py:45-71`). So the strict
  reading refuses G2, G3, I and J today, whatever the profile says. The lenient one, for files from other software
  (`gcode.py:74-131`): strips `( )` and `;` comments and skips `%`; understands G0-G3, G20/G21, G90/G91 and records
  them in `Program.seen` for the checker (which refuses G20 and G91); passes G4, G17, G94, G54, G40, G49 and G80
  (`:110`); records any M-word (`:124-125`); ignores N and T; refuses R arcs and any other G-code as problems; and
  records an unknown letter as a note, not a problem (`:126-131`). Only N and T are dropped without a trace.

A machine is already data (CLAUDE.md, "keep the core machine-agnostic"; [ADR 0004](0004-data-ships-as-package-data.md)),
but a controller that differs from Grbl (another preamble, another dwell word, another spindle command) would today
be a code change in the module that [hard-to-change.md](../hard-to-change.md) entry 1 ranks most expensive. Phase 4
also ports the writer and the parser to Rust ([target/roadmap.md](../target/roadmap.md), R1), and two
implementations of the same dialect must not drift: machines in the field run what they produce (goal entry T7).

## Decision

**A dialect is a data file.** Each controller dialect is a TOML file shipped as package data,
`gcodile/data/dialects/<id>.toml`, with `schema = 1` and a `[provenance]` table as in
[ADR 0012](0012-profile-schema-and-provenance.md). It holds what tells one controller's G-code from another's and
nothing a generator decides:

- the words and codes of the strict reading (today's `STRICT_G`, `STRICT_M`, the word letters, P only with G4) and
  the extra G-words the lenient reading passes;
- the line limit (`MAX_LINE`), the comment delimiters and the number format;
- the preamble and postamble lines, the dwell word and its unit, and the spindle on/off commands;
- whether the dialect can express arcs at all (G17, I J centres; R is never written).

Schema 1, with the values of `grbl.toml` (which reproduces today's output byte for byte):

```toml
schema = 1
id = "grbl"
title = "Grbl 1.1 and compatible (grblHAL, FluidNC in Grbl mode)"

[format]
decimals = 3                  # default decimals of every number; integer, at least 1
max_line = 70                 # characters per line, comments included (today's MAX_LINE)
comment = "paren"             # "paren": (text), wrapped to max_line; or "semicolon": ; text

[program]
preamble = ["G21 G90 G17 G94"]  # after the header comments, before the first G0 Z<safe>
postamble = ["G0 X0 Y0"]        # before the spindle stop and the end word
end = "M2"

[dwell]
word = "G4 P{t}"              # {t} = the dwell in the unit below
unit = "s"                    # "s" or "ms"; the writer's dwells are seconds (FRAME_WAIT, spin-up 3 s)

[spindle]                     # only written when the profile says spindle_control = "gcode"
on = "M3 S{rpm}"
off = "M5"
spin_up_s = 3

[arcs]
expressible = true            # G2/G3 in G17 with I J centres; R is never written

[read.strict]                 # gcodile's own files that must be checkable to the last word
g = [0, 1, 4, 17, 21, 90, 94]
m = [2, 3, 5]
letters = "GMXYZFSP"          # P only with G4
[read.lenient]                # files from other software
pass_g = [4, 17, 94, 54, 40, 49, 80]
ignore_letters = "NT"

[provenance]                  # as in ADR 0012
```

The loader refuses a file that breaks a rule this ADR keeps in code (below), a `decimals` below 1 (today's `_num`
strips the trailing zeros of an integer at 0 decimals: `_num(10, 0)` gives `"1"`, `post.py:19-21`), a `preamble`
without G21 and G90, a `max_line` outside its range (below), a strict list with G2, G3, I or J, and an
`ignore_letters` with any of G M X Y Z I J K R F S P.

`max_line` drives the checker's `check.gcode.line_too_long` as well as the writer's comment wrapping, so it is a
safety limit like the tolerances: a dialect may lower it, never raise it above today's 70 (already well inside Grbl's
128-byte receive buffer). A controller with a larger buffer gains nothing from longer lines, since comments wrap and
moves fit; raising the cap needs an ADR. Its floor is the longest move line the writer can form under that dialect:
48 characters for `G1` at 5 decimals with four-digit coordinates (`G1 X-9999.99999 Y-9999.99999 Z-999.99999 F99999`),
64 for `G2` with I and J at 3 decimals when `expressible = true`. Both writers also refuse to write a move line
longer than `max_line` rather than let the checker find it.

**What the reader keeps in code.** What a word *means* for the checker stays in `gcodile-dialect`'s and
`gcode.py`'s code, not in the file: G0-G3, G20/G21 and G90/G91 are understood and recorded in `seen`; R arcs and any
G-code outside the dialect's lists are problems; an unknown letter is a note; `%` is skipped. A dialect file can only
narrow what passes, with its lists, or rename the words the writer uses.

**The strict reading stays arc-free.** G2, G3, I and J are not in any dialect's strict lists, and the loader refuses
them there. The strict reading is for files that must be judged move by move without linearising (the V-inlay pair),
and an arc there would fall back to `CHORD_TOL` = 0.005 mm. So the V-inlay pair is always written with arcs off:
today it passes the job's `arcs` (`inlay.py:582, 598`; `Job.arcs` defaults to `False`, `job.py:35`), and the R1 PR
passes `arcs=False` there explicitly. Arcs on a profile with `arcs = true` stay for the lenient reading, as today.

**Which dialect a machine uses.** A mill profile names its dialect in a new `MillSpec` field `dialect`, default
`"grbl"`, so every shipped profile and every local overlay in `private/settings/` keeps loading unchanged. It is not
`Machine.controller`: that general field names the hardware for every kind (`"grbl"` on the Shapeoko,
`shapeoko-3-xxl.toml:9`; `"ruida"` and `"unknown"` on the lasers, flagged VERIFY) and stays descriptive, while
several controllers share one dialect (grblHAL and FluidNC in Grbl mode write Grbl's words). `mill.dialect` is a
machine setting like `mill.arcs`, editable in Machine Settings (not in `settings.FIXED`, `gcodile/settings.py:38`);
a value that names no shipped dialect is refused when set and fails to load from a hand-edited overlay. The field is additive in `model.schema.json` with its
default, under [ADR 0010](0010-plain-data-model-and-finding-codes.md)'s rules and
[hard-to-change.md](../hard-to-change.md) entry 10.

**The decisions that stay in code or in the profile.** A dialect file cannot loosen a safety property:

- The tolerances are constants in code, not dialect fields: `ARC_TOL` = 0.002 mm on the writer side, `CHORD_TOL`
  = 0.005 mm on the reader side. Changing either needs an ADR, as [ADR 0005](0005-optional-arc-output.md) and
  [ADR 0016](0016-geometry-backend-and-tolerance-policy.md) say. The fit's other limits (`ARC_MAX_SWEEP`,
  `ARC_MIN_MOVES`, `ARC_MAX_R`, `ARC_RADIUS_MISMATCH`, `ARC_MIN_CHORD`, `post.py:84-88`) are code in both writers
  too, with the same values; `ARC_RADIUS_MISMATCH` = 0.002 mm already sits below the strictest controller limit known
  (Grbl refuses more than 0.005 mm), so no dialect needs a looser one.
- Arc output needs both: the dialect can express arcs, **and** the machine profile says `arcs = true`. The writer
  refuses otherwise, and the checker keeps refusing G2/G3 on a profile without `arcs = true`.
- Whether spindle commands are written at all stays the profile's `spindle_control` (`"manual"` or `"gcode"`); the
  dialect only says which words they are. With `"manual"` no spindle word is written, as today.
- The decimal precision is chosen per call by the operation that needs it (3 by default from the dialect, 5 for the
  V-inlay pair). A dialect sets the default, never a maximum below what a caller asks; both writers refuse a precision below 1.
- The air frame stays an option of the job (`Job.air_frame`), with `FRAME_Z` and `FRAME_WAIT` (seconds) in the
  writer; the dialect supplies only its words and converts the dwell to its unit (`G4 P3` on Grbl, `G4 P3000` on a
  dialect with `unit = "ms"`).
- ASCII only, `G21`/`G90`, and a vertical `G0 Z<safe>` as the first move hold for every dialect (CLAUDE.md); a
  dialect file that would break them fails to load.

**Two crates, one file.** `gcodile-dialect` holds the dialect types, reads a dialect from TOML text handed to it
(it opens no files), and holds the parser with its strict and lenient readings and allow-lists. It writes nothing.
`gcodile-post` turns toolpaths plus `PostContext` plus a dialect into G-code text, including the arc fit. The
verifier depends on `gcodile-dialect` and never on `gcodile-post`
([ADR 0015](0015-verifier-independence-across-two-languages.md)).

**Python reads the same file, in the R1 PR.** `gcodile/post.py`, `gcodile/gcode.py` and `gcodile/check.py` read
`grbl.toml` in the PR that adds it, with no change to any written byte or any finding code, so both languages share
one source of truth and the Python versions stay the reference. That PR (part of R1 in
[target/roadmap.md](../target/roadmap.md), about 1 pd, **ESTIMATE**):

- adds `gcodile/dialect.py` (load and validate a dialect, cached per id);
- gives `post.to_gcode` the machine's dialect for the preamble, postamble, dwell, spindle words, comments and
  default decimals;
- gives `gcode.parse(text, strict=False, dialect=None)` a dialect argument, `None` meaning `grbl`, so every caller
  and test keeps working; `STRICT_G`, `STRICT_M` and `MAX_LINE` stay as module names that read the `grbl` file;
- makes `check.check` take the line limit from the profile's dialect instead of importing `MAX_LINE`
  (`check.py:12`), and word the message with the dialect's title instead of "GRBL's 128-byte receive buffer"
  (`check.py:116-120`); the code `check.gcode.line_too_long` stays;
- adds `mill.dialect` to `MillSpec`, `model.schema.json` and the settings labels, and makes `settings.change` refuse
  (`SettingsError`, nothing written) a `mill.dialect` that names no shipped dialect. Today `settings.change` skips
  the whole-entry validation for the machine scope (`gcodile/settings.py:347`), so without this check an unknown id
  would land in `private/settings/` and fail only at the next load.

**The golden gate (goal entry T7).** Every dialect file has a golden `.nc` per golden case, recorded from the Python
writer, at 3 and at 5 decimals. For `grbl` the start of that set is the frozen corpus already on `main`
(`tests/golden/`, `e007273`): in the six milling cases, `expected*.nc.gz` posted at 3 decimals from the recorded
`toolpaths.json.gz` (`expected.nc.gz` and, where the case has arcs, `expected_arcs.nc.gz` for one tool;
`expected_01_<tool>.nc.gz`, `expected_02_<tool>.nc.gz` for the two-tool cases `b2-vcarve-clear`,
`pocket-and-trace` and `star-clear`), and the four `expected_*.nc.gz` of
`notch-inlay-nc` at 5 decimals, which `tests/test_goldens.py` already requires byte-identical from the Python post.
R1 adds the missing precision per case and the files of every further dialect over the same cases, through
`scripts/record_goldens.py`.

- **Arcs off: byte-identical.** The Rust writer gives the same bytes as the golden on every case and every platform
  in CI. Everything that decides a byte there is rounding and comparing given numbers, so it is exactly reproducible.
- **Arcs on: the same path within a fixed bound, and the same verdict.** `fit_arcs` (`post.py:105-188`) decides arc runs by
  comparisons such as `radial + bulge > ARC_TOL` over `hypot`, `atan2` and `sqrt`, and a one-ULP difference between
  numpy's and Rust's math libraries at a boundary can move one run boundary and every arc after it. Byte identity
  would then test the platform's `libm`, not the writer. So with arcs on, two checks replace byte identity:
  - *Path.* Each writer's file is compared with the case's **arcs-off golden** (the same toolpath, written as lines),
    never with the other writer's file: two valid fits can lie on opposite sides of the toolpath, up to twice the
    fit's tolerance apart. The arcs-on file and the golden are parsed by the same reader with a fine linearisation
    (`gcode._arc(..., tol=0.0001)`, so the chord sag stays far below the bound), and every cutting point of the
    arcs-on file lies within **`ARC_TOL` + 10^-precision** of the arcs-off path (0.003 mm at 3 decimals; the second
    term covers the rounding of the arc's end point and of I and J). The test fixes this bound in code; loosening it
    needs an ADR, as for the tolerances themselves ([ADR 0016](0016-geometry-backend-and-tolerance-policy.md)).
  - *Verdict.* The Python checker, with its default `CHORD_TOL` parse, gives the same findings on both writers'
    files (ADR 0015's parity).

  Byte identity with arcs on is still compared on the CI reference platform (Linux x86_64) and reported, not gated.
- A change to a dialect file that changes any byte re-records its goldens in a PR that says why.

**Number formatting is part of the contract.** Both writers round the exact binary value correctly, with ties to
even as Python's `format` does, strip trailing zeros and write `-0` as `0`; a test covers exact binary ties (for
example 0.0625 at 3 decimals). The caller's `precision` applies to X, Y, Z, I and J only; F, the safe Z, the air
frame and the header dimensions always use the dialect's `decimals` (today 3 everywhere, `post.py:63, 67-77, 216,
237-243, 278`), and the spindle speed is written as the integer rpm. An axis is written again only when its
unrounded value moved more than half a unit of the last decimal (`0.5 * 10**-precision`, `post.py:211, 252, 272`);
the Rust writer compares the same unrounded values.

## Alternatives considered

- **A post per controller as code (Python module or Rust function).** It is what exists today. Every new controller
  touches hard-to-change entry 1 in two languages, and the two copies drift.
- **Scriptable posts** (FreeCAD's Python posts, Fusion's JavaScript `.cps`, a template language). Arbitrary code in a
  post cannot run in a WebAssembly-clean core, cannot be reviewed as data, and could write G-code the checker's
  reading never saw.
- **One reading for both gcodile's files and other software's.** A strict-only reader refuses Estlcam's and
  FreeCAD's files; a lenient-only reader drops the guarantee the V-inlay pair relies on.
- **Tolerances and precision limits in the dialect file.** Convenient for a controller with another `$12`, but it
  would let a data edit loosen what the checker accepts, which [ADR 0001](0001-checker-independent-of-generators.md)
  forbids for generator constants.
- **Byte-identical goldens with arcs on too.** The strongest gate, but it would hinge on one-ULP differences between
  numpy's and Rust's `hypot` and `atan2` at the fit's comparisons, which are not the writer's behaviour; each
  writer's path within `ARC_TOL` + 10^-precision of the arcs-off golden, plus the same verdict, tests what the
  machine does.
- **The dialect in `Machine.controller`.** No new field, but `controller` names hardware for every kind and is
  flagged VERIFY on two lasers; one controller family can run several dialects and several controllers one dialect.
- **Python keeps its constants and a parity test against `grbl.toml`.** No Python change in R1, but two sources of
  truth that a test only compares; a second dialect would then need the Python post rewritten anyway.

## Consequences

- Easier: a new controller is a TOML file and its goldens, not a code change; the Python and Rust writers are held to
  one file and one golden set; adapters and hosts can list dialects as data.
- Harder: dialect files become a contract that machines in the field depend on (goal entry T7); the number format
  must match across two languages to the last digit; a dialect edit that changes bytes needs a reviewed golden
  update; R1 also touches `post.py`, `gcode.py` and `check.py`.
- Sections, diagrams and layer rules that change with it, when phase 4 R1 lands: [contracts.md](../contracts.md)
  (the G-code dialect and the profile field `dialect`), [hard-to-change.md](../hard-to-change.md) entry 1, entry 10
  (`model.schema.json` gains `mill.dialect`) and the new entry T7, [05-building-blocks.md](../05-building-blocks.md),
  [07-deployment.md](../07-deployment.md) (new package data). Nothing changes before then. Extends [ADR 0004](0004-data-ships-as-package-data.md) and
  [ADR 0005](0005-optional-arc-output.md).
