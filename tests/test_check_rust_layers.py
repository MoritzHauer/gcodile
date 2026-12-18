"""`scripts/check_rust_layers.py` on synthetic `cargo metadata` graphs: one clean and one failing case per rule."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_rust_layers", ROOT / "scripts" / "check_rust_layers.py")
assert _spec is not None and _spec.loader is not None
layers = importlib.util.module_from_spec(_spec)
sys.modules["check_rust_layers"] = layers
_spec.loader.exec_module(layers)

REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


class Meta:
    """A tiny `cargo metadata --format-version 1` builder: packages, declared deps and resolved edges."""

    def __init__(self) -> None:
        self.packages: dict[str, dict[str, Any]] = {}
        self.nodes: dict[str, dict[str, Any]] = {}
        self.workspace: list[str] = []

    def pkg(self, name: str, *, ws: bool = False, source: str | None = REGISTRY, links: str | None = None,
            features: dict[str, list[str]] | None = None, node_features: list[str] | None = None) -> Meta:
        pid = f"{name}@0.1.0"
        self.packages[pid] = {
            "id": pid, "name": name, "version": "0.1.0",
            "source": None if ws else source, "links": links,
            "features": features or {}, "dependencies": [],
            "manifest_path": f"/x/{name}/Cargo.toml",
        }
        self.nodes[pid] = {"id": pid, "deps": [], "features": node_features or []}
        if ws:
            self.workspace.append(pid)
        return self

    def dep(self, src: str, dst: str, kind: str | None = None, *, optional: bool = False,
            resolved: bool = True, features: list[str] | None = None) -> Meta:
        for name in (src, dst):
            if f"{name}@0.1.0" not in self.packages:
                self.pkg(name, ws=name.startswith("gcodile-"))
        self.packages[f"{src}@0.1.0"]["dependencies"].append({
            "name": dst, "kind": kind, "optional": optional, "rename": None,
            "features": features or [], "uses_default_features": True,
        })
        if resolved:
            self.nodes[f"{src}@0.1.0"]["deps"].append({
                "name": dst.replace("-", "_"), "pkg": f"{dst}@0.1.0",
                "dep_kinds": [{"kind": kind, "target": None}],
            })
        return self

    def build(self) -> dict[str, Any]:
        return {
            "packages": list(self.packages.values()),
            "workspace_members": list(self.workspace),
            "resolve": {"nodes": list(self.nodes.values()), "root": None},
        }


def base() -> Meta:
    """The R1 workspace: gcodile-model (core) and gcodile-py (leaf, links Python through pyo3-ffi)."""
    m = Meta()
    m.pkg("gcodile-model", ws=True).pkg("gcodile-py", ws=True)
    m.dep("gcodile-model", "serde").dep("gcodile-model", "thiserror").dep("gcodile-model", "toml")
    m.dep("serde", "serde_derive").dep("thiserror", "thiserror-impl")
    m.dep("gcodile-py", "gcodile-model").dep("gcodile-py", "pyo3")
    m.pkg("pyo3-ffi", links="python").dep("pyo3", "pyo3-ffi").dep("pyo3-ffi", "pyo3-build-config", "build")
    return m


def errors(m: Meta) -> list[str]:
    meta = m.build()
    return layers.check_all(meta, meta)


def assert_fails(m: Meta, *needles: str) -> None:
    errs = errors(m)
    assert errs, "expected a violation"
    text = "\n".join(errs)
    for needle in needles:
        assert needle in text, text


# -- clean graph ----------------------------------------------------------------------------------------------------

def test_clean_workspace_passes_both_passes() -> None:
    meta = base().build()
    assert layers.check_unfiltered(meta) == []
    assert layers.check_wasm32(meta) == []


def test_leaf_crates_may_link_c_python_and_js() -> None:
    m = base()
    m.dep("gcodile-py", "cc", "build").dep("gcodile-py", "foo-sys")
    m.pkg("gcodile-wasm", ws=True).dep("gcodile-wasm", "gcodile-model").dep("gcodile-wasm", "wasm-bindgen")
    assert errors(m) == []


# -- WebAssembly-clean core crates ----------------------------------------------------------------------------------

@pytest.mark.parametrize("tool", ["cc", "cmake", "bindgen"])
def test_build_dep_c_toolchain_in_core_crate_fails(tool: str) -> None:
    m = base().dep("gcodile-model", tool, "build")
    assert_fails(m, "core crate gcodile-model", tool)


def test_build_dep_c_toolchain_reached_through_third_party_fails() -> None:
    m = base().dep("toml", "zstd-sys").dep("zstd-sys", "cc", "build")
    assert_fails(m, "gcodile-model", "zstd-sys", "cc")


@pytest.mark.parametrize("name", ["foo-sys", "wasi", "wasi-preview", "wasm-bindgen", "js-sys", "web-sys", "tokio",
                                  "pyo3"])
def test_forbidden_crate_in_core_closure_fails(name: str) -> None:
    assert_fails(base().dep("serde", name), "gcodile-model", name)


def test_links_key_in_core_closure_fails() -> None:
    m = base().pkg("libz-rs", links="z").dep("gcodile-model", "libz-rs")
    assert_fails(m, "gcodile-model", "links = 'z'")


def test_getrandom_wasm_js_feature_fails_and_custom_backend_passes() -> None:
    clean = base().pkg("getrandom", node_features=["std"]).dep("gcodile-model", "getrandom")
    assert errors(clean) == []
    for feature in ("wasm_js", "js"):
        m = base().pkg("getrandom", node_features=["std", feature]).dep("gcodile-model", "getrandom")
        assert_fails(m, "getrandom with feature", feature)


def test_getrandom_wasm_js_only_in_the_wasm32_resolve_is_caught() -> None:
    host = base().pkg("getrandom").dep("gcodile-model", "getrandom").build()
    wasm = base().pkg("getrandom", node_features=["wasm_js"]).dep("gcodile-model", "getrandom").build()
    assert layers.check_unfiltered(wasm) == []
    assert layers.check_wasm32(host) == []
    assert any("wasm_js" in e for e in layers.check_all(host, wasm))


@pytest.mark.parametrize("name", ["cc", "zstd-sys", "rayon", "pyo3", "gcodile-py"])
def test_host_only_ban_dropped_by_the_wasm32_filter_is_caught_unfiltered(name: str) -> None:
    # a `[target.'cfg(not(target_arch = "wasm32"))'.dependencies]` edge: in the unfiltered resolve only
    host = base().dep("gcodile-model", name, "build" if name == "cc" else None).build()
    wasm = base().build()
    assert layers.check_wasm32(wasm) == []
    errs = layers.check_all(host, wasm)
    assert errs and all(e.startswith("[all targets]") for e in errs), errs
    assert any(e.startswith("[all targets] core crate gcodile-model") and name in e for e in errs), errs


def test_wasi_and_getrandom_features_only_count_in_the_wasm32_pass() -> None:
    # getrandom 0.3 depends on wasi under cfg(target_os = "wasi"): in the unfiltered resolve, never linked on wasm32
    host = base().pkg("getrandom", node_features=["wasm_js"]).dep("gcodile-model", "getrandom")
    host.dep("getrandom", "wasi").dep("wasi", "wasi-preview")
    assert layers.check_unfiltered(host.build()) == []
    assert_fails(host, "[wasm32-unknown-unknown]", "'wasi'", "wasi-preview", "wasm_js")


@pytest.mark.parametrize("leaf", sorted(layers.LEAF_CRATES - {"gcodile-py"}))
def test_core_crate_depending_on_leaf_crate_fails(leaf: str) -> None:
    m = base().pkg(leaf, ws=True).dep(leaf, "gcodile-model").pkg("gcodile-dialect", ws=True)
    m.dep("gcodile-dialect", "gcodile-model")
    assert errors(m) == []
    m.dep("gcodile-dialect", "glue").dep("glue", leaf)  # transitively, through a third-party crate
    assert_fails(m, "core crate gcodile-dialect", f"{leaf} (leaf crate)")


def test_feature_asked_by_a_second_declaration_of_the_same_dep_counts() -> None:
    # gcodile-dialect declares gcodile-model twice: as a build dep with `parallel`, then as a plain normal dep.
    # Both declarations' features apply; keeping only the last one would hide the default-on rayon.
    m = base()
    m.packages["gcodile-model@0.1.0"]["features"] = {"default": [], "parallel": ["dep:rayon"]}
    m.dep("gcodile-model", "rayon", optional=True)
    m.dep("gcodile-dialect", "gcodile-model", "build", features=["parallel"])
    m.dep("gcodile-dialect", "gcodile-model", resolved=False)
    assert_fails(m, "core crate gcodile-dialect", "rayon (enabled by default)")


def test_rayon_behind_optional_parallel_feature_passes() -> None:
    m = base()
    m.packages["gcodile-model@0.1.0"]["features"] = {"default": [], "parallel": ["dep:rayon"]}
    m.packages["gcodile-py@0.1.0"]["features"] = {"default": [], "parallel": ["gcodile-model/parallel"]}
    # gcodile-py's feature is unified into the shared resolve, so the resolved edge model -> rayon exists
    m.dep("gcodile-model", "rayon", optional=True)
    assert errors(m) == []


@pytest.mark.parametrize("how", ["plain", "default-feature", "core-to-core"])
def test_rayon_enabled_by_default_fails(how: str) -> None:
    m = base()
    if how == "plain":
        m.dep("gcodile-model", "rayon")
    elif how == "default-feature":
        m.packages["gcodile-model@0.1.0"]["features"] = {"default": ["parallel"], "parallel": ["dep:rayon"]}
        m.dep("gcodile-model", "rayon", optional=True)
    else:
        m.packages["gcodile-model@0.1.0"]["features"] = {"default": [], "parallel": ["dep:rayon"]}
        m.dep("gcodile-model", "rayon", optional=True)
        m.dep("gcodile-dialect", "gcodile-model", features=["parallel"])
    assert_fails(m, "rayon (enabled by default)")


# -- dev-dependencies are not followed --------------------------------------------------------------------------------

def test_dev_dependency_on_forbidden_crate_is_exempt_but_normal_and_build_fail() -> None:
    assert errors(base().dep("gcodile-model", "pyo3", "dev")) == []
    assert_fails(base().dep("gcodile-model", "pyo3"), "pyo3")
    assert_fails(base().dep("gcodile-model", "pyo3", "build"), "pyo3")


def test_dev_dependency_of_verify_on_generator_is_exempt() -> None:
    m = base().dep("gcodile-verify", "gcodile-model").dep("gcodile-ops", "gcodile-model")
    m.dep("gcodile-verify", "gcodile-ops", "dev").dep("gcodile-verify", "gcodile-post", "dev")
    assert errors(m) == []
    assert_fails(m.dep("gcodile-verify", "gcodile-post", "build"), "gcodile-verify depends on ['gcodile-post']")


# -- core by default --------------------------------------------------------------------------------------------------

def test_unknown_workspace_crate_is_core_and_checked() -> None:
    m = base().pkg("gcodile-newthing", ws=True).dep("gcodile-newthing", "gcodile-model")
    assert errors(m) == []
    assert_fails(m.dep("gcodile-newthing", "pyo3"), "core crate gcodile-newthing", "pyo3")


def test_crate_without_gcodile_prefix_in_workspace_is_core() -> None:
    m = base().pkg("helper", ws=True).dep("helper", "libc-sys")
    assert_fails(m, "core crate helper", "libc-sys")


# -- path dependencies ----------------------------------------------------------------------------------------------

def test_registry_and_workspace_packages_pass_path_check() -> None:
    assert layers.check_unfiltered(base().build()) == []


@pytest.mark.parametrize("owner", ["gcodile-model", "gcodile-py"])
def test_path_dependency_outside_workspace_fails_for_core_and_leaf(owner: str) -> None:
    m = base().pkg("vendored-geo", source=None).dep(owner, "vendored-geo")
    errs = layers.check_unfiltered(m.build())
    assert errs and "path dependency outside the workspace" in errs[0] and "vendored-geo" in errs[0]


# -- verifier independence (ADR 0015) -------------------------------------------------------------------------------

def verify_base() -> Meta:
    m = base()
    m.dep("gcodile-dialect", "gcodile-model").dep("gcodile-verify", "gcodile-model")
    m.dep("gcodile-verify", "gcodile-dialect").dep("gcodile-post", "gcodile-dialect")
    m.dep("gcodile-vcarve", "gcodile-model").dep("gcodile-vcarve", "boostvoronoi").dep("boostvoronoi", "robust")
    m.dep("gcodile-ops", "gcodile-model").dep("gcodile-ops", "geo").dep("geo", "num-traits")
    return m


def test_verifier_on_model_and_dialect_passes() -> None:
    assert errors(verify_base()) == []


@pytest.mark.parametrize("target", ["gcodile-post", "gcodile-ops", "gcodile-vcarve", "gcodile-geom", "gcodile-inlay",
                                    "gcodile-plan"])
def test_verifier_depending_on_post_or_generator_fails(target: str) -> None:
    assert_fails(verify_base().dep("gcodile-verify", target), f"gcodile-verify depends on ['{target}']")


def test_verifier_reaching_generator_transitively_fails() -> None:
    m = verify_base().dep("gcodile-verify", "glue").dep("glue", "gcodile-ops")
    assert_fails(m, "gcodile-verify depends on ['gcodile-ops']")


@pytest.mark.parametrize("crate", ["geo", "boostvoronoi", "i_overlay", "i_key_sort", "geo-types", "clipper2-rust",
                                   "raygeo"])
def test_verifier_with_banned_geometry_crate_fails(crate: str) -> None:
    assert_fails(verify_base().dep("gcodile-verify", crate), "pulls in geometry crates", crate)


def test_geometry_denylist_applies_even_without_a_generator() -> None:
    m = base().dep("gcodile-verify", "gcodile-model").dep("gcodile-verify", "i_shape")
    assert_fails(m, "geometry crates ['i_shape']")


def test_geom_closure_outside_the_shared_base_must_be_on_the_denylist() -> None:
    m = verify_base().dep("gcodile-geom", "gcodile-model").dep("gcodile-geom", "i_overlay")
    m.dep("i_overlay", "i_float").dep("i_overlay", "i_key_sort").dep("i_overlay", "serde")  # serde: model's closure
    assert errors(m) == []
    m.dep("i_overlay", "i_new_part")
    assert_fails(m, "gcodile-geom reaches ['i_new_part'], which GEOMETRY_DENYLIST does not list")


def test_verifier_sharing_derived_crate_with_generator_fails() -> None:
    # robust is not on the fixed deny-list: it is banned because gcodile-vcarve's closure has it
    assert_fails(verify_base().dep("gcodile-verify", "robust"), "shares ['robust'] with a generator")
    assert_fails(verify_base().dep("gcodile-verify", "num-traits"), "shares ['num-traits']")


def test_shared_crate_in_shared_base_or_allowlist_passes() -> None:
    m = verify_base().dep("gcodile-ops", "serde").dep("gcodile-verify", "serde")  # serde: model's closure
    assert errors(m) == []
    m = verify_base().dep("gcodile-ops", "thiserror").dep("gcodile-verify", "thiserror")
    assert errors(m) == []
    assert "thiserror" in layers.SHARED_VERIFY_ALLOWLIST
    m = verify_base().dep("gcodile-verify", "memchr")  # not shared with a generator
    assert errors(m) == []


def test_verifier_rules_run_in_the_wasm32_pass_too() -> None:
    clean = verify_base().build()
    dirty = verify_base().dep("gcodile-verify", "gcodile-post").build()
    errs = layers.check_all(clean, dirty)
    assert errs and all(e.startswith("[wasm32-unknown-unknown]") for e in errs), errs


def test_verifier_reaches_only_model_and_dialect_in_the_workspace() -> None:
    # a workspace crate that is no generator is still outside the verifier's allowed deps (ADR 0015)
    assert layers.ALLOWED_WORKSPACE_DEPS["gcodile-verify"] == frozenset({"gcodile-model", "gcodile-dialect"})
    m = verify_base().dep("gcodile-verify", "gcodile-util").dep("gcodile-util", "gcodile-model")
    assert_fails(m, "layer rule: gcodile-verify must not depend on gcodile-util",
                 "allowed workspace deps: gcodile-dialect, gcodile-model")


def test_formats_reaches_only_model_in_the_workspace() -> None:
    assert layers.ALLOWED_WORKSPACE_DEPS["gcodile-formats"] == frozenset({"gcodile-model"})
    ok = verify_base().dep("gcodile-formats", "gcodile-model").dep("gcodile-formats", "roxmltree")
    assert errors(ok) == []
    bad = verify_base().dep("gcodile-formats", "gcodile-model").dep("gcodile-formats", "gcodile-geom")
    assert_fails(bad, "layer rule: gcodile-formats must not depend on gcodile-geom",
                 "allowed workspace deps: gcodile-model")


# -- dialect and plan ------------------------------------------------------------------------------------------------

def test_dialect_without_post_and_plan_without_verify_pass() -> None:
    m = verify_base().dep("gcodile-plan", "gcodile-model").dep("gcodile-post", "gcodile-model")
    assert errors(m) == []


def test_dialect_depending_on_post_fails() -> None:
    assert_fails(verify_base().dep("gcodile-dialect", "gcodile-post"), "gcodile-dialect must not depend on gcodile-post")


@pytest.mark.parametrize(("crate", "target"), [
    ("gcodile-model", "gcodile-dialect"),
    ("gcodile-model", "gcodile-post"),
    ("gcodile-model", "gcodile-ops"),
    ("gcodile-dialect", "gcodile-ops"),
    ("gcodile-dialect", "gcodile-vcarve"),
    ("gcodile-post", "gcodile-ops"),
    ("gcodile-post", "gcodile-vcarve"),
    ("gcodile-render", "gcodile-verify"),
    ("gcodile-render", "gcodile-ops"),
    ("gcodile-render", "gcodile-dialect"),
])
def test_model_dialect_and_post_reach_only_their_allowed_workspace_crates(crate: str, target: str) -> None:
    # before gcodile-verify exists too: the rule does not lean on the verifier check
    m = base().dep("gcodile-dialect", "gcodile-model").dep(target, "serde").dep(crate, target)
    errs = layers.check_unfiltered(m.build())
    assert any(f"layer rule: {crate} must not depend on" in e and target in e for e in errs), errs


def test_plan_depending_on_verify_fails() -> None:
    m = verify_base().dep("gcodile-plan", "gcodile-ops").dep("gcodile-ops", "gcodile-verify", "build")
    assert_fails(m, "gcodile-plan must not depend on gcodile-verify")


def test_plan_dev_dependency_on_verify_passes() -> None:
    assert errors(verify_base().dep("gcodile-plan", "gcodile-verify", "dev")) == []


def test_plan_direct_dependency_on_verify_fails_in_both_passes() -> None:
    meta = verify_base().dep("gcodile-plan", "gcodile-model").dep("gcodile-plan", "gcodile-verify").build()
    for errs in (layers.check_unfiltered(meta), layers.check_wasm32(meta)):
        assert any("gcodile-plan must not depend on gcodile-verify" in e for e in errs), errs


def test_plan_is_a_core_crate() -> None:
    # pure data in layer 2 (gcodile-plan): fenced like every core crate, no Python, no JS, no leaf crate
    m = verify_base().dep("gcodile-plan", "gcodile-model").dep("gcodile-plan", "gcodile-py")
    assert_fails(m, "core crate gcodile-plan is not WebAssembly-clean", "gcodile-py (leaf crate)")
