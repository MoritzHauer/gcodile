"""Enforce the Rust crate-graph rules of ADR 0014 and ADR 0015 on `native/` through `cargo metadata`.

Two `cargo metadata` passes, both run with `native/` as the working directory (so cargo reads
`native/.cargo/config.toml`), neither with `--all-features`:

The unfiltered pass sees every target's dependencies; the `--filter-platform wasm32-unknown-unknown` pass sees
exactly the WebAssembly build's graph and features. Rules 1-4 run in both passes, rule 5 in the wasm32 pass only:

1. Verifier independence (ADR 0015): the normal + build closure of `gcodile-verify` holds no workspace crate but
   `gcodile-model` and `gcodile-dialect` (so no `gcodile-post`, no generator), none of the fixed geometry deny-list,
   and no third-party crate it shares with a generator crate's closure, unless that crate is in the shared base
   (the closure of `gcodile-model` and `gcodile-dialect`, plus `SHARED_VERIFY_ALLOWLIST`).
2. Layer rules (ADR 0014 crate table): `gcodile-model` reaches no workspace crate, `gcodile-dialect` only
   `gcodile-model` (so never `gcodile-post`), `gcodile-post` and `gcodile-verify` only those two, `gcodile-render`
   only `gcodile-model` (no verifier, no generator: it draws preview data);
   `gcodile-plan` has no path to `gcodile-verify`; `gcodile-formats` reaches only `gcodile-model` (target/README.md);
   `gcodile-protocol` (protocol v3 as data) reaches only `gcodile-model`: no generator, no checker, no writer.
3. No path dependency outside the workspace: every package without a `source` is a workspace member (all crates,
   core and leaf alike; `cargo deny` does not check this).
4. Core crates (ADR 0014): every workspace crate not in `LEAF_CRATES` is a core crate, so a new crate is fenced the
   moment it appears. Its normal + build closure must not contain a leaf workspace crate, a `*-sys` crate, `cc`,
   `cmake`, `bindgen`, a package with a `links` key, `wasm-bindgen`, `js-sys`, `web-sys`, `tokio` or `pyo3`; nor
   `rayon` under the crate's own default features (`rayon` is allowed only behind an optional feature, such as
   `parallel`, that only leaf crates turn on). The unfiltered pass catches a ban behind a host-only
   `[target.'cfg(...)'.dependencies]` table, which the wasm32 pass drops.
5. wasm32 pass only: no `wasi`/`wasi-*` and no getrandom with its `wasm_js`/`js` feature in a core crate's closure.
   getrandom 0.3 pulls in `wasi` under `cfg(target_os = "wasi")`, which the unfiltered resolve holds although the
   WebAssembly build never links it, and only the wasm32 resolve has exactly that build's features.

Dev-dependencies are never followed.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
WASM_TARGET = "wasm32-unknown-unknown"

Metadata = dict[str, Any]

# Workspace crates that are leaves (they may link Python, define the getrandom hook, or turn `parallel` on).
# Every other workspace crate is a core crate.
LEAF_CRATES = frozenset({
    "gcodile-py",
    "gcodile-wasm",
    "gcodile-engine",
    "gcodile-component",
    "gcodile-component-smoke",
})

VERIFY = "gcodile-verify"
DIALECT = "gcodile-dialect"
PLAN = "gcodile-plan"
MODEL = "gcodile-model"
POST = "gcodile-post"
FORMATS = "gcodile-formats"
RENDER = "gcodile-render"
PROTOCOL = "gcodile-protocol"
GEOM = "gcodile-geom"
SHARED_BASE_CRATES = frozenset({MODEL, DIALECT})

# ADR 0014 crate table: the only workspace crates these may reach (normal + build closure).
ALLOWED_WORKSPACE_DEPS: dict[str, frozenset[str]] = {
    MODEL: frozenset(),
    DIALECT: frozenset({MODEL}),
    POST: frozenset({MODEL, DIALECT}),
    VERIFY: frozenset({MODEL, DIALECT}),   # ADR 0015: the checker reads parsed files against model data, nothing else
    FORMATS: frozenset({MODEL}),           # target/README.md: SVG and DXF bytes to model data, no generator, no checker
    RENDER: frozenset({MODEL}),            # target/README.md: draws model preview data; heights come in as data
    PROTOCOL: frozenset({MODEL}),          # protocol-v3.md: messages, registry and result shapes; the methods are the leaf's
}

GENERATOR_CRATES = frozenset({
    GEOM,
    "gcodile-ops",
    "gcodile-vcarve",
    "gcodile-inlay",
    PLAN,
})

# ADR 0015: banned from the verifier's closure whatever the shared base says. Every third-party crate that gcodile-geom
# reaches outside the shared base must be listed here; _check_boundaries fails on one that is not.
GEOMETRY_DENYLIST = frozenset({
    "geo",
    "geo-types",
    "i_overlay",
    "i_float",
    "i_shape",
    "i_tree",
    "i_key_sort",
    "libm",  # i_float's float maths: no geometry itself, but banned as part of the i_overlay closure
    "clipper2-rust",
    "raygeo",
    "boostvoronoi",
})

# ADR 0015: third-party utility crates the verifier may share with a generator although they are not in the closure
# of gcodile-model / gcodile-dialect. Grows only by a reviewed PR that names the crate and says why it holds no
# geometry.
SHARED_VERIFY_ALLOWLIST = frozenset({
    "thiserror",  # derives std::error::Error impls; no geometry
    "thiserror-impl",  # thiserror's proc macro; no geometry
})

# ADR 0014: never in the normal + build closure of a core crate, on any platform.
FORBIDDEN_CORE_CRATES = frozenset({
    "cc",
    "cmake",
    "bindgen",
    "wasm-bindgen",
    "js-sys",
    "web-sys",
    "tokio",
    "pyo3",
})
# ADR 0014: never in a core crate's closure on wasm32 (plus `wasi-*`); the unfiltered resolve has it for `wasi` targets.
FORBIDDEN_CORE_CRATES_WASM32 = frozenset({"wasi"})
GATED_CORE_CRATES = frozenset({"rayon"})  # allowed only behind a non-default feature
GETRANDOM_JS_FEATURES = frozenset({"wasm_js", "js"})


def _is_normal_or_build(dep: dict[str, Any]) -> bool:
    kinds = dep.get("dep_kinds")
    if not kinds:  # cargo before 1.41 has no dep_kinds; such an edge is a normal one
        return True
    return any(k.get("kind") in (None, "build") for k in kinds)


class Graph:
    """The resolved package graph of one `cargo metadata` pass, normal and build edges only."""

    def __init__(self, meta: Metadata) -> None:
        self.packages: dict[str, dict[str, Any]] = {p["id"]: p for p in meta["packages"]}
        self.workspace: set[str] = set(meta["workspace_members"])
        self.by_name: dict[str, str] = {self.packages[i]["name"]: i for i in self.workspace}
        self.nodes: dict[str, dict[str, Any]] = {n["id"]: n for n in (meta.get("resolve") or {}).get("nodes", ())}
        self.adj: dict[str, list[str]] = {
            nid: [d["pkg"] for d in node.get("deps", ()) if _is_normal_or_build(d)]
            for nid, node in self.nodes.items()
        }

    def name(self, pid: str) -> str:
        return str(self.packages[pid]["name"])

    def closure(self, start: str | Iterable[str], adj: dict[str, list[str]] | None = None) -> set[str]:
        """Package ids reachable from `start` (not including the start ids themselves unless reached again)."""
        edges = self.adj if adj is None else adj
        starts = [start] if isinstance(start, str) else list(start)
        seen: set[str] = set()
        queue: deque[str] = deque(nxt for s in starts for nxt in edges.get(s, ()))
        while queue:
            cur = queue.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            queue.extend(n for n in edges.get(cur, ()) if n not in seen)
        return seen

    def names(self, ids: Iterable[str]) -> set[str]:
        return {self.name(i) for i in ids}

    def core_ids(self) -> list[str]:
        return sorted((i for i in self.workspace if self.name(i) not in LEAF_CRATES), key=self.name)

    def default_feature_adj(self, root: str) -> dict[str, list[str]]:
        """Edges as `root` builds on its own: workspace crates keep only the deps their enabled features turn on.

        Starts from `root`'s `default` feature and follows the features that workspace crates ask of each other,
        so a feature that only a leaf crate turns on (cargo unifies it into the shared resolve) does not count.
        Third-party crates keep their resolved edges.
        """
        enabled: dict[str, set[str]] = {root: {"default"}}
        changed = True
        while changed:
            changed = False
            for pid in list(enabled):
                for dep_pid, feats in self._requested(pid, enabled[pid]).items():
                    is_new = dep_pid not in enabled
                    have = enabled.setdefault(dep_pid, set())
                    if is_new or not feats <= have:
                        have |= feats
                        changed = True
        adj = dict(self.adj)
        for pid in self.workspace:
            active = self._active_deps(pid, enabled.get(pid, set()))[0]
            adj[pid] = [d for d in self.adj.get(pid, ()) if self.name(d) in active]
        return adj

    def _expand(self, pid: str, features: set[str]) -> tuple[set[str], dict[str, set[str]], set[str]]:
        """Close `features` over the package's feature table; return (features, dep -> asked features, deps on)."""
        table: dict[str, list[str]] = self.packages[pid].get("features", {})
        on: set[str] = set()
        dep_feats: dict[str, set[str]] = {}
        deps_on: set[str] = set()
        queue = deque(f for f in features if f in table)
        while queue:
            feat = queue.popleft()
            if feat in on:
                continue
            on.add(feat)
            for item in table.get(feat, ()):
                if item.startswith("dep:"):
                    deps_on.add(item[4:])
                elif "/" in item:
                    dep, sub = item.split("/", 1)
                    weak = dep.endswith("?")
                    dep = dep.rstrip("?")
                    dep_feats.setdefault(dep, set()).add(sub)
                    if not weak:
                        deps_on.add(dep)
                        if dep in table:
                            queue.append(dep)
                elif item in table:
                    queue.append(item)
                else:
                    deps_on.add(item)
        return on, dep_feats, deps_on

    def _active_deps(self, pid: str, features: set[str]) -> tuple[set[str], dict[str, list[dict[str, Any]]]]:
        """Package names of the normal/build deps active under `features`, and their declarations by key.

        One key may be declared more than once (a normal and a build dependency, or per-target tables), each with
        its own features, so every declaration is kept.
        """
        _, _, deps_on = self._expand(pid, features)
        active: set[str] = set()
        decl: dict[str, list[dict[str, Any]]] = {}
        for dep in self.packages[pid].get("dependencies", ()):
            if dep.get("kind") not in (None, "build"):
                continue
            key = dep.get("rename") or dep["name"]
            if not dep.get("optional", False) or key in deps_on:
                active.add(dep["name"])
                decl.setdefault(key, []).append(dep)
        return active, decl

    def _requested(self, pid: str, features: set[str]) -> dict[str, set[str]]:
        """Features that `pid`, built with `features`, asks of its active workspace dependencies."""
        _, dep_feats, _ = self._expand(pid, features)
        _, decl = self._active_deps(pid, features)
        out: dict[str, set[str]] = {}
        for key, decls in decl.items():
            for dep in decls:
                dep_pid = self.by_name.get(dep["name"])
                if dep_pid is None or dep_pid not in self.workspace:
                    continue
                asked = set(dep.get("features", ())) | dep_feats.get(key, set())
                if dep.get("uses_default_features", True):
                    asked.add("default")
                out.setdefault(dep_pid, set()).update(asked)
        return out


