"""Image tracing and the workflow operation layer: state, suggestions, decisions, checks, build. Synthetic image."""
import json
import re
import shutil
import zipfile

import numpy as np
import pytest
import shapely
from PIL import Image, ImageDraw
from shapely.geometry import Point, box
from shapely.ops import unary_union

from gcodile import Stack, Stock, gcode, sim
from gcodile import workflow as wf
from gcodile.config import load_machine, load_tools
from gcodile.laser import read_svg
from gcodile.raster import polygons
from gcodile.trace import trace_image

PX = 0.5  # mm per pixel of the test picture at 150 mm wide


def picture(path, speck=False):
    """300 x 200 px: a mid-grey band at the bottom with a dark block in it, a light disc, a thin dark stroke.
    At 150 mm wide: band 150 x 40 mm, block 110 x 25 mm, disc r 15 mm at (115, 75), stroke 1.5 x 20 mm."""
    img = Image.new("RGB", (300, 200), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 120, 299, 199), fill=(110, 110, 110))
    d.rectangle((40, 150, 259, 199), fill=(20, 20, 20))
    d.ellipse((200, 20, 259, 79), fill=(190, 190, 190))
    d.rectangle((40, 39, 79, 41), fill=(0, 0, 0))
    if speck:
        d.point((150, 60), fill=(0, 0, 0))
    img.save(path)
    return path


def test_trace_finds_the_tone_levels(tmp_path):
    t = trace_image(picture(tmp_path / "p.png"), width=150, levels=3, blur=0.3)
    assert (t.width, t.height) == (150, 100) and len(t.thresholds) == 3
    tones = [0.0, 0.25, 0.57, 0.92]  # darkness of white, disc, band, block
    assert all(a < th < b for a, th, b in zip(tones, t.thresholds, tones[1:])), t.thresholds
    by = {lv: [s for s in t.shapes if s.level == lv] for lv in range(4)}
    assert [s.id for s in by[0]] == [0] and by[0][0].area == pytest.approx(150 * 100, rel=0.002)  # the board
    disc = min(by[1], key=lambda s: Point(115, 75).distance(s.geom))
    assert disc.area == pytest.approx(np.pi * 15 ** 2, rel=0.03)
    band = max(by[2], key=lambda s: s.area)
    assert band.area == pytest.approx(150 * 40, rel=0.02)
    block = max(by[3], key=lambda s: s.area)
    assert block.area == pytest.approx(110 * 25, rel=0.03)
    assert block.geom.bounds == pytest.approx((20, 0, 130, 25), abs=0.6)
    for lv in (2, 3):  # every level lies inside the one below it
        below = unary_union([s.geom for s in by[lv - 1]]).buffer(0.5)
        assert all(below.contains(s.geom) for s in by[lv])
    assert len({s.id for s in t.shapes}) == len(t.shapes)


def test_trace_options(tmp_path):
    img = picture(tmp_path / "p.png", speck=True)
    plain = trace_image(img, width=150, levels=3, min_area=4.0)
    assert not any(Point(75, 70).distance(s.geom) < 1 for s in plain.shapes if s.level)  # the speck is dropped
    inv = trace_image(img, width=150, levels=1, board=False, thresholds=[0.5])
    assert all(s.level == 1 for s in inv.shapes) and 0 not in {s.id for s in inv.shapes}
    light = trace_image(img, width=150, levels=1, board=False, thresholds=[0.5], invert=True)
    assert sum(s.area for s in light.shapes) == pytest.approx(150 * 100 - sum(s.area for s in inv.shapes), rel=0.02)


@pytest.fixture
def project(tmp_path):
    return wf.create(tmp_path / "pic", image=picture(tmp_path / "in.png"), width=150)


