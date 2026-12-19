"""Native dispatch and pure-Python fallback hook (`gcodile/_native.py`), and the kernels against the Python code."""
from __future__ import annotations

import gzip
import importlib
import itertools
import json
import math
import os
import re
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gcodile import _native, heightmap, sweep, vcarve
from gcodile.job import resolved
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
    vcarve.VCarve(NOTCH, "v-60deg-1f", 1.72).generate(resolved(Job("carve", MACHINE, STOCK, tools=TOOLS)))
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


# ---------------------------------------------------------------- kernel `parse` (gcodile-dialect, ADR 0013)

# golden cases whose G-code reads in well under a second both ways; the rest (the inlay pair, the V-carves, the
# star) holds files of up to 190 000 lines and is compared in the `slow` test
SMALL_GOLDENS = frozenset({"checker-adversarial", "heart-profile", "pocket-and-trace"})


def _golden_gcode(small: bool) -> list[tuple[str, str, bool]]:
    """(where, G-code, strict) of the frozen golden G-code of the small cases (`small`) or of all others: each
    `expected*.nc.gz` read both ways, and every `checker-adversarial` sub-case (with its `before` files) as
    recorded."""
    out: list[tuple[str, str, bool]] = []
    for p in sorted(GOLDEN_DIR.glob("*/expected*.nc.gz")):
        if (p.parent.name in SMALL_GOLDENS) != small:
            continue
        text = gzip.decompress(p.read_bytes()).decode("ascii")
        out += [(f"{p.parent.name}/{p.name}", text, False), (f"{p.parent.name}/{p.name} strict", text, True)]
    if small:
        cases = json.loads((GOLDEN_DIR / "checker-adversarial" / "cases.json").read_text(encoding="utf-8"))["cases"]
        assert len(cases) == 25
        for case in cases:
            out.append((f"checker-adversarial/{case['name']}", case["nc"], case["strict"]))
            out += [(f"checker-adversarial/{case['name']} before {i}", b["nc"], False)
                    for i, b in enumerate(case.get("before") or [])]
    return out


def _native_matches_python(monkeypatch, files: list[tuple[str, str, bool]]) -> None:
    from gcodile import gcode

    for where, text, strict in files:
        monkeypatch.setenv("GCODILE_NATIVE", "1")
        native = gcode.parse(text, strict)
        monkeypatch.setenv("GCODILE_NATIVE", "0")
        _assert_same_program(native, gcode._parse(text, strict, gcode._GRBL), where)


def _same(a: float, b: float) -> bool:
    # arc points go through sin/cos: allow the last bits of a libm other than numpy's; everything else is exact
    return float(a) == float(b) or abs(float(a) - float(b)) <= 1e-9


def _assert_same_program(got: Any, want: Any, where: str) -> None:
    assert got.problems == want.problems, where
    assert got.notes == want.notes, where
    assert got.seen == want.seen, where
    assert got.spindle == want.spindle, where
    assert got.lengths == want.lengths, where
    assert len(got.segments) == len(want.segments), where
    for s, t in zip(got.segments, want.segments):
        assert (s.rapid, s.feed, s.line) == (t.rapid, t.feed, t.line), where
        assert all(_same(a, b) for a, b in zip((*s.start, *s.end), (*t.start, *t.end))), (where, s, t)


