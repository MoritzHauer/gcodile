"""`gcodile package`: job.json (as the Inkscape extension writes it) -> checked router file.

Depths and through cuts are proven through the simulation of the written file. The extension's own Python
runs against fixture drawings with the system's inkex (skipped where Inkscape's inkex is missing).
"""
import contextlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from shapely import affinity
from shapely.geometry import Polygon

from gcodile import gcode, sim
from gcodile.config import Stock, load_machine, load_tools, machine_ids, tools_data
from gcodile.job import build
from gcodile.model import load_schema
from gcodile.package import main, package, to_job
from gcodile.shapes import heart

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures" / "inkscape"
TOOLS = load_tools("mill")


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def circle(cx, cy, r, n=64):
    return [[cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)] for i in range(n)]


def job(ops, w=200, h=120, t=8, tabs=True, cutter="flat-4mm-2f", name="test"):
    return {"format": "gcodile-job", "version": 1, "units": "mm", "name": name,
            "stock": {"width": w, "height": h, "thickness": t}, "cutter": cutter,
            "machine": "shapeoko-3-xxl", "options": {"tabs": tabs, "air_frame": False}, "operations": ops}


def op(kind, outer=None, holes=(), depth=None, label="shape", lines=None, open_=False):
    d = {"kind": kind, "id": label, "label": label}
    if lines is not None:
        d["lines"] = lines
    else:
        d.update(outer=outer, holes=list(holes), open=open_)
    if depth is not None:
        d["depth"] = depth
    return d


def valid_result(out: dict) -> dict:
    """The result as the engine prints it holds to gcodile/data/schemas/result.schema.json."""
    import jsonschema
    jsonschema.Draft202012Validator(load_schema("result")).validate(json.loads(json.dumps(out)))
    return out


def run(tmp_path, data):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "job.json"
    f.write_text(json.dumps(data))
    return package(f, tmp_path / "out")


def heights(res, data):
    st = data["stock"]
    stock = Stock(st["width"], st["height"], st["thickness"])
    h, ext = sim.simulate(gcode.parse(Path(res.files["nc"]).read_text()), stock, TOOLS[data["cutter"]])
    return h, ext


def z_at(h, ext, x, y, res=0.2):
    return float(h[int((y - ext[2]) / res), int((x - ext[0]) / res)])


SIGN = job([op("cut_out", rect(10, 10, 190, 110), label="Sign outline"),
            op("pocket", rect(30, 30, 170, 90), holes=[circle(100, 60, 15)], depth=3, label="Frame pocket")])


def test_sign_with_tabs_and_island(tmp_path):
    res = run(tmp_path, SIGN)
    assert res.ok, res.errors
    h, ext = heights(res, SIGN)
    assert z_at(h, ext, 50, 60) == pytest.approx(-3, abs=0.05)       # pocket floor
    assert z_at(h, ext, 100, 60) == pytest.approx(0, abs=0.05)       # the island stays
    assert z_at(h, ext, 20, 20) == pytest.approx(0, abs=0.05)        # sign face between pocket and edge
    kerf = h[:, int((10 - 2 - ext[0]) / 0.2)]                       # tool centre line left of the outline
    assert (kerf < -8).sum() > 100                                   # cut through
    assert np.isclose(kerf, -8 + 1.5, atol=0.05).sum() > 10          # holding tabs stay
    assert Path(res.files["setup"]).read_text().count("Shapeoko 3 XXL") >= 1
    assert "8 mm" in Path(res.files["setup"]).read_text()
    assert Path(res.files["preview"]).exists()
    text = Path(res.files["nc"]).read_text()
    assert text.isascii() and "G21" in text


HANGBOARD = job([op("cut_out", rect(10, 10, 290, 140), label="Board"),
                 op("pocket", rect(30, 90, 90, 120), depth=6, label="Left edge"),
                 op("pocket", rect(120, 90, 180, 120), depth=10, label="Middle pocket"),
                 op("pocket", rect(210, 90, 270, 120), depth=15, label="Right pocket"),
                 op("engrave", lines=[[[30, 40], [270, 40]]], depth=1, label="Centre line")],
                w=300, h=150, t=20)


def test_hangboard_three_depths_and_an_engraved_line(tmp_path):
    res = run(tmp_path, HANGBOARD)
    assert res.ok, res.errors
    h, ext = heights(res, HANGBOARD)
    for x, depth in ((60, 6), (150, 10), (240, 15)):
        assert z_at(h, ext, x, 105) == pytest.approx(-depth, abs=0.05)
    assert z_at(h, ext, 150, 40) == pytest.approx(-1, abs=0.05)
    assert z_at(h, ext, 150, 60) == pytest.approx(0, abs=0.05)
    assert z_at(h, ext, 150, 10 - 2) < -20                          # outline cut through


def heart_data():
    shape = heart(width=75.0)
    _, _, w, hh = shape.bounds
    sx, sy = round(w + 24), round(hh + 24)
    shape = affinity.translate(shape, (sx - w) / 2, (sy - hh) / 2)
    return job([op("cut_out", [list(p) for p in shape.exterior.coords[:-1]], label="heart")], w=sx, h=sy, t=8), shape


