"""ADR 0015: the native checker (`gcodile-verify`, kernel `check`) gives the findings of the Python rules.

Parity, as the ADR defines it: the same multiset of (code, level); each `Finding.value` within 0.001 mm (0.01 mm² for
the floor area of `check.floor.too_thin`); the same refused lines (`check.gcode.unchecked`, the end of the file as
"EOF"). Message wording may differ. A depth per pass or floor area within 1e-6 of its limit is a boundary case: the
seeded differential test leaves it out, on a golden file it is a failure.

The dispatch tests run on a fake extension; everything else needs the wheel (skipped without it, a failure under
GCODILE_NATIVE=1 as in `tests/test_native.py`).
"""
from __future__ import annotations

import contextlib
import dataclasses
import gzip
import importlib
import json
import math
import os
import re
import sys
import types
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from gcodile import _native, check, gcode, heightmap
from gcodile.config import Stock, load_machine, load_tools
from gcodile.dialect import load_dialect
from gcodile.model import FINDING_CODES, to_dict
from gcodile.problems import InputError

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = ROOT / "tests" / "golden"
NATIVE_REQUIRED = os.environ.get("GCODILE_NATIVE", "").strip().lower() in ("1", "on")
SEED = 20261208
BOUNDARY = 1e-6

CHECK_CODES = frozenset(c for c in FINDING_CODES if c.startswith("check."))
SMALL_CASES = ("heart-profile", "pocket-and-trace", "checker-adversarial")
LARGE_CASES = ("sign-vengrave", "b2-vcarve-plain", "b2-vcarve-clear", "star-clear", "notch-inlay-nc")


@pytest.fixture(autouse=True)
def reset_native_state(monkeypatch):
    _native._reset()
    monkeypatch.delenv("GCODILE_NATIVE", raising=False)
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE", raising=False)
    yield
    _native._reset()


def _installed_native() -> Any:
    try:
        return importlib.import_module("_gcodile_native")
    except ImportError:
        if NATIVE_REQUIRED:
            pytest.fail("GCODILE_NATIVE=1 is set but '_gcodile_native' is not installed")
        pytest.skip("_gcodile_native wheel is not installed in this pure-Python environment")


def _fake_module(**attrs: Any) -> types.ModuleType:
    mod = types.ModuleType("_gcodile_native")
    mod.ABI_VERSION = _native.EXPECTED_ABI  # type: ignore[attr-defined]
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


def _program(text: str, strict: bool = False) -> Any:
    return gcode._parse(text, strict, gcode._GRBL)


def _machine(**mill: Any) -> Any:
    base = load_machine("shapeoko-3-xxl")
    return dataclasses.replace(base, mill=dataclasses.replace(base.as_mill(), **mill)) if mill else base


def _tools() -> dict[str, Any]:
    tools = dict(load_tools("mill"))
    tools["ball-4mm-test"] = dataclasses.replace(tools["flat-4mm-2f"], id="ball-4mm-test", type="ball")
    return tools


def _rows(findings: list[Any]) -> list[tuple[str, str, str, float | None]]:
    return [(f.level, f.text, f.code, f.value) for f in findings]


# ---------------------------------------------------------------- the parity rule

def _refused(findings: list[Any]) -> set[int | str]:
    out: set[int | str] = set()
    for f in findings:
        if f.code == "check.gcode.unchecked":
            m = re.match(r"line (\d+)", f.text)
            out.add(int(m.group(1)) if m else "EOF")
    return out


def _assert_parity(py: list[Any], rs: list[Any], where: str) -> None:
    """ADR 0015's parity rule, and more: the same findings in the same order with the same level, text and code
    (the owner reads the text on the setup sheet), `Finding.value` within the ADR's tolerances, the same refused
    lines."""
    rows = lambda fs: [(f.level, f.text, f.code) for f in fs]
    assert rows(py) == rows(rs), (where, _rows(py), _rows(rs))
    for a, b in zip(py, rs, strict=True):
        tol = 0.01 if a.code == "check.floor.too_thin" else 1e-3
        assert (a.value is None) == (b.value is None), (where, a.code, a.value, b.value)
        if a.value is not None:
            assert abs(a.value - b.value) <= tol, (where, a.code, a.value, b.value)
    assert _refused(py) == _refused(rs), (where, _rows(py), _rows(rs))


