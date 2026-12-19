"""Code projects: settings and redrawn objects next to job.py, the checks they feed, the app's API and the CLI."""
import hashlib
import http.client
import json
import re
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box

from gcodile import Layer, PinTrack, Stack, code
from gcodile.__main__ import main
from gcodile.app import serve
from gcodile.formats.svg import read_svg
from gcodile.params import named, param
from gcodile.workflow import WorkflowError

FISH = Path(__file__).parents[1] / "projects" / "fish"
SMALL = '''
from shapely.geometry import box
from gcodile import Layer, Stack
from gcodile.params import named, param
from gcodile.shapes import soften

HOLE = param("hole", 30.0, "mm", 10, 50, "width of the window")
LABEL = param("label", "front", help="name of the front layer")
DEEP = param("deep", False, help="a pocket in the back")


def job():
    plate = soften(box(0, 0, 80, 60), 4)
    window = named("window", soften(box(20, 15, 20 + HOLE, 45), 4), "the window in the front")
    return Stack("small", "shapeoko-3-xxl", [Layer("back", 3, plate), Layer(LABEL, 3, plate.difference(window))],
                 stepdown=2.5, feed=800, plunge=300)
'''


def fish(tmp_path) -> code.CodeProject:
    folder = tmp_path / "projects" / "fish"
    folder.mkdir(parents=True)
    shutil.copy(FISH / "job.py", folder / "job.py")
    return code.load(folder)


def small(tmp_path, name="small") -> code.CodeProject:
    folder = tmp_path / "projects" / name
    folder.mkdir(parents=True)
    (folder / "job.py").write_text(SMALL)
    return code.load(folder)


def layers(loaded):
    planes, found = code.check(loaded)
    return {l.name: l for p in planes for l in p}, found


def loud(found):
    return [f.text for f in found if f.level != "INFO"]


def test_params_override_the_defaults_without_touching_job_py(tmp_path):
    cp = fish(tmp_path)
    before = hashlib.sha1((cp.folder / "job.py").read_bytes()).hexdigest()
    ls, found = layers(code.run_job(cp))
    assert not loud(found), loud(found)
    low = ls["front"].shape.interiors[0].bounds[1]          # the window's lowest point: the water line
    r = code.set_params(cp, {"water_line": "62", "travel": 50}, by="agent")
    assert "water_line 58 -> 62 mm" in r["message"]
    cp = code.load(cp.folder)                                # what is on disk
    assert cp.values == {"water_line": 62.0, "travel": 50.0} and cp.history[-1]["by"] == "agent"
    ls, _ = layers(code.run_job(cp))
    assert ls["front"].shape.interiors[0].bounds[1] == pytest.approx(low + 4, abs=0.2)
    assert ls["fish"].motion.travel == 50
    for bad, msg in (({"water_line": 200}, "outside 45..80"), ({"water_line": "high"}, "not a number"),
                     ({"waterline": 60}, "no setting 'waterline'")):
        with pytest.raises(WorkflowError, match=msg):
            code.set_params(cp, bad)
    code.set_params(cp, {"travel": 60})                      # the default again: no entry
    assert cp.values == {"water_line": 62.0}
    code.reset_params(cp, by="cli")
    assert cp.values == {} and cp.history[-1] == {**cp.history[-1], "step": "reset", "by": "cli"}
    assert hashlib.sha1((cp.folder / "job.py").read_bytes()).hexdigest() == before


def test_param_kinds_and_defaults_outside_a_project():
    assert param("x", 2.5, "mm", 0, 5) == 2.5 and named("o", box(0, 0, 1, 1)).area == 1  # no session: defaults
    with pytest.raises(ValueError, match="outside"):
        param("y", 9.0, "mm", 0, 5)
    from gcodile.params import Param
    assert Param("n", 3).cast("4") == 4 and Param("b", False).cast("yes") is True
    assert Param("c", "a", options=["a", "b"]).cast("b") == "b"
    with pytest.raises(ValueError, match="not one of"):
        Param("c", "a", options=["a", "b"]).cast("z")
    with pytest.raises(ValueError, match="not a int"):
        Param("n", 3).cast("3.5")