def test_native_parse_matches_python_on_the_small_goldens(monkeypatch):
    """`gcode.parse` reads the small golden files (all 25 checker-adversarial sub-cases, two milling cases) the same
    with the Rust kernel (GCODILE_NATIVE=1) as the Python reader; GCODILE_NATIVE_DISABLE=parse keeps it in Python.
    The large golden files: `test_native_parse_matches_python_on_the_large_goldens` (slow)."""
    from gcodile import gcode

    native_mod = _installed_native()
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert _native.kernel("parse") is native_mod.parse
    # the two tests together cover every golden case that holds G-code: six milling cases, the inlay pair and
    # checker-adversarial (the ninth, medial-and-geos-edge, has none)
    with_gcode = {p.parent.name for p in GOLDEN_DIR.glob("*/expected*.nc.gz")} | {"checker-adversarial"}
    manifest = json.loads((GOLDEN_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert with_gcode == set(manifest["cases"]) - {"medial-and-geos-edge"}
    assert with_gcode > SMALL_GOLDENS
    _native_matches_python(monkeypatch, _golden_gcode(small=True))

    # GCODILE_NATIVE_DISABLE=parse: the kernel is not called, the Python reader gives the same program
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "parse")
    assert _native.kernel("parse") is None
    calls: list[tuple] = []
    monkeypatch.setattr(native_mod, "parse", lambda *a: calls.append(a))
    text = "G21 G90\nG0 Z5\nG1 X1 Y1 F100\nG2 X2 Y2 I1 J0\nM2\n"
    _assert_same_program(gcode.parse(text, True), gcode._parse(text, True, gcode._GRBL), "disabled")
    assert calls == []


def test_native_parse_matches_python_on_the_large_goldens(monkeypatch):
    """As `test_native_parse_matches_python_on_the_small_goldens`, on every other golden file (slow: the inlay
    pair alone is 190 000 lines)."""
    _installed_native()
    files = _golden_gcode(small=False)
    assert files
    _native_matches_python(monkeypatch, files)


def test_native_parse_reads_only_ascii_digits_like_python(monkeypatch):
    """A Unicode decimal digit (Arabic-Indic, superscript, full-width) is no number to either reader: the word is
    not understood, in the strict reading too, and the two readers agree to the last problem."""
    from gcodile import gcode

    _installed_native()
    text = ("G21 G90\nG0 Z5\nG0 X١\nG1 X² F100\nG1 X1 Y３ F100\nG1 X1 F١٠٠\n"
            "G4 P٣\nM2\n")
    want = gcode._parse(text, False, gcode._GRBL)
    assert "line 3: not understood: 'G0 X١'" in want.problems
    assert all(s.end[1] == 0.0 for s in want.segments)         # Y３ never moved Y
    _native_matches_python(monkeypatch, [("unicode digits", text, False), ("unicode digits strict", text, True)])


def test_native_parse_kernel_shape_and_fallbacks(monkeypatch):
    from dataclasses import replace

    from gcodile import gcode
    from gcodile.dialect import load_dialect

    native_mod = _installed_native()
    grbl = load_dialect("grbl")
    segments, problems, notes, seen, spindle, lengths = native_mod.parse(
        "G21 G90\nG0 Z5\nM3 S1000\nG1 X1 F100 A2\nG2 X2 R1\n", False, grbl.source)
    assert segments[0] == ((0.0, 0.0, 0.0), (0.0, 0.0, 5.0), True, None, 2)
    assert segments[1] == ((0.0, 0.0, 5.0), (1.0, 0.0, 5.0), False, 100.0, 4)
    assert problems == ["line 5: arcs with R are not supported"]
    assert notes == ["line 4: word A2 ignored"]
    assert sorted(seen) == ["G0", "G1", "G2", "G21", "G90", "M3"] and spindle == [1000.0]
    assert lengths == [7, 5, 8, 13, 8]
    with pytest.raises(ValueError, match="schema"):
        native_mod.parse("G0 X1\n", False, grbl.source.replace("schema = 1", "schema = 2"))

    # a hand-built dialect (no TOML text) and a replaced `_arc` stay in Python, even with GCODILE_NATIVE=1
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    calls: list[tuple] = []
    monkeypatch.setattr(native_mod, "parse", lambda *a: calls.append(a))
    assert gcode.parse("G21 G90\nG0 X1\n", dialect=replace(grbl, source="")).segments
    monkeypatch.setattr(gcode, "_arc", lambda *a, **kw: gcode._ARC(*a, **kw))
    assert gcode.parse("G21 G90\nG0 X1\nG2 X2 I0.5\n").segments
    assert calls == []


# ---------------------------------------------------------------- kernels `heightmap`, `sweep_*` (gcodile-verify, ADR 0015)

def _mill_tools() -> dict[str, Any]:
    from gcodile.config import load_tools

    return load_tools("mill")


def _program(text: str) -> Any:
    from gcodile import gcode

    return gcode._parse(text, False, gcode._GRBL)


def _wander(seed: int, n: int = 40, zmin: float = -3.0) -> Any:
    """Feed moves of up to 10 mm wandering over a 60 x 60 stock, partly above the top and partly beside the stock."""
    rng = np.random.default_rng(seed)
    x, y = 10.0, 10.0
    lines = ["G21 G90", "G0 Z5", "G0 X10 Y10", "G1 Z-1 F300"]
    for _ in range(n):
        x = float(np.clip(x + rng.uniform(-7, 7), -5, 65))
        y = float(np.clip(y + rng.uniform(-7, 7), -5, 65))
        lines.append(f"G1 X{x:.3f} Y{y:.3f} Z{rng.uniform(zmin, 0.5):.3f} F600")
    return _program("\n".join([*lines, "G0 Z5", "M2", ""]))


def _grooves(z: float, rows: int = 6, x0: float = 10.0, x1: float = 50.0) -> Any:
    """Back-and-forth grooves at depth z, 3 mm apart, plunged and ramped."""
    lines = ["G21 G90", "G0 Z5", f"G0 X{x0} Y10", f"G1 Z{z} F300"]
    for k in range(rows):
        y = 10 + 3 * k
        lines += [f"G1 X{x1 if k % 2 == 0 else x0} Y{y} F600", f"G1 Y{y + 3} Z{z - 0.1 * k:.2f}"]
    return _program("\n".join([*lines, "G0 Z5", "M2", ""]))


def _py_and_native(monkeypatch: pytest.MonkeyPatch, fn: Any) -> tuple[Any, Any]:
    """`fn()` with the Python code (GCODILE_NATIVE=0) and with the wheel's kernels (GCODILE_NATIVE=1)."""
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    ref = fn()
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    got = fn()
    monkeypatch.delenv("GCODILE_NATIVE")
    return ref, got


def _assert_close(got: np.ndarray, want: np.ndarray, tol: float, where: str) -> None:
    assert got.shape == want.shape, where
    if tol == 0.0:
        np.testing.assert_array_equal(got, want, err_msg=where)
    else:
        assert float(np.max(np.abs(got - want), initial=0.0)) <= tol, where


def _assert_heightmap_parity(monkeypatch: pytest.MonkeyPatch, prog: Any, stock: Any, tool: Any, res: float,
                             tol: float = 0.0, where: str = "") -> None:
    """`depth_and_surface` and `simulate` give the same with the kernel as in numpy: exactly on synthetic cases,
    within `tol` (ADR 0015: 0.001 mm) on golden files; the deepest pass's line always the same."""
    (wr, hr, er), (wg, hg, eg) = _py_and_native(monkeypatch, lambda: heightmap.depth_and_surface(prog, stock, tool, res))
    assert eg == er, where
    assert isinstance(wg[0], float) and isinstance(wg[1], int)
    assert wg[1] == wr[1] and abs(wg[0] - wr[0]) <= tol, (where, wg, wr)
    _assert_close(hg, hr, tol, where)
    sr, sg = _py_and_native(monkeypatch, lambda: heightmap.simulate(prog, stock, tool, res)[0])
    _assert_close(sg, sr, tol, where)
    _assert_close(sg, hg, 0.0, where)


def _assert_engagement_parity(monkeypatch: pytest.MonkeyPatch, prog: Any, stock: Any, tool: Any, limit: float,
                              before: list[tuple[Any, Any]], tol: float = 0.0, where: str = "") -> tuple[float, int]:
    """`check.vbit_engagement` (the sweep surface of `before`, then the engagement) and `sweep.engagement` itself give
    the same with the kernels as in numpy."""
    from gcodile.check import vbit_engagement

    ref, got = _py_and_native(monkeypatch, lambda: vbit_engagement(prog, stock, tool, limit, before))
    assert got[1] == ref[1] and abs(got[0] - ref[0]) <= tol, (where, got, ref)

    c = sweep.cuts(prog, tool)
    if not len(c):
        return ref
    lo = np.minimum(c.a[:, :2].min(axis=0), c.b[:, :2].min(axis=0)) - 3
    nx, ny = (int(v) for v in np.ceil((np.maximum(c.a[:, :2].max(axis=0), c.b[:, :2].max(axis=0)) + 3 - lo) / 0.1))
    start = np.zeros((ny, nx))
    if before:
        earlier = sweep.join([sweep.cuts(p, t) for p, t in before])
        sr, sg = _py_and_native(monkeypatch, lambda: sweep.surface(earlier, lo[0], lo[1], 0.1, nx, ny))
        _assert_close(sg, sr, tol, f"{where} surface")
        start = sr
    for batch in (64, 1):
        er, eg = _py_and_native(monkeypatch,
                                lambda batch=batch: sweep.engagement(c, start, lo[0], lo[1], 0.1, limit, batch))
        assert eg[1] == er[1] and abs(eg[0] - er[0]) <= tol, (where, batch, eg[:2], er[:2])
        _assert_close(eg[2], er[2], tol, f"{where} after, batch {batch}")
    assert not np.shares_memory(eg[2], start)
    return ref


def test_heightmap_dispatches_to_the_kernel_in_place(monkeypatch):
    from dataclasses import replace

    from gcodile import Stock
    from gcodile.model.errors import Unsupported

    calls: list[tuple[Any, ...]] = []

    def fake_heightmap(h, *args):
        calls.append((h, *args))
        h[0, 0] = -42.0
        return 1.5, 7

    monkeypatch.setitem(sys.modules, "_gcodile_native", _fake_module(heightmap=fake_heightmap))
    tools = _mill_tools()
    flat, v60 = tools["flat-4mm-2f"], tools["v-60deg-1f"]
    stock = Stock(60, 60, 10)
    prog = _program("G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20\nG0 Z5\n")
    worst, h, extent = heightmap.depth_and_surface(prog, stock, flat, 0.5)
    assert worst == (1.5, 7) and h[0, 0] == -42.0
    (got_h, got_extent, segs, lines, kind, diameter, angle, tip, res, track), = calls
    assert got_h is h and got_extent == extent and all(type(v) is float for v in got_extent)
    assert segs.dtype == np.float64 and segs.flags.c_contiguous and segs.shape == (len(prog.segments), 6)
    np.testing.assert_array_equal(segs[2], [10, 10, 5, 10, 10, -1])
    assert lines.dtype == np.int64 and lines.tolist() == [s.line for s in prog.segments]
    assert (kind, diameter, angle, tip, res, track) == ("flat", flat.diameter, flat.angle, flat.tip_flat, 0.5, True)
    h, _ = heightmap.simulate(prog, stock, v60, 0.25)
    assert calls[-1][4:] == ("vbit", v60.diameter, float(v60.angle), float(v60.tip_flat), 0.25, False)
    assert h[0, 0] == -42.0

    # a grid the kernel cannot write in place, or a cutter without a kernel: the numpy code (which raises for it)
    small = (0.0, 30.0, 0.0, 20.0)
    heightmap._carve(np.zeros((40, 60), dtype=np.float32), small, prog, flat, 0.5)
    heightmap._carve(np.zeros((60, 40)).T, small, prog, flat, 0.5)
    frozen = np.zeros((40, 60))
    frozen.flags.writeable = False
    with pytest.raises(ValueError, match="read-only"):
        heightmap._carve(frozen, small, prog, flat, 0.5)
    with pytest.raises(Unsupported, match="vbit"):
        heightmap.simulate(prog, stock, replace(v60, angle=None), 0.5)
    assert len(calls) == 2

    # switched off, per kernel or altogether: the numpy code
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "heightmap")
    want = heightmap.depth_and_surface(prog, stock, flat, 0.5)
    assert want[0] == (1.0, 4)
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    again = heightmap.depth_and_surface(prog, stock, flat, 0.5)
    assert again[0] == want[0] and np.array_equal(again[1], want[1])
    assert len(calls) == 2