def _boundary(prog: Any, stock: Any, tool: Any, preset: Any, before: Any) -> str | None:
    """What lies within 1e-6 of its limit, measured by the Python rules (GCODILE_NATIVE=0): the depth per pass, the
    floor area; None when nothing does."""
    if not (preset and tool and any(not s.rapid for s in prog.segments)):
        return None
    if tool.type == "vbit" and tool.angle:
        limit = preset.stepdown + check.ENGAGE_TOL
        doc, _ = check.vbit_engagement(prog, stock, tool, limit, before)
        return f"V-bit cut {doc!r}" if abs(doc - limit) <= BOUNDARY else None
    if tool.type not in ("flat", "ball"):
        return None
    (doc, _), heights, (x0, x1, _, _) = heightmap.depth_and_surface(prog, stock, tool)
    if abs(doc - (preset.stepdown + 0.01)) <= BOUNDARY:
        return f"cut {doc!r}"
    left = heights + stock.thickness
    thin = np.pad((left > 0.02) & (left < check.MIN_FLOOR), 1)
    thin = thin[1:-1, 1:-1] & thin[:-2, 1:-1] & thin[2:, 1:-1] & thin[1:-1, :-2] & thin[1:-1, 2:]
    res = (x1 - x0) / heights.shape[1]
    area = float(thin.sum() * res * res)
    return f"floor area {area!r}" if abs(area - 1.0) <= BOUNDARY else None


def _spy(native_mod: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    real = native_mod.check

    def spy(**kw: Any) -> Any:
        calls.append(kw)
        return real(**kw)

    monkeypatch.setattr(native_mod, "check", spy)
    return calls


def _judge(monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, Any]], args: tuple, kw: dict[str, Any],
           where: str, golden: bool = False) -> tuple[list[Any], list[Any]] | None:
    """The findings of both checkers on one input, held to parity; None for a boundary case (a failure on a golden
    file). The kernel must have run: the input is canonical."""
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    py = check.check(*args, **kw)
    prog, _, stock, tool, preset = args
    edge = _boundary(prog, stock, tool, preset, kw.get("before"))
    assert not (golden and edge), f"{where}: boundary case on a golden file: {edge}"
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    n = len(calls)
    rs = check.check(*args, **kw)
    assert len(calls) == n + 1, f"{where}: the native kernel did not run"
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    if edge:
        return None
    _assert_parity(py, rs, where)
    return py, rs


# ---------------------------------------------------------------- dispatch (fake extension)

TEXT = "G21 G90\nG0 Z5\nM3 S18000\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F800\nG1 Y20\nG0 Z5\nM2\n"


def test_check_hands_the_parsed_file_to_the_kernel(monkeypatch):
    """`check` passes the program as arrays and plain lists, the records as their `to_dict` JSON, the dialect's
    own TOML text and the earlier files, and turns the kernel's rows into findings."""
    calls: list[dict[str, Any]] = []

    def fake_check(**kw):
        calls.append(kw)
        return [("INFO", "native", "check.info.runtime", None), ("WARNING", "deep", "check.cut.too_deep", 1.5)]

    monkeypatch.setitem(sys.modules, "_gcodile_native", _fake_module(check=fake_check, VERIFY_VERSION="9.9.9"))
    tools = _tools()
    machine, stock = _machine(), Stock(100, 80, 6, origin=(1.0, 2.0))
    tool, flat = tools["v-30deg-1f"], tools["flat-4mm-2f"]
    preset = tool.presets["wood"]
    prog, earlier = _program(TEXT + "G1 X5 A2\n"), _program(TEXT)
    got = check.check(prog, machine, stock, tool, preset, strict_inlay=True, before=[(earlier, flat)], faced=0.5,
                      rpm=np.int64(18000))
    assert _rows(got) == [("INFO", "native", "check.info.runtime", None),
                          ("WARNING", "deep", "check.cut.too_deep", 1.5)]
    [kw] = calls
    assert set(kw) == {"segments", "lines", "rapid", "feed", "problems", "seen", "spindle", "lengths", "machine_json",
                       "stock_json", "tool_json", "preset_json", "dialect_toml", "strict_inlay", "before", "faced",
                       "rpm"}
    segs = prog.segments
    assert kw["segments"].dtype == np.float64 and kw["segments"].shape == (len(segs), 6)
    np.testing.assert_array_equal(kw["segments"], [(*s.start, *s.end) for s in segs])
    assert kw["lines"].dtype == np.int64 and kw["lines"].tolist() == [s.line for s in segs]
    assert kw["rapid"].dtype == np.bool_ and kw["rapid"].tolist() == [s.rapid for s in segs]
    assert [None if math.isnan(f) else f for f in kw["feed"].tolist()] == [s.feed for s in segs]
    assert kw["problems"] == list(prog.problems) and kw["seen"] == sorted(prog.seen)
    assert kw["spindle"] == [18000.0] and kw["lengths"] == list(prog.lengths)
    assert json.loads(kw["machine_json"]) == to_dict(machine)
    assert json.loads(kw["stock_json"]) == to_dict(stock)
    assert json.loads(kw["tool_json"]) == to_dict(tool)
    assert json.loads(kw["preset_json"]) == to_dict(preset)
    assert kw["dialect_toml"] == load_dialect("grbl").source
    assert kw["strict_inlay"] is True and kw["faced"] == 0.5
    assert kw["rpm"] == 18000 and type(kw["rpm"]) is int
    [(bsegs, blines, bjson)] = kw["before"]
    np.testing.assert_array_equal(bsegs, [(*s.start, *s.end) for s in earlier.segments])
    assert blines.tolist() == [s.line for s in earlier.segments] and json.loads(bjson) == to_dict(flat)

    # no tool, no preset, no rpm
    check.check(prog, machine, stock)
    assert (calls[-1]["tool_json"], calls[-1]["preset_json"], calls[-1]["rpm"], calls[-1]["before"]) == (
        None, None, None, [])
    # a negative rpm fits the kernel's i64: it judges it (out of range) as Python does
    check.check(prog, machine, stock, rpm=-5)
    assert calls[-1]["rpm"] == -5