def test_new_project_suggests_layers_materials_and_machines(project):
    p = wf.load(project.folder)  # what was saved reads back the same
    assert p == project and p.image == "image.png" and (p.folder / "image.png").exists()
    assert [l.name for l in p.layers] == ["back", "level 1", "level 2", "level 3"]
    wf.suggest(p, "layers", count=3)
    back, l1, l23 = p.layers
    assert l23.name == "levels 2-3" and l23.levels == {"sheet": [2], "top": [3]}
    assert (l23.thickness, load_machine(l23.machine).kind, l23.pocket_depth) == (8.0, "mill", 3.0)
    assert [(l.thickness, load_machine(l.machine).kind) for l in (back, l1)] == [(3.0, "laser"), (3.0, "laser")]
    t = wf.get_trace(p)
    stroke = [s for s in t.shapes if s.level and box(19, 78, 41, 82).contains(s.geom)]
    first = min(stroke, key=lambda s: s.level)
    assert (p.shapes[str(first.id)]["layer"], p.shapes[str(first.id)]["role"]) == ("back", "engrave")  # a detail
    assert all(p.shapes[str(s.id)]["layer"] is None for s in stroke if s is not first)
    layers = wf.resolve(p)
    assert first.id in layers[0].ids["engrave"] and not any(first.id in r.ids["sheet"] for r in layers)
    assert '"levels": {"sheet": [2], "top": [3]}' in (p.folder / "project.json").read_text()  # readable state


def test_decisions_override_the_suggestion(project):
    p = project
    wf.suggest(p, "layers", count=3)
    t = wf.get_trace(p)
    disc = next(s for s in t.shapes if s.level == 1 and Point(115, 75).within(s.geom))
    wf.assign(p, [disc.id], "back", "engrave")
    layers = wf.resolve(p)
    assert disc.id in layers[0].ids["engrave"] and disc.id not in layers[1].ids["sheet"]
    wf.set_layer(p, "back", name="board")
    assert p.shapes[str(disc.id)]["layer"] == "board"  # a moved shape follows the renamed layer
    wf.reset_shapes(p, [disc.id])
    assert disc.id in wf.resolve(p)[1].ids["sheet"]
    # other thresholds, same number of levels: the layers stay, the shape moves start over
    wf.assign(p, [disc.id], None)
    wf.trace(p, thresholds=[0.2, 0.45, 0.8])
    assert [l.name for l in p.layers] == ["board", "level 1", "levels 2-3"] and str(disc.id) not in p.shapes
    wf.trace(p, levels=2)  # another number of levels: new layers
    assert len(p.layers) == 3 and p.trace.thresholds is None
    assert p.history[-1]["step"] == "trace" and p.history[0]["step"] == "new"
    with pytest.raises(wf.WorkflowError, match="unknown role"):
        wf.assign(p, [1], 0, "paint")
    with pytest.raises(wf.WorkflowError, match="unknown keys"):
        wf.set_layer(p, 0, colour="#fff")
    data = json.loads((p.folder / "project.json").read_text())
    data["layers"][0]["thikness"] = 3
    (p.folder / "project.json").write_text(json.dumps(data))
    with pytest.raises(wf.WorkflowError, match="thikness"):
        wf.load(p.folder)


def test_quick_checks_show_problems_before_building(project):
    p = project
    wf.suggest(p, "layers", count=3)
    wf.set_layer(p, 2, pocket_depth=7.5)
    wf.set_layer(p, 1, levels={"sheet": [1], "top": [2]})            # a top level on the laser
    wf.set_settings(p, mill={"feed": 1500})
    wf.set_layer(p, 0, thickness=5)
    _general, per = wf.check(p)
    text = lambda i, lv: " | ".join(f.text for f in per[i] if f.level == lv)
    assert "leaves less than 1 mm" in text(2, "ERROR")
    assert "above the library" in text(2, "WARNING")
    assert "need a mill" in text(1, "WARNING")
    assert "not in stock" in text(0, "WARNING")
    wf.set_layer(p, 0, machine="cloudray-mp60")   # work area unknown: nothing to compare with
    wf.set_layer(p, 1, machine="")
    assert "no machine chosen" in " | ".join(f.text for f in wf.check(p)[1][1])