def test_svg_export_and_import_round_trip(tmp_path):
    cp = fish(tmp_path)
    loaded = code.run_job(cp)
    for name in ("fish", "track", "window"):
        path = code.export_object(cp, name)
        assert path == cp.out / "objects" / f"{name}.svg"
        text = path.read_text()
        assert 'width="240mm" height="170mm"' in text and 'gcodile:origin="-10 -10"' in text
        code.import_object(cp, name, path, by="agent")
        obj = code.run_job(cp).session.objects[name]
        assert obj.override is not None and (obj.kind == "area") == (obj.override.geom_type != "LineString")
        assert obj.override.hausdorff_distance(loaded.session.objects[name].generated) < 0.05
        if obj.kind == "area":
            assert obj.override.symmetric_difference(obj.generated).area < 0.002 * obj.generated.area
    assert sorted(cp.objects) == ["fish", "track", "window"]
    assert (cp.folder / "overrides" / "fish.svg").exists() and cp.history[-1]["step"] == "redraw"
    _ls, found = layers(code.run_job(cp))
    assert not loud(found), loud(found)                      # unchanged drawings change nothing


def inkscape_like(svg: str, dx: float, dy_svg: float = 0.0) -> str:
    """The red path as Inkscape may save it: relative commands, a style attribute and a transform that moves it."""
    def relative(m):
        rings = re.findall(r"M ([^MZ]+) Z", m.group(1))
        out = []
        for k, ring in enumerate(rings):
            pts = [tuple(map(float, xy.split(","))) for xy in ring.replace("L", " ").split()]
            head = f"m {pts[0][0]:.4f},{pts[0][1]:.4f} " if not k else f"M {pts[0][0]:.4f},{pts[0][1]:.4f} l "
            out.append(head + " ".join(f"{b[0] - a[0]:.4f},{b[1] - a[1]:.4f}" for a, b in zip(pts, pts[1:])) + " z")
        return f'd="{" ".join(out)}" transform="translate({dx},{dy_svg})" style="fill:none;stroke:#ff0000;stroke-width:0.3"'
    return re.sub(r'd="([^"]+)" fill="none" stroke="#ff0000" stroke-width="0.3"', relative, svg)


def test_redrawn_object_is_used_and_everything_derived_follows(tmp_path):
    cp = fish(tmp_path)
    ls0, _ = layers(code.run_job(cp))
    gen = code.run_job(cp).session.objects["fish"].generated
    text = inkscape_like(code.export_object(cp, "fish").read_text(), dx=12.0)
    code.import_object(cp, "fish", text, source="fish-edited.svg")
    loaded = code.run_job(cp)
    assert loaded.session.objects["fish"].override.hausdorff_distance(affinity.translate(gen, 12, 0)) < 0.05
    ls, found = layers(loaded)
    fish_layer = ls["fish"]
    # the spacer's cut-out follows the new outline through the whole travel
    assert ls["spacer"].shape.intersection(fish_layer.motion.envelope(fish_layer.shape)).area < 1
    assert ls0["spacer"].shape.symmetric_difference(ls["spacer"].shape).area > 100          # the cut-out moved
    assert any("fish is redrawn" in f.text for f in found)
    # a redrawn track moves the pins (job.py puts them on it), and with them the holes and the groove
    line = code.run_job(cp).session.objects["track"].generated
    raised = code.object_svg(code.run_job(cp), "track", affinity.translate(line, 0, 4))
    code.import_object(cp, "track", raised)
    ls2, _ = layers(code.run_job(cp))
    holes = sorted(Point(r.coords[0]).y for r in [*ls2["fish"].shape.interiors] if Point(r.coords[0]).y < 60)
    holes0 = sorted(Point(r.coords[0]).y for r in [*fish_layer.shape.interiors] if Point(r.coords[0]).y < 60)
    assert np.allclose(holes, np.array(holes0) + 4, atol=0.3)
    assert ls2["back"].pockets[0].shape.centroid.y == pytest.approx(ls["back"].pockets[0].shape.centroid.y + 4, abs=0.3)


