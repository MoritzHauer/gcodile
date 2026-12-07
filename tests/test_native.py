"""Native dispatch and pure-Python fallback hook (`gcodile/_native.py`)."""
from __future__ import annotations

import gzip
import importlib
import itertools
import json
import math
import os
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gcodile import _native, vcarve
from gcodile.toolpath import Move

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

    native_mod = _installed_native()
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


def _moves(*spec: tuple[float, float, float, float | None]) -> list[Move]:
    return [Move(float(x), float(y), float(z), None if f is None else float(f)) for x, y, z, f in spec]


def test_simplify_dispatches_to_the_kernel_and_picks_the_callers_moves(monkeypatch):
    calls: list[tuple[Any, ...]] = []

    def fake_simplify(points, tan, tol):
        calls.append((points, tan, tol))
        return [0, 2]

    monkeypatch.setitem(sys.modules, "_gcodile_native", _fake_module(simplify=fake_simplify))
    moves = _moves((0, 0, 5, None), (1, 0, 0, 100), (2, 0, 0, 100), (3, 0, 0, 100))
    out = vcarve.simplify(moves, 0.5)
    assert out == [moves[0], moves[2]] and out[1] is moves[2]
    assert calls == [([(0.0, 0.0, 5.0, None), (1.0, 0.0, 0.0, 100.0), (2.0, 0.0, 0.0, 100.0),
                       (3.0, 0.0, 0.0, 100.0)], 0.5, vcarve.SIMPLIFY)]
    assert all(type(v) is float for v in calls[0][1:])

    # no moves, a tan Python would reject, or the kernel switched off: the Python code runs
    assert vcarve.simplify([], 0.5) == []
    rapids = _moves((0, 0, 5, None), (1, 0, 5, None))
    for tan in (0.0, -0.0, -1.0, math.nan, math.inf, -math.inf):
        assert vcarve.simplify(rapids, tan) == rapids
    with pytest.raises(ZeroDivisionError):
        vcarve.simplify(moves, 0.0)
    python = [moves[0], moves[1], moves[3]]     # the plunge's corner stays, the point on the straight line goes
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "simplify")
    assert vcarve.simplify(moves, 0.5) == python
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "")
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    assert vcarve.simplify(moves, 0.5) == python
    assert len(calls) == 1


def _assert_simplify_parity(native_mod: Any, monkeypatch: pytest.MonkeyPatch, moves: list[Move], tan: float,
                            tol: float, exact: bool = True) -> list[Move]:
    """The kernel's kept indices pick the moves the Python code keeps, and `vcarve.simplify` dispatches to it.

    `exact=False` (real, curved toolpaths) also accepts a Douglas-Peucker tie that went the other way, by ADR 0016:
    numpy's BLAS `@` may fuse multiply-adds and differ from the kernel by an ULP, which on a symmetric arc can pick
    the other of two points that are off the chord by the same amount. Synthetic cases stay exact."""
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    ref = vcarve.simplify(moves, tan, tol)
    kept = native_mod.simplify([(m.x, m.y, m.z, m.feed) for m in moves], tan, tol)
    assert kept == sorted(set(kept))
    got = [moves[k] for k in kept]
    if exact:
        assert got == ref
    elif got != ref:
        _assert_tie_shift_only(moves, kept, ref, tan, tol)
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert vcarve.simplify(moves, tan, tol) == got
    return ref