def _check_boundaries(g: Graph, label: str) -> list[str]:
    """ADR 0015 verifier independence and the layer rules (rules 1 and 2)."""
    errors: list[str] = []
    ws_names = set(g.by_name)
    base_ids = [g.by_name[n] for n in sorted(SHARED_BASE_CRATES & ws_names)]
    base = g.names(g.closure(base_ids)) | SHARED_BASE_CRATES | SHARED_VERIFY_ALLOWLIST

    if GEOM in g.by_name:
        geom_third_party = g.names(i for i in g.closure(g.by_name[GEOM]) if i not in g.workspace)
        unlisted = sorted(geom_third_party - base - GEOMETRY_DENYLIST)
        if unlisted:
            errors.append(
                f"[{label}] verifier independence (ADR 0015): {GEOM} reaches {unlisted}, which GEOMETRY_DENYLIST "
                "does not list; add them there (or, for a crate that holds no geometry, to SHARED_VERIFY_ALLOWLIST)"
            )

    if VERIFY in g.by_name:
        vid = g.by_name[VERIFY]
        closure = g.closure(vid) - {vid}
        ws_deps = {g.name(i) for i in closure if i in g.workspace}
        bad_ws = sorted(ws_deps - SHARED_BASE_CRATES)
        if bad_ws:
            errors.append(
                f"[{label}] verifier independence (ADR 0015): {VERIFY} depends on {bad_ws}; "
                f"allowed workspace deps: {sorted(SHARED_BASE_CRATES)}"
            )
        third_party = {i for i in closure if i not in g.workspace}
        bad_geo = sorted(g.names(third_party) & GEOMETRY_DENYLIST)
        if bad_geo:
            errors.append(f"[{label}] verifier independence (ADR 0015): {VERIFY} pulls in geometry crates {bad_geo}")
        generator_ids = [g.by_name[n] for n in sorted(GENERATOR_CRATES & ws_names)]
        generator_third_party = g.names(i for i in g.closure(generator_ids) if i not in g.workspace)
        shared = sorted((g.names(third_party) & generator_third_party) - base)
        if shared:
            errors.append(
                f"[{label}] verifier independence (ADR 0015): {VERIFY} shares {shared} with a generator crate; "
                "outside the shared base (closure of gcodile-model and gcodile-dialect, SHARED_VERIFY_ALLOWLIST)"
            )

    for crate, allowed in ALLOWED_WORKSPACE_DEPS.items():
        if crate in g.by_name:
            cid = g.by_name[crate]
            bad = sorted(g.names(i for i in g.closure(cid) if i in g.workspace and i != cid) - allowed)
            if bad:
                errors.append(
                    f"[{label}] layer rule: {crate} must not depend on {', '.join(bad)} "
                    f"(allowed workspace deps: {', '.join(sorted(allowed)) or 'none'})"
                )
    if PLAN in g.by_name:
        plan = g.by_name[PLAN]
        if VERIFY in g.names(i for i in g.closure(plan) if i in g.workspace and i != plan):
            errors.append(f"[{label}] layer rule: {PLAN} must not depend on {VERIFY}")
    return errors


