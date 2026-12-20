"""The job family of protocol v3 (`gcodile/engine/job.py`, `jobdoc.py`, `gcodile/model/segments.py`).

The handlers are called directly (`METHODS[...](params, Context(...))`); the transports are tested elsewhere. A v2 job
and its v3 translation (exact segments, ids as shape_id) make the same files as `gcodile package`; results hold to the
strict `result-v3.schema.json`; refusal, cancel and a crash leave no router file or setup sheet of that job.
"""
import json
import math
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, ValidationError

import gcodile.engine.job as ej
from gcodile import package
from gcodile.engine import METHODS, BadRequest, Context
from gcodile.engine.jobdoc import read
from gcodile.model import is_known_code, load_schema
from gcodile.model.cancel import Cancelled, CancelToken
from gcodile.model.segments import flatten, region_of, rings

RESULT = Draft202012Validator(load_schema("result-v3"))
JOB3 = Draft202012Validator(load_schema("job-v3"))


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def circle(cx, cy, r, n=48):
    return [[round(cx + r * math.cos(2 * math.pi * i / n), 4), round(cy + r * math.sin(2 * math.pi * i / n), 4)]
            for i in range(n)]


def job(ops, version=1, w=120, h=80, t=8, name="t", cutter="flat-4mm-2f"):
    return {"format": "gcodile-job", "version": version, "units": "mm", "name": name,
            "stock": {"width": w, "height": h, "thickness": t}, "cutter": cutter, "machine": "shapeoko-3-xxl",
            "options": {"tabs": True, "air_frame": False}, "operations": ops}


def cut(kind, outer, holes=(), depth=None, label="shape"):
    d = {"kind": kind, "id": label, "label": label, "open": False, "outer": outer, "holes": list(holes)}
    if depth is not None:
        d["depth"] = depth
    return d


def vcarve(ring_list, label="Bar", depth=2.0):
    return {"kind": "vcarve", "id": label, "label": label, "depth": depth, "bit": "v-60deg-1f", "clear": True,
            "open": False, "rings": ring_list}


SIGN = job([cut("cut_out", rect(8, 8, 62, 42), label="Outline"),
            cut("pocket", rect(15, 15, 55, 32), holes=[circle(35, 23.5, 4)], depth=2, label="Frame"),
            {"kind": "engrave", "id": "Line", "label": "Line", "depth": 1, "lines": [[[15, 37], [55, 37]]]}],
           w=70, h=50, t=6)
CARVED = job([cut("cut_out", rect(8, 8, 62, 42), label="Outline"),
              cut("pocket", rect(15, 30, 30, 38), depth=2, label="Pocket"),
              vcarve([rect(35, 15, 55, 21)])], version=2, w=70, h=50, t=6)


def segs(ring, closed=True):
    return [{"to": p} for p in (ring + ring[:1] if closed else ring)]


def to_v3(data):
    """The v3 translation of a v1/v2 job: every shape as segments, the job's cutter on every operation."""
    out = json.loads(json.dumps(data))
    out["version"] = 3
    for op in out["operations"]:
        op["cutter"] = data["cutter"]
        if "outer" in op:
            closed = not op.pop("open", False)
            op["segments"] = [segs(op.pop("outer"), closed), *(segs(h) for h in op.pop("holes", []))]
        elif "rings" in op:
            op["segments"] = [segs(r) for r in op.pop("rings")]
            op.pop("open", None)
        elif "lines" in op:
            op["segments"] = [segs(ln, closed=False) for ln in op.pop("lines")]
    return out


def ctx(out, **kw):
    return Context(out_dir=out, **kw)


def call(name, params, out=None, **kw):
    res = METHODS[name](json.loads(json.dumps(params)), ctx(out, **kw))
    RESULT.validate(json.loads(json.dumps(res)))
    for f in res["findings"]:
        assert is_known_code(f["code"]), f
    return res


def files(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}


# ---------------------------------------------------------------- segments

