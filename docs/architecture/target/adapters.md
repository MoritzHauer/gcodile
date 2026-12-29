# Plugins, extensions and host adapters

How third parties extend gcodile, and how each host application reaches the core. Every adapter speaks
[protocol v3](protocol-v3.md). Nothing here exists yet except the Inkscape extension.

## The plugin and extension model

Kept simple on purpose. No open CAM project looked at for this plan uses dynamic or WebAssembly plugins for its
operations.

| A third party wants to add | How | Touches the core? | Works on |
|---|---|---|---|
| A machine | `machines/<id>.toml` in the user's data folder, or a PR | no | every engine |
| A cutter, V-bit or material | the tool and material libraries, with provenance fields | no | every engine |
| A controller dialect (post) | `gcodile/data/dialects/<id>.toml` ([ADR 0013](../adr/0013-posts-as-data.md)): preamble and postamble lines, number format, line limit, comments, dwell, arcs, spindle, allowed G and M words | no | every engine; the checker reads the same file |
| A project template | a `project.json` (or a `job.py`, though `job.py` is not a priority front end under OD2) | no | Python |
| A host | an adapter in any language that speaks protocol v3 | no | depends on the transport |
| An operation, as an experiment | a Python class registered through the `gcodile.ops` entry point, with its parameter schema | no | the Python engine only; `capabilities.ops` lists it only where it runs |
| An operation, for every host | a PR to `gcodile-ops` (Rust) plus its Python twin or a reference test | yes, reviewed | every engine |
| A checker rule | a PR to both checkers, with one finding code | yes, reviewed | every engine |

What there is not:
- no dynamic libraries;
- no WebAssembly plugins of gcodile's own;
- no scripting language in posts: templates are field substitution only (`{t}` in the dwell word, `{rpm}` in the
  spindle command, [ADR 0013](../adr/0013-posts-as-data.md)). A dialect
  that needs logic is a new ADR, not a template feature.

Each of these would be a stable ABI to keep, and none has a user who needs it. gcodile is *itself* a plugin in
SolidCraft, which is the one WebAssembly boundary that matters.

An operation is a strategy: `plan(job, op, library) -> Plan`, model data in and model data out, where a plan holds
the toolpaths in cutting order (one per cutter), the notes and the findings. Today there are two contracts:
`generate(job) -> Toolpath` for a single-cutter operation (`Profile` in `gcodile/ops.py`, docstring at lines 1-6),
and `plan(job)` for one with several cutters, such as a V-carving with clearing end mills, whose `generate` refuses
(`gcodile/vcarve.py:489`). The build already prefers `plan` where it exists (`job.toolpaths_of`,
`gcodile/job.py:81-96`). In the target a single-cutter operation returns a plan with one toolpath, and the contract
moves from classes to a registry keyed by operation kind. The registry describes itself, and that description is
`capabilities.ops` in `engine.hello`. In Rust an operation is a module in `gcodile-ops` behind a trait, compiled in.

The plugin model gets its own ADR in phase 2 (planned ADR 0017), posts as data in phase 4 ([ADR 0013](../adr/0013-posts-as-data.md), Accepted).

## The shared adapter contract

Every adapter does exactly these steps. Anything else belongs in the core.

1. Ask the engine for `engine.hello` and `library.list`. Hide what the engine cannot do.
2. Collect 2D geometry in mm, in gcodile's frame (X0 Y0 front-left, Y up, Z0 stock top), with the host's object ids.
3. Collect the intent per object (cut out, pocket, V-carve, …) using the engine's parameter schema.
4. Write the lowest job version that holds it. Call `job.package` or `job.plan`.
5. Show progress and offer cancel.
6. Show the findings on the host's objects. Open or place the files the result names.

A small **host kit** helps adapter authors: one stdlib-only Python file (`gcodile_host.py`: find the engine, hello,
call, progress, cancel, findings to object ids) and one JS module for the WebAssembly builds. Engine discovery stays
as ADR 0002 has it: `$GCODILE`, then `gcodile.conf`, then `PATH`. The kit is vendored into each adapter, because
Inkscape and FreeCAD cannot install a private wheel into their Python.