def test_build_makes_checked_files_and_the_two_level_sheet(project):
    p = project
    wf.suggest(p, "layers", count=3)
    r = wf.simulate(p)["report"]
    assert r["errors"] == 0, r
    assert {m["kind"] for m in r["machines"]} == {"laser", "mill"}
    out = p.folder / "out"
    for f in ("PROJECT.md", "pic_stack.png", "pic.svg", "report.json"):
        assert (out / f).exists(), f
    mill = next(m for m in r["machines"] if m["kind"] == "mill")
    assert (p.folder / mill["viewer"]).exists() and (p.folder / mill["plan"]).exists()

    # the two-level sheet, proven on the simulated G-code: the top level stays, the rest is pocketed 3 mm deep
    row = r["layers"][2]
    [nc] = [f for f in row["files"] if f.endswith(".nc")]
    sx, sy, t = row["stock"]
    layers = wf.resolve(p)
    made = wf.make(p, layers[2], wf.get_trace(p))
    minx, miny, maxx, maxy = made.sheet.bounds
    # X0 Y0 on the front-left corner of the cut's outer edge, named in the file; the sheet sits in the stock's middle
    code = (p.folder / nc).read_text()
    head = " ".join(ln[1:-1] for ln in code.splitlines() if ln.startswith("("))  # long comments are wrapped
    ox, oy = map(float, re.search(r"; ([\d.]+) mm right of and ([\d.]+) mm behind", head).groups())
    dx, dy = (sx - (maxx - minx)) / 2 - ox - minx, (sy - (maxy - miny)) / 2 - oy - miny
    stock = Stock(sx, sy, t, origin=(ox, oy))
    tool = load_tools("mill")[p.mill.cut_tool]
    prog = gcode.parse(code)
    pts = prog.points()
    assert pts[:, :2].min() >= 0 and pts[pts[:, 2] < 0][:, :2].min(axis=0) == pytest.approx((tool.radius,) * 2, abs=0.01)
    h, (x0, _, y0, _) = sim.simulate(prog, stock, tool)
    x, y = np.meshgrid(x0 + np.arange(h.shape[1]) * 0.2 - dx, y0 + np.arange(h.shape[0]) * 0.2 - dy)
    top = layers[2].geom["top"].intersection(made.sheet)
    assert np.all(h[shapely.contains_xy(top.buffer(-0.5), x, y)] == 0)
    floor = h[shapely.contains_xy(made.pocket.buffer(-2.5), x, y)]
    assert floor.size > 1000 and np.allclose(floor, -3.0, atol=1e-6)
    assert np.mean(h[shapely.contains_xy(made.sheet.buffer(3).difference(made.sheet.buffer(0.5)), x, y)] < -t) > 0.85

    # the laser files read back as the layers' sheets and engraving
    back = r["layers"][0]
    svg = read_svg(p.folder / next(f for f in back["files"] if f.endswith(".svg")))
    assert svg.engrave().area == pytest.approx(made_area(p, 0, "engrave"), rel=0.02)
    assert svg.parts().area == pytest.approx(150 * 100, rel=0.002)

    files = wf.export(p)
    assert not wf.last_report(p)["stale"]
    names = zipfile.ZipFile(p.folder / files["zip"]).namelist()
    assert any(n.endswith(".nc") for n in names) and any(n.endswith("SETUP.md") for n in names)
    assert "PROJECT.md" in names and "trace.png" not in names
    wf.set_layer(p, 0, color="#123456")
    assert wf.last_report(p)["stale"]


def made_area(p, i, what):
    layers = wf.resolve(p)
    return getattr(wf.make(p, layers[i], wf.get_trace(p)), what).area


def test_view_is_json_for_the_app(project):
    v = wf.view(project)
    text = json.dumps(v)
    assert v["trace"]["levels"] == 3 and len(v["shapes"]) >= 5 and v["shapes"][0]["d"].startswith("M")
    assert v["layers"][0]["sheet"] and v["suggestions"]["trace"]["thresholds"] == v["trace"]["thresholds"]
    assert {m["kind"] for m in v["library"]["machines"]} == {"mill", "laser"}
    assert v["report"] is None and len(text) < 2_000_000
    assert v["suggestions"]["layers"]["count"] == 4 and v["suggestions"]["materials"][0]["thickness"] == 3.0
    assert "Project pic" in wf.summary(project)


def test_shift_keeps_bands_at_the_frame_edge_and_moves_the_rest():
    frame = box(0, 0, 100, 80)
    band, sun = box(0, 0, 100, 20), Point(70, 60).buffer(8)
    up = wf.shift(unary_union([band, sun]), 0, 10, frame)
    parts = sorted(polygons(up), key=lambda q: q.bounds[1])
    assert len(parts) == 2
    assert parts[0].symmetric_difference(box(0, 0, 100, 30)).area < 0.5      # still reaches the bottom edge
    assert parts[1].symmetric_difference(Point(70, 70).buffer(8)).area < 0.5  # moved, no trail left behind
    down = wf.shift(unary_union([band, sun]), 0, -10, frame)
    assert down.intersection(box(0, 0, 100, 10)).area == pytest.approx(1000, abs=1)  # cut off at the frame
    assert down.intersection(box(0, 10, 100, 80)).symmetric_difference(Point(70, 50).buffer(8)).area < 0.5
    right = wf.shift(band, 5, 0, frame)
    assert right.symmetric_difference(band).area < 0.5                       # touches both sides: stays whole
    assert wf.shift(sun, 0, 30, frame).area < sun.area - 50                   # partly out of the frame: cut off


