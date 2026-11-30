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
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from shapely import affinity
from shapely.geometry import Polygon

from gcodile import gcode, sim
from gcodile.config import Stock, load_machine, load_tools, machine_ids
from gcodile.job import build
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
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["errors"] == [] and "front-left" in out["zero_point"] and out["minutes"] > 0
    assert set(out["files"]) == {"nc", "milled", "preview", "setup"}
    f.write_text(json.dumps(job([op("pocket", rect(20, 20, 80, 80), depth=8, label="Deep")])))
    assert main(f, tmp_path / "out2") == 1
    out = json.loads(capsys.readouterr().out)
    assert not out["ok"] and out["errors"][0]["label"] == "Deep"
    f.write_text("{}")
    assert main(f, tmp_path / "out3") == 1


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
    lib = tomllib.loads((ROOT / "gcodile" / "data" / "tools" / "mill.toml").read_text())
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
el.set(gc.KIND, "vcarve")   # a kind this version does not know: not set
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
print(json.dumps({{
    "depth only": gc.targets(current, None, 2.5, 2.5),
    "kind only": gc.targets(current, "pocket", None, 4.0),
    "both": gc.targets(current, "engrave", 1.5, 1.5),
    "to cut out": gc.targets(current, "cut_out", None, 3.0),
    "to not machined": gc.targets(current, "none", None, 3.0),
    "nothing": gc.targets(current, None, None, 3.0),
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

    assert w.answer("pocket", 3.0, "pocket", 3.0) == {"kind": None, "depth": None, "fallback": 3.0}
    assert not w.changed(w.answer("pocket", 3.0, "pocket", 3.04))           # one decimal, as the old dialog
    assert w.answer("pocket", 3.0, "cut_out", 3.0) == {"kind": "cut_out", "depth": None, "fallback": 3.0}
    assert w.answer(None, 3.0, None, 2.5) == {"kind": None, "depth": 2.5, "fallback": 2.5}
    assert w.answer(None, 3.0, "engrave", 3.0) == {"kind": "engrave", "depth": None, "fallback": 3.0}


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
    assert [c[0] for c in request["choices"]] == ["cut_out", "cut_hole", "pocket", "engrave", "none"]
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