def test_sweep_dispatches_to_the_kernels(monkeypatch):
    calls: dict[str, list[tuple[Any, ...]]] = {"engagement": [], "surface": []}

    def fake_engagement(*args):
        calls["engagement"].append(args)
        return 0.5, 3, np.full(args[5].shape, -1.0)

    def fake_surface(*args):
        calls["surface"].append(args)
        return np.full((args[-1], args[-2]), -2.0)

    monkeypatch.setitem(sys.modules, "_gcodile_native",
                        _fake_module(sweep_engagement=fake_engagement, sweep_surface=fake_surface))
    v60 = _mill_tools()["v-60deg-1f"]
    c = sweep.cuts(_program("G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20\nG0 Z5\n"), v60)
    before = np.zeros((30, 40))
    bite, line, after = sweep.engagement(c, before, 5.0, 5.0, 0.5, 1.0)
    assert (bite, line) == (0.5, 3) and type(bite) is float and type(line) is int and after[0, 0] == -1.0
    (a, b, r, inv_t, lines, got_before, x0, y0, cell, limit, batch), = calls["engagement"]
    for arr in (a, b, r, inv_t, got_before):
        assert arr.dtype == np.float64 and arr.flags.c_contiguous
    assert a.shape == b.shape == (len(c), 3) and lines.dtype == np.int64 and lines.tolist() == c.line.tolist()
    assert (x0, y0, cell, limit, batch) == (5.0, 5.0, 0.5, 1.0, 64)
    assert sweep.engagement(c, before, 5.0, 5.0, 0.5, 1.0, batch=1)[:2] == (0.5, 3)
    assert calls["engagement"][-1][-1] == 1

    s = sweep.surface(c, 0.0, 0.0, 0.1, 7, 5)
    assert s.shape == (5, 7) and s[0, 0] == -2.0
    assert calls["surface"][0][5:] == (0.0, 0.0, 0.1, 7, 5)

    # switched off, per kernel or altogether: the numpy code
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "sweep_engagement,sweep_surface")
    want = sweep.engagement(c, before, 5.0, 5.0, 0.5, 1.0)
    assert want[1] == 5 and 0.5 < want[0] < 1.0     # the groove, its centre line a quarter cell off the points
    assert np.array_equal(sweep.surface(c, 0.0, 0.0, 0.1, 7, 5), np.zeros((5, 7)))
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    again = sweep.engagement(c, before, 5.0, 5.0, 0.5, 1.0)
    assert again[:2] == want[:2] and np.array_equal(again[2], want[2])
    assert len(calls["engagement"]) == 2 and len(calls["surface"]) == 1


def test_native_heightmap_matches_python(monkeypatch):
    """The kernel cuts the same surface and finds the same deepest pass as the numpy code, bit for bit: flat, ball
    and V-bit (pointed and with a flat tip), two grid steps, long wandering moves over and beside the stock."""
    from dataclasses import replace

    from gcodile import Stock

    native_mod = _installed_native()
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert _native.kernel("heightmap") is native_mod.heightmap
    tools = _mill_tools()
    flat, v60 = tools["flat-4mm-2f"], tools["v-60deg-1f"]
    ball = replace(flat, id="ball-4mm", type="ball")
    cutters = [flat, ball, replace(v60, tip_flat=0.0), replace(v60, tip_flat=0.4)]
    stock = Stock(60, 60, 10)
    for seed, tool in enumerate(cutters):
        for res in (0.5, 0.3):
            _assert_heightmap_parity(monkeypatch, _wander(seed), stock, tool, res, where=f"{tool.id} {res}")
        _assert_heightmap_parity(monkeypatch, _grooves(-1.5), stock, tool, 0.25, where=f"{tool.id} grooves")
    # nothing below the top, and a file without moves
    _assert_heightmap_parity(monkeypatch, _grooves(0.5), stock, flat, 0.5)
    _assert_heightmap_parity(monkeypatch, _program("G21 G90\nM2\n"), stock, flat, 0.5)

    with pytest.raises(ValueError, match="C-contiguous"):
        native_mod.heightmap(np.zeros((10, 10)).T, (0.0, 1.0, 0.0, 1.0), np.zeros((0, 6)),
                             np.zeros(0, dtype=np.int64), "flat", 2.0, None, 0.0, 0.1, False)
    with pytest.raises(ValueError, match="not implemented"):
        native_mod.heightmap(np.zeros((10, 10)), (0.0, 1.0, 0.0, 1.0), np.zeros((0, 6)),
                             np.zeros(0, dtype=np.int64), "vbit", 2.0, None, 0.0, 0.1, False)


def test_native_sweep_matches_python(monkeypatch):
    """The exact surface and the V-bit engagement come out the same from the kernels as from numpy: V grooves on
    fresh stock and on a flat pocket left before them, batches of 64 and of one, limits that split them."""
    from gcodile import Stock

    native_mod = _installed_native()
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert _native.kernel("sweep_engagement") is native_mod.sweep_engagement
    assert _native.kernel("sweep_surface") is native_mod.sweep_surface
    tools = _mill_tools()
    flat, v60 = tools["flat-4mm-2f"], tools["v-60deg-1f"]
    stock = Stock(60, 60, 10)
    pocket = _grooves(-1.0, rows=8, x0=8.0, x1=52.0)
    for limit in (0.3, 1.0, 5.0):
        _assert_engagement_parity(monkeypatch, _grooves(-1.6), stock, v60, limit, [], where=f"fresh {limit}")
        _assert_engagement_parity(monkeypatch, _grooves(-1.6), stock, v60, limit, [(pocket, flat)],
                                  where=f"pocket {limit}")
    for seed in range(3):
        _assert_engagement_parity(monkeypatch, _wander(seed, zmin=-2.0), stock, v60, 0.5, [(_wander(9), flat)],
                                  where=f"wander {seed}")

    with pytest.raises(ValueError, match="batch"):
        native_mod.sweep_engagement(np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0), np.zeros(0),
                                    np.zeros(0, dtype=np.int64), np.zeros((2, 2)), 0.0, 0.0, 0.1, 1.0, 0)
    with pytest.raises(ValueError, match="negative line"):
        native_mod.sweep_surface(np.zeros((1, 3)), np.zeros((1, 3)), np.zeros(1), np.zeros(1),
                                 np.array([-1], dtype=np.int64), 0.0, 0.0, 0.1, 2, 2)


def test_native_verify_kernels_reject_bad_arrays_and_grids():
    """Read-only, aliased and non-contiguous arrays, grids that are not finite or do not fit, moves that cannot be
    stepped through: a `ValueError` from the kernels, never a Rust panic, a wrapped index or a hang."""
    native_mod = _installed_native()
    hm = native_mod.heightmap

    def carve(heights: np.ndarray, segs: Any, extent: Any = (0.0, 30.0, 0.0, 20.0), diameter: float = 2.0,
              lines: Any = None) -> tuple[float, int]:
        segs = np.asarray(segs, dtype=np.float64).reshape(-1, 6)
        if lines is None:
            lines = np.arange(len(segs), dtype=np.int64)
        return hm(heights, extent, segs, lines, "flat", diameter, None, 0.0, 1.0, True)

    frozen = np.zeros((20, 30))
    frozen.flags.writeable = False
    with pytest.raises(ValueError, match="heights"):
        carve(frozen, [])
    shared = np.zeros((20, 30))
    with pytest.raises(ValueError, match="segments"):
        hm(shared, (0.0, 30.0, 0.0, 20.0), shared[:, :6], np.zeros(20, dtype=np.int64), "flat", 2.0, None, 0.0,
           1.0, False)
    with pytest.raises(ValueError, match="segments"):
        hm(shared, (0.0, 30.0, 0.0, 20.0), shared.reshape(-1, 6), np.zeros(100, dtype=np.int64), "flat", 2.0,
           None, 0.0, 1.0, False)
    with pytest.raises(ValueError, match="C-contiguous"):
        carve(np.zeros((20, 30)), np.zeros((6, 2)).T)

    h = np.zeros((20, 30))
    for extent in ((math.nan, 30.0, 0.0, 20.0), (0.0, 30.0, -math.inf, 20.0)):
        with pytest.raises(ValueError, match="extent"):
            carve(h, [], extent)
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="not finite"):
            carve(h, [(bad, 5.0, -1.0, 10.0, 10.0, -1.0)])
    with pytest.raises(ValueError, match="steps"):
        carve(h, [(0.0, 0.0, -1.0, 1e20, 0.0, -1.0)])
    for d in (1e20, math.inf, 1e5):
        with pytest.raises(ValueError, match="kernel"):
            carve(h, [], diameter=d)
    # short moves far off the grid: left out, nothing wraps around into the grid
    assert carve(h, [(1e20, 1e20, -1.0, 1e20, 1e20, -2.0), (-1e20, 5.0, -1.0, -1e20, 5.0, -2.0)]) == (0.0, 0)
    assert not h.any()

    nothing = (np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0), np.zeros(0), np.zeros(0, dtype=np.int64))
    for x0, y0, cell in ((0.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 0.0, math.nan), (math.inf, 0.0, 0.1),
                         (0.0, math.nan, 0.1)):
        with pytest.raises(ValueError, match="cell size"):
            native_mod.sweep_surface(*nothing, x0, y0, cell, 4, 4)
        with pytest.raises(ValueError, match="cell size"):
            native_mod.sweep_engagement(*nothing, np.zeros((4, 4)), x0, y0, cell, 1.0)
    for nx, ny in ((2**62, 2**62), (2**61, 1)):
        with pytest.raises(ValueError, match="too large"):
            native_mod.sweep_surface(*nothing, 0.0, 0.0, 0.1, nx, ny)
    with pytest.raises(ValueError, match="C-contiguous"):
        native_mod.sweep_surface(np.zeros((3, 2)).T, *nothing[1:], 0.0, 0.0, 0.1, 4, 4)
    with pytest.raises(ValueError, match="C-contiguous"):
        native_mod.sweep_engagement(*nothing, np.zeros((4, 4)).T, 0.0, 0.0, 0.1, 1.0)
    # read-only arrays are fine to read, the same array as `a` and `b` too
    ro = np.array([[1.0, 1.0, -1.0]])
    ro.flags.writeable = False
    ones = np.ones(1)
    got = native_mod.sweep_surface(ro, ro, ones, np.zeros(1), np.ones(1, dtype=np.int64), 0.0, 0.0, 0.5, 4, 4)
    assert got.shape == (4, 4) and got.min() == -1.0