def _check_path_deps(g: Graph, label: str) -> list[str]:
    """Rule 3: every package without a `source` is a workspace member."""
    resolved = set(g.nodes) or set(g.packages)
    outside = sorted(
        f"{g.name(i)} ({g.packages[i].get('manifest_path', '?')})"
        for i in resolved
        if g.packages[i].get("source") is None and i not in g.workspace
    )
    if outside:
        return [f"[{label}] path dependency outside the workspace (ADR 0014): {outside}"]
    return []


def _core_violations(g: Graph, pid: str, *, wasm32: bool) -> list[str]:
    """Rule 4 for one core crate, and rule 5 with `wasm32`."""
    found: set[str] = set()
    for dep in g.closure(pid):
        pkg = g.packages[dep]
        name = g.name(dep)
        if dep in g.workspace:
            if name in LEAF_CRATES:
                found.add(f"{name} (leaf crate)")
            continue
        if name in FORBIDDEN_CORE_CRATES or name.endswith("-sys"):
            found.add(name)
        if pkg.get("links") is not None:
            found.add(f"{name} (links = {pkg['links']!r})")
        if not wasm32:
            continue
        if name in FORBIDDEN_CORE_CRATES_WASM32 or name.startswith("wasi-"):
            found.add(name)
        if name == "getrandom":
            on = set(g.nodes.get(dep, {}).get("features", ())) & GETRANDOM_JS_FEATURES
            if on:
                found.add(f"getrandom with feature {sorted(on)}")
    default_closure = g.closure(pid, g.default_feature_adj(pid))
    found |= {f"{n} (enabled by default)" for n in g.names(default_closure) & GATED_CORE_CRATES}
    return sorted(found)