def test_revert_brings_the_generated_shape_back(tmp_path):
    cp = fish(tmp_path)
    gen = code.run_job(cp).session.objects["window"].generated
    code.import_object(cp, "window", code.object_svg(code.run_job(cp), "window", box(30, 70, 190, 130)))
    assert code.run_job(cp).session.objects["window"].geometry.symmetric_difference(box(30, 70, 190, 130)).area < 0.1
    r = code.revert_object(cp, "window", by="app")
    assert "generated by job.py again" in r["message"] and cp.objects == {}
    assert not (cp.folder / "overrides" / "window.svg").exists() and cp.history[-1]["by"] == "app"
    assert code.run_job(cp).session.objects["window"].geometry.equals(gen)
    with pytest.raises(WorkflowError, match="is not redrawn"):
        code.revert_object(cp, "window")


def test_redrawn_objects_that_break_things_are_warned_about(tmp_path):
    cp = fish(tmp_path)
    loaded = code.run_job(cp)
    # a fish with sharp inside corners: the cutter cannot follow them
    star = Point(110, 85).buffer(30).difference(box(110, 85, 150, 125))
    code.import_object(cp, "fish", code.object_svg(loaded, "fish", star))
    _, found = layers(code.run_job(cp))
    assert any(re.search(r"fish \(redrawn\): \d+ inside corners .* tighter than the 2 mm radius", t) for t in loud(found))
    code.revert_object(cp, "fish")
    # a window so low that the track shows
    code.import_object(cp, "window", code.object_svg(loaded, "window", box(20, 30, 200, 130)))
    assert any("the track for fish shows from the front" in t for t in loud(layers(code.run_job(cp))[1]))
    # unreadable and wrong files are refused, and nothing changes
    for bad, msg in (("<svg", "not an SVG"), ("<html/>", "not an SVG"),
                     ('<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10"/>', "no red"),
                     ('<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10">'
                      '<path d="M 1,1 L 5,5 L 1,9" stroke="#ff0000" fill="none"/></svg>', "open")):
        with pytest.raises(WorkflowError, match=msg):
            code.import_object(cp, "fish", bad)
    with pytest.raises(WorkflowError, match="one line: the file has 2 red paths"):
        code.import_object(cp, "track", code.object_svg(loaded, "fish"))
    with pytest.raises(WorkflowError, match="the red path is closed"):
        code.import_object(cp, "track", code.object_svg(loaded, "track", box(20, 20, 60, 40).exterior))
    with pytest.raises(WorkflowError, match="no object 'boat'"):
        code.import_object(cp, "boat", code.object_svg(loaded, "fish"))
    with pytest.raises(WorkflowError, match="not an object name"):
        code.import_object(cp, "../job", code.object_svg(loaded, "fish"))
    assert sorted(cp.objects) == ["window"]


def wave(x):
    return 30 + 3 * np.sin(2 * np.pi * x / 60)