def test_native_sweep_engagement_takes_any_before_layout(monkeypatch):
    """`sweep.engagement` hands the kernel a C-contiguous float64 copy of a Fortran-ordered, reversed or float32
    `before`; the result is the numpy code's (for float32: the kernel's on the same values as float64)."""
    _installed_native()
    v60 = _mill_tools()["v-60deg-1f"]
    c = sweep.cuts(_grooves(-1.6), v60)
    base = np.linspace(0.0, -0.5, 80 * 70).reshape(70, 80)
    for where, before in (("fortran", np.asfortranarray(base)), ("reversed", base[::-1])):
        ref, got = _py_and_native(monkeypatch, lambda before=before: sweep.engagement(c, before, 5.0, 5.0, 0.5, 1.0))
        assert got[:2] == ref[:2], where
        _assert_close(got[2], ref[2], 0.0, where)
    single = base.astype(np.float32)
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    got = sweep.engagement(c, single, 5.0, 5.0, 0.5, 1.0)
    want = sweep.engagement(c, single.astype(np.float64), 5.0, 5.0, 0.5, 1.0)
    assert got[:2] == want[:2] and got[2].dtype == np.float64
    _assert_close(got[2], want[2], 0.0, "float32")


def _golden_files(case: str) -> list[tuple[Any, Any, Any, str]]:
    """(program, stock, tool, file name) of a golden case's recorded G-code, in job order."""
    from gcodile import Stock

    tools = _mill_tools()
    doc = json.loads(gzip.decompress((GOLDEN_DIR / case / "toolpaths.json.gz").read_bytes()))
    out = []
    for entry in doc["files"]:
        st = entry["stock"]
        stock = Stock(st["size_x"], st["size_y"], st["thickness"], material=st["material"],
                      origin=tuple(st["origin"]))
        path = GOLDEN_DIR / case / entry["nc_file"]
        if not path.exists():
            path = path.with_name(path.name + ".gz")
        text = gzip.decompress(path.read_bytes()).decode("ascii")
        out.append((_program(text), stock, tools[entry["tool_id"]], entry["nc_file"]))
    assert out
    return out


def _assert_goldens_parity(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """Every file of a golden case: the heightmap (each cutter), and the engagement of each V-bit file against what
    the files before it left, within ADR 0015's 0.001 mm."""
    files = _golden_files(case)
    for k, (prog, stock, tool, name) in enumerate(files):
        _assert_heightmap_parity(monkeypatch, prog, stock, tool, 0.5, tol=1e-3, where=f"{case}/{name}")
        if tool.type == "vbit":
            before = [(p, t) for p, _, t, _ in files[:k] if t.type in ("flat", "vbit")]
            _assert_engagement_parity(monkeypatch, prog, stock, tool, 1.0, before, tol=1e-3, where=f"{case}/{name}")


def test_native_verify_kernels_match_python_on_goldens(monkeypatch):
    """The frozen heart profile (one flat end mill) and the star (flat clearing, then a V-bit) as recorded."""
    _installed_native()
    for case in ("heart-profile", "star-clear"):
        _assert_goldens_parity(monkeypatch, case)


def test_native_verify_kernels_match_python_on_b2_vcarve(monkeypatch):
    """As `test_native_verify_kernels_match_python_on_goldens` on the b2 V-carve (slow: the numpy reference)."""
    _installed_native()
    _assert_goldens_parity(monkeypatch, "b2-vcarve-plain")


# ---------------------------------------------------------------- kernel `post` (gcodile-post, ADR 0013 and 0014)

# golden cases whose files the writer posts in well under a second; the others (the V-carves, the star and the
# inlay pair at 5 decimals) are compared in the `slow` test
POST_SMALL = ("heart-profile", "pocket-and-trace")
POST_LARGE = ("sign-vengrave", "b2-vcarve-plain", "b2-vcarve-clear", "star-clear", "notch-inlay-nc")


def _golden_text(path: Path) -> str:
    data = path.read_bytes()
    return (gzip.decompress(data) if path.suffix == ".gz" else data).decode("ascii")


def _golden_posts(case):
    """(G-code file, writer job, recorded toolpaths, precision, arcs-on G-code file or None) of every file of a
    golden case, built as `tests/test_goldens.py` builds them."""
    from gcodile.config import Stock, load_machine, load_tools
    from gcodile.job import Job
    from gcodile.model import JobSpec, Toolpath, from_dict

    case_dir = GOLDEN_DIR / case
    spec = from_dict(JobSpec, json.loads((case_dir / "input.json").read_text(encoding="utf-8")))
    machine = load_machine(spec.machine_id)
    tools = load_tools(machine.as_mill().tools)
    doc = json.loads(gzip.decompress((case_dir / "toolpaths.json.gz").read_bytes()))
    out = []
    for entry in doc["files"]:
        st = entry["stock"]
        stock = Stock(st["size_x"], st["size_y"], st["thickness"], material=st["material"],
                      origin=tuple(st["origin"]))
        if case == "notch-inlay-nc":
            job = resolved(Job(entry["job_name"], machine, stock, tools=tools))
        else:
            job = resolved(Job(entry["job_name"], machine, stock, tools=tools, air_frame=spec.air_frame, arcs=spec.arcs))
        tps = [from_dict(Toolpath, tp) for tp in entry["toolpaths"]]
        out.append((entry["nc_file"], job, tps, entry["precision"], entry.get("nc_arcs_file")))
    return out


def _spy_post(native_mod: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, bool]]:
    """(precision, arcs) of every call of the real kernel `post` from here on."""
    calls: list[tuple[Any, bool]] = []
    real = native_mod.post

    def spy(**kw: Any) -> Any:
        calls.append((kw["precision"], kw["arcs"]))
        return real(**kw)

    monkeypatch.setattr(native_mod, "post", spy)
    return calls


def _assert_post_goldens(monkeypatch: pytest.MonkeyPatch, cases: tuple[str, ...]) -> list[int]:
    """Every golden file of `cases` written by the kernel (GCODILE_NATIVE=1, arcs off) to the recorded byte; the
    precisions of the files."""
    from gcodile.post import to_gcode

    monkeypatch.setenv("GCODILE_NATIVE", "1")
    precisions = []
    for case in cases:
        for name, job, tps, precision, _ in _golden_posts(case):
            got = to_gcode(job, tps, precision=precision, arcs=False)
            assert got == _golden_text(GOLDEN_DIR / case / name), f"{case}/{name}"
            precisions.append(precision)
    return precisions