def _fallbacks() -> list[tuple[str, dict[str, Any]]]:
    """(why, changes to the call) of inputs the kernel does not take as they are: Python judges them."""
    tools = _tools()
    flat, vbit = tools["flat-4mm-2f"], tools["v-30deg-1f"]
    text, five, half = cast(Any, "100"), cast(Any, 5), cast(Any, 2.5)   # wrong types, as a caller may pass them
    return [
        ("rpm 2**63", {"rpm": 2 ** 63}),
        ("rpm below i64", {"rpm": -(2 ** 63) - 1}),
        ("rpm np.uint64(2**63)", {"rpm": np.uint64(2 ** 63)}),
        ("float rpm", {"rpm": 1.5}),
        ("bool rpm", {"rpm": True}),
        ("NaN stock", {"stock": Stock(100, 80, float("nan"))}),
        ("inf tool", {"tool": dataclasses.replace(flat, diameter=math.inf)}),
        ("custom tool type", {"tool": dataclasses.replace(flat, type="conical")}),
        ("str in a number field", {"stock": Stock(text, 80, 6)}),
        ("non-str id", {"tool": dataclasses.replace(flat, id=five)}),
        ("flutes not an int", {"tool": dataclasses.replace(flat, flutes=half)}),
        ("flutes beyond u32", {"tool": dataclasses.replace(flat, flutes=2 ** 32)}),
        ("preset rpm beyond u32", {"tool": dataclasses.replace(
            flat, presets={"wood": dataclasses.replace(flat.presets["wood"], rpm=2 ** 32)})}),
        ("str faced", {"faced": "0.5"}),
        ("earlier ball cutter", {"before": [(_program(TEXT), tools["ball-4mm-test"])]}),
        ("earlier V-bit without angle", {"before": [(_program(TEXT), dataclasses.replace(vbit, angle=None))]}),
        ("earlier not a pair", {"before": [(_program(TEXT),)]}),
        ("unknown spindle control", {"machine": _machine(spindle_control="pwm")}),
        ("spindle range beyond u32", {"machine": _machine(spindle_rpm=(0, 2 ** 32))}),
    ]


