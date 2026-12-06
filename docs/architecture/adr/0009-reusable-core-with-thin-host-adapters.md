# 0009. One reusable core behind one versioned host protocol, thin host adapters, Rust growing behind that boundary

- Status: Accepted
- Date: 2026-12-06

## Context

gcodile should reach more host applications than Inkscape: FreeCAD, SolidCraft, a browser or CNCjs page, and later
Blender, Rayforge, MeerK40t and file pipelines. Each host should reuse the same core, so that the files and the
independent check are the same everywhere.

Today:
- The core is the Python package `gcodile/`. Its geometry is GEOS (shapely), Boost (pyvoronoi) and numpy, so it cannot
  build for WebAssembly. A SolidCraft plugin can only be a WebAssembly component, and a browser page only WebAssembly
  or JavaScript.
- The one host adapter, the Inkscape extension, talks to the engine over a versioned JSON file contract
  ([ADR 0002](0002-inkscape-runs-the-engine-as-a-process.md), [ADR 0006](0006-job-json-v2-handshake-and-progress.md),
  [ADR 0008](0008-settings-command-for-the-inkscape-settings-window.md)). It also repeats engine rules: the output
  names (`inkscape/gcodile_common.py:399-410`) and the machine and cutter ids (`inkscape/gcodile_make.inx:8-16`).
  A second adapter built the same way would copy them again.
- Speed does not call for a rewrite. Algorithm fixes took B2-clear from 57 s (review of 2026-11-22) to 13.6 s
  (`bench/baseline.json` at `14f4e6a`) with no native code. A Rust spike was 9-13x slower than GEOS on pocket offsets
  and 3.3x faster on buffers plus union. The largest Python stages left are the checker's engagement check (6.6 s
  of B7's 10.5 s) and the inlay pair check (19.0 s of B3's 34.5 s); the medial walk is about 1.1 s of a B2 build.
- `job.py` projects are Python, and the project format is [hard-to-change](../hard-to-change.md) entry 2.

The goal and its evidence are in [target/](../target/README.md).

## Decision

**One reusable core.** The model, geometry, operations, posts and the verifier form one core that does not know which
host calls it. What crosses a boundary is plain data with a schema. Machines, tools and controller dialects are data.

**One versioned host protocol.** Every host reaches the core through gcodile protocol v3
([target/protocol-v3.md](../target/protocol-v3.md)): JSON, versioned by integers, additive within a version, a
superset of today's `job.json` v2 and handshake, so the installed Inkscape extension keeps working. It runs over
stdio for hosts that can start a process, and in-process (WebAssembly component, WebAssembly with JS, PyO3) for hosts
that cannot or that are Python. Its details get their own ADR when it is built.

**Adapters hold no CAM logic.** An adapter collects geometry and intent in mm with the host's object ids, calls the
engine, shows progress, findings and files. It copies no engine rule and hard-codes no library
([target/adapters.md](../target/adapters.md)).

**Rust grows behind that boundary, kernel by kernel.** A Rust kernel replaces a Python one for an operation kind only
when it passes the gates in [target/geometry-and-tolerances.md](../target/geometry-and-tolerances.md) against the
Python version as the oracle. The Python checker stays the independent reference
([ADR 0001](0001-checker-independent-of-generators.md)). A Python kernel is removed only by its own ADR.

**`job.py` is not a priority front end (OD2); the PyO3 binding is kept for now as the Python engine bridge and test
oracle (OD8).** The build makes no promise that the `job.py` Python API stays stable. Today's Python engine (and so
the Inkscape extension), the workflow, the app and the CLI stay Python and call the Rust kernels through an optional
PyO3 binding with a Python fallback, so the Rust kernels reach the Python engine from phase 4 and the existing Python
tests can check them directly. The owner may revisit dropping the PyO3 binding for a JSON-protocol-only core later
(OD8, [target/README.md](../target/README.md#open-decisions)).

This ADR sets the frame only. The model package, the protocol, posts as data, the Rust workspace, the geometry and
tolerance policy, the plugin model, the licence and the SolidCraft component each get their own ADR in their phase
([target/roadmap.md](../target/roadmap.md)). The open owner decisions the plan proceeds on are listed in
[target/README.md](../target/README.md#open-decisions); this ADR decides none of them.

## Alternatives considered

- **Stay as today: Python core, one adapter per host built like the Inkscape one.** Each new host copies output names
  and library ids, and WebAssembly hosts stay out of reach.
- **A big-bang Rust rewrite.** ESTIMATE 130-200 pd for one developer, with no deliverable until the end. It loses
  the Python engine bridge and the Python tests as direct oracle, and the speed it promises is mostly already won by
  algorithm fixes.
- **Make FreeCAD CAM (or another CAM) the core.** It ties every host to one CAD application and cannot run in a
  browser or a SolidCraft plugin. FreeCAD stays a host whose files gcodile checks; whether gcodile stays the engine
  is an open owner decision, planned on "yes".
- **A C ABI or dynamic plugins for operations.** Another stable binary surface, and no host or user needs one.
- **Each host links the Python package directly.** Inkscape and FreeCAD cannot install private wheels into their
  Python, and WebAssembly hosts have no Python.

## Consequences

- Easier: a new host is an adapter that speaks one documented protocol; a new machine or dialect stays a data file;
  Rust can start on one kernel without a rewrite, and the owner can stop after any phase.
- Harder: the protocol becomes a public contract once third-party adapters ship; while Rust grows, two
  implementations of the same kernels must agree, and every new safety rule lands in both checkers.
- Sections, diagrams and layer rules that change with it: none of the current-state sections change now. The goal is
  described in [target/](../target/README.md). As each phase lands, its ADR updates [03-context.md](../03-context.md),
  [05-building-blocks.md](../05-building-blocks.md), [07-deployment.md](../07-deployment.md),
  [hard-to-change.md](../hard-to-change.md) (the goal entries T1-T7 in [target/roadmap.md](../target/roadmap.md)) and
  the import-linter contracts in `pyproject.toml`.