def _both_ways(monkeypatch, job, tps, **kw) -> tuple[str, str]:
    """`to_gcode` with the kernel and in Python: the text, or the error's type and message."""
    from gcodile import post

    out = []
    for mode in ("1", "0"):
        monkeypatch.setenv("GCODILE_NATIVE", mode)
        try:
            out.append(post.to_gcode(job, tps, **kw))
        except ValueError as e:
            out.append(f"{type(e).__name__}: {e}")
    return out[0], out[1]


def test_post_dispatches_to_the_kernel_and_falls_back(monkeypatch):
    """`to_gcode` hands the job's fields, the dialect's TOML text and the moves as they are to the kernel; Python
    writes with GCODILE_NATIVE=0, GCODILE_NATIVE_DISABLE=post, and for what the kernel would not write as Python does
    (a dialect changed by hand, a float rpm, more than 100 decimals); a refusal of the kernel is an `InputError`."""
    from dataclasses import replace

    from test_dialect import MACHINE, _toolpath

    from gcodile import Job, Stock, post
    from gcodile.dialect import load_dialect
    from gcodile.model.errors import InputError

    calls: list[dict[str, Any]] = []

    def fake_post(**kw):
        calls.append(kw)
        return "native\n"

    fake = _fake_module(post=fake_post)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)
    job = resolved(Job(name="p", machine=MACHINE, stock=Stock(50, 40, 10), air_frame=True))
    tp = _toolpath()
    assert post.to_gcode(job, [tp], arcs=False) == "native\n"
    [kw] = calls
    mill, tool = MACHINE.as_mill(), job.tool(tp.tool_id)
    assert kw == {
        "job_name": "p", "machine_id": MACHINE.id, "material": job.stock.material, "size": (50, 40, 10),
        "zero": job.stock.zero, "tool_id": tool.id, "tool_diameter": tool.diameter, "rpm": 18000,
        "safe_z": mill.safe_z, "spindle_by_gcode": mill.spindle_control == "gcode", "machine_arcs": mill.arcs,
        "air_frame": True, "toolpaths": [(tp.label, tp.moves)], "dialect_toml": load_dialect("grbl").source,
        "precision": None, "arcs": False,
    }
    assert kw["toolpaths"][0][1] is tp.moves  # nothing built per move
    post.to_gcode(replace(job, arcs=True), [tp], precision=5)
    assert (calls[-1]["arcs"], calls[-1]["precision"]) == (True, 5)
    del calls[:]

    monkeypatch.setenv("GCODILE_NATIVE", "0")
    python = post.to_gcode(job, [tp], arcs=False)
    assert python.startswith("(Job: p)\n") and python.endswith("\nM2\n")
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "post")
    assert post.to_gcode(job, [tp], arcs=False) == python
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    grbl = load_dialect("grbl")
    for changed in (replace(grbl, format=replace(grbl.format, max_line=69)), replace(grbl, source="")):
        monkeypatch.setattr(post, "load_dialect", lambda name="grbl", d=changed: d)
        assert post.to_gcode(job, [tp], arcs=False).startswith("(Job: p)\n")
    monkeypatch.setattr(post, "load_dialect", load_dialect)
    assert post.to_gcode(job, [replace(tp, rpm=18000.0)], arcs=False).count("18000.0 rpm") == 1
    from gcodile.toolpath import Move
    long_tp = replace(tp, moves=[Move(10.123456, 20.123456, 5), *tp.moves[1:]])
    with pytest.raises(InputError, match="G-code line"):
        post.to_gcode(job, [long_tp], precision=101, arcs=False)
    # below i64: Python refuses it (an InputError, not PyO3's OverflowError)
    with pytest.raises(InputError, match="at least 1 are needed"):
        post.to_gcode(job, [tp], precision=-(2 ** 63) - 1, arcs=False)
    assert calls == []

    def refuses(**kw):
        calls.append(kw)
        raise ValueError("G-code precision: 0 decimals, at least 1 are needed")

    monkeypatch.setattr(fake, "post", refuses)
    with pytest.raises(InputError, match=r"^G-code precision: 0 decimals, at least 1 are needed$"):
        post.to_gcode(job, [tp], precision=0, arcs=False)
    assert len(calls) == 1


def test_native_post_matches_python_and_the_small_goldens(monkeypatch):
    """The kernel writes the small golden files to the recorded byte (arcs off), and what Python writes (or refuses,
    with the same message) for both dialects, both spindle controls, the air frame, 3, 5 and 8 decimals, rounding
    ties, long and bracketed labels. The other golden files: `test_native_post_matches_the_large_goldens` (slow)."""
    from dataclasses import replace

    from test_dialect import MACHINE, OTHER, OTHER_TOML, _toolpath, with_

    from gcodile import Job, Stock, post
    from gcodile.dialect import load_dialect, parse_dialect_toml
    from gcodile.toolpath import Toolpath

    native_mod = _installed_native()
    calls = _spy_post(native_mod, monkeypatch)
    precisions = _assert_post_goldens(monkeypatch, POST_SMALL)
    assert set(precisions) == {3} and len(calls) == len(precisions)
    with_toolpaths = {p.parent.name for p in GOLDEN_DIR.glob("*/toolpaths.json.gz")}
    assert with_toolpaths == set(POST_SMALL) | set(POST_LARGE)
    del calls[:]

    by_gcode = replace(MACHINE, mill=replace(MACHINE.as_mill(), spindle_control="gcode"))
    ties = Toolpath("flat-4mm-2f", 18000, [
        Move(0.0625, 0.0635, 5), Move(0.0625, 0.0635, -0.0004, 100.0625), Move(2.675, -0.0004, -0.0006, 100.0625),
        Move(2.6754, 1e-9, -0.0006, 99.99951), Move(np.float64(10.1), 10, -1.5, 300), Move(10.1, 10, 5)],
        label="ties (and brackets)")
    empty = Toolpath("flat-4mm-2f", 18000, [], label="")
    cases = []
    for machine in (MACHINE, by_gcode):
        for air_frame in (False, True):
            job = resolved(Job(name="p (x)", machine=machine, stock=Stock(50.5, 40.25, 9.999), air_frame=air_frame))
            for precision in (None, 3, 5, 8):
                cases.append((job, [_toolpath(), ties, empty], precision))
    for job, tps, precision in cases:
        native, python = _both_ways(monkeypatch, job, tps, precision=precision, arcs=False)
        assert native == python, (job.machine.as_mill().spindle_control, job.air_frame, precision)
    assert len(calls) == len(cases)

    # another dialect: semicolon comments, 4 decimals, dwells in ms, M30; with and without the spin-up dwell
    other = replace(MACHINE, mill=replace(MACHINE.as_mill(), dialect="test-other", spindle_control="gcode"))
    waits = parse_dialect_toml(with_("spin_up_s = 3", "spin_up_s = 0", OTHER_TOML))
    half = parse_dialect_toml(with_("spin_up_s = 3", "spin_up_s = 0.5", OTHER_TOML))
    for dialect in (OTHER, waits, half):
        monkeypatch.setattr(post, "load_dialect", lambda name="grbl", d=dialect: d)
        for air_frame in (False, True):
            job = resolved(Job(name="p", machine=other, stock=Stock(50, 50, 10), air_frame=air_frame))
            native, python = _both_ways(monkeypatch, job, [_toolpath(), ties], arcs=False)
            assert native == python and native.startswith("; Job: p\n") and native.endswith("\nM30\n")
    assert len(calls) == len(cases) + 6
    monkeypatch.setattr(post, "load_dialect", load_dialect)

    # refusals: the same message from both writers
    job = resolved(Job(name="p", machine=MACHINE, stock=Stock(50, 50, 10)))
    no_arcs = replace(job, machine=replace(MACHINE, mill=replace(MACHINE.as_mill(), arcs=False)))
    flat = parse_dialect_toml(with_("expressible = true", "expressible = false"))
    long_tp = replace(_toolpath(), moves=[Move(10.123456, 20.123456, 5), *_toolpath().moves[1:]])
    for refused, tp_case, precision, arcs, dialect, start in (
            (job, _toolpath(), 0, False, None, "InputError: G-code precision: 0 decimals"),
            (job, long_tp, 60, False, None, "InputError: G-code line "),
            (no_arcs, _toolpath(), None, True, None, "InputError: arc output: the profile of"),
            (job, _toolpath(), None, True, flat, "InputError: arc output: the dialect grbl")):
        monkeypatch.setattr(post, "load_dialect", lambda name="grbl", d=dialect: d or load_dialect(name))
        native, python = _both_ways(monkeypatch, refused, [tp_case], precision=precision, arcs=arcs)
        assert native == python and native.startswith(start), native
    assert len(calls) == len(cases) + 6 + 4