def test_check_falls_back_to_python_for_what_the_kernel_does_not_take(monkeypatch):
    """GCODILE_NATIVE=0, GCODILE_NATIVE_DISABLE=check, a dialect changed or built by hand, and input that is not
    canonical (out-of-range integers, NaN, unknown enum values, coerced fields) stay in Python: the same findings as
    `_check_py`, the kernel never called. A laser is an `InputError` either way."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "_gcodile_native",
                        _fake_module(check=lambda **kw: calls.append(kw) or [], VERIFY_VERSION="9.9.9"))
    prog = _program(TEXT)
    base: dict[str, Any] = {"machine": _machine(), "stock": Stock(100, 80, 6), "tool": _tools()["flat-4mm-2f"]}

    def same(**changes: Any) -> None:
        kw = {**base, **changes}
        assert _rows(check.check(prog, **kw)) == _rows(check._check_py(prog, **kw)), changes
        assert check.checked(prog, **kw)[1] == f"gcodile.check {check._version()}", changes   # and says so

    for mode, disable in (("0", ""), ("1", "check")):
        monkeypatch.setenv("GCODILE_NATIVE", mode)
        monkeypatch.setenv("GCODILE_NATIVE_DISABLE", disable)
        same()
    monkeypatch.delenv("GCODILE_NATIVE")
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    assert calls == []

    grbl = load_dialect("grbl")
    for changed in (dataclasses.replace(grbl, format=dataclasses.replace(grbl.format, max_line=60)),
                    dataclasses.replace(grbl, source="")):
        monkeypatch.setattr(check, "load_dialect", lambda name="grbl", d=changed: d)
        same()
    monkeypatch.setattr(check, "load_dialect", load_dialect)
    assert calls == []

    for why, changes in _fallbacks():
        with contextlib.suppress(TypeError, ValueError, OverflowError):   # Python's own refusal is fine too
            same(**changes)
        assert calls == [], why

    assert check.checked(prog, **base)[1] == "gcodile-verify 9.9.9"
    assert len(calls) == 1   # and the canonical input reaches the kernel

    laser = load_machine("omtech-max1060")
    for mode in ("1", "0"):
        monkeypatch.setenv("GCODILE_NATIVE", mode)
        with pytest.raises(InputError, match="not a mill"):
            check.check(prog, laser, Stock(100, 80, 6))
    assert len(calls) == 1


def test_active_checker_names_the_checker_that_runs(monkeypatch):
    version = check._version()
    monkeypatch.setitem(sys.modules, "_gcodile_native",
                        _fake_module(check=lambda **kw: [], heightmap=lambda *a: None, VERIFY_VERSION="9.9.9"))
    assert check.active_checker() == "gcodile-verify 9.9.9"
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "heightmap")
    assert check.active_checker() == "gcodile-verify 9.9.9"
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", "check")
    assert check.active_checker() == f"gcodile.check {version}"
    monkeypatch.delenv("GCODILE_NATIVE_DISABLE")
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    assert check.active_checker() == f"gcodile.check {version}"
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    assert check.active_checker() == "gcodile-verify 9.9.9"


def test_setup_sheet_names_the_checkers_that_ran(monkeypatch):
    """The sheet names the checker that judged each file (`Output.checker`), not the one that is installed: a file
    the kernel does not take is judged by the Python rules, and the sheet says so. No files, no line."""
    from gcodile import report
    from gcodile.job import Job, Output

    monkeypatch.setitem(sys.modules, "_gcodile_native", _fake_module(check=lambda **kw: [], VERIFY_VERSION="9.9.9"))
    job = Job("p", _machine(), Stock(100, 80, 6))
    tool = _tools()["flat-4mm-2f"]

    def out(checker: str) -> Output:
        return Output(Path("p.nc"), tool, 18000, [], 1.0, Path("p.png"), checker)

    assert "Checked by" not in report.setup_sheet(job, [])
    assert "**Checked by:** `gcodile-verify 9.9.9`" in report.setup_sheet(job, [out("gcodile-verify 9.9.9")] * 2)
    both = report.setup_sheet(job, [out("gcodile-verify 9.9.9"), out("gcodile.check 1.0")])
    assert "**Checked by:** `gcodile-verify 9.9.9 and gcodile.check 1.0`" in both
    assert check.checker_names([]) == ""


def _package(tmp_path: Path) -> Any:
    from gcodile.package import package

    data = {"format": "gcodile-job", "version": 1, "units": "mm", "name": "t",
            "stock": {"width": 60, "height": 50, "thickness": 4}, "cutter": "flat-4mm-2f",
            "machine": "shapeoko-3-xxl", "options": {"tabs": False, "air_frame": False},
            "operations": [{"kind": "pocket", "id": "p", "label": "p", "holes": [], "open": False, "depth": 1,
                            "outer": [[15, 15], [45, 15], [45, 35], [15, 35]]}]}
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "job.json").write_text(json.dumps(data))
    res = package(tmp_path / "job.json", tmp_path / "out")
    assert res.ok, res.errors
    return res


def test_package_result_and_setup_sheet_name_the_python_checker(monkeypatch, tmp_path):
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    res = _package(tmp_path)
    want = f"gcodile.check {check._version()}"
    assert res.checker == want and res.as_dict()["checker"] == want
    assert f"**Checked by:** `{want}`" in Path(res.files["setup"]).read_text()


def test_package_result_and_setup_sheet_name_the_native_checker(monkeypatch, tmp_path):
    native_mod = _installed_native()
    calls = _spy(native_mod, monkeypatch)
    monkeypatch.setenv("GCODILE_NATIVE", "1")
    res = _package(tmp_path)
    want = f"gcodile-verify {native_mod.VERIFY_VERSION}"
    assert calls and res.checker == want and res.as_dict()["checker"] == want
    assert f"**Checked by:** `{want}`" in Path(res.files["setup"]).read_text()


# ---------------------------------------------------------------- the kernel itself

def _kernel_args(text: str, tool_id: str | None = "flat-4mm-2f") -> dict[str, Any]:
    tools = _tools()
    tool = None if tool_id is None else tools[tool_id]
    args = check._native_args(_program(text), _machine(), Stock(100, 80, 6), tool,
                              None if tool is None else tool.presets["wood"], False, None, 0.0, None)
    assert args is not None
    return args


def test_native_check_kernel_refuses_bad_input_with_value_error():
    native_mod = _installed_native()
    good = _kernel_args(TEXT)
    assert isinstance(native_mod.check(**good), list)
    n = len(good["lines"])
    bad = [
        {"segments": np.zeros((n, 5))},
        {"lines": np.arange(n + 1, dtype=np.int64)},
        {"lines": np.full(n, -1, dtype=np.int64)},
        {"rapid": np.zeros(n + 1, dtype=np.bool_)},
        {"feed": np.zeros(n + 1)},
        {"machine_json": "{not json"},
        {"stock_json": json.dumps({"size_x": 1})},
        {"tool_json": json.dumps({**json.loads(good["tool_json"]), "type": "conical"})},
        {"preset_json": json.dumps({**json.loads(good["preset_json"]), "rpm": -1})},
        {"machine_json": json.dumps(to_dict(load_machine("omtech-max1060")))},
        {"dialect_toml": "schema = 99\n"},
        {"dialect_toml": "not [ toml"},
        {"before": [(np.zeros((1, 6)), np.zeros(2, dtype=np.int64), good["tool_json"])]},
        {"before": [(np.zeros((1, 6)), np.zeros(1, dtype=np.int64), "{}")]},
    ]
    for change in bad:
        with pytest.raises(ValueError):
            native_mod.check(**{**good, **change})


@pytest.mark.parametrize("far", [1e12, 1e200, math.inf, math.nan])
def test_native_check_kernel_never_panics_on_far_moves(far):
    """A V-bit move far away, or to a coordinate that is no number: a `ValueError` (or `MemoryError`) or findings,
    never a panic."""
    native_mod = _installed_native()
    args = _kernel_args("G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F50\nG1 X30 F180\nG0 Z5\nM2\n", "v-30deg-1f")
    segs = args["segments"].copy()
    segs[-2, 3] = far
    segs[-1, 0] = far
    for change in ({"segments": segs},
                   {"before": [(segs, args["lines"], json.dumps(to_dict(_tools()["flat-4mm-2f"])))]}):
        try:
            got = native_mod.check(**{**args, **change})
        except (ValueError, MemoryError):
            continue
        assert isinstance(got, list) and all(isinstance(r, tuple) and len(r) == 4 for r in got)


# ---------------------------------------------------------------- golden parity

def _golden_text(path: Path) -> str:
    data = path.read_bytes()
    return (gzip.decompress(data) if path.suffix == ".gz" else data).decode("ascii")


def _lifted(prog: Any, dz: float) -> Any:
    """A faced file's program as the inlay package hands it on: its moves `dz` up (inlay_package._make)."""
    if not dz:
        return prog
    lift = lambda p: (p[0], p[1], p[2] + dz)
    return dataclasses.replace(prog, segments=[dataclasses.replace(s, start=lift(s.start), end=lift(s.end))
                                               for s in prog.segments])