def test_stack_warns_about_pins_off_the_track_holes_outside_and_parts_outside_the_frame():
    plate = box(0, 0, 120, 100)
    path = [(x, wave(x)) for x in np.linspace(5, 115, 441)]

    def stack(pins, slider, front):
        track = PinTrack(path, pins, 40, seat="back", depth=2.5)
        return Stack("t", "shapeoko-3-xxl", [Layer("back", 4, plate),
                                             (Layer("slider", 3, slider, motion=track), Layer("spacer", 4, plate)),
                                             Layer("front", 3, front)])
    good = ((20, wave(20)), (50, wave(50)))
    slider = box(12, 20, 58, 46)
    _, found = stack(good, slider, plate.difference(box(10, 52, 110, 90))).resolve()
    assert not loud(found), loud(found)
    _, found = stack(((20, wave(20) + 3), (50, wave(50))), slider, plate.difference(box(10, 52, 110, 90))).resolve()
    assert any("drawn up to 3.0 mm off its track" in t for t in loud(found))
    _, found = stack(good, box(24, 20, 58, 46), plate.difference(box(10, 52, 110, 90))).resolve()
    assert any("pin holes of slider are not inside it" in t for t in loud(found))
    _, found = stack(good, slider, box(0, 0, 130, 100).difference(box(10, 52, 110, 90))).resolve()
    assert any("front reaches up to 10.0 mm outside the frame" in t for t in loud(found))


def test_job_py_errors_are_reported_with_the_line(tmp_path):
    cp = small(tmp_path)
    (cp.folder / "job.py").write_text(SMALL.replace("plate.difference(window)", "plate.difference(windw)"))
    loaded = code.run_job(cp)
    assert "NameError" in loaded.error and "job.py line" in loaded.error
    assert list(loaded.session.params) == ["hole", "label", "deep"]  # declared before it failed
    v = code.view(cp)
    assert v["error"] and v["findings"][0]["level"] == "ERROR" and len(v["params"]) == 3
    with pytest.raises(WorkflowError, match=r"job\.py failed"):
        code.build(cp)


# ---------------------------------------------------------------- the app and the CLI