def test_native_post_matches_the_large_goldens(monkeypatch):
    """As `test_native_post_matches_python_and_the_small_goldens`, on the V-carves, the star and the inlay pair at
    5 decimals (slow: the inlay pair alone is 190 000 lines)."""
    native_mod = _installed_native()
    calls = _spy_post(native_mod, monkeypatch)
    precisions = _assert_post_goldens(monkeypatch, POST_LARGE)
    assert set(precisions) == {3, 5} and len(calls) == len(precisions)


def _cut_segments(prog: Any) -> np.ndarray:
    """The cutting moves of a read program as (start, end) pairs, n x 2 x 3."""
    return np.array([(s.start, s.end) for s in prog.segments if not s.rapid], dtype=float).reshape(-1, 2, 3)


def _farthest(points: np.ndarray, segs: np.ndarray, reach: float) -> float:
    """The largest distance (3D) from any of `points` to the nearest of the segments `segs`; inf when one has no
    segment within `reach` in XY."""
    import shapely

    tree = shapely.STRtree(np.atleast_1d(shapely.linestrings(segs[:, :, :2])))
    pi, si = tree.query(shapely.points(points[:, :2]), predicate="dwithin", distance=reach)
    a, d, p = segs[si, 0], segs[si, 1] - segs[si, 0], points[pi]
    den = np.einsum("ij,ij->i", d, d)
    u = np.clip(np.einsum("ij,ij->i", p - a, d) / np.where(den > 0, den, 1.0), 0.0, 1.0)
    best = np.full(len(points), np.inf)
    np.minimum.at(best, pi, np.linalg.norm(p - (a + u[:, None] * d), axis=1))
    return float(best.max())


def _verdict(text, job, tp):
    """What the checker finds in `text` (read as by default), line numbers left out."""
    from gcodile import gcode
    from gcodile.check import check

    tool = job.tool(tp.tool_id)
    found = check(gcode.parse(text), job.machine, job.stock, tool, tool.presets.get(job.preset), rpm=tp.rpm)
    return sorted((f.level, f.code, re.sub(r"line \d+", "line N", f.text)) for f in found)


@pytest.mark.parametrize("case", ["heart-profile", "b2-vcarve-plain"])
def test_native_post_arcs_keep_the_path_and_the_verdict(monkeypatch, case):
    """ADR 0013's gate for arcs on, where the bytes may differ from Python's by the last bit of a libm (reported,
    not gated): every cutting point of the kernel's file, its arcs read finely (chords within 0.1 um), lies within
    ARC_TOL + one unit of the last decimal of the cutting path of the arcs-off golden file, and the checker finds the
    same in it as in the recorded arcs-on file of the Python writer."""
    from functools import partial

    from gcodile import gcode
    from gcodile.post import ARC_TOL, to_gcode

    native_mod = _installed_native()
    calls = _spy_post(native_mod, monkeypatch)
    files = [f for f in _golden_posts(case) if f[4] is not None]
    assert files
    for name, job, tps, precision, arcs_name in files:
        monkeypatch.setenv("GCODILE_NATIVE", "1")
        got = to_gcode(job, tps, precision=precision, arcs=True)
        assert "\nG2 " in got or "\nG3 " in got
        lines = _cut_segments(gcode.parse(_golden_text(GOLDEN_DIR / case / name)))
        with monkeypatch.context() as mp:
            mp.setattr(gcode, "_arc", partial(gcode._ARC, tol=1e-4))
            fine = _cut_segments(gcode.parse(got))
        tol = ARC_TOL + 10.0 ** -precision
        assert _farthest(fine.reshape(-1, 3), lines, 2 * tol) <= tol, f"{case}/{name}"

        want = _golden_text(GOLDEN_DIR / case / arcs_name)
        assert _verdict(got, job, tps[0]) == _verdict(want, job, tps[0]), f"{case}/{name}"
    assert calls == [(precision, True) for *_, precision, _ in files]


# ---------------------------------------------------------------- kernel `medial_paths` (gcodile-vcarve, ADR 0016)

MEDIAL_DIR = GOLDEN_DIR / "medial-and-geos-edge"


def _square_region(holes: bool = False) -> Any:
    from gcodile.model.geometry import Polygon2D, Region, Ring2D

    hole = (Ring2D(((3.0, 3.0), (3.0, 7.0), (7.0, 7.0), (7.0, 3.0))),) if holes else ()
    return Region((Polygon2D(Ring2D(((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))), hole),))


def test_medial_paths_dispatches_to_the_kernel_and_falls_back(monkeypatch):
    """`medial_paths_from_rings` hands the closed rings to the kernel and does not load pyvoronoi; GCODILE_NATIVE=0
    and GCODILE_NATIVE_DISABLE=medial_paths walk in Python (here: without pyvoronoi, so EngineMissing); a refusal of
    the kernel is an `InputError` with its message; `backends()` names the Voronoi engine in use (ADR 0016)."""
    from gcodile import medial
    from gcodile.model.errors import InputError
    from gcodile.package import Result

    calls: list[tuple[Any, ...]] = []

    def fake_medial(polygons, xy_error, max_rho=None):
        calls.append((polygons, xy_error, max_rho))
        return [(np.array([[1.0, 2.0], [3.0, 4.0]]), np.array([0.5, 1.5]), 7, 9)]

    fake = _fake_module(medial_paths=fake_medial)
    monkeypatch.setitem(sys.modules, "_gcodile_native", fake)
    monkeypatch.setitem(sys.modules, "pyvoronoi", None)     # the kernel needs no pyvoronoi
    [p] = medial.medial_paths_from_rings(_square_region(holes=True), xy_error=0.001, max_rho=2)
    assert isinstance(p, medial.MedialPath) and (p.a, p.b) == (7, 9) and type(p.a) is int
    assert p.xy.tolist() == [[1.0, 2.0], [3.0, 4.0]] and p.rho.tolist() == [0.5, 1.5]
    [(polygons, xy_error, max_rho)] = calls
    assert (xy_error, max_rho) == (0.001, 2.0) and type(max_rho) is float
    [(outer, holes)] = polygons
    assert outer.dtype == np.float64 and outer.tolist() == [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]
    assert [h.tolist() for h in holes] == [[[3, 3], [3, 7], [7, 7], [7, 3], [3, 3]]]
    medial.medial_paths_from_rings(_square_region())
    assert calls[-1][1:] == (0.0001, None) and calls[-1][0][0][1] == []
    assert medial.backends() == {"geometry": "shapely/GEOS", "voronoi": "boostvoronoi (gcodile-vcarve)"}

    # nothing to do calls nothing; the Python checks before the walk stay in Python
    from gcodile.model.geometry import Region
    del calls[:]
    assert medial.medial_paths_from_rings(Region(())) == []
    assert calls == []

    def refuses(polygons, xy_error, max_rho=None):
        calls.append(polygons)
        raise ValueError("the outline crosses or touches itself near X1.000 Y2.000")

    monkeypatch.setattr(fake, "medial_paths", refuses)
    with pytest.raises(InputError, match=r"^the outline crosses or touches itself near X1\.000 Y2\.000$"):
        medial.medial_paths_from_rings(_square_region())
    assert len(calls) == 1

    for env, value in (("GCODILE_NATIVE", "0"), ("GCODILE_NATIVE_DISABLE", "medial_paths")):
        monkeypatch.setenv(env, value)
        with pytest.raises(medial.EngineMissing):
            medial.medial_paths_from_rings(_square_region())
        assert medial.backends() == {"geometry": "shapely/GEOS", "voronoi": "pyvoronoi"}
        monkeypatch.delenv(env)
    assert len(calls) == 1

    # package.Result: the backends only when set (an additive field, contracts.md)
    assert "backends" not in Result(True).as_dict()
    named = {"geometry": "shapely/GEOS", "voronoi": "pyvoronoi"}
    assert Result(True, backends=named).as_dict()["backends"] == named