def test_arcs_and_cubics_are_flattened_within_the_tolerance():
    # a full circle of radius 10 as two half arcs (bulge 1), counter-clockwise
    pts = flatten([{"to": [10, 0]}, {"to": [-10, 0], "bulge": 1}, {"to": [10, 0], "bulge": 1}], 0.05)
    assert all(abs(math.hypot(*p) - 10) < 1e-9 for p in pts)
    mids = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(pts, pts[1:])]
    assert max(10 - math.hypot(*m) for m in mids) <= 0.05 + 1e-9
    assert min(10 - math.hypot(*m) for m in mids) > 0.02         # not finer than it needs
    # bulge sign: a clockwise quarter from (10, 0) to (0, -10) about the origin stays below the X axis
    cw = flatten([{"to": [10, 0]}, {"to": [0, -10], "bulge": -math.tan(math.pi / 8)}])
    assert all(p[1] <= 1e-9 and abs(math.hypot(*p) - 10) < 1e-9 for p in cw)
    # a cubic: every point of the curve lies within the tolerance of the polyline
    p0, c1, c2, p3 = (0, 0), (0, 20), (30, 20), (30, 0)
    line = flatten([{"to": p0}, {"to": p3, "c1": c1, "c2": c2}], 0.02)

    def bez(t):
        return tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t * t * c + t ** 3 * d
                     for a, b, c, d in zip(p0, c1, c2, p3))

    def dist(p, a, b):
        (ax, ay), (bx, by) = a, b
        L = (bx - ax) ** 2 + (by - ay) ** 2
        s = max(0.0, min(1.0, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L)) if L else 0.0
        return math.hypot(p[0] - ax - s * (bx - ax), p[1] - ay - s * (by - ay))
    worst = max(min(dist(bez(k / 400), a, b) for a, b in zip(line, line[1:])) for k in range(401))
    assert worst <= 0.02 and len(line) > 8


def test_closing_distance_rounding_and_region_grouping():
    ring = rect(0, 0, 10, 10)
    [(pts, closed)] = rings([[*segs(ring)[:-1], {"to": [0, 0.009]}]])
    assert closed and pts == [tuple(p) for p in ring]               # within 0.01 mm: closed, end dropped
    [(_, closed)] = rings([[*segs(ring)[:-1], {"to": [0, 0.02]}]])
    assert not closed
    [(_, closed)] = rings([[*segs(ring)[:-1], {"to": [0, 0.02]}]], close=0.05)
    assert closed
    [(pts, _)] = rings([[{"to": [0.123456, 0]}, {"to": [1, 0]}, {"to": [1, 0]}, {"to": [1, 1]}]])
    assert pts == [(0.1235, 0.0), (1.0, 0.0), (1.0, 1.0)]           # 4 decimals, repeats dropped
    reg = region_of(rings([segs(rect(2, 2, 4, 4)), segs(rect(0, 0, 10, 10))]))
    assert reg is not None and reg.outer == [tuple(p) for p in rect(0, 0, 10, 10)] and len(reg.holes) == 1
    assert not reg.separate and not reg.open
    assert region_of(rings([segs(rect(0, 0, 10, 10)), segs(rect(20, 0, 30, 10))])).separate


# ---------------------------------------------------------------- reading

@pytest.mark.parametrize("change, needle", [
    ({"version": 4}, "job version 4"),
    ({"version": True}, "job version True"),
    ({"format": "svg"}, "not a gcodile-job"),
    ({"units": "in"}, "units must be mm"),
    ({"stock": {"width": 10, "height": 10}}, "no 'thickness'"),
    ({"machine": 3}, "'machine' has the wrong type"),
    ({"operations": [{"id": "x"}]}, "has no 'kind'"),
    ({"cutter": None}, "'cutter' has the wrong type"),
])
def test_not_a_job_document_is_a_bad_request(change, needle):
    with pytest.raises(BadRequest, match=needle) as e:
        read({**to_v3(SIGN), **change})
    assert e.value.findings and e.value.findings[0]["code"] == "job.document"