The kit is where cross-platform process handling lives, once, instead of in each adapter. Today's Inkscape code is
POSIX-only: the progress window reads the engine's pipes with `select` and ends it with `os.killpg` in a new session
(`inkscape/gcodile_progress.py`), and the Settings window finds its open instance through `SIGUSR1`, `pass_fds` and
`select` on a pipe (`inkscape/gcodile_settings.py`). On Windows `select` works on sockets only, and ending the engine
alone leaves its worker processes running. The kit therefore:
- reads the engine's output on reader threads (or through `QProcess` in Qt hosts), never `select` on pipes;
- starts the engine in a Windows Job Object that ends its children with it, and relies on the engine's stdin-EOF
  watchdog everywhere ([protocol-v3.md](protocol-v3.md#progress-and-cancel));
- cancels cooperatively first (`$/cancel`, or closing stdin in one-shot mode) and ends the process only after a
  grace period;
- keeps one window per kind with a cross-platform single-instance lock (a lock file and a local socket), not a
  signal.

Phase 2's exit gate planned the kit's tests on Linux, Windows and macOS; for now they run on Linux only (owner's
decision, 2026-12-20, D31 in [11-risks-and-debt.md](../11-risks-and-debt.md)).

*Built in phase 2:* the kit is `hostkit/gcodile_host.py` at the repo root (not in the wheel; add-ons copy it), Python
3.8 syntax and the standard library only, kept from importing gcodile by the import-linter contract `hostkit`.
Its API: `find_engine(path, python, conf)` (the path the add-on passes, `$GCODILE`, `gcodile.conf` next to the kit,
`PATH`, then `python -m gcodile`); `Engine.hello(client)` with version negotiation (`Incompatible` names what to
update); `Engine.call(method, params, out_dir, on_progress, cancel, timeout)` over one-shot `engine call` (params in
a temporary file, so closing stdin cancels), which returns the result or raises `Refused` (carrying the result),
`BadRequest`, `EngineFault` (`trace_id`, `log`), `Cancelled` or `Ended`; `Session` over `engine serve` (request ids,
a reader thread, `$/progress` per request, `cancel(id)`, EOF on `close()`, `shutdown()`); a `Cancel` flag whose
`cancel()` is cooperative and is followed by a forced end after the grace period (5 s), and whose `kill()` ends at
once. Forced end: the process group (POSIX, a new session) or a kill-on-close Job Object (Windows, through `ctypes`).
After `Ended`, or an `EngineFault`, in `job.package`/`pair.package` the kit calls `job.clear`/`pair.clear` on the
same `out_dir`. The single-instance lock is not in it yet. Guide for add-on authors: [docs/hostkit.md](../../hostkit.md).
Its tests (`tests/test_hostkit.py`) run on Linux; Windows and macOS need a CI matrix.

### Review checklist for an adapter

An adapter PR passes review only when every answer is "yes":

| # | Check |
|---|---|
| 1 | It holds no CAM logic: no offsets, depths, feeds, tab placement or ordering of its own. |
| 2 | It copies no engine rule: no output file names, no finding texts, no unit or zero-point conversion beyond the host's own units to mm. |
| 3 | It hard-codes no library: machines, cutters, V-bits and materials come from `library.list`. A static fallback entry is allowed where the host needs one at start-up, and is named as such. |
| 4 | It asks `engine.hello` first and hides what the engine does not list. |
| 5 | It writes the lowest job version that holds its content. |
| 6 | It reports findings on the host's objects by `shape_id`, and reads file names from `artefacts`. |
| 7 | It offers cancel. After a cancel or a forced end it calls `job.clear` and reports that nothing was made ([protocol-v3.md](protocol-v3.md#output-on-refusal-cancel-and-crash)). |
| 8 | It has a headless round-trip test: host geometry in, engine call, files and findings out. |
| 9 | It does not import gcodile (it is a separate process or an in-process binding, never a copy). |

## Inkscape (exists; migrated in phase 3)

**Today:** the extension in `inkscape/` (10 modules, about 2,550 lines) writes `job.json` v1 or v2, runs the engine
one-shot over stdio, asks the handshake, shows progress lines in a window with Cancel, and has the Settings window
(ADR 0008). Its debts against the contract above:
- it repeats the engine's output names (`inkscape/gcodile_common.py:399-410` repeats `package.outputs` and
  `PER_CUTTER`);
- it hard-codes the machine and cutter ids in the `.inx` files (`inkscape/gcodile_make.inx:8-16`,
  `inkscape/gcodile_inlay.inx:15-39`);
- it groups regions itself.

**Target:**
- Write job v3 only when the job needs it. Read `artefacts` instead of computing file names, and delete the copied
  `outputs` and `PER_CUTTER`.
- Send curves as segments with ids. Region grouping moves into the core, so its rule holds for every host.
- Show findings in the report window with each object's label and SVG id. An extension cannot change Inkscape's
  live selection: it returns a changed document, not a selection.
- The `.inx` option lists cannot be dynamic: Inkscape reads them at start-up. The machine, cutter and material choices
  move out of the `.inx` files into the GTK windows, which are already separate processes
  (`inkscape/gcodile_machining.py`) and offer the library from `library.list`. The `.inx` files keep only what does
  not depend on the library.
- The GTK windows are the fragile part. They use GTK 3 through `gi` (`inkscape/gcodile_set.py:18-19` says so in its
  message), which Inkscape ships on Linux; its Windows and macOS bundles have had `gi` loading problems, and
  Inkscape's move to GTK 4 will break `gi.require_version("Gtk", "3.0")` in all four windows
  (`gcodile_progress.py`, `gcodile_machining.py`, `gcodile_window.py`, `gcodile_settings_window.py`). Phase 3
  tests the windows on the Windows and macOS builds and keeps the window code behind one small module, so a GTK 4
  port touches one place.

**Transport:** stdio one-shot. **Compatibility:** the unchanged current extension must keep working against the v3
engine (phase 2's exit gate). **ESTIMATE** 5-8 pd.

## FreeCAD (new; phase 3, in three slices)

FreeCAD has a full CAM workbench. gcodile should not compete with it on general CAM. gcodile adds the independent
checker, V-carve and inlay, verified hobby-machine profiles and setup sheets. This rests on open decision OD4
([README.md](README.md#open-decisions)): gcodile stays the engine and FreeCAD is a host.

| Slice | What | Transport | ESTIMATE |
|---|---|---|---:|
| F1 | **Check a CAM-posted file.** A toolbar command takes the selected CAM job's posted `.nc`, its stock and its tool, calls `gcode.check`, and shows the findings, the minutes and a removal picture. No geometry export. | one-shot, through `QProcess` so the GUI stays responsive | 5-8 pd |
| F2 | **gcodile operations on sketches and faces.** A planar sketch or a face outline goes into job v3, with the feature as `shape_id`. V-carve and inlay are the reason; cut out and pocket come with them. | one-shot | 8-12 pd |
| F3 | **Live preview.** Session mode: `job.plan` on every sketch change, cancel on the next change; the toolpath preview drawn as an overlay in the 3D view. | session | 5-8 pd |

- **FreeCAD today:** FreeCAD 26.3 (released 2026-12-03) is the first release on a calendar version scheme and
  follows 1.1. Its CAM workbench gained 3+2 indexed machining, a machine library and editor with machine-based post
  processing, Planar and Rotary Surface operations, a feeds and speeds helper and the simulator as a window. Addons
  can use the toponaming API, which F2's `shape_id` for faces needs.
- **Packaging:** an addon in FreeCAD's Addon Manager, pure Python, with the host kit vendored. An addon may only ask
  for Python packages on FreeCAD's allow-list, and gcodile is not on it. How the engine reaches the user (a separate
  install, or a verified first-run download by the addon) is open decision OD7
  ([README.md](README.md#open-decisions)).
- **Why F1 first:** what FreeCAD has that gcodile lacks is adaptive clearing, helix, drilling, dogbones, and lead-in
  and lead-out. Only adaptive clearing is expensive to build. With F1 a FreeCAD user gets FreeCAD's adaptive
  clearing *and* gcodile's independent check, and neither project depends on the other.
- **Licence:** FreeCAD is LGPL-2.1, so the addon may carry any licence; it carries gcodile's MIT (ADR 0018).
- **Exit gate:** F1 checks a file posted by FreeCAD CAM on the Shapeoko profile.

## SolidCraft (new; external in phase 3, in-app in phase 5b)

Confirmed under OD3 ([README.md](README.md#open-decisions)): SolidCraft is `tangency-labs/solidcraft`, a parametric
3D CAD in pure Rust under MIT OR Apache-2.0 (desktop, browser, headless CLI and an MCP server; v0.56.0 when this was
written). It ships no CAM, its
maintainer closed the in-tree CAM pull requests, and a draft RFC proposes CAM as a separate plugin workbench. gcodile
should offer what that workbench will not have first: V-carve and inlay, the independent checker and setup sheets.
It should not offer general 2.5D CAM.

**External route (phase 3, ESTIMATE 5-10 pd).** A small `gcodile-solidcraft` tool in Python:
1. It starts SolidCraft's CLI as an MCP server through SolidCraft's Python client (`pip install solidcraft`). The
   client carries no binary: without a `solidcraft-cli` of its version, it downloads one from SolidCraft's GitHub
   release on first use (about 100 MB, about 200 MB on macOS), checked against the release's checksums.
   `SOLIDCRAFT_CLI` points it at an installed one, and `SOLIDCRAFT_NO_DOWNLOAD=1` turns the download off. That
   outward download is the user's to allow; the tool says so before it runs, under the same answer as OD7.
2. It reads a 2D profile of the design: a sketch, a planar face or a sheet's flat pattern (see the commands below).
3. It turns the profile into job v3, with SolidCraft feature ids as `shape_id`.
4. It calls the engine in session mode and writes the files next to the design.

This route depends on nothing unstable: SolidCraft's plugin ABI is 0.x, and a minor version may break the one before
it. Phase 3 starts by reading the exact output schemas of these commands, which were not read for this plan.

**In-app route (phase 5b; host-agnostic milling core in phase 5a).** The Rust core compiled as a component of
SolidCraft's `command-plugin` world (`craft:plugin`):
- SolidCraft calls `entry.execute(entry, params)` with the menu entry's name and its parameters as JSON;
- `commands.run` reads geometry. The source is a sketch, a planar face or a sheet-metal flat pattern:
  - `document.inspect` gives the sketches with their curves and profiles (within the 1 MiB result cap);
  - `model.edges` and `model.faces` give a body's faces and edges, from which a planar face's outline comes;
  - `sheet.flat_pattern` (`summary: true`) gives a flat pattern's outline as lines, arcs and circles;
  - `sketch.export_dxf` and `sketch.export_svg` write a sketch to a file, which needs a write-folder grant;
- `files.write-file(grant, path, data)` writes the `.nc` into a folder the user grants. Writing several files is
  not atomic in SolidCraft, so the component writes the setup sheet last and names every file in its result;
- `control.progress` and `control.cancelled` for progress and cancel;
- the run's changes to the design as one undo step;
- settings in `user-storage` (per user, outside designs: at most 128 keys and 64 KiB), and per-design data such as
  the chosen cutters in the design's plugin `storage` (`storage@0.1`);
- one `.wasm` file for every system, and later the browser.

It runs inside SolidCraft's plugin limits. The defaults, and the ceilings a user can raise them to:

| Limit | Default | User ceiling |
|---|---|---|
| fuel (metered WebAssembly operations) | 10,000,000 | 100,000,000,000 |
| memory | 64 MiB | 128 MiB |
| compute time per call | 5 s | 30 s for commands |
| host calls | 256 | set by the user |
| params, one host result, the final result | 1 MiB each | - |
| component input | 16 MiB | - |

The defaults do not fit a V-carve. B2-clear's whole build takes 13.6 s in the Python engine (`bench/baseline.json`),
nearly three times the 5 s deadline; whole-job times in Rust are not measured yet. The default fuel is the tighter
limit: 10,000,000 metered operations, where SolidCraft's runtime documentation notes that a substantial compiled CAD
routine can use billions. So the component's manifest asks for raised limits, and V-carve's fuel, peak memory and time must be measured on the
bench cases built for WebAssembly before release. Results stay under 1 MiB because previews travel as files
([protocol-v3.md](protocol-v3.md#previews-as-data)).

**Measured envelope (phase 5a and 5b, 2026-12-21, ESTIMATE for other hosts).** The zero-WASI component's whole-job `build`
(no fuel or memory cap, Wasmtime 51.0.1, Intel Core i5-6200U; every answer held to its golden; table and method in
[07-deployment.md](../07-deployment.md#whole-jobs-in-the-component-phase-5a)):

| Case | Checker on: fuel / peak memory / time | Checker off (`check: false`) |
|---|---|---|
| B1 `heart-profile` | 143.2 M / 2.9 MiB / 0.02 s | 116.3 M / 2.2 MiB / 0.02 s |
| `star-clear` | 40.3 G / 97.9 MiB / 4.6 s | 39.2 G / 88.1 MiB / 4.4 s |
| B2-plain | **15.3 G** / 24.5 MiB / 2.2 s | 7.4 G / 24.5 MiB / 1.0 s |
| B2-clear | **85.6 G** / 52.4 MiB / 10.2 s | 78.5 G / 47.8 MiB / 9.0 s |

(Before the cheaper generators of phase 5b: B1 148.5 M / 121.0 M, `star-clear` 45.3 G / 43.0 G, B2-plain 32.3 G /
11.3 G and B2-clear **111.8 G** / 95.6 G, 13.9 s / 11.6 s.)

Memory fits the 128 MiB ceiling everywhere, so a manifest that asks for 128 MiB covers every measured case. Fuel
does not fit the 10 M default: no case, not even B1, does. With the checker made cheaper (2026-12-21, the engagement
prunes pairs that cannot lower a cell and evaluates the rest with the move's constants hoisted, every finding
identical; was 115.1 G and 228.0 G with the checker on) and then the generators and the `hypot` of `wasm32` made
cheaper (phase 5b, 2026-12-21, every G-code byte and finding identical, [07-deployment.md](../07-deployment.md#whole-jobs-in-the-component-phase-5a)),
**every case is within the 100 G ceiling with the checker on, B2-plain at 15.3 G and B2-clear at 85.6 G (14 % under
it)**; both are within the 30 s command ceiling on this CPU (2.2 s and 10.2 s). With `check: false` B2-clear is 78.5 G.
The checker is 7.9 G of B2-plain and 7.0 G of B2-clear; as its own call it costs 8.7 G / 1.4 s on B2-plain's file and
7.8 G / 1.2 s on B2-clear's V-bit file with the end mill's file as `before` (was 104.6 G / 14.9 s and 133.3 G). The jobs
of the sizes above take a raised manifest request in any case.

**Decided (owner, 2026-12-21): two calls for a job over the ceiling; cheaper generators in phase 5b. Result of 5b's
cheaper generators (2026-12-21): B2-clear fits in one call.** B2-clear with the checker on was 11.8 % over the fuel
ceiling, because its generators took 95.6 G; the in-app route was to run such a job as `build` with `check: false` and
then the independent checker as its own call. The generators are now 78.5 G and the whole job 85.6 G, so the in-app
route runs B2-clear and everything smaller (B2-plain 15.3 G) as one `build` call with the checker on. The headroom is
14 %, short of the 80 G (20 %) aimed for, and it is measured with Wasmtime 51's default metering (one unit per
operator) on this build of the component; a job larger than B2-clear (more text or a deeper
floor, whose generators grow with the V-carving's area and moves) can still pass the ceiling, and for those the
two-call route stays the fallback: `build` with `check: false`, then `check` as its own call (7.8 G for B2-clear's
V-bit file, 8.7 G for B2-plain's), each within the ceiling. The manifest asks for 128 MiB of memory and the 100 G fuel
ceiling.

**Entry gate for the in-app route (phase 5b):**
- in-app scope is confirmed (OD1);
- phase 5a's host-agnostic milling core (built before `craft:plugin` reaches 1.0) passes its tolerance gates
  ([geometry-and-tolerances.md](geometry-and-tolerances.md)) and zero-WASI memory/fuel checks, and phase 2 freezes
  protocol v3;
- `craft:plugin` reaches 1.0, or the owner accepts following its 0.x breaks.

It gets its own ADR then (planned ADR 0019).

**Licence:** SolidCraft is MIT OR Apache-2.0, at the user's option. A separately distributed component talks to
SolidCraft across the WIT boundary and does not link its code, so it may carry gcodile's own licence, MIT
([ADR 0018](../adr/0018-licence-mit.md)). Code taken into SolidCraft's own tree would need MIT OR Apache-2.0. Whether
SolidCraft would bundle a separately licensed component is not known. A component built from `gcodile-geom` contains
its LGPL-2.1 GEOS ports (D32).

## The next hosts, ranked

| Rank | Host | Route | Reason | Phase |
|---:|---|---|---|---|
| 1 | **Browser check page, CNCjs widget** | WebAssembly + JS, checker build only | Every job ends at a G-code sender. The independent checker is gcodile's most reusable part, it is small, and phase 4 makes it WebAssembly-clean (verified by a headless smoke harness); the browser UI itself remains open under OD1 ([README.md](README.md#open-decisions)). | open (OD1; after 4) |
| 2 | **Rayforge** (MIT, a Python laser and CNC app over a Rust geometry library) | PyO3 (kept for now, OD8) or stdio | Laser plus CNC, Python like gcodile; the owner runs a laser. Its geometry library is a possible collaboration, not a dependency: its dependencies and its offset drift keep it out today ([geometry-and-tolerances.md](geometry-and-tolerances.md#backend-policy)). | after 3 |
| 3 | **Blender** with CAD Sketcher or Fabex | PyO3 wheel (kept for now, OD8) in a Blender extension | Maker art and a 3D pipeline. Blender's extension platform takes native code only as Python wheels, one per platform and Python version, not as a separate program, and lists extensions under GPL-3.0-or-later | after 4 |
| 4 | **File pipelines**: SolveSpace, OpenSCAD, LibreCAD, QCAD | no adapter: `gcodile package` on DXF or SVG through a formats reader, and a how-to page | Common sources of parts; no code per host now that the Rust-only DXF reader exists (OD9) | any time after 2 |
| 5 | **MeerK40t** | its plugin entry point, PyO3 (kept for now, OD8) or stdio | An open laser app with a real plugin API | later |
| 6 | **KiCad** | IPC plugin, separate process | Only once a PCB operation exists; FlatCAM and pcb2gcode own isolation routing | not planned |

**Considered, later.** Not ranked yet, each with the reason:
- **gSender** (Sienci Labs' G-code sender for GRBL and grblHAL, v1.6.6 released 2026-12-02): the closest sender to
  the owner's Shapeoko. The checker widget of rank 1 is the way in; a gSender plugin waits until the browser check
  page exists.
- **Kiri:Moto** (MIT, browser CAM in JavaScript): a peer more than a host, with its own CAM engine. Worth comparing
  against if a browser build is confirmed under OD1.
- **LinuxCNC and FluidNC**: controllers with their own interfaces. gcodile reaches them through a post (a dialect
  file) and the browser checker, not an adapter.

Every new host follows the contract and checklist above. A host that needs something the protocol lacks gets an
additive capability, not a private side channel.