def band_layer(p):
    """The layer whose sheet is the grey band along the bottom of the test picture."""
    layers = wf.resolve(p)
    return next(r for r in layers if r.index and r.geom["sheet"].bounds[1] < 0.5 and r.geom["sheet"].bounds[3] < 60)


def test_layer_moves_within_the_frame(project):
    p = project
    r = band_layer(p)
    before = r.geom["sheet"]
    wf.set_layer(p, r.index, offset="0,8", by="agent")
    assert wf.load(p.folder).layers[r.index].offset == [0.0, 8.0] and p.history[-1]["by"] == "agent"
    moved = wf.resolve(p)[r.index].geom["sheet"]
    assert moved.bounds[1] == pytest.approx(before.bounds[1], abs=0.1)       # still on the bottom edge
    assert moved.bounds[3] == pytest.approx(before.bounds[3] + 8, abs=0.1)   # 8 mm higher
    assert moved.area == pytest.approx(before.area + 8 * 150, rel=0.01)
    v = wf.view(p)
    assert v["layers"][r.index]["offset"] == [0.0, 8.0]
    assert any("moved 0 mm right and 8 mm up" in f["text"] for f in v["layers"][r.index]["findings"])
    for bad in ("8", "a,b", [1, 2, 3]):
        with pytest.raises(wf.WorkflowError, match="two numbers"):
            wf.set_layer(p, r.index, offset=bad)
    with pytest.raises(wf.WorkflowError, match="import_layer"):
        wf.set_layer(p, r.index, drawn="x.svg")


def test_layer_redraw_round_trip_build_and_revert(project):
    p = project
    wf.suggest(p, "layers", count=3)
    r = band_layer(p)
    wf.set_layer(p, r.index, offset=[0, 5])
    made = wf.resolve(p)[r.index].geom
    path = wf.export_layer(p, r.index)
    text = path.read_text()
    assert 'gcodile:origin="-10 -10"' in text and 'stroke="#ff0000"' in text
    state = wf.last_report(p)
    res = wf.import_layer(p, r.index, path, by="agent")
    assert "the move is part of the drawing now" in res["message"]
    l = p.layers[r.index]
    assert l.offset == [0.0, 0.0] and l.drawn == "overrides/" + wf.slug(l.name) + ".svg"
    assert (p.folder / l.drawn).exists() and p.history[-1]["step"] == "redraw"
    again = wf.resolve(p)[r.index]
    assert again.drawn
    for role in wf.ROLES:
        assert again.geom[role].symmetric_difference(made[role]).area < 0.002 * max(1.0, made[role].area), role
    # an Inkscape-style edit: the sheet moved 3 mm to the right by a transform on its path
    edited = text.replace('<path id="sheet"', '<path id="sheet" transform="translate(3,0)"')
    wf.import_layer(p, r.index, edited, source="edited.svg")
    sheet = wf.resolve(p)[r.index].geom["sheet"]
    assert sheet.bounds[0] == pytest.approx(made["sheet"].bounds[0] + 3, abs=0.05)
    report = wf.build(p)
    assert report["errors"] == 0 and state is None
    for bad, msg in (('<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10"/>',
                      "no red"), ("<svg", "not an SVG")):
        with pytest.raises(wf.WorkflowError, match=msg):
            wf.import_layer(p, r.index, bad)
    res = wf.revert_layer(p, r.index, by="cli")
    assert "takes its shapes again" in res["message"] and not (p.folder / "overrides" / f"{wf.slug(l.name)}.svg").exists()
    assert wf.resolve(p)[r.index].geom["sheet"].symmetric_difference(r.geom["sheet"]).area < 1
    assert wf.last_report(p)["stale"]
    with pytest.raises(wf.WorkflowError, match="not redrawn"):
        wf.revert_layer(p, r.index)