def test_v3_bad_requests_name_the_operation():
    doc = to_v3(SIGN)
    del doc["cutter"]
    doc["operations"][0].pop("cutter")
    with pytest.raises(BadRequest, match="operation 0 names no cutter"):
        read(doc)
    doc = to_v3(SIGN)
    doc["operations"][1]["segments"][0][2] = {"to": [1, 2], "bulge": "x"}
    with pytest.raises(BadRequest, match="operation 1: subpath 0 item 2 'bulge'"):
        read(doc)
    doc["operations"][1]["segments"][0][2] = {"to": [1]}
    with pytest.raises(BadRequest, match="point"):
        read(doc)
    with pytest.raises(BadRequest, match="'tolerance' must be above 0"):
        read({**to_v3(SIGN), "tolerance": 0})


def test_v3_reader_ignores_unknown_keys_but_refuses_unknown_kinds_with_a_finding(tmp_path):
    doc = to_v3(SIGN)
    doc["host"] = {"anything": 1}
    doc["operations"][0]["colour"] = "red"
    res = call("job.validate", doc)
    assert res["ok"] and res["findings"] == [] and res["artefacts"] == []
    with pytest.raises(ValidationError):   # the strict schema is for the producers' tests
        JOB3.validate(doc)
    doc["operations"] += [{"kind": "spiral", "id": "s1", "label": "Swirl"}, {"kind": "laser_cut", "id": "d1"}]
    res = call("job.validate", doc)
    assert not res["ok"]
    assert [(f["code"], f["op"], f.get("shape_id"), f.get("label")) for f in res["findings"]] == [
        ("job.op.unknown", 3, "s1", "Swirl"), ("job.op.unsupported", 4, "d1", "d1")]
    # v1 keeps its strict reading: V-carve is no kind of version 1 (as `gcodile package` says)
    res = call("job.validate", {**CARVED, "version": 1})
    assert not res["ok"] and res["findings"][0]["code"] == "job.op.unknown" and res["findings"][0]["label"] == "Bar"


def test_strict_schemas_hold_the_v3_translations():
    Draft202012Validator.check_schema(load_schema("job-v3"))
    for data in (SIGN, CARVED):
        JOB3.validate(to_v3(data))
    bad = to_v3(SIGN)
    bad["operations"][0]["outer"] = rect(0, 0, 1, 1)   # segments or the polylines, never both
    with pytest.raises(ValidationError):
        JOB3.validate(bad)
    with pytest.raises(ValidationError):
        JOB3.validate({**to_v3(SIGN), "version": 2})


# ---------------------------------------------------------------- refusals as findings

@pytest.mark.parametrize("op, code, text", [
    (cut("pocket", rect(20, 20, 60, 60), depth=9, label="Deep"), "job.depth.too_deep", "as deep as the material"),
    (cut("pocket", rect(20, 20, 60, 60), depth=0, label="Flat"), "job.depth.missing", "above 0 mm"),
    (cut("cut_out", rect(1, 20, 60, 60), label="Edge"), "job.region.off_stock", "Leave at least 2 mm"),
    (cut("pocket", rect(20, 20, 23, 60), depth=2, label="Slot"), "job.region.narrow", "narrower than the cutter"),
    (cut("cut_out", [[20, 20], [60, 60], [60, 20], [20, 60]], label="Bow"), "job.region.invalid", "crosses itself"),
    ({**cut("pocket", rect(20, 20, 60, 60), depth=2, label="Open"), "open": True}, "job.region.open", "open"),
    ({**vcarve([rect(30, 25, 90, 35)]), "bit": "flat-4mm-2f"}, "job.vcarve.bit", "is none"),
    (vcarve([rect(30, 25, 90, 35)], depth=2.6), "job.depth.vbit", "deeper than v-60deg-1f cuts"),
    ({**cut("pocket", rect(20, 20, 60, 60), depth=2, label="Odd"), "cutter": "flat-99mm"}, "job.cutter.unknown",
     "flat-99mm"),
])
def test_every_refusal_has_a_code_and_points_at_its_operation(op, code, text):
    data = to_v3(job([cut("cut_hole", rect(80, 20, 100, 40), label="Ok"), op], version=2))
    if "cutter" in op:
        data["operations"][1]["cutter"] = op["cutter"]
    res = call("job.validate", data)
    assert not res["ok"]
    [f] = res["findings"]
    assert (f["severity"], f["code"], f["op"], f["shape_id"]) == ("error", code, 1, op["id"]) and text in f["text"]
    legacy = package.to_job(read(data).data)[1]   # the v2 field keeps today's text, the finding has no host UI
    assert res["errors"] == [{"text": legacy[0].text, "label": op["label"]}] and f["text"] == legacy[0].v3_text


