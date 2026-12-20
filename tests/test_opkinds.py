"""The operation registry (`gcodile/opkinds.py`): the built-in kinds' descriptions, their factories, the `gcodile.ops`
plugins, and the Drill operation proved through the simulation."""
from __future__ import annotations

import copy
import json
from dataclasses import replace
from types import SimpleNamespace

import jsonschema
import numpy as np
import pytest
from jsonschema import Draft202012Validator

from gcodile import Stock, build, gcode, opkinds, sim
from gcodile.config import load_machine
from gcodile.job import Job, resolved
from gcodile.model import FINDING_CODES, load_schema
from gcodile.ops import Drill, Pocket, Profile, Trace
from gcodile.problems import InputError, UnknownName
from gcodile.vcarve import VCarve

SCHEMA = load_schema("opkind")
SQUARE = [[10, 10], [50, 10], [50, 50], [10, 50]]
CTX = opkinds.OpInput(cutter="flat-4mm-2f", thickness=6.0)


@pytest.fixture(autouse=True)
def fresh_registry():
    opkinds.reload()
    yield
    opkinds.reload()


def fake_entry_points(monkeypatch, *eps):
    monkeypatch.setattr(opkinds, "entry_points", lambda group: [ep for ep in eps if group == opkinds.GROUP])


def ep(name: str, obj, dist: str | None = "gcodile-extra"):
    def load():
        if isinstance(obj, Exception):
            raise obj
        return obj
    return SimpleNamespace(name=name, value=f"extra:{name}", load=load,
                           dist=SimpleNamespace(name=dist) if dist else None)


def slot(name: str = "slot") -> opkinds.OpKind:
    return opkinds.OpKind(name, "Slot", "mill", "lines", "A groove of a width.",
                          {"width": opkinds.Param("number", "How wide.", unit="mm", minimum=1, maximum=20, default=6.0)},
                          lambda op, ctx: [Trace(op["lines"], ctx.cutter, 1.0, label="slot")])


# ---------------------------------------------------------------- the descriptions

def test_schema_is_draft_2020_12_and_ships():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$id"].endswith("/opkind.schema.json")


def test_builtin_kinds_and_their_order():
    assert list(opkinds.capabilities()) == ["cut_out", "cut_hole", "pocket", "engrave", "vcarve", "drill"]
    assert opkinds.capabilities("laser") == {}   # the laser pipeline does not build from a job document yet
    assert list(opkinds.capabilities("mill")) == list(opkinds.capabilities())


@pytest.mark.parametrize("name", list(opkinds.BUILTIN))
def test_every_builtin_spec_validates_and_its_defaults_lie_within_limits(name):
    spec = json.loads(json.dumps(opkinds.capabilities()[name]))   # as a host reads it
    Draft202012Validator(SCHEMA).validate(spec)
    assert opkinds.spec_problems(spec) == []
    for pname, p in spec["params"].items():
        if p.get("default") is None:
            assert p["nullable"] or p["required"], pname
            continue
        d = p["default"]
        if p["type"] in ("number", "integer"):
            assert p.get("minimum", -np.inf) <= d <= p.get("maximum", np.inf), pname
            assert d > p.get("exclusiveMinimum", -np.inf), pname
        assert d in p.get("enum", [d]), pname


def test_the_job_schema_kinds_are_registered_with_their_version():
    job = _job_schema()
    v2 = job["$defs"]["operation"]["properties"]["kind"]["enum"]
    assert set(v2) <= set(opkinds.BUILTIN)
    assert {k for k, kind in opkinds.BUILTIN.items() if kind.since <= 2} == set(v2)
    # every v2 operation key the reader takes (besides the shape's) is a parameter of its kind
    shape = {"kind", "id", "label", "open", "outer", "holes", "lines", "rings"}
    for ref in ("pocket", "engrave", "vcarve"):
        keys = set(job["$defs"][ref]["properties"]) - shape
        assert keys == set(opkinds.BUILTIN[ref].params), ref