def _medial_points(paths: list[Any]) -> tuple[np.ndarray, np.ndarray]:
    """The lines' points as (x, y, rho) and their segments, n x 2 x 3: the distance moves with the line."""
    pts = [np.column_stack([p.xy, p.rho]) for p in paths]
    segs = [np.stack([q[:-1], q[1:]], axis=1) for q in pts]
    return np.vstack(pts).reshape(-1, 3), np.vstack(segs).reshape(-1, 2, 3)


def _hausdorff(a: list[Any], b: list[Any], reach: float) -> float:
    """Symmetric Hausdorff distance (point to polyline, in x, y and rho) between two sets of medial lines."""
    pa, sa = _medial_points(a)
    pb, sb = _medial_points(b)
    return max(_farthest(pa, sb, reach), _farthest(pb, sa, reach))


def test_native_medial_paths_match_python_on_the_recorded_shapes(monkeypatch):
    """The kernel against the Python walk (pyvoronoi) on every shape of medial.json: the same number of lines and
    junctions, about as many points, the lines within 1e-4 mm (xy and rho; a split of the curve refinement that
    tips the other way at the threshold moves a point by up to `xy_error`), and the same refusals. pyvoronoi is not
    loaded while the kernel runs."""
    from gcodile import medial
    from gcodile.model import Region, from_dict
    from gcodile.model.errors import InputError

    _installed_native()
    doc = json.loads((MEDIAL_DIR / "medial.json").read_text(encoding="utf-8"))
    assert len(doc["valid"]) >= 9 and len(doc["invalid"]) >= 4
    for entry in doc["valid"]:
        name = entry["name"]
        reg = from_dict(Region, entry["region"])

        def walk(reg=reg, entry=entry):
            return medial.medial_paths_from_rings(reg, xy_error=entry["xy_error"], max_rho=entry["max_rho"])

        monkeypatch.setenv("GCODILE_NATIVE", "0")
        ref = walk()
        with monkeypatch.context() as mp:
            mp.setitem(sys.modules, "pyvoronoi", None)
            mp.setenv("GCODILE_NATIVE", "1")
            got = walk()
        assert len(got) == len(ref) == entry["path_count"], name
        junctions = {n for p in got for n in (p.a, p.b)}
        assert len(junctions) == entry["junction_count"], name
        points, want = sum(len(p.xy) for p in got), entry["total_points"]
        assert abs(points - want) <= max(2, 0.01 * want), (name, points, want)
        assert all(p.xy.shape == (len(p.rho), 2) and p.xy.dtype == np.float64 for p in got), name
        assert all(type(p.a) is int and type(p.b) is int for p in got), name
        tol = max(1e-4, entry["xy_error"])
        assert _hausdorff(got, ref, 1.0) <= tol, name
        rho = np.concatenate([p.rho for p in got])
        assert rho.min() == pytest.approx(entry["min_rho"], abs=1e-6), name
        assert rho.max() == pytest.approx(entry["max_rho_observed"], abs=1e-6), name
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    for entry in doc["invalid"]:
        with pytest.raises(InputError, match=entry["expected_error_substring"]):
            medial.medial_paths_from_rings(from_dict(Region, entry["region"]))
    assert medial.backends()["voronoi"] == medial.NATIVE_VORONOI


def _touching_regions() -> dict[str, Any]:
    """Valid multipolygons with a ring whose every vertex lies on another ring: an island diamond in a hole, its
    corners on the hole's edge middles, and a triangle in a C shape's notch, touching it at three corners."""
    from gcodile.model.geometry import Polygon2D, Region, Ring2D

    hole = Ring2D(((4.0, 4.0), (10.0, 4.0), (16.0, 4.0), (16.0, 10.0), (16.0, 16.0), (10.0, 16.0), (4.0, 16.0),
                   (4.0, 10.0)))
    diamond = Ring2D(((10.0, 4.0), (16.0, 10.0), (10.0, 16.0), (4.0, 10.0)))
    outer = Ring2D(((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)))
    c_shape = Ring2D(((0.0, 0.0), (10.0, 0.0), (10.0, 3.0), (6.0, 3.0), (3.0, 5.0), (6.0, 7.0), (10.0, 7.0),
                      (10.0, 10.0), (0.0, 10.0)))
    triangle = Ring2D(((10.0, 3.0), (10.0, 7.0), (3.0, 5.0)))
    return {
        "island": Region((Polygon2D(outer, (hole,)), Polygon2D(diamond, ()))),
        "notch": Region((Polygon2D(c_shape, ()), Polygon2D(triangle, ()))),
    }


def test_native_medial_paths_accept_rings_touching_at_every_vertex(monkeypatch):
    """A ring with every vertex on another ring is placed by the middle of an edge: the kernel takes these valid
    multipolygons as the Python walk does, with the same lines."""
    from gcodile import medial

    _installed_native()
    for name, reg in _touching_regions().items():
        monkeypatch.setenv("GCODILE_NATIVE", "0")
        ref = medial.medial_paths_from_rings(reg, xy_error=0.001)
        monkeypatch.setenv("GCODILE_NATIVE", "1")
        got = medial.medial_paths_from_rings(reg, xy_error=0.001)
        assert ref and len(got) == len(ref), name
        assert _hausdorff(got, ref, 1.0) <= 1e-3, name


ENGINES = {"1": "**Engines:** geometry shapely/GEOS, Voronoi boostvoronoi (gcodile-vcarve)",
           "0": "**Engines:** geometry shapely/GEOS, Voronoi pyvoronoi"}