def _assert_tie_shift_only(moves: list[Move], kept: list[int], ref: list[Move], tan: float, tol: float) -> None:
    """ADR 0016's rule for a run a tie shifted: the same rapids, ends and feeds, a move count within max(2, 1 %),
    and the kernel's result still a valid simplification, every left-out move within `tol` of its chord."""
    got = [moves[k] for k in kept]
    assert got[0] == ref[0] and got[-1] == ref[-1]
    assert [m for m in got if m.feed is None] == [m for m in ref if m.feed is None]
    assert {m.feed for m in got} == {m.feed for m in ref}
    assert abs(len(got) - len(ref)) <= max(2, len(ref) // 100)
    a = np.array([(m.x / tan, m.y / tan, m.z) for m in moves])
    for lo, hi in itertools.pairwise(kept):
        if hi - lo < 2:
            continue
        assert all(moves[k].feed is not None and moves[k].feed == moves[hi].feed for k in range(lo + 1, hi + 1))
        delta = a[hi] - a[lo]
        den = float(delta @ delta)
        u = np.clip((a[lo + 1:hi] - a[lo]) @ delta / den, 0, 1) if den > 0 else np.zeros(hi - lo - 1)
        err = np.linalg.norm(a[lo + 1:hi] - (a[lo] + u[:, None] * delta), axis=1)
        assert float(err.max()) <= tol * (1 + 1e-9) + 1e-15


def _noisy_moves(seed: int, n: int = 600) -> list[Move]:
    """Runs of nearly straight feed moves with ripples around the tolerance, feed changes and rapids between."""
    rng = np.random.default_rng(seed)
    out: list[Move] = []
    x = y = 0.0
    for _ in range(n):
        r = rng.random()
        if r < 0.03:
            out.append(Move(x, y, 5.0))
            x, y = float(rng.uniform(0, 50)), float(rng.uniform(0, 50))
            out.append(Move(x, y, 5.0))
            continue
        x += float(rng.uniform(0.0, 0.2))
        y += float(rng.choice([0.0, 0.0, 1e-5, -1e-5, 1e-4, 0.05]))
        z = -1.0 + float(rng.choice([0.0, 0.0, 5e-5, -5e-5, 2e-4, -0.3]))
        feed = 400.0 if r < 0.9 else 250.0
        out.append(Move(x, y, z, feed))
    return out


def test_installed_native_simplify_matches_python_on_synthetic_moves(monkeypatch):
    from test_vcarve import SIMPLIFY_CASES

    native_mod = _installed_native()
    for moves, tan, tol, expected in SIMPLIFY_CASES.values():
        want = [moves[k] for k in expected]
        assert _assert_simplify_parity(native_mod, monkeypatch, moves, tan, tol) == want
        # the per-kernel switch, against the real wheel: GCODILE_NATIVE=1 is still set, simplify alone runs in Python
        monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "simplify")
        assert _native.kernel("simplify") is None
        assert vcarve.simplify(moves, tan, tol) == want
        monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    for seed in range(8):
        moves = _noisy_moves(seed)
        for tan in (0.2679491924311227, 0.5773502691896257, 1.0):     # tan of 15, 30 and 45 degrees
            for tol in (vcarve.SIMPLIFY, 0.001, 0.05):
                _assert_simplify_parity(native_mod, monkeypatch, moves, tan, tol)

    for tan in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match="tan must be finite"):
            native_mod.simplify([(0.0, 0.0, 0.0, None)], tan, vcarve.SIMPLIFY)
    assert native_mod.simplify([], 1.0, vcarve.SIMPLIFY) == []


def test_installed_native_simplify_matches_python_on_a_real_v_carve(monkeypatch):
    """The moves the V-carve hands to `simplify` (captured while it carves a notched plate) and star-clear's recorded
    toolpaths, simplified again with coarser tolerances so that points really go."""
    from test_vcarve import MACHINE, NOTCH, STOCK, TOOLS

    from gcodile import Job

    native_mod = _installed_native()
    captured: list[tuple[list[Move], float]] = []
    original = vcarve.simplify

    def recording(moves, tan, tol=vcarve.SIMPLIFY):
        captured.append((list(moves), tan))
        return original(moves, tan, tol)

    monkeypatch.setattr(vcarve, "simplify", recording)
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    vcarve.VCarve(NOTCH, "v-60deg-1f", 1.72).generate(Job("carve", MACHINE, STOCK, tools=TOOLS))
    monkeypatch.setattr(vcarve, "simplify", original)
    total = sum(len(m) for m, _ in captured)
    assert captured and total > 100
    kept = 0
    for moves, tan in captured:
        for tol in (vcarve.SIMPLIFY, 0.002):
            kept += len(_assert_simplify_parity(native_mod, monkeypatch, moves, tan, tol, exact=False))
    assert kept < 2 * total

    _assert_recorded_goldens_parity(native_mod, monkeypatch, "star-clear")


def _assert_recorded_goldens_parity(native_mod: Any, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    from gcodile.model import Toolpath, from_dict

    doc = json.loads(gzip.decompress((GOLDEN_DIR / case / "toolpaths.json.gz").read_bytes()))
    n = 0
    for entry in doc["files"]:
        for tp_dict in entry["toolpaths"]:
            moves = from_dict(Toolpath, tp_dict).moves
            n += len(moves)
            for tol in (vcarve.SIMPLIFY, 0.001, 0.01):
                _assert_simplify_parity(native_mod, monkeypatch, moves, 0.5773502691896257, tol, exact=False)
    assert n > 1000


def test_installed_native_simplify_matches_python_on_b2_goldens(monkeypatch):
    native_mod = _installed_native()
    for case in ("b2-vcarve-plain", "b2-vcarve-clear"):
        _assert_recorded_goldens_parity(native_mod, monkeypatch, case)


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