def _job_schema() -> dict:
    from importlib import resources
    return json.loads(resources.files("gcodile").joinpath("data", "job.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("bad, where", [
    ({"machine": "lathe"}, "machine"),
    ({"geometry": "cloud"}, "geometry"),
    ({"since": 0}, "since"),
    ({"source": "elsewhere"}, "source"),
    ({"colour": "red"}, "keys"),
    ({"params": {"depth": {"type": "number", "description": "", "required": True, "nullable": False,
                           "minimum": 1, "default": 0.5}}}, "default"),
    ({"params": {"bit": {"type": "tool", "description": "", "required": True, "nullable": False}}}, "tool_type"),
    ({"params": {"on": {"type": "boolean", "description": "", "required": False, "nullable": False,
                        "maximum": 3}}}, "only go with a number"),
    ({"params": {"Depth": {"type": "number", "description": "", "required": True, "nullable": False}}}, "lower case"),
])
def test_spec_problems_and_the_schema_refuse_the_same(bad, where):
    spec = {**copy.deepcopy(opkinds.capabilities()["pocket"]), **bad}
    assert any(where in p for p in opkinds.spec_problems(spec))
    if where != "default":   # a default outside its limits is a rule the schema cannot say
        with pytest.raises(jsonschema.ValidationError):
            Draft202012Validator(SCHEMA).validate(spec)


# ---------------------------------------------------------------- the factories

def test_factory_builds_an_op_for_each_mill_kind():
    ring = [[0, 0], [20, 0], [20, 20], [0, 20]]
    hole = [[5, 5], [15, 5], [15, 15], [5, 15]]
    ops = {
        "cut_out": {"kind": "cut_out", "id": "a", "label": "A", "open": False, "outer": ring, "holes": [hole]},
        "cut_hole": {"kind": "cut_hole", "id": "b", "label": "", "open": False, "outer": ring, "holes": []},
        "pocket": {"kind": "pocket", "id": "c", "label": "C", "depth": 2, "open": False, "outer": ring, "holes": []},
        "engrave": {"kind": "engrave", "id": "d", "label": "D", "depth": 1, "lines": [[[0, 0], [10, 0]]]},
        "vcarve": {"kind": "vcarve", "id": "e", "label": "E", "depth": 2, "bit": "v-60deg-1f", "clear": True,
                   "open": False, "rings": [ring, hole]},
        "drill": {"kind": "drill", "id": "f", "label": "F", "points": [[5, 5], [10, 10]], "depth": 2},
    }
    assert set(ops) == set(opkinds.kinds("mill"))
    out = {k: opkinds.build(op, CTX) for k, op in ops.items()}
    outline, inner = out["cut_out"]
    assert isinstance(outline, Profile) and outline.side == "outside" and outline.depth == pytest.approx(6.8)
    assert outline.tabs is not None and outline.shape.area == pytest.approx(400)
    assert isinstance(inner, Profile) and inner.side == "inside" and inner.label == "A hole 1"
    [hole_op] = out["cut_hole"]
    assert hole_op.side == "inside" and hole_op.label == "b"   # the id when there is no label, as package.py
    [pocket] = out["pocket"]
    assert isinstance(pocket, Pocket) and pocket.depth == 2.0 and pocket.shape.area == pytest.approx(400)
    [trace] = out["engrave"]
    assert isinstance(trace, Trace) and trace.depth == 1.0
    [carve] = out["vcarve"]
    assert isinstance(carve, VCarve) and carve.clearing == ("flat-4mm-2f",) and carve.region.area == pytest.approx(300)
    [drill] = out["drill"]
    assert isinstance(drill, Drill) and drill.depth == 2.0 and drill.peck is None
    no_tabs = opkinds.build(ops["cut_out"], replace(CTX, tabs=False))
    assert all(p.tabs is None for p in no_tabs)