def _golden_inputs(case: str) -> list[tuple[str, tuple, dict[str, Any]]]:
    """(where, args, keywords) of `check.check` for every recorded file of a golden case, as the recorder judged
    it (scripts/record_goldens.py)."""
    tools = load_tools("mill")
    case_dir = GOLDEN_DIR / case
    out: list[tuple[str, tuple, dict[str, Any]]] = []
    if case == "checker-adversarial":
        cases = json.loads((case_dir / "cases.json").read_text(encoding="utf-8"))["cases"]
        assert len(cases) == 25
        for c in cases:
            st = c["stock"]
            stock = Stock(st["size_x"], st["size_y"], st["thickness"], material=st["material"],
                          origin=tuple(st["origin"]))
            tool = tools[c["tool_id"]]
            before = [(_program(b["nc"], c["strict"]), tools[b["tool_id"]]) for b in c["before"]]
            args = (_program(c["nc"], c["strict"]), _machine(**c["machine_overrides"]), stock, tool,
                    tool.presets.get(c["preset_material"]))
            out.append((f"{case}/{c['name']}", args, {"strict_inlay": c["strict_inlay"], "before": before,
                                                      "rpm": c["rpm"]}))
        return out
    spec = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
    machine = load_machine(spec["machine_id"])
    recorded = json.loads((case_dir / "findings.json").read_text(encoding="utf-8"))["files"]
    doc = json.loads(gzip.decompress((case_dir / "toolpaths.json.gz").read_bytes()))
    strict = case == "notch-inlay-nc"
    progs: dict[str, tuple[Any, Any]] = {}
    for entry in doc["files"]:
        st = entry["stock"]
        stock = Stock(st["size_x"], st["size_y"], st["thickness"], material=st["material"],
                      origin=tuple(st["origin"]))
        for name in (entry["nc_file"], entry["nc_arcs_file"]):
            if name is None:
                continue
            rec = recorded[name]
            tool = tools[rec["tool_id"]]
            prog = _program(_golden_text(case_dir / name), strict)
            preset = tool.presets.get(rec["preset_material"]) if rec["preset_material"] else None
            kw = {"strict_inlay": rec["strict_inlay"], "before": [progs[b] for b in rec["before"]],
                  "faced": rec["faced"], "rpm": rec["rpm"]}
            out.append((f"{case}/{name}", (prog, machine, stock, tool, preset), kw))
            progs[name] = (_lifted(prog, rec["faced"]), tool)
    assert out
    return out


