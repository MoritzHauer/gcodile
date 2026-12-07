"""Native dispatch and pure-Python fallback hook (`gcodile/_native.py`)."""
from __future__ import annotations

import importlib
import json
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from gcodile import _native

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = ROOT / "tests" / "golden"
# read before the autouse fixture clears the switches: GCODILE_NATIVE=1 (the test-native CI job) needs the wheel
NATIVE_REQUIRED = os.environ.get("GCODILE_NATIVE", "").strip().lower() in ("1", "on")


@pytest.fixture(autouse=True)
def reset_native_state(monkeypatch):
    _native._reset()
    monkeypatch.delenv("GCODILE_NATIVE", raising=False)
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE", raising=False)
    yield
    _native._reset()


def _fake_module(abi: int | None = _native.EXPECTED_ABI, **attrs) -> types.ModuleType:
    mod = types.ModuleType("_gcodile_native")
    if abi is not None:
        mod.ABI_VERSION = abi  # type: ignore[attr-defined]
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


def test_auto_without_extension_falls_back_silently(monkeypatch):
    monkeypatch.setitem(sys.modules, "_gcodile_native", None)
    assert _native.EXPECTED_ABI == 1
    assert _native.load() is None
    assert not _native.available()
    assert _native.kernel("parse") is None


def test_require_mode_raises_when_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "_gcodile_native", None)
    for val in ("1", "on"):
        _native._reset()
        monkeypatch.setenv("GCODILE_NATIVE", val)
        with pytest.raises(RuntimeError, match="_gcodile_native"):
            _native.load()


def test_off_mode_skips_installed_extension(monkeypatch):
    fake = _fake_module(parse=lambda text: text)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)
    for val in ("0", "off"):
        monkeypatch.setenv("GCODILE_NATIVE", val)
        assert _native.load() is None
        assert not _native.available()
        assert _native.kernel("parse") is None


def test_valid_extension_dispatches_and_honors_disable(monkeypatch):
    fn_parse = lambda text: text
    fn_sweep = lambda x: x
    fake = _fake_module(parse=fn_parse, sweep=fn_sweep)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)

    assert _native.load() is fake
    assert _native.available()
    assert _native.kernel("parse") is fn_parse
    assert _native.kernel("sweep") is fn_sweep

    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", " parse , unknown ")
    assert _native.kernel("parse") is None
    assert _native.kernel("sweep") is fn_sweep

    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert _native.kernel("parse") is None
    assert _native.kernel("sweep") is fn_sweep


def test_abi_mismatch_warns_in_auto_and_raises_in_require(monkeypatch):
    fake = _fake_module(abi=999, parse=lambda text: text)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)

    with pytest.warns(RuntimeWarning, match="ABI_VERSION"):
        assert _native.load() is None
    assert not _native.available()

    monkeypatch.setenv("GCODILE_NATIVE", "1")
    with pytest.raises(RuntimeError, match="ABI_VERSION"):
        _native.load()


def test_missing_kernel_warns_in_auto_and_raises_in_require(monkeypatch):
    fake = _fake_module(parse=lambda text: text)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)

    with pytest.warns(RuntimeWarning, match="missing kernel 'sweep'"):
        assert _native.kernel("sweep") is None

    monkeypatch.setenv("GCODILE_NATIVE", "1")
    with pytest.raises(RuntimeError, match="does not export kernel 'sweep'"):
        _native.kernel("sweep")


def test_invalid_mode_raises_value_error(monkeypatch):
    monkeypatch.setenv("GCODILE_NATIVE", "bogus")
    with pytest.raises(ValueError, match="invalid GCODILE_NATIVE"):
        _native.load()