@pytest.mark.parametrize("mode", ["1", "0"])
def test_setup_sheet_names_the_medial_engines(monkeypatch, tmp_path, mode):
    """`gcodile build`'s SETUP.md names the engines that drew a VCarve or a VEngrave (ADR 0016), the kernel's under
    GCODILE_NATIVE=1 and pyvoronoi under 0; a job without V-carving names none."""
    from shapely.geometry import box

    from gcodile.config import Stock, load_machine
    from gcodile.job import Job, build_job
    from gcodile.ops import Profile
    from gcodile.vcarve import VCarve, VEngrave

    if mode == "1":
        _installed_native()
    monkeypatch.setenv("GCODILE_NATIVE", mode)
    bar = box(10, 19, 40, 21)
    machine = load_machine("shapeoko-3-xxl")
    for name, op in (("carve", VCarve(bar, "v-60deg-1f", 2.0, clear_floor=False)),
                     ("engrave", VEngrave(bar, "v-60deg-1f"))):
        out = tmp_path / name
        build_job(resolved(Job(name, machine, Stock(50, 40, 12, material="multiplex"), [op])), out, view3d=False)
        sheet = (out / "SETUP.md").read_text(encoding="utf-8")
        assert ENGINES[mode] in sheet.splitlines(), name
    plain = resolved(Job("plain", machine, Stock(50, 40, 6), [Profile(box(10, 10, 40, 30), "flat-4mm-2f", 1.0)]))
    build_job(plain, tmp_path / "plain", view3d=False)
    assert "**Engines:**" not in (tmp_path / "plain" / "SETUP.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["1", "0"])
def test_package_reports_the_medial_engines(monkeypatch, tmp_path, mode):
    """`gcodile package` (the Inkscape extension's job.json) puts the engines of a V-carve into its result
    (`Result.backends`, contracts.md) and on its SETUP.md (ADR 0016)."""
    from gcodile import medial
    from gcodile.package import package

    if mode == "1":
        _installed_native()
    monkeypatch.setenv("GCODILE_NATIVE", mode)
    data = {"format": "gcodile-job", "version": 2, "units": "mm", "name": "bar",
            "stock": {"width": 50, "height": 40, "thickness": 8}, "cutter": "flat-4mm-2f",
            "machine": "shapeoko-3-xxl", "options": {"tabs": False, "air_frame": False},
            "operations": [{"kind": "vcarve", "id": "Bar", "label": "Bar", "depth": 2.0, "bit": "v-60deg-1f",
                            "clear": False, "open": False,
                            "rings": [[[10, 19], [40, 19], [40, 21], [10, 21]]]}]}
    src = tmp_path / "job.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    res = package(src, tmp_path / "out")
    assert res.ok, res.errors
    voronoi = medial.NATIVE_VORONOI if mode == "1" else medial.PYTHON_VORONOI
    assert res.backends == {"geometry": medial.GEOMETRY_BACKEND, "voronoi": voronoi}
    assert res.as_dict()["backends"] == res.backends
    sheet = Path(res.files["setup"]).read_text(encoding="utf-8")
    assert ENGINES[mode] in sheet.splitlines()


def _recorder() -> Any:
    spec = importlib.util.spec_from_file_location("record_goldens_native", ROOT / "scripts" / "record_goldens.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _carve(rec: Any, spec: Any, tmp: Path, mode: str,
           monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[tuple[Path, Any, Any]]]:
    """A golden case's job, built from its frozen input (`spec`) with the Python walk (mode "0") or the kernel ("1"),
    posted per cutter (arcs off) into `tmp`: (job, [(file, tool, its toolpaths)])."""
    from gcodile.job import toolpaths_of
    from gcodile.ops import prepare_pockets
    from gcodile.post import to_gcode

    case = spec.name
    files = []
    # scoped: the caller's GCODILE_NATIVE comes back afterwards
    with monkeypatch.context() as mp:
        mp.setenv("GCODILE_NATIVE", mode)
        job = prepare_pockets(rec.job_from_spec(spec))
        tps, _ = toolpaths_of(job)
        by_tool: dict[str, list[Any]] = {t: [] for t in job.tool_order}
        for tp in tps:
            by_tool.setdefault(tp.tool_id, []).append(tp)
        tmp.mkdir(parents=True, exist_ok=True)
        mp.setenv("GCODILE_NATIVE_DISABLE", "post")    # the same writer for both: only the medial walk differs
        for tid, group in by_tool.items():
            if group:
                path = tmp / f"{case}-{mode}-{tid}.nc"
                path.write_text(to_gcode(job, group, precision=3, arcs=False), encoding="ascii")
                files.append((path, job.tool(tid), group))
    return job, files


def _findings(job: Any, files: list[tuple[Path, Any, Any]]) -> list[list[Any]]:
    """The Python checker on every file, each on the stock the files before it left."""
    from gcodile import gcode
    from gcodile.check import check

    progs = [gcode.parse(p.read_text(encoding="ascii")) for p, _, _ in files]
    out = []
    for k, ((_, tool, group), prog) in enumerate(zip(files, progs)):
        before = [(progs[j], files[j][1]) for j in range(k)]
        out.append(check(prog, job.machine, job.stock, tool, tool.presets.get(job.preset), rpm=group[0].rpm,
                         before=before))
    return out


@pytest.mark.parametrize("case", ["star-clear", "b2-vcarve-plain", "b2-vcarve-clear", "sign-vengrave"])
def test_native_medial_paths_pass_the_adr_0016_gates(monkeypatch, tmp_path, case):
    """ADR 0016's gate A for the medial walk on the golden V-carves and the V-engraved sign, the kernel's build
    against the Python one: removed material no worse (`bench/metrics.py:quality` within the bench guards'
    tolerances), the same findings of the Python checker (codes and severities exact, values within 0.001 mm,
    ADR 0015) and worst bite, and the toolpath shape reported per cutter against max(0.02, 0.002 x the offset)
    (a diagnostic, printed, not a gate)."""
    from bench import metrics
    from bench.test_budgets import GUARDS
    from gcodile.model import JobSpec, VCarveSpec, from_dict
    from gcodile.model.vprofile import VProfile
    from gcodile.vcarve import VEngrave

    _installed_native()
    rec = _recorder()
    spec = from_dict(JobSpec, json.loads((GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8")))
    job, py_files = _carve(rec, spec, tmp_path / "py", "0", monkeypatch)
    _, rs_files = _carve(rec, spec, tmp_path / "rs", "1", monkeypatch)
    assert [t.id for _, t, _ in rs_files] == [t.id for _, t, _ in py_files]

    stock = (float(job.stock.size_x), float(job.stock.size_y), float(job.stock.thickness))
    carves = [o for o in spec.operations if isinstance(o, VCarveSpec)]
    if carves:
        [carve] = carves
        region = rec._region_to_shapely(carve.region)
        vtool = job.tool(carve.tool)
        max_depth = carve.max_depth
    else:   # VEngrave operations: union of the carved regions and deepest allowed depth
        from shapely.ops import unary_union

        engraves = [o for o in job.operations if isinstance(o, VEngrave)]
        assert engraves
        region = unary_union([o.region() for o in engraves])
        vtool = job.tool(engraves[0].tool)
        max_depth = max(o.depth_limit(VProfile.from_tool(vtool), job.stock.thickness) for o in engraves)

    # removed material
    q_py = metrics.quality([(p, t) for p, t, _ in py_files], region, stock, vtool, max_depth, cell=0.05)
    q_rs = metrics.quality([(p, t) for p, t, _ in rs_files], region, stock, vtool, max_depth, cell=0.05)
    guard_case = "B2-plain"
    tolerances = {k: (a, r) for c, k, a, r in GUARDS if c == guard_case}
    for key in ("wall_rms", "max_gouge", "max_left", "floor_uncut_mm2", "outside_cut_mm2", "area_symdiff_mm2",
                "parts_lost"):
        a, r = tolerances[key]
        limit = q_py[key] + max(a, r * abs(q_py[key]))
        assert q_rs[key] <= limit + 1e-12, f"{case} {key}: {q_rs[key]} > {q_py[key]} (limit {limit:g})"

    # checker verdict and worst bite
    def order(f: Any) -> tuple[str, str, float]:
        return (f.level, f.code or "", -1.0 if f.value is None else f.value)

    with monkeypatch.context() as mp:
        mp.setenv("GCODILE_NATIVE", "0")    # the Python reference checker judges both builds
        f_py, f_rs = _findings(job, py_files), _findings(job, rs_files)
    for (_, tool, _), a, b in zip(py_files, f_py, f_rs):
        sa, sb = sorted(a, key=order), sorted(b, key=order)
        assert [(f.level, f.code) for f in sb] == [(f.level, f.code) for f in sa], f"{case} {tool.id}"
        for fa, fb in zip(sa, sb):
            assert (fa.value is None) == (fb.value is None), f"{case} {tool.id} {fa.code}"
            if fa.value is not None:
                assert abs(fa.value - fb.value) <= 1e-3, f"{case} {tool.id} {fa.code}: {fb.value} vs {fa.value}"
        if tool.type == "vbit":
            bite_py, bite_rs = metrics.bite_of(a), metrics.bite_of(b)
            assert (bite_py is None) == (bite_rs is None), f"{case} {tool.id} worst bite"
            if bite_py is not None:
                bite_tol = tolerances["worst_bite"][0]
                assert bite_rs <= bite_py + bite_tol, f"{case} {tool.id} worst bite {bite_rs} > {bite_py}"

    # the toolpath shape: reported, not gated
    from gcodile import gcode
    offset = max_depth * math.tan(math.radians(vtool.angle) / 2)
    bound = max(0.02, 0.002 * offset)
    for (pp, tool, _), (pr, _, _) in zip(py_files, rs_files):
        a = _cut_segments(gcode.parse(pp.read_text(encoding="ascii")))
        b = _cut_segments(gcode.parse(pr.read_text(encoding="ascii")))
        d = max(_farthest(a.reshape(-1, 3), b, 1.0), _farthest(b.reshape(-1, 3), a, 1.0))
        flag = "FLAGGED" if d > bound else "ok"
        print(f"ADR 0016 toolpath shape {case} {tool.id}: Hausdorff {d:.6f} mm, bound {bound:.4f} mm: {flag}")