def test_heart_like_the_heart_project(tmp_path):
    spec = importlib.util.spec_from_file_location("heart", ROOT / "projects/heart/job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    heart_job = mod.job
    data, _ = heart_data()
    ours = run(tmp_path, data)
    assert ours.ok, ours.errors
    ref_job = heart_job()
    assert (data["stock"]["width"], data["stock"]["height"]) == (ref_job.stock.size_x, ref_job.stock.size_y)
    [ref] = build(ref_job, tmp_path / "ref")
    h_ref, _ = sim.simulate(gcode.parse(ref.nc.read_text()), ref_job.stock, ref.tool)
    h, _ = heights(ours, data)
    through, through_ref = (h < -8).sum(), (h_ref < -8).sum()
    assert abs(through - through_ref) < 0.1 * through_ref           # same kerf, give or take the tabs
    assert np.isclose(h, -8 + 1.5, atol=0.05).sum() > 500           # holding tabs stay
    cut = (h < -0.1)
    assert ((h_ref < -0.1) == cut).mean() > 0.98                    # cut in the same places


@pytest.mark.parametrize("data, needle, label", [
    (job([op("pocket", rect(20, 20, 80, 80), depth=3, open_=True, label="Open")]), "open", "Open"),
    (job([op("cut_out", [[20, 20], [80, 80], [80, 20], [20, 80]], label="Bow")]), "crosses itself", "Bow"),
    (job([op("pocket", rect(20, 20, 80, 80), depth=8, label="Deep")]), "as deep as the material", "Deep"),
    (job([op("pocket", rect(20, 20, 80, 80), depth=9, label="Deeper")]), "as deep as the material", "Deeper"),
    (job([op("cut_out", rect(1, 20, 80, 80), label="Edge")]), "Leave at least 2 mm", "Edge"),
    (job([op("pocket", rect(20, 20, 23, 80), depth=2, label="Slot")]), "narrower than the cutter", "Slot"),
    (job([op("pocket", rect(20, 20, 80, 80), holes=[rect(23, 30, 70, 70)], depth=2, label="Gap")]),
     "narrower than the cutter", "Gap"),
    (job([op("cut_out", [[20, 20], [49, 20], [49, 70], [51, 70], [51, 20], [80, 20], [80, 80], [20, 80]],
             label="Notch")]), "narrower than the cutter", "Notch"),
    (job([op("cut_hole", rect(40, 40, 43, 60), label="Tiny")]), "narrower than the cutter", "Tiny"),
    (job([op("cut_out", rect(10, 10, 50, 50), label="A"), op("cut_out", rect(52, 10, 90, 50), label="B")]),
     "Move them further apart", "A"),
    (job([]), "Nothing is set to be machined", ""),
])
def test_refuses_with_a_plain_sentence(tmp_path, data, needle, label):
    j, problems = to_job(data)
    assert j is None
    assert any(needle in p.text and p.label == label for p in problems), problems
    res = run(tmp_path, data)
    assert not res.ok and "nc" not in res.files


def test_refusal_removes_only_the_files_of_an_earlier_run(tmp_path):
    out = tmp_path / "out"   # where run() builds
    data = json.loads(json.dumps(SIGN))
    assert run(tmp_path, data).ok
    made = ["test.nc", "test.png", "test.svg", "test_milled.png", "test_milled.jpg", "SETUP.md"]
    assert all((out / f).exists() for f in made)
    (out / "other.nc").write_text("not ours")
    data["operations"][0]["outer"] = rect(-5, 10, 190, 110)   # off the page: refused before anything is built
    res = run(tmp_path, data)
    assert not res.ok and res.files == {}
    assert not any((out / f).exists() for f in made) and (out / "other.nc").exists()


def test_setup_sheet_is_self_contained(tmp_path):
    data = json.loads(json.dumps(SIGN))
    data["options"]["air_frame"] = True
    res = run(tmp_path, data)
    sheet = Path(res.files["setup"]).read_text()
    assert "Shapeoko 3 XXL" in sheet and "thickness **8 mm**" in sheet and "flat-4mm-2f" in sheet
    assert "`test_milled.png`" in sheet and "Frame pocket" in sheet and "Air frame" in sheet
    assert "spindle turns during the frame if you switched it on" in sheet
    for wrong in ("docs/", "job.py", "3D view", "10 mm above", "spindle off"):
        assert wrong not in sheet, wrong
    assert res.files["milled"].endswith("test_milled.png")


def test_command_prints_machine_readable_result(tmp_path, capsys):
    f = tmp_path / "job.json"
    f.write_text(json.dumps(SIGN))
    assert main(f, tmp_path / "out") == 0
    out = valid_result(json.loads(capsys.readouterr().out))
    assert out["ok"] and out["errors"] == [] and "front-left" in out["zero_point"] and out["minutes"] > 0
    assert set(out["files"]) == {"nc", "milled", "preview", "setup"}
    f.write_text(json.dumps(job([op("pocket", rect(20, 20, 80, 80), depth=8, label="Deep")])))
    assert main(f, tmp_path / "out2") == 1
    out = valid_result(json.loads(capsys.readouterr().out))
    assert not out["ok"] and out["errors"][0]["label"] == "Deep"
    f.write_text("{}")
    assert main(f, tmp_path / "out3") == 1
    valid_result(json.loads(capsys.readouterr().out))   # an unusable job.json: the same shape


def test_make_dialog_tabs_and_menu_names():
    tree = ET.parse(ROOT / "inkscape" / "gcodile_make.inx")
    ns = {"i": "http://www.inkscape.org/namespace/inkscape/extension"}
    assert [p.attrib["gui-text"] for p in tree.findall(".//i:page", ns)] == [
        "Board and cutter", "Holding", "Output", "Help"]
    for inx in sorted((ROOT / "inkscape").glob("*.inx")):   # Inkscape adds "…" to an entry with a dialog itself
        assert not ET.parse(inx).find("i:name", ns).text.endswith(("…", "...")), inx.name


def test_dropdowns_follow_the_libraries():
    inx = (ROOT / "inkscape" / "gcodile_make.inx").read_text()
    cutters = dict(re.findall(r'<option value="(flat-[^"]+)">([^<]+)</option>', inx))
    lib = tools_data("mill", local=False)
    want = {k for k, t in lib.items() if t["type"] == "flat" and "wood" in t.get("presets", {})}
    assert set(cutters) == want
    assert all(name == f"Flat {lib[k]['diameter']:g} mm, {lib[k]['flutes']} flutes" for k, name in cutters.items())
    block = inx.split('name="machine"')[1].split("</param>")[0]
    assert set(re.findall(r'value="([^"]+)"', block)) == {m for m in machine_ids() if load_machine(m).kind == "mill"}


# --- the extension's own Python, run like Inkscape runs it: the system Python with Inkscape's inkex ---------

EXT = ROOT / "inkscape"
INKEX_DIRS = [p for p in ("/usr/share/inkscape/extensions", "/usr/local/share/inkscape/extensions",
                          "/Applications/Inkscape.app/Contents/Resources/share/inkscape/extensions")
              if Path(p, "inkex").is_dir()]
# no display: the result window cannot open, so the extension gives its plain message (the path tested here)
ENV = {**{k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")},
       "PYTHONPATH": os.pathsep.join([str(EXT), *INKEX_DIRS]), "GCODILE_PLAIN": "1"}


def _python():
    for py in (os.environ.get("INKEX_PYTHON"), "/usr/bin/python3", shutil.which("python3")):
        if py and subprocess.run([py, "-c", "import inkex"], env=ENV, capture_output=True).returncode == 0:
            return py
    assert not os.environ.get("INKEX_PYTHON"), "INKEX_PYTHON is set but cannot import inkex"   # CI must not skip
    pytest.skip("no Python with Inkscape's inkex found")


def ext(code: str):
    """Run code with gcodile_common as gc and inkex imported; returns what it prints, as JSON."""
    run = subprocess.run([_python(), "-c", "import json, inkex, gcodile_common as gc\n" + code],
                         env=ENV, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def job_of(fixture, thickness=8.0):
    return ext(f"""
svg = inkex.load_svg({str(FIX / fixture)!r}).getroot()
try:
    print(json.dumps(gc.job_data(svg, "x", {thickness}, "flat-4mm-2f", "shapeoko-3-xxl", True, False)))
except gc.Refused as e:
    print(json.dumps({{"refused": "\\n".join(gc.reason(p) for p in e.reasons)}}))
""")


def test_extension_writes_job_json_the_engine_makes(tmp_path):
    data = job_of("sign.svg")
    assert data["stock"] == {"width": 200.0, "height": 120.0, "thickness": 8.0}
    kinds = {o["label"]: o for o in data["operations"]}
    assert set(kinds) == {"Sign outline", "Frame pocket", "Name line"}
    pocket = kinds["Frame pocket"]
    assert pocket["depth"] == 3 and len(pocket["holes"]) == 1 and not pocket["open"]
    xs, ys = zip(*pocket["outer"])
    # drawn at x 30..170, y 30..90 from the TOP of the page: flipped once, front-left = 0,0
    assert (min(xs), max(xs), min(ys), max(ys)) == pytest.approx((30, 170, 30, 90))
    island = np.array(pocket["holes"][0])
    assert np.hypot(island[:, 0] - 100, island[:, 1] - 60).max() == pytest.approx(15, abs=0.06)
    line = kinds["Name line"]["lines"][0]
    assert line[0][1] == pytest.approx(20) and line[-1][1] == pytest.approx(20)   # 100 mm from the top = 20 from the front
    xs, ys = zip(*kinds["Sign outline"]["outer"])                                  # the layer's transform applied
    assert (min(xs), max(xs), min(ys), max(ys)) == pytest.approx((10, 190, 10, 110))
    res = run(tmp_path, data)
    assert res.ok, res.errors
    h, ext_ = heights(res, data)
    assert z_at(h, ext_, 50, 60) == pytest.approx(-3, abs=0.05)
    assert z_at(h, ext_, 100, 60) == pytest.approx(0, abs=0.05)
    assert z_at(h, ext_, 100, 20) == pytest.approx(-1, abs=0.05)


def test_extension_hangboard_and_heart_fixtures(tmp_path):
    data = job_of("hangboard.svg", 20.0)
    assert sorted(o.get("depth", 0) for o in data["operations"]) == [0, 1, 6, 10, 15]
    assert run(tmp_path / "h", data).ok
    data = job_of("heart.svg")
    ref, shape = heart_data()
    assert (data["stock"]["width"], data["stock"]["height"]) == (ref["stock"]["width"], ref["stock"]["height"])
    ours = Polygon(data["operations"][0]["outer"])
    assert ours.symmetric_difference(shape).area < 0.01 * shape.area
    assert run(tmp_path / "x", data).ok


def test_extension_refusals():
    assert "no real-world size" in job_of("no-size.svg")["refused"]
    assert re.fullmatch(r"A text, image or clone\. .*Object to Path\)\. \(shape: [^)]+\)", job_of("text.svg")["refused"])
    data = job_of("open.svg")
    assert data["operations"][0]["open"]
    _, problems = to_job(data)
    assert any("open" in p.text and p.label == "Open line" for p in problems)


def test_set_machining_stores_attributes_and_colour():
    out = ext(f"""
svg = inkex.load_svg({str(FIX / "open.svg")!r}).getroot()
el = svg.getElementById("open1")
seen = []
for kind, depth in (("pocket", 4.5), ("cut_out", 4.5), ("none", 0)):
    gc.set_machining(el, kind, depth)
    seen.append([el.get(gc.KIND), el.get(gc.DEPTH), el.style["stroke"]])
shapes, refused = gc.shapes_in([inkex.TextElement()])
print(json.dumps({{"seen": seen, "refused": refused}}))
""")
    assert out["seen"] == [["pocket", "4.5", "#0044aa"], ["cut_out", None, "#d40000"], [None, None, "#999999"]]
    assert "Object to Path" in out["refused"][0]


def test_extension_and_engine_agree_on_file_names():
    """The extension cleans up with its own copy of the engine's file list and name rule: they must stay equal."""
    from gcodile.package import _name, outputs
    names = ["sign", "My sign (2)", "ä/b c", "--", ""]
    out = ext(f"print(json.dumps([[gc.safe_name(n), gc.outputs(gc.safe_name(n))] for n in {names!r}]))")
    assert out == [[_name(n), outputs(_name(n))] for n in names]


def test_window_titles():
    spec = importlib.util.spec_from_file_location("gcodile_window", EXT / "gcodile_window.py")
    assert spec and spec.loader
    window = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(window)
    title = window.title
    assert title("Not made. Fix these and try again:") == "Not made"
    assert title("Router file ready") == "Router file ready"
    assert title("Machining not set. Fix this and try again:") == "Machining not set"
    assert title("Machining set, except for these. Fix them and set it again:") == "Machining set, except for these"


def test_set_menu_reports_through_the_same_path(tmp_path):
    """Without a display the dialog 1 problems come as the plain message; nothing set means an abort. These come
    before the Machining window opens."""
    base = [_python(), str(EXT / "gcodile_set.py"), f"--output={tmp_path / 'out.svg'}"]
    run = subprocess.run([*base, str(FIX / "sign.svg")], env=ENV, capture_output=True, text=True)
    assert run.returncode != 0 and run.stderr.strip().startswith("Machining not set. Fix this and try again:")
    assert "Select the shapes first" in run.stderr
    run = subprocess.run([*base, "--id=t", str(FIX / "text.svg")], env=ENV, capture_output=True, text=True)
    assert run.returncode != 0 and "Machining not set" in run.stderr and "Object to Path" in run.stderr


def test_machining_window_reads_the_current_setting():
    """The window opens on what each shape is set to, read as set_machining stores it; not set is not a kind."""
    out = ext(f"""
svg = inkex.load_svg({str(FIX / "sign.svg")!r}).getroot()
seen = {{i: gc.machining_of(svg.getElementById(i)) for i in ("outline", "frame", "name", "loose")}}
for style in ("stroke:#000000", "fill:#999999", "stroke:url(#g)", "stroke:#999999"):
    seen[style] = gc.machining_of(inkex.PathElement(d="M 0,0 L 1,1", style=style))
for depth in ("abc", "0", None):   # a depth kind without a usable depth
    el = inkex.PathElement(d="M 0,0 L 1,1")
    el.set(gc.KIND, "pocket")
    if depth is not None:
        el.set(gc.DEPTH, depth)
    seen["pocket " + str(depth)] = gc.machining_of(el)
el = inkex.PathElement(d="M 0,0 L 1,1", style="stroke:#d40000")
el.set(gc.KIND, "laser_etch")   # a kind this version does not know: not set
seen["unknown"] = gc.machining_of(el)
for kind, depth in (("engrave", 0.5), ("cut_hole", 2), ("none", 0)):   # what set_machining stores reads back
    gc.set_machining(el, kind, depth)
    seen["set " + kind] = gc.machining_of(el)
print(json.dumps({{k: [v, gc.describe(*v)] for k, v in seen.items()}}))
""")
    assert out == {
        "outline": [["cut_out", None], "Cut out"], "frame": [["pocket", 3.0], "Pocket, 3 mm deep"],
        "name": [["engrave", 1.0], "Engrave along the line, 1 mm deep"], "loose": [["none", None], "Not machined"],
        "stroke:#000000": [[None, None], "Not set"], "fill:#999999": [[None, None], "Not set"],
        "stroke:url(#g)": [[None, None], "Not set"], "stroke:#999999": [["none", None], "Not machined"],
        "pocket abc": [["pocket", None], "Pocket, no depth"], "pocket 0": [["pocket", None], "Pocket, no depth"],
        "pocket None": [["pocket", None], "Pocket, no depth"], "unknown": [[None, None], "Not set"],
        "set engrave": [["engrave", 0.5], "Engrave along the line, 0.5 mm deep"],
        "set cut_hole": [["cut_hole", None], "Cut hole"], "set none": [["none", None], "Not machined"]}


def test_mixed_selection_keeps_what_was_not_changed():
    """Apply sets only what the user changed: a depth change keeps each kind, a kind change keeps each depth."""
    current = [["pocket", 3.0], ["engrave", 1.0], ["cut_out", None], [None, None], ["none", None], ["pocket", None]]
    out = ext(f"""
current = [tuple(c) for c in {current!r}]
def two(ts):   # kind and depth; the V-carve fields have their own test
    return [t[:2] if t else t for t in ts]
print(json.dumps({{
    "depth only": two(gc.targets(current, None, 2.5, 2.5)),
    "kind only": two(gc.targets(current, "pocket", None, 4.0)),
    "both": two(gc.targets(current, "engrave", 1.5, 1.5)),
    "to cut out": two(gc.targets(current, "cut_out", None, 3.0)),
    "to not machined": two(gc.targets(current, "none", None, 3.0)),
    "nothing": two(gc.targets(current, None, None, 3.0)),
}}))
""")
    keep = None
    assert out["depth only"] == [["pocket", 2.5], ["engrave", 2.5], keep, keep, keep, ["pocket", 2.5]]
    assert out["kind only"] == [keep, ["pocket", 1.0], ["pocket", 4.0], ["pocket", 4.0], ["pocket", 4.0],
                                ["pocket", 4.0]]
    assert out["both"] == [["engrave", 1.5], ["engrave", 1.5], ["engrave", 1.5], ["engrave", 1.5], ["engrave", 1.5],
                           ["engrave", 1.5]]
    assert out["to cut out"] == [["cut_out", None], ["cut_out", None], keep, ["cut_out", None], ["cut_out", None],
                                 ["cut_out", None]]
    assert out["to not machined"] == [["none", None]] * 4 + [keep, ["none", None]]
    assert out["nothing"] == [keep] * 5 + [["pocket", 3.0]]   # a pocket without a depth gets the depth shown


def _machining_window():
    spec = importlib.util.spec_from_file_location("gcodile_machining", EXT / "gcodile_machining.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_machining_window_opens_on_the_selection():
    """What the window shows first and what its Apply hands back: only what differs from what it opened on."""
    w = _machining_window()

    def shape(kind, depth=None):
        return {"label": "s", "kind": kind, "depth": depth, "said": ""}

    assert w.start([shape("pocket", 3.0)]) == ("pocket", 3.0, [3.0])
    assert w.start([shape(None)]) == (None, w.DEFAULT_DEPTH, [])            # not set: no kind preselected
    assert w.start([shape("pocket", 3.0), shape("pocket", 5.0)]) == ("pocket", 3.0, [3.0, 5.0])
    assert w.start([shape("pocket", 3.0), shape("cut_out"), shape("engrave", 3.0)]) == (None, 3.0, [3.0])
    assert w.heading([shape("pocket", 3.0)], "pocket") == "Selected: 1 shape"
    assert w.heading([shape(None), shape(None)], None) == "Selected: 2 shapes"
    assert w.heading([shape("pocket", 3.0), shape(None)], None) == "Selected: 2 shapes with different settings"

    same = {"bit": None, "clear": None}
    assert w.answer("pocket", 3.0, "pocket", 3.0) == {"kind": None, "depth": None, "fallback": 3.0, **same}
    assert not w.changed(w.answer("pocket", 3.0, "pocket", 3.04))           # one decimal, as the old dialog
    assert w.answer("pocket", 3.0, "cut_out", 3.0) == {"kind": "cut_out", "depth": None, "fallback": 3.0, **same}
    assert w.answer(None, 3.0, None, 2.5) == {"kind": None, "depth": 2.5, "fallback": 2.5, **same}
    assert w.answer(None, 3.0, "engrave", 3.0) == {"kind": "engrave", "depth": None, "fallback": 3.0, **same}


def test_set_menu_writes_only_what_the_window_changed(tmp_path):
    """gcodile_set.py as Inkscape calls it, with a stand-in for the window: it gets the shapes' own settings, and
    the drawing gets the answer of Apply, nothing at all after Cancel, and an abort when no window opens."""
    stand_in = tmp_path / "window.py"
    env = {**ENV, "GCODILE_MACHINING": str(stand_in)}
    seen = tmp_path / "request.json"
    out = tmp_path / "out.svg"

    def run_with(answer, *ids):
        stand_in.write_text(f"import shutil, sys\nshutil.copy(sys.argv[1], {str(seen)!r})\nprint({answer!r})\n")
        out.unlink(missing_ok=True)
        return subprocess.run([_python(), str(EXT / "gcodile_set.py"), *[f"--id={i}" for i in ids],
                               f"--output={out}", str(FIX / "sign.svg")], env=env, capture_output=True, text=True)

    def settings():
        svg = ET.parse(out).getroot()
        ns = "{https://github.com/MoritzHauer/cnc-gcodile/inkscape}"
        return {el.get("id"): (el.get(ns + "kind"), el.get(ns + "depth"))
                for el in svg.iter() if el.get("id") in ("outline", "frame", "name", "loose")}

    run = run_with('{"kind": null, "depth": 2.5, "fallback": 2.5}', "frame", "name", "outline", "loose")
    assert run.returncode == 0 and run.stderr == "", run.stderr
    request = json.loads(seen.read_text())
    assert [(s["label"], s["kind"], s["depth"], s["said"]) for s in request["shapes"]] == [
        ("Frame pocket", "pocket", 3.0, "Pocket, 3 mm deep"),
        ("Name line", "engrave", 1.0, "Engrave along the line, 1 mm deep"),
        ("Sign outline", "cut_out", None, "Cut out"), ("Not machined", "none", None, "Not machined")]
    assert [c[0] for c in request["choices"]] == ["cut_out", "cut_hole", "pocket", "engrave", "vcarve", "none"]
    assert "last choice" not in request["help"] and request["help"].startswith("Select one or more shapes")
    assert settings() == {"outline": ("cut_out", None), "frame": ("pocket", "2.5"), "name": ("engrave", "2.5"),
                          "loose": (None, None)}

    run = run_with('{"kind": "pocket", "depth": null, "fallback": 4.0}', "frame", "name", "outline")
    assert run.returncode == 0, run.stderr
    assert settings() == {"outline": ("pocket", "4"), "frame": ("pocket", "3"), "name": ("pocket", "1"),
                          "loose": (None, None)}

    run = run_with('{"cancel": true}', "frame")
    assert run.returncode == 0 and run.stderr == "" and not out.exists()   # Cancel: nothing written back

    run = run_with("", "frame")   # the window program printed nothing: no window, nothing changed
    assert run.returncode != 0 and "The Machining window could not open" in run.stderr and not out.exists()


def test_set_machining_keeps_a_visible_stroke_width():
    out = ext("""
seen = []
for style in ("stroke:#000000;stroke-width:2", "fill:#000000", "stroke:none;stroke-width:3"):
    el = inkex.PathElement(d="M 0,0 L 10,0 L 10,10 Z", style=style)
    gc.set_machining(el, "pocket", 2)
    seen.append(el.style.get("stroke-width"))
print(json.dumps(seen))
""")
    assert out == ["2", "0.5", "0.5"]


def test_make_menu_end_to_end(tmp_path):
    """gcodile_make.py as Inkscape calls it: the drawing in, the gcodile program as a separate process."""
    gcodile = Path(sys.executable).with_name("gcodile")
    if not gcodile.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    args = [_python(), str(EXT / "gcodile_make.py"), "--thickness=8", "--cutter=flat-4mm-2f",
            "--machine=shapeoko-3-xxl", "--tabs=true", "--air_frame=false", f"--out_dir={tmp_path}",
            f"--output={tmp_path / 'drawing.svg'}", str(FIX / "sign.svg")]
    env = {**ENV, "GCODILE": str(gcodile)}
    made = ["sign.nc", "sign.png", "sign.svg", "sign_milled.png", "sign_milled.jpg", "SETUP.md"]

    def make(thickness):
        args[2] = f"--thickness={thickness}"
        return subprocess.run(args, env=env, capture_output=True, text=True)

    run = make(8)
    assert run.returncode == 0, run.stderr
    text = run.stderr
    assert text.startswith("Router file ready") and "Zero point: X0 Y0 on the front-left corner" in text
    assert "200 x 120 mm, 8 mm thick" in text and "Cutter: Flat 4 mm, 2 flutes" in text
    assert "Frame pocket: Pocket, 3 mm deep" in text and "Sign outline: Cut out, through the board" in text
    assert f"Picture: {tmp_path / 'sign_milled.png'}" in text
    files = text[text.index("Files:"):].splitlines()
    assert files[1:6] == [f"- Folder: {tmp_path}", "- sign.nc: the router file, this one goes to the machine",
                          "- SETUP.md: the setup sheet, read it at the machine", "- sign_milled.png: the simulated board",
                          "- sign.png: the cutter's path"]
    assert all((tmp_path / f).exists() for f in made) and not (tmp_path / "job.json").exists()
    assert not (tmp_path / "drawing.svg").exists()   # the drawing is not changed, so nothing is written back
    (tmp_path / "mine.txt").write_text("not ours")

    # refused by the engine: the 3 mm pocket is now as deep as the board. Nothing of the first run is left.
    run = make(3)
    assert run.returncode != 0 and "Router file ready" not in run.stderr
    assert "Not made. Fix these and try again:" in run.stderr and "(shape: Frame pocket)" in run.stderr
    assert not any((tmp_path / f).exists() for f in made) and (tmp_path / "mine.txt").exists()

    # refused in the extension, before the engine runs: cleans up the same way
    assert make(8).returncode == 0
    run = make(0)
    assert "Not made. Fix these and try again:" in run.stderr and "thickness of your board" in run.stderr
    assert not any((tmp_path / f).exists() for f in made) and (tmp_path / "mine.txt").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mine.txt"]   # a folder that existed stays

    # a drawing that never had a good run: neither refusal creates the output folder
    new = tmp_path / "new"
    args[7] = f"--out_dir={new}"
    for thickness in (0, 3):
        run = make(thickness)
        assert run.returncode != 0 and "Not made." in run.stderr and not new.exists()


def test_result_window_does_not_block_the_extension(tmp_path):
    """The window runs as its own process: the extension returns while it is still open."""
    gcodile = Path(sys.executable).with_name("gcodile")
    if not gcodile.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    fake = tmp_path / "window.py"
    fake.write_text(f"""import json, os, sys, time
report = json.load(open(sys.argv[1]))
os.remove(sys.argv[1])
open({str(tmp_path / 'window.json')!r}, "w").write(json.dumps({{"pid": os.getpid(), **report}}))
os.write(int(sys.argv[2]), b"ok\\n")
os.close(int(sys.argv[2]))
time.sleep(60)
""")
    env = {k: v for k, v in ENV.items() if k != "GCODILE_PLAIN"}
    env.update(GCODILE=str(gcodile), GCODILE_WINDOW=str(fake))
    out = tmp_path / "out"
    started = time.monotonic()
    run = subprocess.run([_python(), str(EXT / "gcodile_make.py"), "--thickness=8", f"--out_dir={out}",
                          f"--output={tmp_path / 'drawing.svg'}", str(FIX / "sign.svg")],
                         env=env, capture_output=True, text=True, timeout=120)
    took = time.monotonic() - started
    shown = json.loads((tmp_path / "window.json").read_text())
    try:
        assert run.returncode == 0 and run.stdout == "" and run.stderr == "", run.stderr   # no plain message
        os.kill(shown["pid"], 0)   # the window process is still alive after the extension returned
        assert shown["headline"] == "Router file ready" and shown["folder"] == str(out)
        assert took < 60
    finally:
        with contextlib.suppress(OSError):
            os.kill(shown["pid"], signal.SIGKILL)

    # a window program that never answers: the plain message, as without a display
    fake.write_text("import time\ntime.sleep(60)\n")
    run = subprocess.run([_python(), str(EXT / "gcodile_make.py"), "--thickness=0", f"--out_dir={out}",
                          f"--output={tmp_path / 'drawing.svg'}", str(FIX / "sign.svg")],
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode != 0 and run.stderr.strip().startswith("Not made.")


def test_a_new_result_window_closes_the_earlier_one(tmp_path):
    """One result window at a time: show() ends the window in the per-user record, nothing else; the record goes
    when the window closes. The stand-in runs the real window process code with a window that needs no display."""
    stand_in = tmp_path / "window.py"
    stand_in.write_text("""import os, sys, time
import gcodile_window as w

def window(headline, picture, sections, folder, ready):
    ready()
    while not os.path.exists(folder):   # the test closes this window by creating its folder
        time.sleep(0.05)
    return True

w.window = window
sys.exit(w.main(sys.argv[1], int(sys.argv[2])))
""")
    env = {k: v for k, v in ENV.items() if k != "GCODILE_PLAIN"}
    env.update(GCODILE_WINDOW=str(stand_in), XDG_RUNTIME_DIR=str(tmp_path))
    record = tmp_path / f"gcodile-window-{os.getuid()}.pid"

    def show(name):
        run = subprocess.run([_python(), "-c", "import sys, gcodile_window as w\n"
                              f"print(w.show({name!r}, None, [], {str(tmp_path / name)!r}))"],
                             env=env, capture_output=True, text=True, timeout=30)
        assert run.stdout.strip() == "True", run.stderr
        return int(record.read_text())

    def alive(pid):
        try:
            os.kill(pid, 0)
            return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"   # a zombie has ended
        except (ProcessLookupError, FileNotFoundError):
            return False

    def gone(pid):
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        return not alive(pid)

    foreign = subprocess.Popen(["sleep", "60"])
    first = second = 0
    try:
        first = show("first")
        assert alive(first)
        second = show("second")   # the earlier window is closed, the newer one stays
        assert second != first and gone(first) and alive(second)
        assert int(record.read_text()) == second   # the closed window did not remove the newer one's record

        record.write_text(f"{foreign.pid}\n")   # a record naming another program: never signalled
        third = show("third")
        assert alive(foreign.pid) and alive(third)
        os.kill(third, signal.SIGTERM)
        assert gone(third) and not record.exists()   # closed by a signal: the record is gone too
        time.sleep(0.3)
        assert alive(second)   # second was not in the record any more, so it was left alone
        (tmp_path / "second").mkdir()
        assert gone(second)

        record.write_text("999999999\n")   # dead process, then an unreadable record: ignored and overwritten
        fourth = show("fourth")
        record.write_text("not a pid")
        fifth = show("fifth")
        assert alive(fifth) and int(record.read_text()) == fifth and alive(fourth)
        (tmp_path / "fourth").mkdir()
        (tmp_path / "fifth").mkdir()   # closed normally: the record is gone
        assert gone(fourth) and gone(fifth) and not record.exists()
    finally:
        foreign.kill()
        foreign.wait()
        for pid in (first, second):
            if pid:   # 0 would signal the whole process group, pytest included
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)


def test_packaged_file_keeps_line_limit_and_stays_above_zero(tmp_path):
    """Air frame on, a long object label and a pocket at the page edge: still no line over the limit and no move
    below X0/Y0 (the zero is the front-left page corner)."""
    from gcodile.gcode import MAX_LINE
    data = json.loads(json.dumps(HANGBOARD))
    data["options"]["air_frame"] = True
    data["operations"][1]["label"] = "A very long label for the left edge pocket that a beginner typed " * 2
    res = run(tmp_path, data)
    assert res.ok, res.errors
    text = Path(res.files["nc"]).read_text()
    assert max(len(line) for line in text.splitlines()) <= MAX_LINE
    pts = gcode.parse(text).points()
    assert pts[:, :2].min() >= -0.001


# --- job.json version 2: V-carve, one router file per cutter, the handshake, progress (ADR 0006) -------------

SCHEMA = ROOT / "gcodile" / "data" / "job.schema.json"


def vcarve(rings, depth=2.0, bit="v-60deg-1f", clear=True, label="Bar", open_=False):
    return {"kind": "vcarve", "id": label, "label": label, "depth": depth, "bit": bit, "clear": clear,
            "open": open_, "rings": rings}


def job2(ops, **kw):
    return {**job(ops, **kw), "version": 2}


CARVED = job2([op("cut_out", rect(10, 10, 110, 70), label="Outline"), op("pocket", rect(20, 50, 40, 65), depth=2,
               label="Pocket"), vcarve([rect(30, 25, 90, 35)])], w=120, h=80)


def validate(data):
    import jsonschema
    jsonschema.validate(data, json.loads(SCHEMA.read_text()))


def test_schema_holds_both_versions_from_the_engine_side():
    import jsonschema
    jsonschema.Draft202012Validator.check_schema(json.loads(SCHEMA.read_text()))
    for data in (SIGN, HANGBOARD, heart_data()[0], CARVED):
        validate(data)
    with pytest.raises(jsonschema.ValidationError):   # V-carve is version 2 only
        validate({**CARVED, "version": 1})
    with pytest.raises(jsonschema.ValidationError):
        validate({**CARVED, "version": 3})
    bad = json.loads(json.dumps(CARVED))
    del bad["operations"][2]["bit"]
    with pytest.raises(jsonschema.ValidationError):
        validate(bad)


def test_engine_handshake_names_versions_and_v_bits(tmp_path):
    from gcodile.inlay_model import VProfile
    from gcodile.package import handshake
    run = subprocess.run([sys.executable, "-m", "gcodile", "engine"], capture_output=True, text=True, cwd=ROOT)
    assert run.returncode == 0 and len(run.stdout.splitlines()) == 1
    info = json.loads(run.stdout)
    assert info == handshake() and info["format"] == "gcodile-job" and info["reads"] == [1, 2] and info["progress"]
    vbits = [t for t in TOOLS.values() if t.type == "vbit"]
    assert [b["id"] for b in info["vbits"]] == [t.id for t in vbits]
    for b, t in zip(info["vbits"], vbits):
        assert b["usable_depth"] == pytest.approx(VProfile.from_tool(t).usable_depth, abs=1e-3)


def test_v_carve_makes_one_checked_file_per_cutter_flat_first(tmp_path):
    res = run(tmp_path, CARVED)
    assert res.ok, res.errors
    assert {"router", "backends"} <= set(valid_result(res.as_dict()))
    out = tmp_path / "out"
    assert [(Path(r["nc"]).name, r["cutter"]) for r in res.router] == [
        ("test_1_flat-4mm-2f.nc", "flat-4mm-2f"), ("test_2_v-60deg-1f.nc", "v-60deg-1f")]
    assert res.minutes == pytest.approx(sum(r["minutes"] for r in res.router), abs=0.15)
    assert not (out / "test.nc").exists() and (out / "test_milled.png").exists()
    flat = gcode.parse(Path(res.router[0]["nc"]).read_text())
    v = gcode.parse(Path(res.router[1]["nc"]).read_text())
    st = Stock(120, 80, 8)
    h, ext_ = sim.simulate(flat, st, TOOLS["flat-4mm-2f"])
    assert z_at(h, ext_, 30, 57) == pytest.approx(-2, abs=0.05)    # the pocket
    assert z_at(h, ext_, 60, 30) == pytest.approx(-2, abs=0.05)    # the V-carve's floor, cleared by the flat cutter
    assert (h < -8).sum() > 0                                       # the cut-out is in the flat file
    assert v.points()[:, 2].min() == pytest.approx(-2, abs=0.01)   # the V-bit goes no deeper than set
    # the warning: the part hangs on its tabs during the V-bit file, said in the result and on the sheet
    assert any("held only by its holding tabs" in w.text for w in res.warnings)
    sheet = Path(res.files["setup"]).read_text()
    order = [sheet.index(s) for s in ("1. Put in **flat-4mm-2f**", "2. **Cutter change:** put in **v-60deg-1f**",
                                      "`test_2_v-60deg-1f.nc`")]
    assert order == sorted(order)
    assert "Re-zero Z on an untouched part of this board's original top" in sheet
    assert "## Holding during the V-bit" in sheet and "held only by its holding tabs" in sheet
    assert "| Bar | V-carve | up to 2 mm with v-60deg-1f" in sheet


def test_v1_job_writes_the_same_bytes_with_and_without_progress(tmp_path):
    """Version 1 stays as it was: one file, no router list; the progress lines change nothing of it."""
    import io

    from gcodile.package import reporter
    plain = run(tmp_path / "a", SIGN)
    stream = io.StringIO()
    f = tmp_path / "b" / "job.json"
    f.parent.mkdir()
    f.write_text(json.dumps(SIGN))
    told = package(f, tmp_path / "b" / "out", progress=reporter(stream))
    assert plain.ok and told.ok and plain.router is None and "router" not in plain.as_dict()
    for key in ("nc", "setup"):
        assert Path(plain.files[key]).read_bytes() == Path(told.files[key]).read_bytes()
    steps = [json.loads(line.removeprefix("gcodile-progress ")) for line in stream.getvalue().splitlines()]
    assert steps and all(line.startswith("gcodile-progress {") for line in stream.getvalue().splitlines())
    assert {"step", "cutter", "seconds"} <= set(steps[0]) and any(s["cutter"] == "flat-4mm-2f" for s in steps)
    import jsonschema
    progress = jsonschema.Draft202012Validator(load_schema("progress"))
    assert load_schema("progress")["x-prefix"] == "gcodile-progress "
    for step in steps:   # every line holds to gcodile/data/schemas/progress.schema.json
        progress.validate(step)
    valid_result(told.as_dict())


@pytest.mark.parametrize("change, needle", [
    ({"depth": 2.6}, "deeper than v-60deg-1f cuts (2.58 mm at most)"),
    ({"depth": 9}, "as deep as the material"),
    ({"bit": "flat-4mm-2f"}, "'flat-4mm-2f' is none"),
    ({"bit": "v-99deg-1f"}, "v-99deg-1f"),
    ({"bit": ""}, "V-bit"),
    ({"open": True}, "open"),
])
def test_v_carve_refusals_are_finding_lines(tmp_path, change, needle, capsys):
    data = json.loads(json.dumps(CARVED))
    data["operations"][2].update(change)
    f = tmp_path / "job.json"
    f.write_text(json.dumps(data))
    assert main(f, tmp_path / "out") == 1
    out = valid_result(json.loads(capsys.readouterr().out))   # a result line, never a traceback
    assert not out["ok"] and any(needle in e["text"] and e["label"] == "Bar" for e in out["errors"]), out["errors"]
    assert not list((tmp_path / "out").glob("*.nc"))


def test_version_1_does_not_know_v_carve():
    _, problems = to_job({**CARVED, "version": 1})
    assert any("Unknown machining" in p.text and p.label == "Bar" for p in problems), problems


def test_extension_reads_and_writes_v_carve():
    out = ext("""
el = inkex.PathElement(d="M 0,0 h 20 v 10 h -20 z", style="fill:#000000")
gc.set_machining(el, "vcarve", 2.5, "v-60deg-1f", False)
seen = {"stored": [el.get(gc.KIND), el.get(gc.DEPTH), el.get(gc.BIT), el.get(gc.CLEAR), str(el.style.get("stroke"))],
        "read": [gc.machining_of(el), gc.vcarve_of(el)], "said": gc.describe("vcarve", 2.5, "v-60deg-1f", False)}
gc.set_machining(el, "vcarve", 2.5, "v-60deg-1f", True)
seen["clear on"] = [el.get(gc.CLEAR), gc.vcarve_of(el)]
gc.set_machining(el, "pocket", 2.5)
seen["pocket"] = [el.get(gc.BIT), el.get(gc.CLEAR), gc.vcarve_of(el)]
line = inkex.PathElement(d="M 0,0 L 10,0", style="fill:#000000")
stroke = inkex.PathElement(d="M 0,0 h 5 v 5 z", style="fill:none;stroke:#000000")
group = inkex.Group(style="fill:none")
inner = group.add(inkex.PathElement(d="M 0,0 h 5 v 5 z"))
seen["carvable"] = [gc.carvable(el), gc.carvable(line), gc.carvable(stroke), gc.carvable(inner)]
print(json.dumps(seen))
""")
    assert out["stored"] == ["vcarve", "2.5", "v-60deg-1f", "false", "#8800aa"]
    assert out["read"] == [["vcarve", 2.5], ["v-60deg-1f", False]]
    assert "V-carve" in out["said"] and "V-bit 60 degrees" in out["said"]
    assert out["clear on"] == [None, ["v-60deg-1f", True]]   # on is the default and not stored
    assert out["pocket"] == [None, None, [None, None]]         # another kind drops the V-carve fields
    ok, line, stroke, inner = out["carvable"]
    assert ok == "" and "open path" in line and "only a stroke" in stroke and "only a stroke" in inner


def test_mixed_selection_keeps_its_own_v_bits_and_clearing():
    current = [["vcarve", 2.0, "v-60deg-1f", True], ["vcarve", 1.5, "v-30deg-1f", False], ["pocket", 3.0, None, None],
               [None, None, None, None]]
    out = ext(f"""
current = [tuple(c) for c in {current!r}]
print(json.dumps({{
    "depth only": gc.targets(current, None, 1.0, 1.0),
    "bit only": gc.targets(current, None, None, 3.0, "v-45deg-1f"),
    "clear only": gc.targets(current, None, None, 3.0, None, False),
    "to vcarve": gc.targets(current, "vcarve", None, 2.0, "v-45deg-1f"),
    "to pocket": gc.targets(current, "pocket", None, 2.0),
}}))
""")
    assert out["depth only"] == [["vcarve", 1.0, "v-60deg-1f", True], ["vcarve", 1.0, "v-30deg-1f", False],
                                 ["pocket", 1.0, None, None], None]
    assert out["bit only"] == [["vcarve", 2.0, "v-45deg-1f", True], ["vcarve", 1.5, "v-45deg-1f", False], None, None]
    assert out["clear only"] == [["vcarve", 2.0, "v-60deg-1f", False], None, None, None]
    assert out["to vcarve"] == [["vcarve", 2.0, "v-45deg-1f", True], ["vcarve", 1.5, "v-45deg-1f", False],
                                ["vcarve", 3.0, "v-45deg-1f", True], ["vcarve", 2.0, "v-45deg-1f", True]]
    assert out["to pocket"] == [["pocket", 2.0, None, None], ["pocket", 1.5, None, None], None,
                                ["pocket", 2.0, None, None]]


def test_machining_window_v_carve_fields():
    w = _machining_window()

    def shape(kind, bit=None, clear=None):
        return {"label": "s", "kind": kind, "depth": 2.0, "said": "", "bit": bit, "clear": clear}

    assert w.start_vcarve([shape("vcarve", "v-60deg-1f", True)]) == ("v-60deg-1f", True)
    assert w.start_vcarve([shape(None)]) == (None, None)                       # not set: nothing preselected
    assert w.start_vcarve([shape("vcarve", "v-60deg-1f", True), shape("pocket")]) == (None, None)   # mixed
    assert w.start_vcarve([shape("vcarve", "v-60deg-1f", True), shape("vcarve", "v-30deg-1f", True)]) == (None, True)
    same = w.answer("vcarve", 2.0, "vcarve", 2.0, "v-60deg-1f", "v-60deg-1f", True, True)
    assert not w.changed(same)
    assert w.answer("vcarve", 2.0, "vcarve", 2.0, None, "v-45deg-1f", None, None)["bit"] == "v-45deg-1f"
    assert w.answer("vcarve", 2.0, "vcarve", 2.0, None, None, None, False)["clear"] is False
    assert w.changed(w.answer("vcarve", 2.0, "vcarve", 2.0, None, None, True, False))
    # V-carve on a shape without a V-bit needs one picked first
    assert w.needs_bit([shape("pocket")], w.answer("pocket", 2.0, "vcarve", 2.0))
    assert not w.needs_bit([shape("pocket")], w.answer("pocket", 2.0, "vcarve", 2.0, None, "v-60deg-1f"))
    assert not w.needs_bit([shape("vcarve", "v-60deg-1f")], w.answer("vcarve", 2.0, None, 1.0))
    assert [w.limit(d) for d in (5.551, 3.591, 2.576, 2.0)] == [5.5, 3.5, 2.5, 2.0]
    # the field ends at the V-bit's depth; a stored deeper depth is kept but cannot be raised further
    assert w.deepest(2.5, True, [3.0]) == 2.5 and w.deepest(2.5, False, [2.5]) == 2.5
    assert w.deepest(2.5, False, [3.0, 1.0]) == 3.0 and w.deepest(2.5, False, []) == 2.5


def test_extension_writes_version_2_only_with_a_v_carving():
    out = ext(f"""
svg = inkex.load_svg({str(FIX / "sign.svg")!r}).getroot()
first = gc.job_data(svg, "sign", 8, "flat-4mm-2f", "shapeoko-3-xxl", True, False)
gc.set_machining(svg.getElementById("frame"), "vcarve", 2.5, "v-60deg-1f", True)
second = gc.job_data(svg, "sign", 8, "flat-4mm-2f", "shapeoko-3-xxl", True, False)
print(json.dumps([first, second]))
""")
    first, second = out
    assert first["version"] == 1 and second["version"] == 2
    validate(first)
    validate(second)
    [carve] = [o for o in second["operations"] if o["kind"] == "vcarve"]
    assert carve["bit"] == "v-60deg-1f" and carve["clear"] and carve["depth"] == 2.5 and len(carve["rings"]) == 2


def test_extension_and_engine_agree_on_per_cutter_file_names():
    from gcodile.package import PER_CUTTER
    out = ext("print(json.dumps(gc.PER_CUTTER))")
    assert out == PER_CUTTER


def _make(tmp_path, env, fixture, *extra):
    return subprocess.run([_python(), str(EXT / "gcodile_make.py"), "--thickness=8", "--cutter=flat-4mm-2f",
                           f"--out_dir={tmp_path / 'out'}", f"--output={tmp_path / 'drawing.svg'}", *extra,
                           str(fixture)], env=env, capture_output=True, text=True, timeout=300)


def _carved_sign(tmp_path):
    """The sign fixture with the frame pocket set to V-carve (a drawing made for the test)."""
    drawing = tmp_path / "carved.svg"
    ext(f"""
doc = inkex.load_svg({str(FIX / "sign.svg")!r})
gc.set_machining(doc.getroot().getElementById("frame"), "vcarve", 2.5, "v-60deg-1f", True)
doc.write({str(drawing)!r})
print("1")
""")
    return drawing


def test_make_refuses_v_carve_for_an_engine_too_old(tmp_path):
    """An engine without the handshake (older gcodile): one plain update sentence, no traceback, nothing made."""
    old = tmp_path / "old-gcodile"
    old.write_text("#!/bin/sh\necho 'usage: gcodile [-h] {build,check,package}' >&2\nexit 2\n")
    old.chmod(0o755)
    env = {**ENV, "GCODILE": str(old)}
    run = _make(tmp_path, env, _carved_sign(tmp_path))
    assert run.returncode != 0 and "update gcodile" in run.stderr and "Traceback" not in run.stderr
    assert "unknown" not in run.stderr.lower() and not (tmp_path / "out").exists()
    # a version 1 drawing still goes to the same old engine without asking it anything it cannot answer
    old.write_text(f"#!/bin/sh\n[ \"$1\" = engine ] && exit 2\necho '{{\"ok\": true}}' > {tmp_path / 'called'}\n")
    _make(tmp_path, env, FIX / "sign.svg")
    assert (tmp_path / "called").exists()


def test_make_v_carve_end_to_end_with_progress_and_cancel(tmp_path):
    """Make with a stand-in for the progress window: it hears the engine's steps; Cancel leaves nothing."""
    gcodile = Path(sys.executable).with_name("gcodile")
    if not gcodile.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    heard = tmp_path / "heard.txt"
    stand_in = tmp_path / "progress.py"
    env = {k: v for k, v in ENV.items() if k != "GCODILE_PLAIN"}
    env.update(GCODILE=str(gcodile), GCODILE_PROGRESS=str(stand_in), GCODILE_WINDOW=str(tmp_path / "none.py"))
    drawing = _carved_sign(tmp_path)

    stand_in.write_text(f"""import sys
print("ok", flush=True)
with open({str(heard)!r}, "w") as f:
    for line in sys.stdin:
        f.write(line)
""")
    run = _make(tmp_path, env, drawing)
    assert run.returncode == 0, run.stderr
    text = run.stderr   # the result window stand-in never answers: the plain message
    assert text.startswith("Router files ready") and "Cutters: Flat 4 mm, 2 flutes, then V-bit 60 degrees" in text
    assert "1. carved_1_flat-4mm-2f.nc" in text and "2. carved_2_v-60deg-1f.nc" in text
    assert "held only by its holding tabs" in text
    steps = [json.loads(line) for line in heard.read_text().splitlines()]
    assert steps[0]["step"] == "Reading the drawing" and {"flat-4mm-2f", "v-60deg-1f"} <= {s["cutter"] for s in steps}
    out = tmp_path / "out"
    assert (out / "carved_1_flat-4mm-2f.nc").exists() and (out / "carved_2_v-60deg-1f.nc").exists()

    # Cancel at the first step: the engine stops, nothing of this run or the one before stays
    stand_in.write_text("import sys\nprint('ok', flush=True)\nsys.stdin.readline()\nprint('cancel', flush=True)\n"
                        "sys.stdin.read()\n")
    (out / "mine.txt").write_text("not ours")
    run = _make(tmp_path, env, drawing)
    assert "Cancelled. Nothing was made." in run.stderr and "Traceback" not in run.stderr
    assert sorted(p.name for p in out.iterdir()) == ["mine.txt"]
    (out / "mine.txt").unlink()
    out.rmdir()
    run = _make(tmp_path, env, drawing)   # a folder this run made goes again
    assert "Cancelled." in run.stderr and not out.exists()


def test_installer_copies_every_extension_file(tmp_path):
    """A new module of the extension (here the progress window) must be installed too, or Make fails to import."""
    ext = ROOT / "inkscape"
    env = {**os.environ, "INKSCAPE_EXTENSIONS": str(tmp_path)}
    run = subprocess.run(["sh", str(ext / "install.sh"), str(Path(sys.executable).with_name("gcodile"))],
                         env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    wanted = {p.name for p in ext.iterdir() if p.suffix in (".py", ".inx", ".svg")}
    assert wanted <= {p.name for p in (tmp_path / "gcodile").iterdir()}


def test_engine_runs_without_inkscapes_python_path(tmp_path):
    """Inkscape puts its extensions folder on PYTHONPATH, and the extension is installed there as `gcodile/`. An
    engine that inherited that path saw the extension folder as its own package and found no machine data."""
    (tmp_path / "gcodile").mkdir()   # the installed extension, as Inkscape's extensions folder holds it
    prog = str(Path(sys.executable).with_name("gcodile"))
    env = {**ENV, "PYTHONPATH": os.pathsep.join([str(tmp_path), ENV["PYTHONPATH"]])}
    code = f"print(json.dumps([gc.engine({prog!r}) is not None, 'PYTHONPATH' in gc.engine_env()]))"
    run = subprocess.run([_python(), "-c", "import json, inkex, gcodile_common as gc\n" + code],
                         env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == [True, False]