def test_installed_native_extension_roundtrips_goldens_and_finding_codes(monkeypatch):
    """The real `_gcodile_native`, when installed (required under GCODILE_NATIVE=1): ABI, codes, golden inputs."""
    from jsonschema import Draft202012Validator

    from gcodile.model import FINDING_CODES, load_model_schema

    try:
        native_mod: Any = importlib.import_module("_gcodile_native")
    except ImportError:
        if NATIVE_REQUIRED:
            pytest.fail("GCODILE_NATIVE=1 is set but '_gcodile_native' is not installed")
        pytest.skip("_gcodile_native wheel is not installed in this pure-Python environment")

    assert native_mod.ABI_VERSION == _native.EXPECTED_ABI
    assert _native.load() is native_mod
    assert _native.available()

    monkeypatch.setenv("GCODILE_NATIVE", "0")
    assert _native.load() is None
    assert not _native.available()

    monkeypatch.setenv("GCODILE_NATIVE", "1")
    _native._reset()
    with pytest.raises(RuntimeError, match="does not export kernel 'nonexistent_kernel'"):
        _native.kernel("nonexistent_kernel")

    assert dict(native_mod.all_finding_codes()) == FINDING_CODES

    manifest = json.loads((GOLDEN_DIR / "manifest.json").read_text(encoding="utf-8"))
    cases = sorted(manifest["cases"])
    assert cases
    assert sorted(p.parent.name for p in GOLDEN_DIR.glob("*/input.json")) == cases
    validator = Draft202012Validator(load_model_schema())
    for case in cases:
        raw = (GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8")
        parsed = json.loads(native_mod.model_roundtrip_json(raw))
        validator.validate(parsed)
        assert parsed == json.loads(raw), f"round-trip mismatch on {case}"

    with pytest.raises(ValueError, match="invalid JSON"):
        native_mod.model_roundtrip_json("{not json")
    with pytest.raises(ValueError, match="unknown field `tab`"):
        native_mod.model_roundtrip_json(
            '{"kind": "profile", "shape": {"outer": {"points": []}, "holes": []}, "tool": "t", "depth": 1,'
            ' "tab": null}',
            "OperationSpec",
        )
    with pytest.raises(ValueError, match="unknown variant"):
        native_mod.model_roundtrip_json('{"id": "t", "type": "conical", "diameter": 6, "flutes": 1,'
                                        ' "flute_length": 5}', "Tool")
    with pytest.raises(ValueError, match="unknown model kind"):
        native_mod.model_roundtrip_json("{}", "NotAType")


def _installed_native() -> Any:
    try:
        return importlib.import_module("_gcodile_native")
    except ImportError:
        if NATIVE_REQUIRED:
            pytest.fail("GCODILE_NATIVE=1 is set but '_gcodile_native' is not installed")
        pytest.skip("_gcodile_native wheel is not installed in this pure-Python environment")


def test_installed_native_extension_roundtrips_every_python_model_type():
    """Every Python `to_dict()` payload, each `*Spec` operation on its own included, survives the Rust model."""
    from test_model import _validate_def, model_samples

    from gcodile.model import InputError, load_model_schema, to_dict

    native_mod = _installed_native()
    ms = load_model_schema()
    cases, _, _ = model_samples()
    for def_name, _cls, inst in cases:
        raw = json.loads(json.dumps(to_dict(inst)))
        out = json.loads(native_mod.model_roundtrip_json(json.dumps(raw), def_name))
        _validate_def(ms, def_name, out)
        assert out == raw, f"round-trip mismatch on {def_name}"

    profile = json.dumps(to_dict(next(inst for name, _, inst in cases if name == "ProfileSpec")))
    with pytest.raises(ValueError, match="kind mismatch: expected a PocketSpec, got a ProfileSpec"):
        native_mod.model_roundtrip_json(profile, "PocketSpec")
    with pytest.raises(ValueError, match="at least 1"):
        native_mod.model_roundtrip_json('{"count": 0, "width": 6, "height": 1.5}', "TabsSpec")

    # Python's InputError still emits the legacy alias "INPUT" (ADR 0010): accepted and kept verbatim
    legacy = to_dict(InputError("no such tool").finding())
    assert json.loads(native_mod.model_roundtrip_json(json.dumps(legacy), "Finding")) == legacy
    with pytest.raises(ValueError, match="unknown finding code"):
        native_mod.model_roundtrip_json('{"level": "ERROR", "text": "x", "code": "NOT_A_CODE"}', "Finding")