def _check_core(g: Graph, label: str, *, wasm32: bool) -> list[str]:
    errors: list[str] = []
    for pid in g.core_ids():
        bad = _core_violations(g, pid, wasm32=wasm32)
        if bad:
            errors.append(f"[{label}] core crate {g.name(pid)} is not WebAssembly-clean (ADR 0014): {bad}")
    return errors


def _check_pass(meta: Metadata, label: str, *, wasm32: bool) -> list[str]:
    g = Graph(meta)
    return _check_boundaries(g, label) + _check_path_deps(g, label) + _check_core(g, label, wasm32=wasm32)


def check_unfiltered(meta: Metadata) -> list[str]:
    """Rules 1-4 on the unfiltered `cargo metadata` (every target's dependencies)."""
    return _check_pass(meta, "all targets", wasm32=False)


def check_wasm32(meta: Metadata) -> list[str]:
    """Rules 1-5 on `cargo metadata --filter-platform wasm32-unknown-unknown`."""
    return _check_pass(meta, WASM_TARGET, wasm32=True)


def check_all(unfiltered: Metadata, wasm32: Metadata) -> list[str]:
    return check_unfiltered(unfiltered) + check_wasm32(wasm32)


def cargo_metadata(*extra: str) -> Metadata:
    proc = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--locked", *extra],
        cwd=NATIVE,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit(proc.returncode)
    data: Metadata = json.loads(proc.stdout)
    return data


def main() -> int:
    unfiltered = cargo_metadata()
    wasm32 = cargo_metadata("--filter-platform", WASM_TARGET)
    errors = check_all(unfiltered, wasm32)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    g = Graph(unfiltered)
    core = [g.name(i) for i in g.core_ids()]
    leaf = sorted(set(g.by_name) - set(core))
    print(f"rust-layers ok (core: {', '.join(core) or '-'}; leaf: {', '.join(leaf) or '-'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