def test_separate_shapes_and_empty_shapes_are_refused_by_the_core():
    data = job([{"kind": "pocket", "id": "two", "label": "Two", "depth": 2, "cutter": "flat-4mm-2f",
                 "segments": [segs(rect(10, 10, 30, 30)), segs(rect(50, 10, 70, 30))]},
                {"kind": "cut_hole", "id": "dot", "segments": [[{"to": [5, 5]}, {"to": [5, 5]}]]},
                {"kind": "engrave", "id": "ok", "depth": 1, "segments": [segs([[10, 50], [60, 50]], False)]}],
               version=3)
    res = call("job.validate", data)
    assert [(f["code"], f["op"]) for f in res["findings"]] == [("job.region.separate", 0), ("job.region.empty", 1)]
    assert not res["ok"]


def test_dialect_must_be_the_machines():
    res = call("job.validate", {**to_v3(SIGN), "dialect": "grbl"})
    assert res["ok"]
    res = call("job.validate", {**to_v3(SIGN), "dialect": "marlin"})
    assert not res["ok"] and res["findings"][0]["code"] == "job.dialect"


# ---------------------------------------------------------------- v2 -> v3: the same files

@pytest.mark.parametrize("data", [SIGN, CARVED], ids=["v1-sign", "v2-carved"])
def test_v2_job_and_its_v3_translation_make_the_files_package_makes(tmp_path, data):
    src = tmp_path / "job.json"
    src.write_text(json.dumps(data))
    legacy = package.package(src, tmp_path / "legacy")
    assert legacy.ok, legacy.errors
    want = files(tmp_path / "legacy")
    same = call("job.package", data, tmp_path / "v2")
    v3 = call("job.package", to_v3(data), tmp_path / "v3")
    for res, folder in ((same, tmp_path / "v2"), (v3, tmp_path / "v3")):
        assert res["ok"], res["findings"]
        got = files(folder)
        assert got.pop("t.result.json")
        assert set(got) == set(want)
        for name in want:
            if name.endswith((".nc", ".md", ".svg")):
                assert got[name] == want[name], name
        assert res["errors"] == [p.as_dict() for p in legacy.errors]
        assert res["warnings"] == [p.as_dict() for p in legacy.warnings]
        assert {k: Path(v).name for k, v in res["files"].items()} == {k: Path(v).name for k, v in legacy.files.items()}
        assert all(Path(v).parent == folder for v in res["files"].values())
        assert res["minutes"] == round(legacy.minutes, 1) and res["zero_point"] == legacy.zero_point
        routers = [a for a in res["artefacts"] if a["role"] == "router"]
        assert [a["order"] for a in routers] == list(range(1, len(routers) + 1))
        assert {a["name"] for a in res["artefacts"]} == set(files(folder))
        assert json.loads((folder / "t.result.json").read_text()) == json.loads(json.dumps(res))
        assert res["input_digest"].startswith("sha256:") and res["engine"]
    if data["version"] == 2:
        assert [Path(r["nc"]).name for r in v3["router"]] == [Path(r["nc"]).name for r in legacy.router or []]
        assert [(a["name"], a["cutter"]) for a in v3["artefacts"] if a["role"] == "router"] == [
            ("t_1_flat-4mm-2f.nc", "flat-4mm-2f"), ("t_2_v-60deg-1f.nc", "v-60deg-1f")]
        held = [f for f in v3["findings"] if f["code"] == "build.hold.tabs"]
        assert held and held[0]["severity"] == "warning"