def _assert_golden_parity(monkeypatch: pytest.MonkeyPatch, cases: tuple[str, ...]) -> set[str]:
    calls = _spy(_installed_native(), monkeypatch)
    codes: set[str] = set()
    for case in cases:
        for where, args, kw in _golden_inputs(case):
            got = _judge(monkeypatch, calls, args, kw, where, golden=True)
            assert got is not None
            codes |= {f.code for f in got[1]}
    return codes


def test_native_check_matches_python_on_the_small_goldens(monkeypatch):
    """Every file of the heart and the pocket-and-trace case and all 25 checker-adversarial cases. The other golden
    cases: `test_native_check_matches_python_on_the_large_goldens` (slow)."""
    manifest = json.loads((GOLDEN_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert set(SMALL_CASES) | set(LARGE_CASES) == set(manifest["cases"]) - {"medial-and-geos-edge"}
    _assert_golden_parity(monkeypatch, SMALL_CASES)


def test_native_check_matches_python_on_the_large_goldens(monkeypatch):
    _assert_golden_parity(monkeypatch, LARGE_CASES)


# ---------------------------------------------------------------- every code

H = "G21 G90\nG0 Z5\n"
GROOVE = "G0 X10 Y10\nG1 Z{z} F300\nG1 X30 F800\nG0 Z5\nM2\n"


def _every_code_cases() -> list[tuple[str, tuple, dict[str, Any]]]:
    tools = _tools()
    flat, vbit, ball = tools["flat-4mm-2f"], tools["v-30deg-1f"], tools["ball-4mm-test"]
    m, std, tall = _machine(), Stock(100, 100, 6), Stock(100, 100, 30)
    cases: list[tuple[str, str, Any, Any, Any, dict[str, Any]]] = [
        ("unchecked R arc", H + "G0 X10 Y10\nG1 Z-1 F300\nG2 X20 Y10 R5 F500\nG0 Z5\nM2\n", m, std, flat, {}),
        ("arcs unsupported", H + "G0 X10 Y5\nG1 Z-1 F300\nG3 X30 Y5 I10 J0 F500\nG0 Z5\n", _machine(arcs=False),
         std, flat, {}),
        ("line too long", H + "(" + "x" * 80 + ")\n" + GROOVE.format(z=-1), m, std, flat, {}),
        ("missing G21", "G90\nG0 Z5\nG1 X10 F500\n", m, std, flat, {}),
        ("G20", "G20 G90\nG0 Z5\nG0 X1 Y1\nG1 Z-0.1 F100\nG0 Z5\n", m, std, flat, {}),
        ("G91", H + "G91\nG0 X10 Y10\nG1 Z-1 F300\nG0 Z5\n", m, std, flat, {}),
        ("no moves", "G21 G90\nM2\n", m, std, flat, {}),
        ("below zero, work area", H + "G0 X-3 Y10\nG1 Z-1 F300\nG1 X900 F500\nG0 Z5\n", m, std, flat, {}),
        ("clamp area", H + GROOVE.format(z=-1), m, Stock(900, 100, 6), flat, {}),
        ("spoilboard", H + "G1 X10 Y10 F500\nG1 Z-7.5\nG0 Z5\n", m, std, flat, {}),
        ("flute length", H + "G1 X10 Z-23 F500\nG0 Z5\n", m, tall, flat, {}),
        ("V-bit usable depth", H + "G0 X10 Y10\nG1 Z-5.9 F50\nG0 Z5\n", m, Stock(60, 60, 10), vbit, {}),
        ("rapid in material", H + "G1 Z-1 F500\nG0 X20\n", m, std, flat, {}),
        ("outside stock", H + "G0 X150 Y10\nG1 Z-1 F500\nG0 Z5\n", m, std, flat, {}),
        ("stock edge", H + "G0 X101 Y10\nG1 Z-1 F300\nG1 Y40 F800\nG0 Z5\n", m, std, flat, {}),
        ("feed missing", H + "G0 X10 Y10\nG1 Z-1\nG0 Z5\n", m, std, flat, {}),
        ("feed above machine", H + "G1 X10 Y10 Z-1 F5000\nG0 Z5\n", m, std, flat, {}),
        ("feed above preset", H + "G0 X10 Y10\nG1 Z-1 F300\nG1 X30 F1500\nG0 Z5\n", m, std, flat, {}),
        ("plunge above preset", H + "G0 X10 Y10\nG1 Z-1 F600\nG1 X30 F800\nG0 Z5\n", m, std, flat, {}),
        ("flat too deep", H + GROOVE.format(z=-5), m, std, flat, {"strict_inlay": True}),
        ("ball cut depth", H + GROOVE.format(z=-1), m, std, ball, {}),
        ("V-bit too deep", H + "G0 X10 Y10\nG1 Z-1.2 F50\nG1 X30 F180\nG0 Z5\n", m, Stock(60, 60, 10), vbit, {}),
        ("V-bit cut depth", H + "G0 X10 Y10\nG1 Z-0.3 F50\nG1 X30 F180\nG0 Z5\nM2\n", m, Stock(60, 60, 10), vbit,
         {}),
        ("thin floor", H + "G0 X20 Y20\nG1 Z-2.9 F300\nG1 X60 F500\nG1 Z-5.7 F300\nG1 X20 F500\nG0 Z5\n", m, std,
         flat, {}),
        ("spindle out of range", H + "M3 S30000\n" + GROOVE.format(z=-1), _machine(spindle_control="gcode"), std,
         flat, {"rpm": 30000}),
        ("manual rpm", H + GROOVE.format(z=-1), m, std, flat, {"rpm": 30000}),
        ("two speeds out of range", H + "M3 S9\nM3 S16\n" + GROOVE.format(z=-1), _machine(spindle_control="gcode"),
         std, flat, {}),   # reported in the order the file sets them, by both
        ("spindle missing", H + GROOVE.format(z=-1), _machine(spindle_control="gcode"), std, flat, {}),
        ("below safe Z", H + "G0 X10 Y10\nG1 Z-1 F300\nG1 X30 F800\nG0 Z1\n", m, std, flat, {}),
        ("no acceleration", H + GROOVE.format(z=-1), _machine(acceleration=None), std, flat, {}),
        ("no tool", H + GROOVE.format(z=-1), m, std, None, {}),
    ]
    out = []
    for name, text, machine, stock, tool, kw in cases:
        strict = name == "unchecked R arc"
        preset = None if tool is None else tool.presets["wood"]
        out.append((name, (_program(text, strict), machine, stock, tool, preset), kw))
    out.append(("strict missing M2", (_program(H + "G0 X10 Y10\nG1 Z-0.5 F50\nG1 X20 F180\nG0 Z5\n", True), m,
                                      Stock(60, 60, 10), vbit, vbit.presets["wood"]), {"strict_inlay": True}))
    return out


def test_native_check_emits_every_check_code_as_python_does(monkeypatch):
    """Hand-made inputs that between them raise each of the 31 `check.*` codes: both checkers emit each one, with
    parity on every input."""
    calls = _spy(_installed_native(), monkeypatch)
    py_codes: set[str] = set()
    rs_codes: set[str] = set()
    for where, args, kw in _every_code_cases():
        got = _judge(monkeypatch, calls, args, kw, where, golden=True)
        assert got is not None
        py_codes |= {f.code for f in got[0]}
        rs_codes |= {f.code for f in got[1]}
    assert len(CHECK_CODES) == 31
    assert py_codes == rs_codes == CHECK_CODES, (CHECK_CODES - py_codes, CHECK_CODES - rs_codes)


# ---------------------------------------------------------------- seeded differential

def _random_text(rng: np.random.Generator) -> str:
    """A small random program over about 0..45 mm: rapids, feeds and plunges, I J arcs, R arcs, missing feeds,
    long comments, unknown words, a missing G21, a missing end."""
    lines = [str(rng.choice(["G21 G90", "G21 G90", "G21 G90 G17 G94", "G90"])), f"G0 Z{rng.choice([5, 3, 0.3])}"]
    if rng.random() < 0.4:
        lines.append(f"M3 S{int(rng.integers(0, 30001))}")
    c = lambda lo, hi: f"{rng.uniform(lo, hi):.3f}"
    for _ in range(int(rng.integers(0, 25))):
        r = rng.random()
        if r < 0.15:
            lines.append(f"G0 X{c(-2, 45)} Y{c(-2, 45)}")
        elif r < 0.25:
            lines.append(f"G0 Z{rng.choice(['5', c(-2, 3)])}")
        elif r < 0.6:
            feed = "" if rng.random() < 0.05 else f" F{rng.choice([50, 180, 300, 800, 1500, 2500])}"
            lines.append(f"G1 X{c(-2, 45)} Y{c(-2, 45)} Z{c(-7, 1)}{feed}")
        elif r < 0.72:
            lines.append(f"G1 Z{c(-7, 0.5)} F{rng.choice([50, 300, 600])}")
        elif r < 0.84:
            lines.append(f"{rng.choice(['G2', 'G3'])} X{c(0, 40)} Y{c(0, 40)} I{c(-6, 6)} J{c(-6, 6)} F500")
        elif r < 0.9:
            lines.append("(" + "x" * int(rng.integers(5, 90)) + ")")
        elif r < 0.95:
            lines.append(f"G1 X{c(0, 40)} A2 F300")
        else:
            lines.append(f"G2 X{c(0, 40)} Y{c(0, 40)} R5 F500")
    if rng.random() < 0.8:
        lines.append("G0 Z5")
    if rng.random() < 0.7:
        lines.append("M2")
    return "\n".join(lines) + "\n"


def _random_case(rng: np.random.Generator) -> tuple[tuple, dict[str, Any]]:
    tools = _tools()
    strict = bool(rng.random() < 0.3)
    prog = _program(_random_text(rng), strict)
    machine = _machine(arcs=bool(rng.random() < 0.8), spindle_control=str(rng.choice(["manual", "gcode"])))
    origin = (0.0, 0.0) if rng.random() < 0.7 else (float(rng.uniform(0, 3)), float(rng.uniform(0, 3)))
    stock = Stock(float(rng.uniform(25, 50)), float(rng.uniform(25, 50)), float(rng.uniform(2, 8)), origin=origin)
    tool_id = rng.choice(["flat-4mm-2f", "flat-2mm-2f", "ball-4mm-test", "v-30deg-1f", "v-60deg-1f", "none"])
    tool = None if tool_id == "none" else tools[str(tool_id)]
    preset = None if tool is None or rng.random() < 0.15 else tool.presets.get("wood")
    before: list[tuple[Any, Any]] = []
    if tool is not None and tool.type == "vbit" and rng.random() < 0.5:
        earlier = str(rng.choice(["flat-4mm-2f", "v-60deg-1f"]))
        before.append((_program(_random_text(rng)), tools[earlier]))
    kw = {"strict_inlay": bool(rng.random() < 0.3), "before": before,
          "faced": float(rng.choice([0.0, 0.0, 0.5])),
          "rpm": rng.choice([None, None, -5, 18000, int(rng.integers(0, 30001))])}
    return (prog, machine, stock, tool, preset), kw


def _assert_differential(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    calls = _spy(_installed_native(), monkeypatch)
    judged = 0
    for i in range(count):
        rng = np.random.default_rng(SEED + i)
        args, kw = _random_case(rng)
        judged += _judge(monkeypatch, calls, args, kw, f"seed {SEED}+{i}") is not None
    assert judged >= count * 0.9   # boundary cases are rare


def test_native_check_matches_python_on_random_programs(monkeypatch):
    """Seeded random programs, machines, stocks, cutters, presets, rpms and earlier files (SEED); the long run:
    `test_native_check_matches_python_on_many_random_programs` (slow)."""
    _assert_differential(monkeypatch, 20)


def test_native_check_matches_python_on_many_random_programs(monkeypatch):
    _assert_differential(monkeypatch, 300)


# ---------------------------------------------------------------- cross product: either build, either checker

def _built_files(case: str) -> list[tuple[str, tuple, dict[str, Any]]]:
    """The files of a golden case built from its input.json (as tests/test_goldens.py builds them) and read back,
    with the checker's input for each, in the GCODILE_NATIVE mode set now."""
    from test_goldens import REC

    from gcodile.job import toolpaths_of
    from gcodile.model import JobSpec, from_dict
    from gcodile.ops import prepare_pockets
    from gcodile.post import to_gcode

    spec = from_dict(JobSpec, json.loads((GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8")))
    job = prepare_pockets(REC.job_from_spec(spec))
    tps, _ = toolpaths_of(job)
    by_tool: dict[str, list[Any]] = {t: [] for t in job.tool_order}
    for tp in tps:
        by_tool.setdefault(tp.tool_id, []).append(tp)
    out: list[tuple[str, tuple, dict[str, Any]]] = []
    before: list[tuple[Any, Any]] = []
    for tool_id, group in by_tool.items():
        if not group:
            continue
        tool = job.tool(tool_id)
        prog = gcode.parse(to_gcode(job, group, precision=3, arcs=False))
        out.append((f"{case}/{tool_id}", (prog, job.machine, job.stock, tool, tool.presets.get(job.stock.preset)),
                    {"before": list(before), "rpm": group[0].rpm}))
        before.append((prog, tool))
    assert out
    return out


@pytest.mark.parametrize("case", ["heart-profile", "b2-vcarve-plain"])
def test_either_build_judged_by_either_checker(monkeypatch, case):
    """The files built in Python (GCODILE_NATIVE=0) and with the kernels (GCODILE_NATIVE=1), each judged by both
    checkers: all four verdicts agree (the b2 V-carve is slow)."""
    calls = _spy(_installed_native(), monkeypatch)
    builds = []
    for mode in ("0", "1"):
        monkeypatch.setenv("GCODILE_NATIVE", mode)
        builds.append(_built_files(case))
    monkeypatch.setenv("GCODILE_NATIVE", "0")
    py_build, rs_build = builds
    assert [w for w, _, _ in py_build] == [w for w, _, _ in rs_build]
    for (where, pargs, pkw), (_, rargs, rkw) in zip(py_build, rs_build, strict=True):
        a = _judge(monkeypatch, calls, pargs, pkw, f"{where} built in Python", golden=True)
        b = _judge(monkeypatch, calls, rargs, rkw, f"{where} built natively", golden=True)
        assert a is not None and b is not None
        _assert_parity(a[0], b[0], f"{where}: the two builds")
        _assert_parity(a[0], b[1], f"{where}: Python build, Python checker / native build, native checker")
