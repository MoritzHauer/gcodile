"""Plates: objects on one board, one operation per colour. Proved through the G-code and the simulation."""
import json

import numpy as np
import pytest
from shapely.geometry import Point
from test_app import call, server  # noqa: F401 (the fixture)

from gcodile import gcode, motifs, plate, plate_layers, plate_service, settings, sim
from gcodile import workflow as wf
from gcodile.__main__ import main
from gcodile.config import load_machine, load_tools

TOOL = "flat-4mm-2f"


def sample(tmp_path):
    """200 x 120 multiplex 8 (measured 8.2): outline, a star 4 deep, letters 2 deep, a hexagon groove, a hole."""
    p = plate.create(tmp_path / "sign", width=200, length=120, thickness=8)
    plate_service.set_plate(p, measured=8.2)
    plate.add_object(p, "shared/star", x=50, y=60, scale=1.2, colour="C02")
    plate.add_object(p, "text:HI", x=135, y=80, size=30, colour="C03")
    plate.add_object(p, "shape:hexagon", x=135, y=35, width=30, colour="C04")
    plate.add_object(p, "shape:circle", x=25, y=25, width=8, colour="C01")
    return p


def heights(p):
    """The simulated surface after the plate's one file, and a lookup by stock coordinates."""
    j = plate.job(p)
    [nc] = sorted(p.out.glob("*.nc"))
    h, extent = sim.simulate(gcode.parse(nc.read_text()), j.stock, load_tools(load_machine(p.machine).mill.tools)[TOOL],
                             res=0.25)
    at = lambda x, y: h[round((y - extent[2]) / 0.25), round((x - extent[0]) / 0.25)]
    return h, extent, at


def test_plate_mills_each_colour_as_its_operation(tmp_path):
    p = sample(tmp_path)
    rep = plate_service.build(p)
    assert rep["errors"] == 0 and rep["warnings"] == 0, rep["findings"]
    h, extent, at = heights(p)
    through = -8.2 - 0.8
    assert at(50, 60) == pytest.approx(-4, abs=0.05)              # the star: pocket 4 mm
    assert at(25, 25) <= through + 0.05                           # the hole goes through
    assert at(8, 60) <= through + 0.05 and at(100, 8) <= through + 0.05   # the kerf around the outline goes through
    assert at(3, 60) == 0                                         # the offcut outside it stays
    assert at(100, 60) == 0                                       # the plate's face is left alone
    # the letters: 2 mm, nothing deeper
    x0, x1 = 135 - 30, 135 + 30
    ys, xs = np.mgrid[0:h.shape[0], 0:h.shape[1]]
    xs, ys = extent[0] + xs * 0.25, extent[2] + ys * 0.25
    box = (xs > x0) & (xs < x1) & (ys > 66) & (ys < 94)
    assert h[box].min() == pytest.approx(-2, abs=0.05)
    # the groove follows the hexagon's outline, 1 mm deep
    ring = plate.object_geom(p, p.object("hexagon")).exterior
    on = [at(*ring.interpolate(t, normalized=True).coords[0]) for t in np.linspace(0, 1, 24, endpoint=False)]
    assert all(v == pytest.approx(-1, abs=0.05) for v in on), on
    # the outline keeps tabs: a ring around the part where the board stays above the cut
    ys_, xs_ = (ys > 8) & (ys < 112), (xs > 8) & (xs < 192)
    band = ~(((xs > 11) & (xs < 189)) & ((ys > 11) & (ys < 109))) & xs_ & ys_
    tabs = band & (h > through + 1) & (h < -1)
    assert tabs.sum() > 50
    # order: letters (2 mm) before the star (4 mm), the outline last
    labels = [op.label for op in plate.job(p).operations]
    assert labels.index("letters: pocket") < labels.index("deep: pocket") < labels.index("outline")
    assert labels[-1] == "outline"


def test_direction_setting_reaches_the_walls_that_stay(tmp_path):
    p = sample(tmp_path)
    ways = lambda: {op.label.split(":")[-1].strip(): getattr(op, "direction", None) for op in plate.job(p).operations}
    before = ways()
    assert set(before.values()) == {"conventional"}
    plate_service.set_plate(p, direction="climb")
    after = ways()
    grooves = {k for k in after if "groove" in k}
    assert grooves and {k for k, v in after.items() if v == "conventional"} == grooves  # both walls of a groove stay
    assert plate.load(p.folder).mill.direction == "climb"
    with pytest.raises(wf.WorkflowError, match="direction"):
        plate_service.set_plate(p, direction="up")


