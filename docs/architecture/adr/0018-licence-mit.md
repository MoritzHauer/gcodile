# 0018. gcodile is under the MIT License; ported GEOS files keep LGPL-2.1

- Status: Accepted
- Date: 2026-12-20

## Context

Open decision OD6 ([target/README.md](../target/README.md#open-decisions)) asked under which licence gcodile is
published. The question was overtaken by the repository itself: when it went public (#74, 2026-12-11), it got a
`LICENSE` file with the MIT License ("Copyright (c) 2026 Moritz Hauer"), `pyproject.toml` declares
`license = "MIT"` with `license-files = ["LICENSE"]` (PEP 639), and the README section "License & third-party assets"
names the exceptions. The architecture docs still called OD6 open. On 2026-12-20 the owner confirmed: keep MIT.

The facts the decision rests on are the table "The licence facts (OD6)" in [target/README.md](../target/README.md):
MIT allows every route in the plan (the Inkscape extension, the FreeCAD addon, a separately distributed SolidCraft
component, static Rust and WebAssembly linking, embedding in permissive hosts, reusing MIT code), and rules out only
porting GPL code (F-Engrave's clean-up).

Three parts of the repository are not MIT and stay so:

- the ports of GEOS code in `native/crates/gcodile-geom` (`src/simplify.rs` and `src/geos/` except `src/geos/stl.rs`)
  are under GEOS's licence, `LGPL-2.1-only`, each with an SPDX header, the licence text in
  `native/crates/gcodile-geom/LICENSE-LGPL-2.1.txt`;
- the bundled assets in `gcodile/data/tools/icons/` and `fonts/` keep their own licences (Phosphor: MIT; game-icons.net:
  CC BY 3.0, a few CC0; the Hershey fonts: their acknowledgement terms; Allerta Stencil: SIL OFL 1.1);
- third-party dependencies keep theirs; `cargo deny` (ADR 0014) guards the Rust graph.

## Decision

- gcodile's own code is under the **MIT License** (`LICENSE`), for the Python package, the Inkscape extension, the
  host kit (`hostkit/gcodile_host.py`) and the Rust workspace.
- The Rust workspace declares it: `license = "MIT"` in `[workspace.package]` of `native/Cargo.toml`, inherited by every
  crate; `gcodile-geom` declares `MIT AND LGPL-2.1-only`, because it holds the GEOS ports.
- The crates stay `publish = false` (ADR 0014): publishing is a separate step that also waits on OD7 (how a beginner
  gets the engine) and the release questions, not on the licence.
- A new file ported from GPL code is refused (risk K5); code ported from LGPL code carries its licence in an SPDX
  header and is listed in the README section "License & third-party assets".

## Alternatives considered

- **MIT OR Apache-2.0** (the Rust ecosystem's usual pair, adds an explicit patent grant). Not needed while nothing is
  on crates.io; it can be added later, as dual licensing only widens the terms. Code taken into SolidCraft's own tree
  would need it (SolidCraft is MIT OR Apache-2.0); the plan does not take code there.
- **MPL-2.0 or LGPL** (changes to gcodile's files must be shared). Not chosen: the relinking clause of LGPL does not
  fit static Rust or one `.wasm`, and the owner wants the widest reuse.
- **GPL-3.0-or-later** (would allow porting F-Engrave's GPL code). Not chosen: it makes every combined host GPL-3 and
  rules out permissive hosts.

## Consequences

- Easier: everyone may use, change and redistribute gcodile, in open or closed products, keeping the notice; the
  Inkscape extension (which imports GPL-2.0-or-later `inkex`) is fine, as MIT is GPL-compatible; the FreeCAD addon and
  a separately distributed SolidCraft component may carry MIT.
- Harder: a **binary that links `gcodile-geom`** (the `gcodile-native` wheel once it links the crate, `gcodile_wasm.wasm`,
  the SolidCraft component, a `gcodile-engine` binary) contains LGPL-2.1 code. Before such a binary is published, its
  LGPL obligations are met: the GEOS-derived source shipped or offered, and the user able to replace that part
  (for static Rust and one `.wasm` that means providing the object files or the source to relink), or the ports
  replaced by MIT code. Tracked as debt D32 in [11-risks-and-debt.md](../11-risks-and-debt.md).
- Sections that change with it: [target/README.md](../target/README.md) (OD6 answered), [roadmap.md](../target/roadmap.md)
  (entry gates, the ADR table, T6), [07-deployment.md](../07-deployment.md), [adapters.md](../target/adapters.md),
  [11-risks-and-debt.md](../11-risks-and-debt.md) (R10 settled, D32), ADR 0014's notes on OD6.