def test_objects_from_the_libraries_with_their_effects(project, tmp_path, monkeypatch):
    from gcodile import motifs
    home = tmp_path / "home"
    shutil.copytree(motifs.library_dir("shared"), home / "tools" / "motifs")
    monkeypatch.setattr(motifs, "HOME", home)
    monkeypatch.setattr(motifs, "SHIPPED", home)
    p = project
    wf.suggest(p, "layers", count=3)
    sheet0 = {r.spec.name: r.geom for r in wf.resolve(p)}
    star = motifs.motif("shared/star")
    # added and engraved on the back, at a place, scaled, turned, mirrored
    r = wf.add_object(p, "shared/star", "back", x=40, y=60, scale=0.5, rotate=10, mirror=True, sheet="add",
                      face="engrave", by="agent")
    assert r["id"] == "star" and p.history[-1]["by"] == "agent"
    g = wf.object_geom(p, p.objects[0])
    assert g.centroid.distance(Point(40, 60)) < 2 and g.area == pytest.approx(star.area * 0.25, rel=1e-6)
    back = {r.spec.name: r for r in wf.resolve(p)}["back"]
    assert back.geom["engrave"].difference(sheet0["back"]["engrave"]).symmetric_difference(g).area < 1
    # cut out of a layer, and an outline
    layer = next(r for r in wf.resolve(p) if r.index == 1)
    inside = layer.geom["sheet"].representative_point()
    wf.add_object(p, "shared/heart", 1, x=inside.x, y=inside.y, scale=0.3, sheet="cut")
    wf.add_object(p, "text:Name", 1, x=inside.x, y=inside.y + 30, size=12, sheet="", face=["outline"], outline=1.5)
    l1 = wf.resolve(p)[1]
    heart = wf.object_geom(p, p.objects[1])
    assert l1.geom["sheet"].intersection(heart.buffer(-0.1)).area < 0.5            # a hole where the heart is
    assert l1.geom["engrave"].area > 0 and wf.object_geom(p, p.objects[2]).bounds[3] - wf.object_geom(
        p, p.objects[2]).bounds[1] == pytest.approx(12, abs=0.5)
    # combinations that do not fit are refused, and nothing changes
    for bad, msg in (({"sheet": "cut", "face": "engrave"}, "cut-out has no face"),
                     ({"face": "top,pocket"}, "exclude each other"), ({"face": "glaze"}, "unknown face"),
                     ({"sheet": "melt"}, "add, cut or none"), ({"scale": 0}, "above 0"), ({"source": "x"}, "cannot")):
        with pytest.raises(wf.WorkflowError, match=msg):
            wf.set_object(p, "star", **bad)
    assert (p.objects[0].sheet, p.objects[0].face, p.objects[0].scale) == ("add", ["engrave"], 0.5)
    with pytest.raises(wf.WorkflowError, match="no motif shared/unicorn"):
        wf.add_object(p, "shared/unicorn", 0)
    # a private motif from an SVG; the private library gets its .gitignore
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="50mm" viewBox="0 0 40 50">'
           '<path d="M20 2 L38 20 L20 48 L2 20 Z M20 14 L26 20 L20 28 L14 20 Z" fill="#336699"/></svg>')
    assert wf.add_motif("private", "My Kite", svg)["id"] == "private/my-kite"
    assert (home / "private" / ".gitignore").read_text() == "*\n"
    kite = motifs.motif("private/my-kite")
    assert kite.area == pytest.approx(36 * 46 / 2 - 12 * 14 / 2, rel=0.02) and len(kite.interiors) == 1
    with pytest.raises(wf.WorkflowError, match="no filled area"):
        wf.add_motif("private", "empty", '<svg xmlns="http://www.w3.org/2000/svg" width="1mm" height="1mm"/>')
    assert {m["id"] for m in motifs.listing()} >= {"shared/cloud", "shared/star", "private/my-kite"}
    # saved and read back; the view and the summary show them
    q = wf.load(p.folder)
    assert [o.id for o in q.objects] == ["star", "heart", "name"] and q.objects[0].mirror
    v = wf.view(q)
    assert v["objects"][0]["dims"][0] > 0 and v["objects"][2]["size"] == 12
    assert any(m["id"] == "private/my-kite" for m in v["motifs"])
    assert ("star: shared/star on back at x 40, y 60 mm, scale 0.5, turned 10 deg, mirrored: sheet add + face engrave"
            in wf.summary(q))
    # renaming the layer keeps its objects; a removed layer leaves a warning
    wf.set_layer(q, "back", name="board")
    assert q.objects[0].layer == "board"
    wf.remove_object(q, "heart")
    assert [o.id for o in q.objects] == ["star", "name"]