def test_setup_sheet_names_machine_stock_and_tool(tmp_path):
    p = sample(tmp_path)
    plate_service.build(p)
    text = (p.out / "SETUP.md").read_text()
    assert "Shapeoko 3 XXL" in text and "200 x 120" in text.replace("×", "x") and TOOL in text
    assert "8.2" in text and "job.py" not in text


def test_too_fine_letters_get_a_scale_fix(tmp_path):
    p = plate.create(tmp_path / "tag", width=120, length=60, thickness=8)
    plate.add_object(p, "text:tiny", size=5)
    found, fixes = plate_service.check(p)
    assert any("narrower than the 4 mm cutter" in f.text for f in found)
    fix, stroke = fixes
    assert fix["op"] == "set_object" and fix["args"]["scale"] > 1 and "mm letters" in fix["text"]
    assert stroke["args"] == {"id": "tiny", "font": "stroke"}
    plate.set_object(p, **fix["args"])
    found, fixes = plate_service.check(p)
    assert not any("narrower" in f.text for f in found) and not fixes


SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="40mm" viewBox="0 0 60 40">
<rect width="60" height="40" fill="#000000"/>
<circle cx="18" cy="20" r="12" fill="#ff0000"/><circle cx="18" cy="20" r="5" fill="#ffffff"/>
<rect x="38" y="8" width="14" height="24" fill="#0000ff"/></svg>"""


def test_svg_colours_become_plate_colours(tmp_path):
    """One imported SVG: black pocketed 1 mm, its red ring 3 mm, its blue box cut through as a hole."""
    p = plate.create(tmp_path / "logo", width=120, length=80, thickness=8)
    plate_service.set_plate(p, measured=8)
    plate.set_colour(p, "C02", depth=1)
    r = plate.import_svg(p, "My Logo.svg", SVG, x=60, y=40, colour="C02")
    o = p.object(r["id"])
    assert o.source == "file:objects/my-logo.svg" and (p.folder / "objects/my-logo.svg").read_text() == SVG
    assert o.colour == "C02" and set(o.parts) == {"#ff0000", "#0000ff"}
    red, blue = p.colour(o.parts["#ff0000"]), p.colour(o.parts["#0000ff"])
    assert red.op == blue.op == "off" and red.rgb == "#ff0000"   # new colours do nothing until they get an operation
    plate.set_colour(p, red.id, op="mill-pocket", depth=3)
    plate.set_object(p, o.id, **{"part:#0000ff": "C01"})        # the blue box goes to the cut colour: a hole
    with pytest.raises(wf.WorkflowError, match="used by"):
        plate.remove_colour(p, red.id)
    with pytest.raises(wf.WorkflowError, match="no colour #00ff00"):
        plate.set_object(p, o.id, **{"part:#00ff00": "C01"})
    rep = plate_service.build(p)
    assert rep["errors"] == 0, rep["findings"]
    [nc] = sorted(p.out.glob("*.nc"))
    h, extent = sim.simulate(gcode.parse(nc.read_text()), plate.job(p).stock,
                             load_tools(load_machine(p.machine).mill.tools)[TOOL], res=0.25)
    at = lambda x, y: h[round((y - extent[2]) / 0.25), round((x - extent[0]) / 0.25)]
    # the SVG is 60 x 40 around (60, 40): its left edge at x 30, the red ring around (48, 40)
    assert at(36, 25) == pytest.approx(-1, abs=0.05)      # black
    assert at(48, 31) == pytest.approx(-3, abs=0.05)      # red ring
    assert at(48, 40) == 0                                 # its white middle: white covers, the board stays
    assert at(70, 40) <= -8.8 + 0.05                       # blue (x 68..82): a hole, its kerf goes through
    v = plate_service.view(p)
    [ov] = [q for q in v["objects"] if q["id"] == o.id]
    assert {c["rgb"]: c["colour"] for c in ov["svg_colours"]} == {"#000000": "C02", "#ff0000": red.id, "#0000ff": "C01"}
    assert {q["colour"] for q in ov["pieces"]} == {"C02", red.id, "C01"}
    plate.remove_object(p, o.id)
    assert not (p.folder / "objects/my-logo.svg").exists()


def test_stroke_letters_are_traced_with_the_cutter_centre(tmp_path):
    """Single-stroke letters: the cutter follows the strokes, 1 mm deep (a new op, Trace, proved in the sim)."""
    p = plate.create(tmp_path / "name", width=160, length=60, thickness=8)
    plate_service.set_plate(p, measured=8)
    plate.add_object(p, "text:LIA", x=80, y=30, size=25, font="stroke", colour="C04")
    rep = plate_service.build(p)
    assert rep["errors"] == 0, rep["findings"]
    assert any(op.label == "line: strokes" for op in plate.job(p).operations)
    [nc] = sorted(p.out.glob("*.nc"))
    h, extent = sim.simulate(gcode.parse(nc.read_text()), plate.job(p).stock,
                             load_tools(load_machine(p.machine).mill.tools)[TOOL], res=0.25)
    at = lambda x, y: h[round((y - extent[2]) / 0.25), round((x - extent[0]) / 0.25)]
    lines = plate.object_parts(p, p.object("lia"))["C04"]
    on = [at(*ln.interpolate(t, normalized=True).coords[0]) for ln in lines.geoms for t in (0.25, 0.5, 0.75)]
    assert all(v == pytest.approx(-1, abs=0.05) for v in on), on
    x0, y0, x1, y1 = lines.bounds
    assert at((x0 + x1) / 2, y1 + 4) == 0 and at(x1 + 4, (y0 + y1) / 2) == 0   # nothing beyond the 2 mm half width
    assert "font stroke" in plate_service.summary(p)
    milled = [f["text"] for row in rep["layers"] for f in row["findings"]]
    assert not any("cut away that the design keeps" in t for t in milled), milled  # the milled result knows Trace
    # the stroke font makes no area: it cannot be a hole or the outline
    plate.set_object(p, "lia", colour="C05")
    assert any(f.level == "ERROR" and "single-stroke" in f.text for f in plate_service.check(p)[0])


def test_stencil_letters_keep_their_counters():
    """Stencil bridges hold the middle of an O when letters are cut through; the sans O loses it."""
    sans, stencil = motifs.text("O", 30, "sans"), motifs.text("O", 30, "stencil")
    assert len(sans.interiors) == 1                        # one ring with a hole: the middle falls out
    assert len(getattr(stencil, "geoms", [stencil])) >= 2   # pieces with bridges between them


def test_icon_sets_are_read_only_libraries_with_credits(tmp_path):
    entries = {m["id"]: m for m in plate.library(plate.create(tmp_path / "i"))["motifs"]}
    assert entries["phosphor/cat"]["licence"] == "MIT" and entries["game-icons/owl"]["licence"] == "CC BY 3.0"
    assert entries["phosphor/cat"]["d"] and isinstance(entries["phosphor/cat"]["fits"], bool)
    with pytest.raises(motifs.MotifError, match="not 'phosphor'"):
        motifs.add("phosphor", "mine", SVG)
    p = plate.create(tmp_path / "badge", width=120, length=80, thickness=8)
    plate.add_object(p, "game-icons/mushroom", x=40, y=40, colour="C02")
    plate.add_object(p, "phosphor/star", x=85, y=40, colour="C02")
    assert plate.credits(p) == ["Icons from game-icons.net by Lorc, CC BY 3.0 "
                                "(https://creativecommons.org/licenses/by/3.0/)"]
    plate_service.build(p)
    assert "game-icons.net by Lorc" in (p.out / "SETUP.md").read_text()


def test_through_depth_follows_the_measured_board(tmp_path):
    p = plate.create(tmp_path / "t", width=100, length=60, thickness=8)
    assert p.through == pytest.approx(8.8)
    assert any("not measured" in f.text for f in plate_service.check(p)[0])
    plate_service.set_plate(p, measured=7.9)
    assert p.through == pytest.approx(8.7)
    plate_service.set_plate(p, overcut=3)
    assert any(f.level == "ERROR" and "spoilboard" in f.text for f in plate_service.check(p)[0])


def test_refusals(tmp_path):
    p = plate.create(tmp_path / "r", width=100, length=60)
    with pytest.raises(wf.WorkflowError, match="laser"):
        plate_service.set_plate(p, machine="omtech-max1060")
    with pytest.raises(wf.WorkflowError, match="used by"):
        plate.remove_colour(p, "C01")
    with pytest.raises(wf.WorkflowError, match="no operation"):
        plate.set_colour(p, "C02", op="burn")
    with pytest.raises(wf.WorkflowError, match="not a plate"):
        plate.load(tmp_path)
    with pytest.raises(wf.WorkflowError, match="plate"):
        wf.load(p.folder)  # the image workflow does not open a plate


def laser_sample(tmp_path, **plate_args):
    """200 x 120 with the default outline, letters pocketed 2 deep, a disc burnt as a fill, a ring burnt as a line."""
    p = plate.create(tmp_path / "both", width=200, length=120, thickness=8)
    plate_service.set_plate(p, measured=8.0, **plate_args)
    fill = plate.add_colour(p, rgb="#5d4037", op="laser-fill", name="burn")["id"]
    line = plate.add_colour(p, rgb="#3e2723", op="laser-line", name="burnline")["id"]
    plate.add_object(p, "text:HI", x=140, y=70, size=25, colour="C03")
    plate.add_object(p, "shape:circle", x=60, y=60, width=30, colour=fill)
    plate.add_object(p, "shape:hexagon", x=60, y=60, width=50, colour=line)
    return p, fill, line


def svg_marks(path, colour):
    """The centres of the crosshairs in one colour of a hand-off SVG, read back like any other file."""
    from gcodile.formats.svg import read_svg
    arms = [s.points for s, _, c in read_svg(path).lines if c == colour and len(s.points) == 2]
    return sorted((round(float(a[:, 0].mean()), 1), round(float(a[:, 1].mean()), 1)) for a in arms[::2])


def test_laser_handoff_mill_first_marks_line_up(tmp_path):
    p, fill, _line = laser_sample(tmp_path)
    rep = plate_service.build(p)
    assert rep["errors"] == 0 and rep["warnings"] == 0, rep["findings"]
    res = plate.resolve(p)
    assert len(res.marks) == 2
    (ax, ay), (bx, by) = res.marks
    assert abs(ax - bx) > 150 and abs(ay - by) > 90    # towards opposite corners
    # the mill cuts the marks shallow, in the waste: the simulation finds them at their depth, clear of the plate
    _h, _extent, at = heights(p)
    for x, y in res.marks:
        assert at(x, y) == pytest.approx(-plate.MARK_DEPTH, abs=0.05)
        assert not res.part.buffer(4).contains(plate.Point(x, y))
    assert at(60, 60) == 0                             # the burn is not milled
    # the hand-off SVG: the same marks on tool layer T1 for Print and Cut, the burns on their layers
    svg = p.out / "both_laser.svg"
    assert svg_marks(svg, plate.PALETTE["T1"]) == sorted(res.marks)
    text = svg.read_text()
    assert 'id="layer-00" data-mode="fill"' in text and 'id="layer-01" data-mode="line"' in text
    assert 'id="layer-T2"' in text and plate.PALETTE["09"] not in text
    assert (p.out / "both_laser_burn.png").exists()
    [laser] = [r for r in rep["layers"] if r["kind"] == "laser"]
    assert 700 < laser["engrave_area"] < 800           # the disc, 30 mm: 707 mm², and the ring's line
    sheet = (p.out / "SETUP.md").read_text()
    assert "| 00 | #000000 | Fill | " + fill in sheet and "Print and Cut" in sheet
    assert sheet.index("Shapeoko") < sheet.index("## Laser")
    [mill, las] = plate_service.steps(p)
    assert mill["kind"] == "mill" and las["kind"] == "laser"
    assert any("alignment marks" in s for s in mill["steps"])
    v = plate_service.view(p)                                  # what the workbench draws
    assert v["laser"]["both"] and [(m["x"], m["y"]) for m in v["result"]["marks"]] == res.marks
    assert {c["layer_used"] for c in v["colours"] if c["mode"]} == {"00", "01"}


def test_laser_first_needs_a_squared_board_and_zeroes_the_mill_on_mark_a(tmp_path):
    p, *_ = laser_sample(tmp_path, order="laser-first")
    found, _ = plate_service.check(p)
    assert any(f.level == "ERROR" and "squared edge" in f.text for f in found)
    plate_service.set_plate(p, squared=True)
    rep = plate_service.build(p)
    assert rep["errors"] == 0, rep["findings"]
    res = plate.resolve(p)
    (ax, ay), _ = res.marks
    # the laser burns the marks (layer 09), the mill does not cut them and zeroes on A
    assert svg_marks(p.out / "both_laser.svg", plate.PALETTE["09"]) == sorted(res.marks)
    assert "alignment marks" not in (p.out / "both.nc").read_text()
    sheet = (p.out / "SETUP.md").read_text()
    assert f"G10 L20 P1 X{ax:g} Y{ay:g}" in sheet and "X0 Y0 = front-left corner" not in sheet
    assert sheet.index("## Laser") < sheet.index("**Shapeoko")
    assert [s["kind"] for s in plate_service.steps(p)] == ["laser", "mill"]


def test_laser_layer_checks_and_refusals(tmp_path):
    p, fill, line = laser_sample(tmp_path)
    plate.set_colour(p, line, layer="00")              # a Line colour on the Fill layer
    assert any(f.level == "ERROR" and "one layer does one thing" in f.text for f in plate_service.check(p)[0])
    plate.set_colour(p, line, layer="")
    assert not [f for f in plate_service.check(p)[0] if f.level == "ERROR"]
    for bad in ("T1", "09", "42"):
        with pytest.raises(wf.WorkflowError, match="layer"):
            plate.set_colour(p, fill, layer=bad)
    with pytest.raises(wf.WorkflowError):
        plate_service.set_plate(p, order="sideways")
    # no room for the marks in a thin waste: an ERROR, and a fix that turns them off
    plate.set_object(p, "outline", width=196, height=116)
    found, fixes = plate_service.check(p)
    assert any(f.level == "ERROR" and "alignment marks" in f.text for f in found)
    [fx] = [fx for fx in fixes if fx["op"] == "plate"]
    plate_service.set_plate(p, **fx["args"])
    found, _ = plate_service.check(p)
    assert not [f for f in found if f.level == "ERROR"]
    assert any("no alignment marks and no squared edge" in f.text for f in found)


def test_laser_only_plate_hands_off_without_g_code(tmp_path):
    p = plate.create(tmp_path / "tag", width=120, length=60, outline=False)
    cut = plate.add_colour(p, rgb="#222222", op="laser-cut", name="cut")["id"]
    fill = plate.add_colour(p, rgb="#5d4037", op="laser-fill", name="burn")["id"]
    plate.add_object(p, "shape:rect", x=60, y=30, width=100, height=40, radius=5, colour=cut)
    plate.add_object(p, "text:TAG", x=60, y=30, size=15, colour=fill)
    rep = plate_service.build(p)
    assert rep["errors"] == 0, rep["findings"]
    assert not list(p.out.glob("*.nc"))
    assert [r["kind"] for r in rep["layers"]] == ["laser"]
    text = (p.out / "tag_laser.svg").read_text()
    assert 'id="layer-02" data-mode="cut"' in text
    assert "## Laser: " in (p.out / "SETUP.md").read_text()
    assert [s["kind"] for s in plate_service.steps(p)] == ["laser"]


def test_local_settings_are_laid_over_and_a_raise_warns(tmp_path, monkeypatch):
    monkeypatch.setenv("GCODILE_SETTINGS", str(tmp_path / "settings"))
    base = load_tools("mill")[TOOL].presets["wood"].feed
    settings.change("tool", f"{TOOL}@mill", "presets.wood.feed", base + 200)
    assert load_tools("mill")[TOOL].presets["wood"].feed == base + 200
    assert (tmp_path / "settings/.gitignore").read_text() == "*\n"
    [f] = [f for f in settings.findings("shapeoko-3-xxl", [TOOL]) if "presets.wood.feed" in f.text]
    assert f.level == "WARNING" and "above the shipped library" in f.text
    p = sample(tmp_path)
    assert any("presets.wood.feed" in f.text and f.level == "WARNING" for f in plate_service.check(p)[0])

    settings.change("machine", "shapeoko-3-xxl", "mill.max_spoilboard_cut", 0.5)
    assert load_machine("shapeoko-3-xxl").mill.max_spoilboard_cut == 0.5
    assert any("spoilboard" in f.text and f.level == "ERROR" for f in plate_service.check(p)[0])

    # back to the shipped values: the files go away
    settings.change("tool", f"{TOOL}@mill", "presets.wood.feed", reset=True)
    settings.change("machine", "shapeoko-3-xxl", "mill.max_spoilboard_cut", reset=True)
    assert load_tools("mill")[TOOL].presets["wood"].feed == base
    assert not list((tmp_path / "settings").rglob("*.toml"))
    with pytest.raises(settings.SettingsError):
        settings.change("machine", "shapeoko-3-xxl", "kind", "laser")
    with pytest.raises(settings.SettingsError):
        settings.change("machine", "shapeoko-3-xxl", "mill.max_feed", "fast")


def test_settings_overview_flags_and_lightburn_layers():
    o = settings.overview()
    shapeoko = next(m for m in o["machines"] if m["id"] == "shapeoko-3-xxl")
    assert any(f.get("flag") == "ESTIMATE" for f in shapeoko["fields"])
    laser = next(m for m in o["machines"] if m["id"] == "omtech-max1060")
    assert [h["layer"] for h in laser["handoff"]] == ["Cut", "Engrave"]
    assert any(t["id"] == TOOL for t in o["tools"]["mill"])


def test_api_plate_and_settings(server, monkeypatch):  # noqa: F811
    url, root = server
    monkeypatch.setenv("GCODILE_SETTINGS", str(root / "private/settings"))
    status, r = call(url, "/api/new", {"folder": "projects/sign", "width": 220, "kind": "plate", "length": 100})
    assert status == 200 and r["view"]["kind"] == "plate" and r["view"]["stock"]["length"] == 100
    status, r = call(url, "/api/run", {"project": "projects/sign", "op": "add_object",
                                       "args": {"source": "shared/heart", "x": 60, "y": 50, "colour": "C02"}})
    assert status == 200 and r["result"]["id"] == "heart" and r["view"]["objects"][-1]["d"]
    status, r = call(url, "/api/run", {"project": "projects/sign", "op": "colour", "args": {"id": "C02", "depth": 3}})
    assert r["view"]["colours"][1]["computed"] == 3
    status, r = call(url, "/api/run", {"project": "projects/sign", "op": "trace", "args": {}})
    assert status == 400 and "unknown operation" in r["error"]
    assert json.loads((root / "projects/sign/project.json").read_text())["kind"] == "plate"
    assert {"folder": "projects/sign", "name": "sign", "private": False, "kind": "plate"} in \
        call(url, "/api/projects")[1]["projects"]
    assert wf.projects(root) == []  # the image workflow does not list plates

    status, o = call(url, "/api/settings")
    assert status == 200 and o["folder"] == str(root / "private/settings")
    status, o = call(url, "/api/settings", {"scope": "tool", "name": f"{TOOL}@mill", "key": "presets.wood.plunge",
                                            "value": 150})
    assert status == 200
    [f] = [f for t in o["tools"]["mill"] if t["id"] == TOOL for f in t["fields"] if f["key"] == "presets.wood.plunge"]
    assert f["local"] and f["value"] == 150 and not f.get("raised")
    status, o = call(url, "/api/settings", {"scope": "tool", "name": "nope@mill", "key": "x", "value": 1})
    assert status == 400


def test_cli_plate(tmp_path, capsys):
    folder = tmp_path / "tag"
    assert main(["plate", "new", str(folder), "--width", "120", "--length", "60"]) == 0
    assert main(["plate", "set", str(folder), "measured=8.1"]) == 0
    assert main(["plate", "place", str(folder), "text:MAX", "size=22"]) == 0
    assert main(["plate", "colour", str(folder), "C06", "output=no"]) == 0
    assert plate.load(folder).colour("C06").output is False
    assert main(["plate", "colour", str(folder), "C02", "op=burn"]) == 2
    svg = tmp_path / "logo.svg"
    svg.write_text(SVG)
    assert main(["plate", "import", str(folder), str(svg), "x=60", "y=30", "scale=0.5"]) == 0
    assert main(["plate", "object", str(folder), "logo", "part:#0000ff=C04"]) == 0
    assert plate.load(folder).object("logo").parts["#0000ff"] == "C04"
    assert main(["build", str(folder)]) == 0
    assert (folder / "out/tag.nc").exists() and (folder / "out/SETUP.md").exists()
    assert "Setup sheet" in capsys.readouterr().out


def wheel_toy(tmp_path):
    """A frame 200 x 150: back 8, front 8 (the back's outline), a 70 mm wheel 4 thick beside the front, on an axle."""
    p = plate.create(tmp_path / "toy", width=200, length=150, thickness=8)
    plate_service.set_plate(p, mode="layers")
    assert plate_layers.add_layer(p, name="front")["id"] == "L2"
    plate_layers.add_layer(p, name="wheel", thickness=4, beside=True)
    plate.add_object(p, "shape:circle", x=100, y=75, width=70, colour="C01", layer="L3")
    plate_layers.set_layer(p, "L3", motion="rotary")
    for ly in ("L1", "L2", "L3"):
        plate_layers.set_layer(p, ly, measured=p.layers[0].thickness if ly != "L3" else 4)
    return plate.load(p.folder)


def test_layered_plate_turns_a_wheel(tmp_path):
    p = wheel_toy(tmp_path)
    assert p.layers[2].motion == {"kind": "rotary", "x": 100.0, "y": 75.0, "axle": 8.0, "seat": "L1"}
    assert [[ly.id for ly in pl] for pl in plate_layers.planes(p)] == [["L1"], ["L2", "L3"]]
    rep = plate_service.build(p)
    assert rep["mode"] == "layers" and rep["errors"] == 0 and rep["warnings"] == 0, rep["findings"]
    assert any("axle for wheel" in f["text"] for f in rep["findings"])
    m = plate_layers.make(p)
    [[back], [front, wheel]] = m.planes
    tool = load_tools(load_machine(p.machine).mill.tools)[TOOL]
    for number, ly, solid, cut in [(1, back, (100, 100), (100, 75)),     # the axle is glued into a hole in the back
                                   (2, front, (60, 75), (65.5, 75)),  # cut-out r 35 + 1.5, cutter inside it
                                   (3, wheel, (100, 95), (102, 75))]:    # the wheel turns on the axle (hole 8.4)
        job, _ = m.stack.layer_job(ly, number)
        [nc] = (p.out / f"0{number}-{ly.name}").glob("*.nc")
        h, (x0, _x1, y0, _y1) = sim.simulate(gcode.parse(nc.read_text()), job.stock, tool, res=0.25)
        at = lambda xy, h=h, x0=x0, y0=y0, ly=ly: h[(lambda q: (round((q.y - y0) / 0.25), round((q.x - x0) / 0.25)))(
            m.stack.to_stock(ly, Point(*xy)))]
        assert at(solid) == 0 and at(cut) <= -ly.thickness, (ly.name, at(solid), at(cut))
    steps = plate_service.steps(p)
    assert [s["title"] for s in steps][-1].startswith("Assembly")
    assert any("dowel 8 mm" in line for s in steps for line in s["steps"])
    assert "Assemble back to front" in (p.out / "STACK.md").read_text()
    v = plate_service.view(p)
    assert v["result"] is None and [ly["id"] for ly in v["layered"]["layers"]] == ["L1", "L2", "L3"]
    assert [ly["motion"] for ly in v["layered"]["stack"]] == ["", "", "Rotary"] or v["layered"]["stack"][-1]["frames"]


def test_layered_plate_slides_on_a_pin_track(tmp_path):
    p = plate.create(tmp_path / "boat", width=200, length=140, thickness=8)
    plate_service.set_plate(p, mode="layers")
    plate_layers.add_layer(p, name="boat")
    plate.add_object(p, "shape:rect", x=60, y=70, width=50, height=30, colour="C01", layer="L2")
    plate_layers.set_layer(p, "L2", motion="pintrack")
    mo = plate.load(p.folder).layers[1].motion
    assert mo["kind"] == "pintrack" and mo["seat"] == "L1" and mo["depth"] == 3.0
    [a, b] = mo["path"]
    assert 35 < a[0] < b[0] and 55 < a[1] < 85 and mo["spacing"] < 50  # both pins inside the 50 x 30 boat
    m = plate_layers.make(plate.load(p.folder))
    assert m.stack and not [f for f in m.findings + m.derived if f.level == "ERROR"]
    assert m.planes[0][0].pockets, "the track is a groove in the back"
    plate_layers.set_layer(p, "L2", motion="linear", dx=30)
    assert plate.load(p.folder).layers[1].motion == {"kind": "linear", "dx": 30.0, "dy": 0.0}


def test_layered_refusals(tmp_path):
    p = wheel_toy(tmp_path)
    with pytest.raises(wf.WorkflowError, match="objects"):
        plate_layers.remove_layer(p, "L3")
    with pytest.raises(wf.WorkflowError, match="layer"):
        plate_service.set_plate(p, mode="plate")  # objects on two layers
    with pytest.raises(wf.WorkflowError, match="no layer"):
        plate.add_object(p, "shape:circle", x=10, y=10, width=5, layer="L9")
    with pytest.raises(wf.WorkflowError, match="seat"):
        plate_layers.set_layer(p, "L3", seat="L9")
    with pytest.raises(wf.WorkflowError, match="motion first"):
        plate_layers.set_layer(p, "L2", axle=6)
    plate.add_object(p, "shape:circle", x=40, y=40, width=10, colour="C04", layer="L2")  # a groove colour
    plate.set_colour(p, "C05", op="laser-cut")
    plate.add_object(p, "shape:circle", x=160, y=40, width=10, colour="C05", layer="L1")
    texts = [str(f) for f in plate_layers.check(plate.load(p.folder))[0] if f.level == "ERROR"]
    assert any("front" in t and "grooves" in t for t in texts) and any("back" in t and "laser colours" in t
                                                                       for t in texts), texts


def test_plate_refuses_a_layered_plate_and_names_the_service(tmp_path):
    """S10: `plate` works on one plate; a layered piece goes through `plate_service`."""
    p = wheel_toy(tmp_path)
    for fn in (plate.check, plate.build, plate.steps, plate.view, plate.summary, plate.simulate, plate.export):
        with pytest.raises(wf.WorkflowError, match="plate_service"):
            fn(p)


def test_the_mode_is_set_through_the_service(tmp_path):
    p = sample(tmp_path)
    with pytest.raises(wf.WorkflowError, match="plate_service"):
        plate.set_plate(p, mode="layers")
    assert p.mode == "plate"


@pytest.mark.parametrize("set_plate", [plate.set_plate, plate_service.set_plate], ids=["plate", "plate_service"])
def test_layers_is_no_plate_setting(tmp_path, set_plate):
    """No setting name collides with the mode dispatch: `layers=` is an unknown setting, not a TypeError."""
    p = sample(tmp_path)
    with pytest.raises(wf.WorkflowError, match="no plate setting 'layers'"):
        set_plate(p, layers="yes")


def test_cli_plate_layers(tmp_path, capsys):
    folder = tmp_path / "toy"
    assert main(["plate", "new", str(folder), "--width", "160", "--length", "100"]) == 0
    assert main(["plate", "layer-add", str(folder), "name=front", "thickness=4"]) == 0
    p = plate.load(folder)
    assert p.mode == "layers" and [(ly.id, ly.thickness) for ly in p.layers] == [("L1", 8), ("L2", 4)]
    assert main(["plate", "place", str(folder), "shape:circle", "x=80", "y=50", "width=40", "layer=L2"]) == 0
    assert main(["plate", "layer", str(folder), "L2", "axle=6", "motion=rotary"]) == 0
    assert plate.load(folder).layers[1].motion["axle"] == 6
    assert main(["plate", "layer", str(folder), "L2", "wobble=1"]) == 2
    assert main(["plate", "layer-add", str(folder), "name=spare"]) == 0
    assert main(["plate", "layer-remove", str(folder), "L3"]) == 0
    assert "L2 front: plane 2" in capsys.readouterr().out or "L2 front" in plate_layers.summary(plate.load(folder))[1]


def test_plate_rpm_and_speeds_persist_and_reach_every_operation(tmp_path):
    p = plate.create(tmp_path / "speeds", width=65, length=55, thickness=6)
    path = p.folder / plate.STATE
    legacy = json.loads(path.read_text())
    legacy["mill"].pop("rpm")
    path.write_text(json.dumps(legacy))
    p = plate.load(p.folder)
    assert p.mill.rpm is None
    plate_service.set_plate(p, cut_tool="flat-6mm-2f", rpm=18000, feed=950, plunge=240, stepdown=2)
    plate.add_object(p, "shape:circle", x=25, y=25, width=18, colour="C02")
    plate.add_object(p, "shape:hexagon", x=45, y=30, width=12, colour="C04")
    p = plate.load(p.folder)
    assert p.mill.rpm == 18000
    j = plate.job(p)
    assert all(op.rpm == 18000 and op.tool == "flat-6mm-2f" for op in j.operations)
    plate_service.build(p)
    for nc in p.out.glob("*.nc"):
        text = nc.read_text()
        assert "18000 rpm" in text and "F950" in text and "F240" in text and "D=6 mm" in text
        assert "Z-1.7" in text                     # 6.8 / 4 passes
    assert "18000" in (p.out / "SETUP.md").read_text()
    plate_service.set_plate(p, rpm="")
    assert plate.load(p.folder).mill.rpm is None
    assert all(op.generate(plate.job(p)).rpm == load_tools("mill")["flat-6mm-2f"].preset("wood").rpm
               for op in plate.job(p).operations)


def test_air_frame_setting_reaches_the_plate_file(tmp_path):
    p = sample(tmp_path)
    assert plate.job(p).air_frame is False
    plate_service.set_plate(p, air_frame=True)
    p = plate.load(p.folder)
    assert p.mill.air_frame and plate.job(p).air_frame
    rep = plate_service.build(p)
    assert rep["errors"] == 0, rep["findings"]
    [nc] = sorted(p.out.glob("*.nc"))
    assert "AIR FRAME" in nc.read_text() and "G4 P3" in nc.read_text()
    # the plate's objects stay where the user put them: its zero is the stock corner, as before
    assert "front-left stock corner" in nc.read_text()
