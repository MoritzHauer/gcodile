"""Protocol v3 golden fixtures against the Rust engine (`native/crates/gcodile-engine`, `gcodile-engine`).

The same stored requests as `tests/test_golden_v3.py` (never edited), run through `gcodile-engine call` and one
`gcodile-engine serve` session, for every golden whose method the Rust engine offers (read from its own
method-not-found answer, so a method it gains is picked up). The test skips when the binary is not built
(`cargo build -p gcodile-engine` in `native/`, or `$GCODILE_ENGINE`).

Where an answer legitimately differs by engine, only that is normalized, here, on both sides (`same`):
- the engine version, the V-bits and the paths of the out_dir (as `scripts/record_v3_goldens.py` does);
- `checker` ("gcodile.check <v>" in Python, "gcodile-verify <v>" in Rust) and `capabilities.geometry`, `backends`
  (the geometry and Voronoi engines named: shapely/GEOS vs gcodile-geom);
- `engine.hello`: the Rust engine has no `drill`, no `pair` and no `settings`, so those are not in its answer;
- the milled-result analysis (`milled.analyse`, the `build.milled` findings and `<name>_milled.jpg`) is Python's: the
  Rust engine draws `<name>_milled.png` and nothing more, so the expected side drops those findings and the .jpg;
- `SETUP.md` is compared by what it must name (machine, stock, tool), not by hash: the Rust engine writes
  gcodile-plan's sheet, Python's `package` sheet has other words (and the checker's name);
- pictures are never compared (previews are data, protocol-v3.md "Previews as data": matplotlib vs tiny-skia);
- `method-unknown`: the list of methods the engine has.
The bytes of every `.nc` file and of the parts `.svg` are compared as stored. A golden whose bytes differ for a
reason the Rust core has (marked `XFAIL`) fails strictly the day it passes, so the entry is removed then.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from gcodile.model import load_schema

ROOT = Path(__file__).resolve().parents[1]


def _load_recorder():
    spec = importlib.util.spec_from_file_location("record_v3_goldens", ROOT / "scripts" / "record_v3_goldens.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REC = _load_recorder()
STORED = REC.load()


def engine_binary() -> str | None:
    env = os.environ.get("GCODILE_ENGINE")
    if env:
        return env if Path(env).is_file() else None
    for kind in ("release", "debug"):
        p = ROOT / "native" / "target" / kind / "gcodile-engine"
        if p.is_file():
            return str(p)
    return shutil.which("gcodile-engine")


BIN: str = engine_binary() or ""
pytestmark = pytest.mark.skipif(not BIN, reason="gcodile-engine is not built (cargo build -p gcodile-engine)")

# case -> why the Rust engine's files differ from the recorded ones (strict: remove the entry when it passes)
XFAIL: dict[str, str] = {}


def run_env(tmp: Path) -> dict[str, str]:
    return {**os.environ, "GCODILE_DATA": str(ROOT / "gcodile" / "data"), "GCODILE_ENGINE_LOG_DIR": str(tmp / "logs")}


def offered(tmp: Path) -> set[str]:
    run = subprocess.run([BIN, "call", "nothing.here"], capture_output=True, text=True, env=run_env(tmp), timeout=60,
                         stdin=subprocess.DEVNULL)
    msg = json.loads(run.stdout)["error"]["message"]
    return set(re.search(r"this engine has: (.*)\)$", msg).group(1).split(", "))  # type: ignore[union-attr]


def call(name: str, method: str, params: Any, writes: bool, tmp: Path) -> dict:
    out = tmp / f"call-{name}"
    pfile = tmp / f"{name}.params.json"
    pfile.write_text(json.dumps(params), encoding="utf-8")
    cmd = [BIN, "call", method, "--params", str(pfile)] + (["--out", str(out)] if writes else [])
    run = subprocess.run(cmd, capture_output=True, text=True, env=run_env(tmp), timeout=600, stdin=subprocess.DEVNULL)
    lines = run.stdout.splitlines()
    assert len(lines) == 1, f"{name}: not one JSON line on stdout:\n{run.stdout}\n{run.stderr}"
    return REC.entry_of(name, method, params, writes, run.returncode, json.loads(lines[0]), out if writes else None)


def raw(method: str, params: Any, tmp: Path) -> dict:
    """The answer as the binary wrote it (no normalization)."""
    pfile = tmp / "raw.params.json"
    pfile.write_text(json.dumps(params), encoding="utf-8")
    run = subprocess.run([BIN, "call", method, "--params", str(pfile)], capture_output=True, text=True,
                         env=run_env(tmp), timeout=120, stdin=subprocess.DEVNULL)
    return json.loads(run.stdout)


def serve(cases: dict[str, tuple[str, Any, bool]], tmp: Path) -> dict[str, dict]:
    proc = subprocess.Popen([BIN, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=run_env(tmp))
    assert proc.stdin is not None and proc.stdout is not None
    got: dict[str, dict] = {}
    try:
        for n, (name, (method, params, writes)) in enumerate(cases.items(), 1):
            out = tmp / f"serve-{name}"
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": n, "method": method, "params": params}
            if writes:
                msg["out_dir"] = str(out)
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            while True:
                line = proc.stdout.readline()
                assert line, f"{name}: the session ended: {proc.stderr.read() if proc.stderr else ''}"
                reply = json.loads(line)
                if reply.get("id") == n and "method" not in reply:
                    break
            if "error" in reply:
                code, answer = REC.EXIT_OF_ERROR.get(reply["error"]["code"], 2), {"error": reply["error"]}
            else:
                answer = reply["result"]
                code = 0 if answer.get("ok", True) else 1
            got[name] = REC.entry_of(name, method, params, writes, code, answer, out if writes else None)
        proc.stdin.close()
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
    return got


# ---------------------------------------------------------------- the normalization

def _normal(rec: dict, expected: bool) -> dict:
    """`rec` (a fixture entry) with what legitimately differs by engine taken out; see the module's docstring."""
    rec = json.loads(json.dumps(rec))
    a = rec["answer"]
    if "error" in a:
        if rec["method"] == "job.nope":
            a["error"]["message"] = a["error"]["message"].split(" (this engine has:")[0]
        return rec
    for key in ("checker", "backends"):
        if key in a:
            a[key] = f"<{key}>"
    if rec["method"] == "engine.hello":
        caps = a["capabilities"]
        caps["geometry"] = "<geometry>"
        caps["ops"].pop("drill", None)
        for key in ("settings", "pair"):
            a.pop(key, None)
            a["documents"].pop(key, None)
    if expected:   # what only Python's milled analysis makes
        if "findings" in a:
            a["findings"] = [f for f in a["findings"] if f["code"] != "build.milled"]
        if "artefacts" in a:
            a["artefacts"] = [x for x in a["artefacts"] if not x["name"].endswith("_milled.jpg")]
    rec["files"] = {k: v for k, v in rec.get("files", {}).items() if k != "SETUP.md"}
    return rec


