# 0003. Native code only through maintained wheels; optional native features degrade with a message

- Status: Proposed
- Date: 2026-11-30

## Context

gcodile is Python, and its projects are Python (`job.py`). The heavy work already runs in native code reached
through mature bindings: GEOS through shapely, numpy, matplotlib's Agg renderer, Pillow, and Boost.Polygon's
Voronoi diagram through pyvoronoi, which only `gcodile/medial.py` imports, on first use.

The planned audience includes beginners who install the Inkscape extension without a terminal or a compiler
(quality goal Q2). A native dependency without a wheel for their platform makes pip build it from source, which
fails without a C++ toolchain. pyvoronoi 1.2.8 has no wheels for Intel macOS, Windows on ARM or older glibc, and
it is a required dependency today, so the whole install fails there (R2, [07-deployment.md](../07-deployment.md)).

Measurements so far show that most of the time goes into algorithmic or duplicated work rather than into Python
itself ([06-runtime.md](../06-runtime.md)), so a native kernel of gcodile's own is not needed now.

## Decision

- gcodile depends on native code only through packages that publish maintained binary wheels for the supported
  platforms and Python versions. gcodile itself ships no C, C++ or Rust code that the user would have to compile.
- A native dependency that only some features need is imported lazily, inside the module that needs it, as
  `gcodile/medial.py` does with pyvoronoi.
- Where such a dependency is missing, the feature that needs it fails with a plain message that names the
  feature and the platform; the rest of gcodile keeps working.
- A native kernel of gcodile's own, should one become necessary, follows the same rule: built as wheels for every
  supported platform in CI, optional, and with the Python implementation kept as the fallback and as the
  reference it is tested against.

## Alternatives considered

- **Build from source on install.** Works for developers, fails for the beginners Q2 is about.
- **Vendor and build every native library ourselves.** Full control over the platform matrix, at the cost of a
  build matrix to maintain; acceptable for a single missing wheel (for example pyvoronoi on Intel macOS) if the
  owner decides so under R2.
- **Rewrite the engine in a compiled language.** Gives one binary per platform, but loses Python projects
  (`job.py`), which [hard-to-change.md](../hard-to-change.md) entry 2 rests on, and would not remove most of the
  measured time.

## Consequences

- Easier: installs from wheels on every platform that the dependencies cover; contributors read and change only
  Python.
- Harder: a library without wheels for a supported platform cannot be added at a seam without its own ADR; making
  pyvoronoi optional so V-carve degrades instead of the install failing is follow-up work (R2).
- Changes: [07-deployment.md](../07-deployment.md) platform matrix, [hard-to-change.md](../hard-to-change.md)
  entry 5, risk R2; a native dependency is an ADR trigger ([adr/README.md](README.md)).