def test_arcs_go_in_and_a_cutter_per_operation_gives_one_file_each_cut_free_last(tmp_path):
    hole = [{"to": [60, 30]}, {"to": [60, 50], "bulge": 1}, {"to": [60, 30], "bulge": 1}]   # a circle, r 10
    data = job([{"kind": "cut_out", "id": "out", "label": "Outline", "segments": [segs(rect(10, 10, 110, 70))]},
                {"kind": "cut_hole", "id": "hole", "label": "Hole", "cutter": "flat-6mm-2f", "segments": [hole]},
                {"kind": "pocket", "id": "p", "label": "Pocket", "depth": 2, "cutter": "flat-6mm-2f",
                 "segments": [segs(rect(20, 20, 40, 60))]}], version=3)
    JOB3.validate(data)
    steps = []
    res = call("job.package", data, tmp_path, progress=lambda step, cutter=None, fraction=None: steps.append(step))
    assert res["ok"], res["findings"]
    assert [(a["name"], a["cutter"]) for a in res["artefacts"] if a["role"] == "router"] == [
        ("t_1_flat-6mm-2f.nc", "flat-6mm-2f"), ("t_2_flat-4mm-2f.nc", "flat-4mm-2f")]
    assert steps[0] == "Reading the drawing" and any(s.startswith("Writing file") for s in steps)
    sheet = (tmp_path / "SETUP.md").read_text()
    assert "flat-6mm-2f" in sheet and "Cutter change" in sheet


# ---------------------------------------------------------------- plan, clear