def differences(a: Any, b: Any, path: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b))
                for d in differences(a.get(k, "<missing>"), b.get(k, "<missing>"), f"{path}.{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: rust {a!r} != python {b!r}"]


def same(expected: dict, got: dict, tmp: Path) -> None:
    diff = differences(_normal(got, False), _normal(expected, True))
    assert not diff, "\n".join(diff)


def check_setup_sheet(rec: dict, out: Path) -> None:
    """SETUP.md of a made job names the machine, the board's thickness and each cutter."""
    params, answer = rec["params"], rec["answer"]
    if rec["method"] != "job.package" or not answer.get("ok"):
        return
    sheet = (out / "SETUP.md").read_text(encoding="utf-8")
    assert params["machine"] in sheet
    assert f"**{params['stock']['thickness']:g} mm**" in sheet
    for a in answer["artefacts"]:
        if a["role"] == "router":
            assert a["cutter"] in sheet and a["name"] in sheet


@pytest.fixture(scope="module")
def methods(tmp_path_factory) -> set[str]:
    return offered(tmp_path_factory.mktemp("offered"))


def runs_on_rust(name: str, methods: set[str]) -> bool:
    """A golden runs when the Rust engine offers its method, or when it is the golden of an unknown method."""
    method = REC.CASES[name][0]
    return method in methods or STORED[name]["answer"].get("error", {}).get("code") == -32601


def cases_offered(methods: set[str]) -> list[str]:
    return [n for n in REC.CASES if runs_on_rust(n, methods)]