@pytest.fixture
def server(tmp_path):
    srv = serve(0, root=tmp_path)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def call(url, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, data=data, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_api_opens_code_projects(server, tmp_path):
    url = server
    cp = small(tmp_path)
    status, r = call(url, "/api/projects")
    assert r["projects"] == [{"folder": "projects/small", "name": "small", "private": False, "kind": "code"}]
    status, v = call(url, "/api/view?project=projects/small")
    assert status == 200 and v["kind"] == "code" and v["type"] == "stack" and v["folder"] == "projects/small"
    assert [q["name"] for q in v["params"]] == ["hole", "label", "deep"]
    assert [q["kind"] for q in v["params"]] == ["number", "text", "bool"]
    assert [o["name"] for o in v["objects"]] == ["window"] and [l["name"] for l in v["layers"]] == ["back", "front"]
    run = lambda op, args: call(url, "/api/run", {"project": "projects/small", "op": op, "args": args})
    status, r = run("set", {"values": {"hole": 40, "label": "face"}})
    assert status == 200 and [l["name"] for l in r["view"]["layers"]] == ["back", "face"]
    assert r["view"]["layers"][1]["size"] == [80, 60] and r["view"]["state"]["history"][-1]["by"] == "app"
    assert code.load(cp.folder).values == {"hole": 40.0, "label": "face"}

    with urllib.request.urlopen(f"{url}/api/object?project=projects/small&name=window") as f:
        assert f.headers["Content-Type"].startswith("image/svg+xml") and "attachment" in f.headers["Content-Disposition"]
        svg = f.read().decode()
    sharp = code.object_svg(code.run_job(code.load(cp.folder)), "window", box(20, 15, 60, 45))
    status, r = call(url, "/api/object?project=projects/small&name=window&file=edited.svg", raw=sharp.encode())
    assert status == 200 and r["view"]["objects"][0]["redrawn"] and r["view"]["objects"][0]["from"] == "edited.svg"
    assert any("window (redrawn)" in f["text"] and f["level"] == "WARNING" for f in r["view"]["findings"])
    status, r = run("simulate", {})
    rep = r["result"]["report"]
    assert status == 200 and rep["errors"] == 0 and rep["redrawn"] == ["window"] and not r["view"]["report"]["stale"]
    assert rep["layers"][1]["label"] == "02-face" and rep["machines"][0]["kind"] == "mill"
    preview = rep["layers"][1]["previews"][0]["path"]
    with urllib.request.urlopen(f"{url}/files/projects/small/{preview}") as f:
        assert f.read(4) == b"\x89PNG"
    status, r = run("revert", {"name": "window"})
    assert status == 200 and not r["view"]["objects"][0]["redrawn"] and r["view"]["report"]["stale"]
    status, r = run("export", {})
    assert status == 200 and r["result"]["zip"] == "out/small-files.zip" and "window" in svg


def test_api_refuses_what_it_should_for_code_projects(server, tmp_path):
    url = server
    small(tmp_path)
    (tmp_path / "secret.svg").write_text("<svg/>")
    run = lambda op, args: call(url, "/api/run", {"project": "projects/small", "op": op, "args": args})
    assert run("trace", {})[0] == 400                                     # an image-project operation
    assert "outside 10..50" in run("set", {"values": {"hole": 99}})[1]["error"]
    assert "no setting" in run("set", {"values": {"nope": 1}})[1]["error"]
    assert run("set", {"values": {"hole": 20}, "bogus": 1})[0] == 400
    for path in ("/api/object?project=projects/small&name=../job", "/api/object?project=projects/small&name=nope",
                 "/api/object?project=projects/../secret&name=window", "/api/object?project=projects/small",
                 "/api/object?project=private/none&name=window"):
        assert call(url, path)[0] == 400, path
        assert call(url, path + "&file=x.svg", raw=b"<svg/>")[0] == 400, path
    assert call(url, "/api/object?project=projects/small&name=window", raw=b"MZ\x00not svg")[0] == 400
    assert call(url, "/api/object?project=projects/small&name=window", raw=b"<svg>")[0] == 400
    assert not (tmp_path / "projects/small/overrides").exists() and not (tmp_path / "projects/small/params.json").exists()
    host, port = url.removeprefix("http://").split(":")
    for path in ("/files/projects/small/../../secret.svg", "/files/projects/small/%2e%2e/%2e%2e/secret.svg"):
        c = http.client.HTTPConnection(host, int(port))
        c.request("GET", path)
        assert c.getresponse().status == 404, path


def test_cli_sets_redraws_and_builds_with_them(tmp_path, capsys):
    cp = small(tmp_path)
    folder = str(cp.folder)
    assert main(["code", "set", folder, "hole=24", "deep=yes"]) == 0
    assert main(["code", "set", folder, "hole=5"]) == 2 and "outside 10..50" in capsys.readouterr().err
    out = tmp_path / "w.svg"
    assert main(["code", "export", folder, "window", "-o", str(out)]) == 0 and out.exists()
    out.write_text(code.object_svg(code.run_job(code.load(cp.folder)), "window", box(25, 20, 55, 40).buffer(3)))
    assert main(["code", "import", folder, "window", str(out)]) == 0
    capsys.readouterr()
    assert main(["code", "show", folder]) == 0
    text = capsys.readouterr().out
    assert "hole = 24 mm  (default 30, 10..50 mm)" in text and "window (area): REDRAWN from w.svg" in text
    cp = code.load(cp.folder)
    assert {h["by"] for h in cp.history} == {"cli"} and cp.values == {"hole": 24.0, "deep": True}
    assert main(["build", folder, "--no-viewer"]) == 0                   # gcodile build uses them too
    assert "window: redrawn" in capsys.readouterr().out
    front = read_svg(cp.folder / "out" / "02-front" / "02-front.svg", cut_color="#000000").parts()
    x0, y0, x1, y1 = Polygon(front.interiors[0]).bounds
    assert (x1 - x0, y1 - y0) == (pytest.approx(36, abs=0.1), pytest.approx(26, abs=0.1))  # the redrawn window
    assert main(["code", "revert", folder, "window"]) == 0 and code.load(cp.folder).objects == {}
    assert main(["code", "reset", folder]) == 0 and code.load(cp.folder).values == {}


def test_fish_example_declares_settings_motion_and_objects():
    loaded = code.run_job(code.load(FISH))
    assert loaded.error is None and isinstance(loaded.project, Stack)
    assert len(loaded.session.params) >= 3 and {"fish", "track", "window"} <= set(loaded.session.objects)
    assert isinstance(loaded.session.objects["track"].generated, LineString)
    ls, found = layers(loaded)
    assert ls["fish"].motion is not None and not loud(found), loud(found)


BOARD = '''
from shapely.geometry import box
from gcodile import Layer, Stack
from gcodile.ops import Pocket
from gcodile.params import param

LEFT = param("left", 6.0, "mm", 2, 8, "depth of the left pocket")


def job():
    pockets = [Pocket(box(10, 10, 40, 40), "flat-4mm-2f", LEFT, label="left", setting="left", label_at=(25, 50)),
               Pocket(box(60, 10, 90, 40), "flat-4mm-2f", 3.0, label="right")]
    return Stack("board", "shapeoko-3-xxl", [Layer("plate", 12, box(0, 0, 100, 60), pockets=pockets, depth_labels=5)],
                 stepdown=2.5, feed=800, plunge=300)
'''


def board(tmp_path) -> code.CodeProject:
    folder = tmp_path / "projects" / "board"
    folder.mkdir(parents=True)
    (folder / "job.py").write_text(BOARD)
    return code.load(folder)


def test_view_links_a_pocket_to_its_setting(tmp_path):
    cp = board(tmp_path)
    f, = code.view(cp)["layers"][0]["features"]  # the pocket without a setting is not linked
    assert (f["id"], f["setting"], f["depth"], f["floor"], f["at"]) == ("plate/left", "left", 6.0, 6.0, [25, 50])
    code.set_params(cp, {"left": 7.5})
    again, = code.view(cp)["layers"][0]["features"]
    assert (again["id"], again["depth"], again["floor"]) == ("plate/left", 7.5, 4.5)


def test_depth_labels_follow_the_setting_into_the_exported_svg(tmp_path):
    cp = board(tmp_path)
    code.set_params(cp, {"left": 7.5})
    r = code.export(cp)
    assert any(f.endswith("01-plate-depth-labels.svg") for l in code.view(cp)["report"]["layers"] for f in l["files"])
    name = next(f for f in r["files"] if f.endswith("-depth-labels.svg"))
    assert name in r["report"]["layers"][0]["files"]
    text = (cp.folder / name).read_text()
    assert 'id="depth-left" data-depth-mm="7.5" data-text="7.5 mm"' in text
    assert 'id="depth-right" data-depth-mm="3" data-text="3 mm"' in text
    svg = read_svg(next(cp.out.rglob("*-depth-labels.svg")))
    assert not svg.cuts and len(svg.fills) == 2  # labels engrave, the milled shapes in the file do not cut
    nc = next(cp.out.rglob("*.nc")).read_text()
    assert "Z-7.5" in nc


HOLED = BOARD.replace("pockets=pockets,", "pockets=[], holes=pockets,")


def test_a_pocket_set_through_stays_linked_and_gets_no_label(tmp_path):
    (tmp_path / "job.py").write_text(HOLED)
    cp = code.load(tmp_path)
    feats = code.view(cp)["layers"][0]["features"]
    assert feats and all(f["through"] and f["floor"] == 0 and f["setting"] for f in feats)
    code.export(cp)
    assert not list(cp.out.rglob("*-depth-labels.svg"))
    assert "Through cuts that are pockets" in (cp.out / "01-plate" / "SETUP.md").read_text()


MACHINING_JOB = '''
from shapely.geometry import box, LineString
from gcodile import Job, Stock, Layer, Stack
from gcodile.ops import Profile, Pocket, Trace

def job():
    ops = [Pocket(box(12,12,28,28), "flat-4mm-2f", 3),
           Trace([LineString([(12,32),(28,32)])], "flat-4mm-2f", 3),
           Profile(box(8,8,40,40), "flat-4mm-2f", 6, ramp_length=0)]
    return Job("speeds", "shapeoko-3-xxl", Stock(50,50,6), operations=ops)
'''


def machining_project(tmp_path, stack=False):
    cp = small(tmp_path, "speeds")
    text = MACHINING_JOB
    if stack:
        text = text[:text.index('    ops =')] + '''    return Stack("speeds", "shapeoko-3-xxl",
        [Layer("plate", 6, box(0,0,32,32),
        pockets=[Pocket(box(8,8,24,24), "flat-4mm-2f", 3)])])
'''
    (cp.folder / "job.py").write_text(text)
    return cp


@pytest.mark.parametrize("stack", [False, True])
def test_machining_values_reach_layer_and_sheet_gcode(tmp_path, stack):
    from gcodile.config import load_tools
    from gcodile.project import build_project
    cp = machining_project(tmp_path, stack)
    (cp.folder / "params.json").write_text('{"values":{},"objects":{},"history":[]}')
    cp = code.load(cp.folder)
    assert cp.machining == {}                      # legacy params.json without machining
    values = dict(tool="flat-6mm-2f", rpm=18000, feed=950, plunge=240, stepdown=2)
    original = load_tools("mill")
    code.set_machining(cp, "flat-4mm-2f", values, by="app")
    cp = code.load(cp.folder)
    assert cp.machining == {"flat-4mm-2f": values}
    assert cp.history[-1]["by"] == "app" and cp.history[-1]["step"] == "machining"
    loaded = code.run_job(cp)
    assert loaded.error is None
    assert loaded.machining[0]["effective"] == {k: v for k, v in values.items() if k != "tool"}
    p = loaded.require()
    if stack:
        assert p.cut_tool == "flat-6mm-2f"          # before planning
    else:
        assert all(op.tool == "flat-6mm-2f" for op in p.operations)
    built = build_project(p, cp.out, viewer=False, sheet=True)   # a plain job is nested only when asked for
    files = sorted(cp.out.rglob("*.nc"))
    assert any("sheets" in f.parts for f in files)
    assert any("sheets" not in f.parts for f in files)
    for f in files:
        text = f.read_text()
        assert "Tool: flat-6mm-2f, D=6 mm" in text
        assert "18000 rpm" in text and "F950" in text and "F240" in text
        assert "Z-2" in text or "Z-1.7" in text  # 6.8 / 4 evenly spread for Stack
        assert "18000" in (f.parent / "SETUP.md").read_text()
    assert all(o.tool.id == "flat-6mm-2f" for o in built.plan.files)
    assert load_tools("mill") == original           # overrides never rewrite the preset
    code.set_machining(cp, "flat-4mm-2f", {k: "" for k in values})
    assert code.load(cp.folder).machining == {}
    assert code.run_job(cp).machining[0]["tool"] == "flat-4mm-2f"


def test_machining_blank_uses_job_defaults_and_library(tmp_path):
    cp = small(tmp_path)
    row = code.view(cp)["machining"][0]
    assert row["effective"]["feed"] == 800 and row["effective"]["stepdown"] == 2.5
    code.set_machining(cp, "flat-4mm-2f", {"tool": "flat-6mm-2f", "rpm": ""})
    row = code.view(cp)["machining"][0]
    from gcodile.config import load_tools
    assert row["effective"]["rpm"] == load_tools("mill")["flat-6mm-2f"].preset("wood").rpm
    assert row["effective"]["feed"] == 800
    code.set_machining(cp, "flat-4mm-2f")
    assert code.load(cp.folder).machining == {}


@pytest.mark.parametrize("values", [{"rpm": 0}, {"rpm": 1.5}, {"feed": -1}, {"feed": "nan"},
                                    {"stepdown": "inf"}, {"tool": "missing"}, {"diameter": 6}])
def test_invalid_machining_is_not_saved(tmp_path, values):
    cp = machining_project(tmp_path)
    with pytest.raises(WorkflowError):
        code.set_machining(cp, "flat-4mm-2f", values)
    assert cp.machining == {} and cp.history == []


def test_machining_keeps_preset_warnings_and_machine_errors(tmp_path):
    from gcodile.job import build_job
    cp = machining_project(tmp_path)
    code.set_machining(cp, "flat-4mm-2f", dict(feed=1500, plunge=600, stepdown=6))
    built = build_job(code.job(cp.folder), cp.out, view3d=False)
    texts = [f.text for o in built.outputs for f in o.findings]
    assert any("above the recommended" in t for t in texts), texts
    assert any("plunging at" in t for t in texts), texts
    assert any("deep in one pass" in t for t in texts), texts
    code.set_machining(cp, "flat-4mm-2f", dict(feed=99999, rpm=99999))
    built = build_job(code.job(cp.folder), cp.out, view3d=False)
    texts = [f.text for o in built.outputs for f in o.findings if f.level == "ERROR"]
    assert any("machine limit" in t for t in texts) and any("spindle range" in t for t in texts)


def test_machining_lists_custom_tools_and_each_original_id(tmp_path):
    cp = machining_project(tmp_path)
    text = MACHINING_JOB.replace('    return Job(', '''    from dataclasses import replace
    from gcodile.config import load_tools
    tools = load_tools("mill")
    tools["own"] = replace(tools["flat-4mm-2f"], id="own")
    ops[0].tool = "own"
    return Job(''').replace('operations=ops)', 'operations=ops, tools=tools)')
    (cp.folder / "job.py").write_text(text)
    rows = code.view(cp)["machining"]
    assert {r["id"] for r in rows} == {"own", "flat-4mm-2f"}
    assert "own" in {t["id"] for t in rows[0]["tools"]}
    code.set_machining(cp, "own", {"tool": "flat-6mm-2f", "feed": 900})
    ops = code.job(cp.folder).operations
    assert ops[0].tool == "flat-6mm-2f" and ops[-1].tool == "flat-4mm-2f"


def test_machining_change_marks_existing_export_stale(tmp_path):
    cp = machining_project(tmp_path)
    cp.out.mkdir()
    (cp.out / "report.json").write_text(json.dumps({"state": code._state_hash(cp), "redrawn": []}))
    assert not code.last_report(cp)["stale"]
    from gcodile.app import App
    app = App(tmp_path)
    response = app.run("projects/speeds", "set_machining", {"tool": "flat-4mm-2f", "values": {"feed": 900}})
    assert response["view"]["report"]["stale"]
    assert code.load(cp.folder).machining == {"flat-4mm-2f": {"feed": 900}}


def test_laser_only_stack_has_no_machining_card(tmp_path):
    cp = machining_project(tmp_path, stack=True)
    text = (cp.folder / "job.py").read_text().replace('pockets=[Pocket(box(8,8,24,24), "flat-4mm-2f", 3)]',
                                                        'machine="creality-falcon2-22w"')
    # Use the repository's laser profile rather than depending on a concrete id.
    from gcodile.config import load_machine, machine_ids
    text = text.replace("creality-falcon2-22w", next(mid for mid in machine_ids() if load_machine(mid).kind == "laser"))
    (cp.folder / "job.py").write_text(text)
    assert code.view(cp)["machining"] == []


def test_plain_code_job_report_names_its_own_stock_not_a_sheet(tmp_path):
    """The app's report of a one-part job: no sheet loads or boards to show, its files are in its layer row."""
    cp = machining_project(tmp_path)
    report = code.export(cp)["report"]
    [m] = report["machines"]
    assert m["own_stock"] is True and m["loads"] == [] and m["boards"] == [] and m["files"] == 1
    [row] = report["layers"]
    assert [f.split("/")[-1] for f in row["files"]] == ["speeds.nc", "SETUP.md"]
    assert not (cp.out / "sheets").exists()
    assert not [f for f in code.export(cp)["files"] if "/sheets/" in f]