def test_a_traced_shape_becomes_an_object_to_move(project):
    p = project
    t = wf.get_trace(p)
    disc = next(s for s in t.shapes if s.level and Point(115, 75).within(s.geom) and s.area < 1000)
    layer = next(r for r in wf.resolve(p) if disc.id in r.ids["sheet"])
    r = wf.detach_shape(p, disc.id, by="agent")
    oid = r["id"]
    assert oid == f"shape-{disc.id}" and (p.folder / "objects" / f"{oid}.svg").exists()
    o = p.objects[0]
    assert (o.layer, o.sheet, o.shape) == (layer.spec.name, "add", disc.id)
    here = {x.index: x for x in wf.resolve(p)}[layer.index].geom["sheet"]
    assert here.symmetric_difference(layer.geom["sheet"]).area < 2                # it stays where it was
    wf.set_object(p, oid, x=40, y=70, scale=0.8)
    moved = {x.index: x for x in wf.resolve(p)}[layer.index].geom["sheet"]
    assert moved.intersection(Point(115, 75).buffer(10)).area < 1                  # gone from where it was
    assert moved.intersection(Point(40, 70).buffer(10)).area > 250                 # and there, smaller
    assert not any("are on no layer" in f.text and str(disc.id) in f.text.split(":")[1].split(",")
                   for f in wf.check(p)[0])
    wf.remove_object(p, oid)
    assert str(disc.id) not in p.shapes and not (p.folder / "objects" / f"{oid}.svg").exists()
    back = {x.index: x for x in wf.resolve(p)}[layer.index].geom["sheet"]
    assert back.symmetric_difference(layer.geom["sheet"]).area < 2                 # follows its level again


def test_image_rpm_and_all_speeds_reach_layer_and_sheet_files(tmp_path):
    p = wf.create(tmp_path / "speeds", picture(tmp_path / "image.png"), width=70)
    path = p.folder / wf.STATE
    legacy = json.loads(path.read_text())
    legacy["mill"].pop("rpm")
    path.write_text(json.dumps(legacy))
    p = wf.load(p.folder)
    assert p.mill.rpm is None                       # existing project, field absent
    wf.suggest(p, "layers", count=1)
    for i in range(len(p.layers)):
        wf.set_layer(p, i, machine="shapeoko-3-xxl", thickness=6)
    wf.set_settings(p, mill=dict(cut_tool="flat-6mm-2f", rpm=18000, feed=950, plunge=240, stepdown=2))
    p = wf.load(p.folder)
    assert p.mill.rpm == 18000
    wf.build(p)
    files = list(p.out.rglob("*.nc"))
    assert files and any("sheets" in f.parts for f in files)
    for nc in files:
        text = nc.read_text()
        assert "18000 rpm" in text and "D=6 mm" in text and "F950" in text and "F240" in text
        assert "18000" in (nc.parent / "SETUP.md").read_text()
    wf.set_settings(p, mill={"rpm": ""})
    assert wf.load(p.folder).mill.rpm is None


def test_direction_setting_reaches_the_mill_jobs(project, monkeypatch):
    p = project
    wf.suggest(p, "layers", count=3)
    wf.set_settings(p, mill={"direction": "climb"})
    assert wf.load(p.folder).mill.direction == "climb"
    with pytest.raises(wf.WorkflowError, match="direction"):
        wf.set_settings(p, mill={"direction": "up"})
    seen = []
    real = Stack.layer_job
    monkeypatch.setattr(Stack, "layer_job", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    assert wf.simulate(p)["report"]["errors"] == 0
    ops = [op for job, _ in seen for op in job.operations]
    assert {type(op).__name__ for op in ops} == {"Pocket", "Profile"} and {op.direction for op in ops} == {"climb"}


def test_air_frame_setting_reaches_the_mill_files(project):
    p = project
    wf.suggest(p, "layers", count=3)
    wf.set_settings(p, mill={"air_frame": True})
    assert wf.load(p.folder).mill.air_frame is True
    r = wf.simulate(p)["report"]
    assert r["errors"] == 0, r
    files = [p.folder / f for row in r["layers"] for f in row["files"] if f.endswith(".nc")]
    assert files and all("AIR FRAME" in f.read_text() for f in files)