def test_the_rust_engine_offers_what_the_docs_say(methods):
    assert methods == {"engine.hello", "engine.shutdown", "gcode.check", "job.clear", "job.package", "job.plan",
                       "job.validate", "library.get", "library.list"}
    assert not methods & {"pair.validate", "pair.package", "settings.get", "gcode.simulate"}


@pytest.mark.parametrize("method", ["pair.validate", "pair.package", "pair.outline", "pair.clear", "settings.get",
                                    "settings.set", "settings.reset", "gcode.simulate"])
def test_the_methods_the_rust_core_cannot_do_yet_answer_method_not_found(method, tmp_path):
    got = call("nf", method, {}, False, tmp_path)
    assert got["exit"] == 2 and got["answer"]["error"]["code"] == -32601
    assert got["answer"]["error"]["message"].startswith(f"unknown method '{method}' (this engine has: engine.hello")


@pytest.mark.parametrize("name", list(REC.CASES))
def test_golden_v3_through_gcodile_engine_call(name, tmp_path, methods):
    method, params, writes = REC.CASES[name]
    if not runs_on_rust(name, methods):
        pytest.skip(f"{method}: the Rust engine does not offer it (method-not-found, absent from engine.hello)")
    got = call(name, method, params, writes, tmp_path)
    same(STORED[name], got, tmp_path)
    if writes:
        check_files(name, got, tmp_path / f"call-{name}")


def check_files(name: str, got: dict, out: Path) -> None:
    exp = {k: v for k, v in STORED[name].get("files", {}).items() if k != "SETUP.md"}
    if name in XFAIL and exp != {k: v for k, v in got["files"].items() if k != "SETUP.md"}:
        pytest.xfail(XFAIL[name])
    assert {k: v for k, v in got["files"].items() if k != "SETUP.md"} == exp
    if STORED[name]["answer"].get("ok"):
        check_setup_sheet(STORED[name], out)


def test_golden_v3_through_one_gcodile_engine_serve_session(tmp_path, methods):
    names = cases_offered(methods)
    got = serve({n: REC.CASES[n] for n in names}, tmp_path)
    assert set(got) == set(names)
    for n in names:
        same(STORED[n], got[n], tmp_path)
        if REC.CASES[n][2]:
            check_files(n, got[n], tmp_path / f"serve-{n}")


def test_rust_answers_hold_to_the_strict_result_schema(tmp_path, methods):
    schema = load_schema("result-v3")
    for n in cases_offered(methods):
        method, params, writes = REC.CASES[n]
        if not method.startswith("job."):
            continue
        got = call(n, method, params, writes, tmp_path)["answer"]
        if "error" not in got:
            Draft202012Validator(schema).validate(got)


def test_rust_hello_holds_to_the_hello_schema_without_settings(tmp_path):
    """The strict hello schema requires `settings` (the version of `gcodile settings`); the Rust engine has no such
    command and says nothing about it. Everything else holds."""
    schema = json.loads(json.dumps(load_schema("hello")))
    schema["required"].remove("settings")
    schema["properties"]["documents"]["required"].remove("settings")
    got = raw("engine.hello", {"client": {"name": "t", "version": "0"}, "protocols": [3]}, tmp_path)
    Draft202012Validator(schema).validate(got)
    assert set(got["documents"]) == {"job"} and "drill" not in got["capabilities"]["ops"]
    from gcodile.package import handshake
    assert got["vbits"] == handshake()["vbits"] and got["reads"] == handshake()["reads"]


def test_hello_ops_are_the_python_registrys_for_the_kinds_rust_runs(tmp_path):
    from gcodile.opkinds import capabilities
    got = call("engine-hello", "engine.hello", {}, False, tmp_path)["answer"]
    ops = got["capabilities"]["ops"]
    py = capabilities()
    assert set(ops) == {"cut_out", "cut_hole", "pocket", "engrave", "vcarve"}
    assert ops == {k: py[k] for k in ops}


def test_the_files_the_rust_engine_writes(tmp_path):
    """The staging and `out_dir` rules of gcodile/engine/job.py: the result file is the answer, the stage is gone."""
    method, params, _ = REC.CASES["job-sign-v3-package"]
    got = call("sign", method, params, True, tmp_path)
    out = tmp_path / "call-sign"
    assert sorted(p.name for p in out.iterdir()) == ["SETUP.md", "sign.nc", "sign.png", "sign.result.json", "sign.svg",
                                                     "sign_milled.png"]
    result = json.loads((out / "sign.result.json").read_text(encoding="utf-8"))
    assert REC.normalize(result, out) == got["answer"]
    assert hashlib.sha256((out / "sign.nc").read_bytes()).hexdigest() == STORED["job-sign-v3-package"]["files"]["sign.nc"]
    assert all((out / a["name"]).is_file() for a in got["answer"]["artefacts"])
    assert (out / "sign_milled.png").read_bytes()[:4] == b"\x89PNG"