def test_factory_fills_defaults_and_refuses_bad_values():
    drill = {"kind": "drill", "label": "Screws", "points": [[5, 5]]}
    [d] = opkinds.build(drill, CTX)
    assert d.depth == 3.0   # the default, as the Machining window's
    [d] = opkinds.build({**drill, "through": True, "peck": 0}, CTX)
    assert d.depth == pytest.approx(6.8) and d.peck == 0
    [c] = opkinds.build({"kind": "vcarve", "depth": 1, "bit": "v-60deg-1f", "rings": [SQUARE]}, CTX)
    assert c.clear_floor   # clear defaults to true
    with pytest.raises(InputError, match="Screws: Drill: 'depth' must be above 0 mm"):
        opkinds.build({**drill, "depth": 0}, CTX)
    with pytest.raises(InputError, match="'peck' must be at least 0"):
        opkinds.build({**drill, "peck": -1}, CTX)
    with pytest.raises(InputError, match="'through' must be true or false"):
        opkinds.build({**drill, "through": "yes"}, CTX)
    with pytest.raises(InputError, match="'bit' is missing"):
        opkinds.build({"kind": "vcarve", "depth": 1, "rings": [SQUARE]}, CTX)
    with pytest.raises(UnknownName, match="unknown operation kind 'laser_cut'"):
        opkinds.build({"kind": "laser_cut"}, CTX)


# ---------------------------------------------------------------- the plugins

def test_a_plugin_adds_a_kind(monkeypatch):
    fake_entry_points(monkeypatch, ep("slot", slot()), ep("groove", lambda: slot("groove"), dist=None))
    assert list(opkinds.kinds())[-2:] == ["groove", "slot"]   # after the built-ins, by name
    caps = opkinds.capabilities("mill")
    assert caps["slot"]["source"] == "plugin:gcodile-extra" and caps["groove"]["source"] == "plugin:extra:groove"
    Draft202012Validator(SCHEMA).validate(json.loads(json.dumps(caps["slot"])))
    assert opkinds.plugin_findings() == []
    [t] = opkinds.build({"kind": "slot", "lines": [[[0, 0], [5, 0]]]}, CTX)
    assert isinstance(t, Trace)
    with pytest.raises(InputError, match="'width' must be at most 20 mm"):
        opkinds.build({"kind": "slot", "lines": [], "width": 30}, CTX)


def test_a_plugin_is_loaded_lazily_and_once(monkeypatch):
    calls = []

    def eps(group):
        calls.append(group)
        return [ep("slot", slot())]
    monkeypatch.setattr(opkinds, "entry_points", eps)
    assert calls == []
    opkinds.capabilities()
    opkinds.kinds()
    assert calls == [opkinds.GROUP]


def test_a_broken_plugin_is_reported_never_a_crash(monkeypatch):
    bad_spec = replace(slot("wide"), params={"width": opkinds.Param("number", "", minimum=1, default=0.0)})

    def crash(op, ctx):
        raise ZeroDivisionError("oops")
    fake_entry_points(monkeypatch,
                      ep("boom", ImportError("no module named extra")),
                      ep("thing", object()),
                      ep("other", slot("named_else")),
                      ep("wide", bad_spec),
                      ep("crash", replace(slot("crash"), factory=crash)))
    assert set(opkinds.kinds()) == {*opkinds.BUILTIN, "crash"}
    found = opkinds.plugin_findings()
    assert [f.level for f in found] == ["WARNING"] * 4 and {f.code for f in found} == {opkinds.BROKEN}
    texts = " ".join(f.text for f in found)
    for part in ("'boom'", "ImportError: no module named extra", "'thing'", "not an OpKind", "names the kind "
                 "'named_else'", "'wide'", "the default does not fit"):
        assert part in texts
    # a plugin's factory that fails becomes one plain sentence
    with pytest.raises(InputError, match="'crash' \\(plugin:gcodile-extra\\) failed: ZeroDivisionError: oops"):
        opkinds.build({"kind": "crash", "label": "x", "lines": []}, CTX)


def test_a_plugin_never_replaces_a_builtin_kind(monkeypatch):
    fake_entry_points(monkeypatch, ep("pocket", replace(slot("pocket"), title="Better pocket")),
                      ep("slot", slot()), ep("slot", slot()))
    assert opkinds.kinds()["pocket"] is opkinds.BUILTIN["pocket"]
    assert opkinds.capabilities()["pocket"]["title"] == "Pocket"
    found = opkinds.plugin_findings()
    assert [f.code for f in found] == [opkinds.CLASH, opkinds.CLASH]   # the built-in, and the second "slot"
    assert "'pocket' is already there and is not replaced" in found[0].text
    assert "slot" in opkinds.kinds()


