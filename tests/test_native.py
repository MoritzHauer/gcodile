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
            job = Job(entry["job_name"], machine, stock, tools=tools)
        else:
            job = Job(entry["job_name"], machine, stock, tools=tools, air_frame=spec.air_frame, arcs=spec.arcs)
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
    job = Job(name="p", machine=MACHINE, stock=Stock(50, 40, 10), air_frame=True)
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
            job = Job(name="p (x)", machine=machine, stock=Stock(50.5, 40.25, 9.999), air_frame=air_frame)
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
            job = Job(name="p", machine=other, stock=Stock(50, 50, 10), air_frame=air_frame)
            native, python = _both_ways(monkeypatch, job, [_toolpath(), ties], arcs=False)
            assert native == python and native.startswith("; Job: p\n") and native.endswith("\nM30\n")
    assert len(calls) == len(cases) + 6
    monkeypatch.setattr(post, "load_dialect", load_dialect)

    # refusals: the same message from both writers
    job = Job(name="p", machine=MACHINE, stock=Stock(50, 50, 10))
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
    found = check(gcode.parse(text), job.machine, job.stock, tool, tool.presets.get(job.stock.preset), rpm=tp.rpm)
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
