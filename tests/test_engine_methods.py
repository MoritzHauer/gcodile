"""Protocol v3 method families in process: engine.hello, library.*, gcode.* (the transports: test_engine_transport.py)."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import jsonschema
import pytest
from jsonschema import Draft202012Validator

from gcodile import config
from gcodile.engine import BadRequest, Context, transport
from gcodile.engine.hello import hello_object
from gcodile.model import load_schema
from gcodile.package import PROGRESS, handshake

ROOT = Path(__file__).resolve().parents[1]
METHODS = transport.load_methods()
HEART = ROOT / "projects" / "heart" / "out" / "heart.nc"


def run(method: str, params: dict | None = None, ctx: Context | None = None) -> dict:
    return METHODS[method](params or {}, ctx or Context())


def valid(name: str, data) -> None:
    Draft202012Validator(load_schema(name)).validate(json.loads(json.dumps(data)))


def test_hello_is_the_handshake_plus_v3_keys():
    h = hello_object()
    valid("hello", h)
    assert {k: h[k] for k in handshake()} == handshake()
    from gcodile import opkinds
    assert h["capabilities"]["ops"] == opkinds.capabilities() and "cut_out" in h["capabilities"]["ops"]
    for spec in h["capabilities"]["ops"].values():
        valid("opkind", spec)
    assert "grbl" in h["capabilities"]["dialects"]
    assert ("findings" in h) == bool(opkinds.plugin_findings())
    with pytest.raises(BadRequest, match="client"):
        run("engine.hello", {"client": "inkscape"})
    with pytest.raises(BadRequest, match="integers"):
        run("engine.hello", {"protocols": "3"})
    with pytest.raises(jsonschema.ValidationError):
        valid("hello", {**h, "reads": {"job": [1, 2]}})   # reads stays a list (installed extensions test it)
    valid("hello", {**h, "findings": [{"severity": "warning", "code": "job.ops.plugin_broken", "text": "x"}]})


def test_hello_reports_a_broken_operation_plugin(monkeypatch):
    from gcodile import opkinds
    from gcodile.model.errors import Finding
    monkeypatch.setattr(opkinds, "plugin_findings", lambda: [Finding("WARNING", "plugin x is left out", "")])
    h = hello_object()
    assert h["findings"] == [{"severity": "warning", "code": "job.ops.plugin_broken", "text": "plugin x is left out"}]
    valid("hello", h)


def test_the_one_shot_progress_prefix_is_the_package_one():
    from gcodile.engine.call import PROGRESS as CALL_PROGRESS
    assert CALL_PROGRESS == PROGRESS


def test_library_list_covers_every_profile_with_provenance():
    out = run("library.list")
    valid("library", out)
    assert [m["id"] for m in out["machines"]] == config.machine_ids()
    vbits = [c for c in out["cutters"] if c["type"] == "vbit"]
    assert vbits and all("angle" in c for c in vbits)
    assert any(c["owned"] for c in out["cutters"]) and any(c["flags"]["ESTIMATE"] for c in out["cutters"])
    assert sum(m["flags"]["VERIFY"] for m in out["machines"]) > 0
    assert [d["id"] for d in out["dialects"]] == ["grbl"] or "grbl" in [d["id"] for d in out["dialects"]]
    only = run("library.list", {"kinds": ["materials"]})
    assert set(only) == {"ok", "materials"} and only["materials"]
    with pytest.raises(BadRequest):
        run("library.list", {"kinds": ["spindles"]})


def test_library_get_gives_values_and_relative_provenance():
    vbit = next(c for c in run("library.list")["cutters"] if c["type"] == "vbit")
    out = run("library.get", {"kind": "cutter", "id": vbit["id"]})
    valid("library", out)
    assert out["library"] == vbit["library"] and out["data"]["angle"] == vbit["angle"]
    raw = config.tools_provenance(vbit["library"])
    assert set(out["provenance"]) == {k.removeprefix(vbit["id"] + ".") for k in raw if k.startswith(vbit["id"] + ".")}
    m = run("library.get", {"kind": "machine", "id": "shapeoko-3-xxl"})
    valid("library", m)
    assert "mill.max_feed" in m["data"] or m["data"]["mill"]["max_feed"] > 0
    assert any(p.get("flag") == "VERIFY" for p in m["provenance"].values())
    for kind, eid in (("material", next(iter(config.load_materials()))), ("dialect", "grbl")):
        valid("library", run("library.get", {"kind": kind, "id": eid}))
    for bad in ({"kind": "cutter", "id": "no-such"}, {"kind": "spindle", "id": "x"}, {"kind": "machine", "id": "x"},
                {"kind": "cutter", "id": vbit["id"], "library": "nope"}, {"kind": "dialect"}):
        with pytest.raises(BadRequest):
            run("library.get", bad)
    with pytest.raises(jsonschema.ValidationError):   # library and owned belong to cutters
        valid("library", {**m, "owned": True})


def test_gcode_simulate_writes_the_picture_and_the_removal_heightmap(tmp_path):
    params = {"text": HEART.read_text(), "machine": "shapeoko-3-xxl", "tool": "flat-4mm-2f",
              "stock": {"width": 99, "height": 91, "thickness": 8}, "previews": ["removal"], "name": "heart"}
    told: list[str] = []
    out = run("gcode.simulate", params, Context(out_dir=tmp_path, progress=lambda s, c=None, f=None: told.append(s)))
    assert out["ok"] is True and told[0] == "Checking the G-code"
    assert out["artefacts"] == [{"role": "preview", "name": "heart.png", "cutter": "flat-4mm-2f"}]
    assert (tmp_path / "heart.png").stat().st_size > 0
    r = out["previews"]["removal"]
    z = base64.b64decode(r["z"])
    assert len(z) == 4 * r["nx"] * r["ny"] and r["cell"] > 0
    for bad in ({"previews": ["toolpath"]}, {"name": "../x"}):
        with pytest.raises(BadRequest):
            run("gcode.simulate", {**params, **bad})


def test_an_input_error_escaping_a_handler_is_a_bad_request_not_a_fault():
    from gcodile.engine import METHODS as registry
    from gcodile.model.errors import InputError

    def boom(params, ctx):
        raise InputError("cannot be made", "INPUT")
    registry["test.input_error"] = boom
    try:
        o = transport.dispatch("test.input_error", {}, Context())
    finally:
        registry.pop("test.input_error")
    assert o.error is not None and o.error["code"] == -32602
    assert o.error["data"]["findings"][0]["code"] == "job.input"


def test_load_methods_skips_a_family_this_build_does_not_have_but_not_a_broken_one(monkeypatch):
    monkeypatch.setattr(transport, "METHOD_MODULES", (*transport.METHOD_MODULES, "no_such_family"))
    assert "engine.hello" in transport.load_methods()
    def broken(name):   # the family is there, a module it imports is not
        raise ModuleNotFoundError("No module named 'some_dependency'", name="some_dependency")
    monkeypatch.setattr(transport.importlib, "import_module", broken)
    with pytest.raises(ModuleNotFoundError):
        transport.load_methods()