def test_listing_the_plugins_failing_is_a_finding(monkeypatch):
    def eps(group):
        raise OSError("metadata unreadable")
    monkeypatch.setattr(opkinds, "entry_points", eps)
    assert list(opkinds.kinds()) == list(opkinds.BUILTIN)
    [f] = opkinds.plugin_findings()
    assert f.level == "WARNING" and "metadata unreadable" in f.text


def test_the_finding_codes_are_registered():
    assert opkinds.BROKEN in FINDING_CODES and opkinds.CLASH in FINDING_CODES


# ---------------------------------------------------------------- Drill, through the simulation

def drill_job(**kw) -> Job:
    holes = [(20, 20), (60, 20), (40, 50), (20, 20)]   # one point twice: drilled once
    return resolved(Job("holes", load_machine("shapeoko-3-xxl"), Stock(80, 70, 10), [Drill(holes, "flat-4mm-2f", **kw)]))


def heights_at(h, extent, x, y, res=0.2):
    return h[int((y - extent[2]) / res), int((x - extent[0]) / res)]


def test_drill_makes_holes_as_wide_as_the_cutter_and_leaves_the_rest(tmp_path):
    job = drill_job(depth=7.0)
    [out] = build(job, tmp_path)
    assert not [f for f in out.findings if f.level == "ERROR"]
    prog = gcode.parse(out.nc.read_text())
    h, extent = sim.simulate(prog, job.stock, out.tool)
    for x, y in [(20, 20), (60, 20), (40, 50)]:
        assert heights_at(h, extent, x, y) == pytest.approx(-7.0, abs=1e-6)
        assert heights_at(h, extent, x + 1.6, y) == pytest.approx(-7.0, abs=1e-6)   # inside the 4 mm cutter
        assert heights_at(h, extent, x + 2.6, y) == 0.0                              # outside it
    inside = h[(h != -job.stock.thickness)]
    hole_cells = (inside < -1).sum()
    assert hole_cells * 0.2 ** 2 == pytest.approx(3 * np.pi * 2 ** 2, rel=0.15)   # three holes, nothing else
    # no rapid in the material, every move down in it at the preset's plunge feed (300), only vertical cuts
    for s in prog.segments:
        if s.rapid:   # a rapid in the hole only goes straight up out of it
            assert min(s.start[2], s.end[2]) >= 0 or (s.end[2] > s.start[2] and s.start[:2] == s.end[:2])
        else:
            assert s.start[:2] == pytest.approx(s.end[:2]) and s.feed == 300


def test_drill_pecks_and_drills_through(tmp_path):
    job = drill_job(depth=0.0)   # replaced below: through
    job = replace(job, operations=[*opkinds.build({"kind": "drill", "points": [[20, 20]], "through": True, "peck": 3},
                                                  opkinds.OpInput("flat-4mm-2f", 10.0))])
    [out] = build(job, tmp_path)
    assert not [f for f in out.findings if f.level == "ERROR"]
    prog = gcode.parse(out.nc.read_text())
    h, extent = sim.simulate(prog, job.stock, out.tool)
    assert heights_at(h, extent, 20, 20) < -job.stock.thickness   # through, into the spoilboard
    floors = [s.end[2] for s in prog.segments if not s.rapid and s.end[2] < s.start[2]]
    assert sorted({round(z, 6) for z in floors if z < 0}, reverse=True) == pytest.approx([-10.8 * i / 4 for i in
                                                                                          range(1, 5)])   # 4 even pecks
    lifts = [s for s in prog.segments if s.rapid and s.start[2] < 0 < s.end[2]]
    assert len(lifts) == 4   # out of the hole after each peck, the last to safe Z


def test_drill_refuses_what_it_cannot_drill():
    job = drill_job(depth=2.0)
    with pytest.raises(InputError, match="no point to drill"):
        Drill([], "flat-4mm-2f", 2.0).generate(job)
    with pytest.raises(InputError, match="depth must be above 0"):
        Drill([(5, 5)], "flat-4mm-2f", 0.0).generate(job)