def test_a_refusal_leaves_only_its_result_and_stale_stages_go(tmp_path):
    out = tmp_path / "out"
    stale = out / ".gcodile-stage-refused-abcd1234"
    stale.mkdir(parents=True)
    other = out / ".gcodile-stage-other-abcd1234"
    other.mkdir()
    (out / "refused.nc").write_text("old")
    (out / "keep.txt").write_text("mine")
    method, params, _ = REC.CASES["job-refused-v3-package"]
    pfile = tmp_path / "p.json"
    pfile.write_text(json.dumps(params))
    run = subprocess.run([BIN, "call", method, "--params", str(pfile), "--out", str(out)], capture_output=True,
                         text=True, env=run_env(tmp_path), stdin=subprocess.DEVNULL, timeout=120)
    assert run.returncode == 1
    assert sorted(p.name for p in out.iterdir()) == [".gcodile-stage-other-abcd1234", "keep.txt", "refused.result.json"]


def test_job_clear_removes_exactly_the_jobs_files(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for f in ("t.nc", "t.png", "t_1_flat-4mm-2f.nc", "t_milled.png", "SETUP.md", "t.result.json", "t-2.nc", "x.nc"):
        (out / f).write_text("x")
    (out / ".gcodile-stage-t-abcd1234").mkdir()
    (out / ".gcodile-stage-t-2-abcd1234").mkdir()
    pfile = tmp_path / "p.json"
    pfile.write_text(json.dumps({"name": "t"}))
    run = subprocess.run([BIN, "call", "job.clear", "--params", str(pfile), "--out", str(out)], capture_output=True,
                         text=True, env=run_env(tmp_path), stdin=subprocess.DEVNULL, timeout=60)
    assert run.returncode == 0
    answer = json.loads(run.stdout)
    assert answer["removed"] == sorted([".gcodile-stage-t-abcd1234", "SETUP.md", "t.nc", "t.png", "t.result.json",
                                        "t_1_flat-4mm-2f.nc", "t_milled.png"])
    assert sorted(p.name for p in out.iterdir()) == [".gcodile-stage-t-2-abcd1234", "t-2.nc", "x.nc"]


def test_library_answers_hold_to_the_library_schema(tmp_path):
    schema = load_schema("library")
    listed = call("l", "library.list", {}, False, tmp_path)["answer"]
    Draft202012Validator(schema).validate(listed)
    assert [m["id"] for m in listed["machines"]] == ["cloudray-mp60", "omtech-max1060", "shapeoko-3-xxl"]
    assert [c["id"] for c in listed["cutters"]][:3] == ["flat-2mm-2f", "flat-4mm-2f", "flat-6mm-2f"]
    for kind, eid in (("machine", "shapeoko-3-xxl"), ("cutter", "v-60deg-1f"), ("material", listed["materials"][0]["id"]),
                      ("dialect", "grbl")):
        got = call("g", "library.get", {"kind": kind, "id": eid}, False, tmp_path)["answer"]
        Draft202012Validator(schema).validate(got)
    bad = call("g", "library.get", {"kind": "cutter", "id": "nope"}, False, tmp_path)
    assert bad["exit"] == 2 and bad["answer"]["error"]["code"] == -32602


def test_library_matches_the_python_engine(tmp_path):
    """The shipped values (no local settings): the Rust list and get give what the Python engine gives."""
    env = {**os.environ, "PYTHONPATH": str(ROOT), "GCODILE_SETTINGS": str(tmp_path / "settings"),
           "GCODILE_NATIVE": "0"}
    for method, params in (("library.list", {}), ("library.get", {"kind": "machine", "id": "shapeoko-3-xxl"}),
                           ("library.get", {"kind": "cutter", "id": "v-60deg-1f"}),
                           ("library.get", {"kind": "dialect", "id": "grbl"})):
        pfile = tmp_path / "p.json"
        pfile.write_text(json.dumps(params))
        py = subprocess.run([sys.executable, "-m", "gcodile", "engine", "call", method, "--params", str(pfile)],
                            capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
                            stdin=subprocess.DEVNULL)
        rs = call("lib", method, params, False, tmp_path)["answer"]
        assert rs == json.loads(py.stdout), method


# ---------------------------------------------------------------- the Python engine as the oracle, on more jobs

def _job(ops: list, version: int = 3, name: str = "t", **kw: Any) -> dict:
    return REC.job(ops, version, name, **kw)


def _cases() -> dict[str, dict]:
    rect, segs = REC.rect, REC.segs
    notabs = json.loads(json.dumps(REC.SIGN_V3))
    notabs["options"] = {"tabs": False, "air_frame": True}
    return {
        "notabs-airframe": notabs,
        "inner-hole-and-cut-hole": _job([
            {"kind": "cut_out", "id": "o", "label": "O", "segments": [segs(rect(5, 5, 65, 45)), segs(rect(20, 20, 40, 35))]},
            {"kind": "cut_hole", "id": "h", "label": "H", "segments": [segs(rect(50, 15, 58, 25))]}]),
        "pocket-open-to-the-cut-out": _job([
            {"kind": "pocket", "id": "p", "label": "P", "depth": 2, "segments": [segs(rect(2, 2, 40, 30))]},
            {"kind": "cut_out", "id": "o", "label": "O", "segments": [segs(rect(2.5, 2.5, 60, 45))]}]),
        "two-cutters": _job([
            {"kind": "pocket", "id": "p", "label": "P", "depth": 2, "cutter": "flat-6mm-2f",
             "segments": [segs(rect(10, 10, 40, 40))]},
            {"kind": "engrave", "id": "e", "label": "E", "depth": 0.5, "cutter": "flat-2mm-2f",
             "segments": [[{"to": [10, 5]}, {"to": [60, 5]}]]}]),
        "deep-engrave": _job([{"kind": "engrave", "id": "e", "label": "E", "depth": 5.9,
                               "segments": [[{"to": [10, 5]}, {"to": [60, 5]}]]}]),
        "v1-sign": REC.SIGN_V1,
    }


def _refusals() -> dict[str, dict]:
    rect, segs = REC.rect, REC.segs
    one = lambda **op: _job([{"id": "a", "label": "A", **op}])
    dialect = _job([{"kind": "cut_out", "id": "a", "label": "A", "segments": [segs(rect(10, 10, 30, 30))]}])
    dialect["dialect"] = "marlin"
    machine = json.loads(json.dumps(REC.SIGN_V3))
    machine["machine"] = "nope"
    flat = json.loads(json.dumps(REC.SIGN_V3))
    flat["stock"]["thickness"] = 0
    return {
        "narrow-pocket": one(kind="pocket", depth=2, segments=[segs(rect(10, 10, 12, 40))]),
        "off-the-page": one(kind="cut_out", segments=[segs(rect(0, 0, 30, 30))]),
        "too-close": _job([{"kind": "cut_out", "id": "a", "label": "A", "segments": [segs(rect(5, 5, 25, 25))]},
                           {"kind": "cut_out", "id": "b", "label": "B", "segments": [segs(rect(26, 5, 46, 25))]}]),
        "unknown-cutter": one(kind="cut_out", cutter="nope", segments=[segs(rect(5, 5, 25, 25))]),
        "too-deep": one(kind="pocket", depth=9, segments=[segs(rect(10, 10, 30, 30))]),
        "empty": _job([]),
        "unknown-kind": one(kind="zap"),
        "separate-shapes": one(kind="pocket", depth=2,
                               segments=[segs(rect(10, 10, 20, 20)), segs(rect(30, 30, 40, 40))]),
        "crossing": one(kind="pocket", depth=2,
                        segments=[[{"to": [10, 10]}, {"to": [30, 30]}, {"to": [30, 10]}, {"to": [10, 30]},
                                   {"to": [10, 10]}]]),
        "hole-in-pocket": one(kind="pocket", depth=2, segments=[segs(rect(10, 10, 60, 40)), segs(rect(20, 20, 30, 30))]),
        "engrave-off-the-page": one(kind="engrave", depth=1, segments=[[{"to": [1, 1]}, {"to": [30, 30]}]]),
        "other-dialect": dialect,
        "unknown-machine": machine,
        "no-thickness": flat,
        "notch-narrower-than-the-cutter": one(kind="cut_out", segments=[segs(
            [[10, 10], [40, 10], [40, 40], [26, 40], [26, 20], [24, 20], [24, 40], [10, 40]])]),
        "v-carve-open": _job([{"kind": "vcarve", "id": "a", "label": "A", "depth": 1, "bit": "v-60deg-1f",
                               "open": True, "rings": [REC.rect(10, 10, 30, 30)]}], 2),
        "v-carve-with-a-flat-cutter": _job([{"kind": "vcarve", "id": "a", "label": "A", "depth": 1, "bit": "flat-4mm-2f",
                                             "open": False, "rings": [REC.rect(10, 10, 30, 30)]}], 2),
        "v-carve-too-deep-for-the-bit": _job([{"kind": "vcarve", "id": "a", "label": "A", "depth": 5.5,
                                               "bit": "v-60deg-1f", "open": False, "rings": [REC.rect(10, 10, 30, 30)]}], 2),
    }


def _python_serve(cases: dict[str, tuple[str, Any, bool]], tmp: Path) -> dict[str, dict]:
    return REC.serve(cases, tmp, REC.env(tmp / "settings"))


def test_refusals_read_the_same_in_rust_and_python(tmp_path):
    """`job.validate` on jobs the drawing checks refuse (and one that passes): the same findings, texts and order."""
    cases = {n: ("job.validate", p, False) for n, p in _refusals().items()}
    py = _python_serve(cases, tmp_path / "py")
    rs = serve(cases, tmp_path / "rs")
    for n in cases:
        same(py[n], rs[n], tmp_path)
    assert sum(not r["answer"]["ok"] for r in py.values()) >= 17   # the cases do refuse


def test_drill_is_the_one_kind_python_runs_and_rust_refuses(tmp_path):
    drill = _job([{"kind": "drill", "id": "a", "label": "A", "depth": 2, "points": [[10, 10]]}])
    got = call("drill", "job.validate", drill, False, tmp_path)
    assert got["exit"] == 1
    assert [(f["code"], f["shape_id"], f["text"]) for f in got["answer"]["findings"]] == [
        ("job.op.unsupported", "a", "This engine cannot run 'drill' in a job.")]


def test_more_jobs_package_to_the_same_files_and_answers_in_rust_and_python(tmp_path):
    cases = {n: ("job.package", p, True) for n, p in _cases().items()}
    py = _python_serve(cases, tmp_path / "py")
    rs = serve(cases, tmp_path / "rs")
    for n in cases:
        same(py[n], rs[n], tmp_path)
        assert {k: v for k, v in rs[n]["files"].items() if k != "SETUP.md"} == \
            {k: v for k, v in py[n]["files"].items() if k != "SETUP.md"}, n


def test_v_carve_files_differ_by_the_geometry_engines_not_by_minutes_or_findings(tmp_path):
    """The V-bit file is not vertex for vertex the Python one (ADR 0016: GEOS vs gcodile-geom, pyvoronoi vs
    boostvoronoi, bounded in `geometry-and-tolerances.md`); the flat file, the minutes and the findings are."""
    rect = REC.rect
    carve = _job([{"kind": "cut_out", "id": "o", "label": "O", "segments": [REC.segs(rect(8, 8, 62, 42))]},
                  {"kind": "vcarve", "id": "bar", "label": "Bar", "depth": 2.0, "bit": "v-60deg-1f", "clear": True,
                   "segments": [REC.segs(rect(35, 15, 55, 21))]}], 3, "carved")
    cases = {"carve": ("job.package", carve, True)}
    py = _python_serve(cases, tmp_path / "py")["carve"]
    rs = serve(cases, tmp_path / "rs")["carve"]
    names = lambda rec: sorted(rec["files"])
    assert names(rs) == names(py)
    same({**py, "files": {}}, {**rs, "files": {}}, tmp_path)
    assert rs["files"]["carved_1_flat-4mm-2f.nc"] == py["files"]["carved_1_flat-4mm-2f.nc"]
    assert rs["files"]["carved_2_v-60deg-1f.nc"] != py["files"]["carved_2_v-60deg-1f.nc"]   # strict: fix when equal