def test_plan_writes_no_file_and_names_what_package_would_write(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    plan = call("job.plan", to_v3(CARVED), out)
    assert plan["ok"] and list(out.iterdir()) == []
    made = call("job.package", to_v3(CARVED), out)
    assert [a for a in plan["artefacts"]] == [a for a in made["artefacts"] if a["role"] != "result"]
    assert plan["minutes"] == made["minutes"] and plan["files"] == {}


def test_clear_removes_only_that_jobs_files(tmp_path):
    call("job.package", SIGN, tmp_path)
    (tmp_path / "other.nc").write_text("not ours")
    (tmp_path / "t-2.nc").write_text("another job")
    res = call("job.clear", {"name": "t"}, tmp_path)
    assert "t.nc" in res["removed"] and "t.result.json" in res["removed"] and "SETUP.md" in res["removed"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["other.nc", "t-2.nc"]
    with pytest.raises(BadRequest):
        METHODS["job.clear"]({"name": "t"}, Context())


# ---------------------------------------------------------------- refusal, cancel, crash: nothing left to run

def router_or_sheet(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.suffix == ".nc" or p.name == "SETUP.md")


def no_stage(folder: Path) -> bool:
    return not list(folder.glob(ej.STAGE + "*"))


def test_refusal_before_the_build_leaves_only_its_result(tmp_path):
    call("job.package", SIGN, tmp_path)
    assert router_or_sheet(tmp_path)
    bad = json.loads(json.dumps(SIGN))
    bad["operations"][1]["depth"] = 9
    res = call("job.package", bad, tmp_path)
    assert not res["ok"] and res["files"] == {}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t.result.json"]
    assert [a["role"] for a in res["artefacts"]] == ["result"]


def test_refusal_after_the_build_leaves_the_result_and_the_failure_previews(tmp_path, monkeypatch):
    from gcodile.model.errors import Finding
    real = ej.package.build_job.__globals__["checks"].checked

    def failing(*a, **kw):
        found, name = real(*a, **kw)
        return [*found, Finding("ERROR", "made up for the test", "check.cut.too_deep")], name
    monkeypatch.setattr(ej.package.build_job.__globals__["checks"], "checked", failing)
    call("job.package", to_v3(CARVED), tmp_path / "x")   # an earlier run's files, refused or not
    res = call("job.package", to_v3(CARVED), tmp_path)
    assert not res["ok"] and any(f["code"] == "check.cut.too_deep" for f in res["findings"])
    assert router_or_sheet(tmp_path) == [] and no_stage(tmp_path)
    left = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
    assert "t.result.json" in left and "t_milled.png" in left and all(n.endswith((".png", ".jpg", ".json"))
                                                                        for n in left)
    assert {a["name"] for a in res["artefacts"]} == set(left)
    assert all(r["nc"] == "" for r in res["router"])
    assert all(Path(v).parent == tmp_path for v in res["files"].values())


def test_cancel_from_the_progress_callback_leaves_nothing_of_the_job(tmp_path):
    call("job.package", SIGN, tmp_path)   # an earlier run: its files go too
    (tmp_path / "other.nc").write_text("not ours")
    token = CancelToken()

    def progress(step, cutter=None, fraction=None):
        if step.startswith("Writing file"):
            token.cancel()
    with pytest.raises(Cancelled):
        METHODS["job.package"](json.loads(json.dumps(SIGN)), ctx(tmp_path, progress=progress, cancel=token))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["other.nc"]


def test_a_crash_mid_build_leaves_no_router_file_or_setup_sheet(tmp_path, monkeypatch):
    call("job.package", SIGN, tmp_path)
    real = package.build_job

    def crash(job, out, **kw):
        real(job, out, **kw)   # every file written, into the staging folder
        (out / "SETUP.md").write_text("half")
        raise RuntimeError("boom")
    monkeypatch.setattr(package, "build_job", crash)
    with pytest.raises(RuntimeError, match="boom"):
        METHODS["job.package"](json.loads(json.dumps(SIGN)), ctx(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_stale_staging_folders_are_removed_by_the_next_run(tmp_path):
    own = tmp_path / f"{ej.STAGE}t-abcd1234"
    own.mkdir(parents=True)
    (own / "t.nc").write_text("half")
    other = tmp_path / f"{ej.STAGE}busy-abcd1234"   # another job's, maybe running now: young, so it stays
    other.mkdir()
    res = call("job.package", SIGN, tmp_path)
    assert res["ok"] and not own.exists() and other.exists()


def test_v3_drills_points_to_depth_or_through_and_refuses_what_it_cannot(tmp_path):
    drill = {"kind": "drill", "id": "h", "label": "Holes", "depth": 3, "points": [[20, 20], [40, 20]]}
    data = job([drill], version=3, w=60, h=40, t=6)
    JOB3.validate(data)
    res = call("job.package", data, tmp_path)
    assert res["ok"], res["findings"]
    from gcodile import gcode
    prog = gcode.parse((tmp_path / "t.nc").read_text())
    assert prog.points()[:, 2].min() == pytest.approx(-3, abs=0.01)
    assert "| Holes | Drill | 3 mm |" in (tmp_path / "SETUP.md").read_text()
    for change, code in (({"depth": 6}, "job.depth.too_deep"), ({"points": []}, "job.region.empty"),
                         ({"points": [[1, 20]]}, "job.region.off_stock")):
        res = call("job.validate", job([{**drill, **change}], version=3, w=60, h=40, t=6))
        assert [f["code"] for f in res["findings"]] == [code]
    assert call("job.validate", job([{**drill, "depth": 6, "through": True}], version=3, w=60, h=40, t=6))["ok"]


def test_design_problems_are_refusals_never_exceptions():
    # the transport turns an escaping InputError into a bad request; only a malformed document may be one
    r = rect(10, 10, 30, 30)
    drill = {"kind": "drill", "id": "h", "depth": 3, "points": [[20, 20]]}
    for data, code in (({**job([cut("cut_out", r)], version=3), "machine": "nope"}, "job.input"),
                       ({**job([cut("cut_out", r)], version=2), "machine": "nope"}, "job.input"),
                       (job([{**vcarve([r]), "bit": "nope"}], version=3), "job.vcarve.bit"),
                       (job([{**drill, "peck": -1}], version=3), "job.input"),
                       (job([{**cut("cut_out", r), "cutter": "nope"}], version=3), "job.cutter.unknown")):
        res = call("job.validate", data)
        assert not res["ok"] and [f["code"] for f in res["findings"] if f["severity"] == "error"] == [code]
