"""The Inkscape adapter: selected SVG -> the CLI input, invocation and command-owned result wording."""
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from shapely.geometry import Polygon
from test_contract_schemas import valid
from test_package import ENV, EXT, ROOT, _python, ext

from gcodile.config import load_tools, tools_data
from gcodile.inlay_model import InlayProblem, VProfile, read_inlay, resolve_depths
from gcodile.inlay_package import FIXED, NC_NAME, owned

FIXTURE = ROOT / "tests" / "fixtures" / "inlay-notch.svg"
REF = ROOT / "tests" / "fixtures" / "inlay-notch.json"
SETTINGS = {"base_thickness": 10, "plug_thickness": 10, "name": "notch"}
NS = {"i": "http://www.inkscape.org/namespace/inkscape/extension"}


def drawing(body, settings=None, attrs='width="80mm" height="62mm" viewBox="0 0 80 62"'):
    xml = f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{body}</svg>'
    return ext(f"""
import gcodile_inlay_common as ic
from lxml import etree
svg = inkex.load_svg({xml.encode()!r}).getroot()
before = etree.tostring(svg)
try:
    data = ic.inlay_data(svg, list(svg), {SETTINGS | (settings or {})!r})
except gc.Refused as e:
    data = {{"refused": e.reasons}}
assert etree.tostring(svg) == before
print(json.dumps(data))
""")


def test_cli_fixture_is_identical_in_every_field():
    actual = ext(f"""
import gcodile_inlay_common as ic
svg = inkex.load_svg({str(FIXTURE)!r}).getroot()
print(json.dumps(ic.inlay_data(svg, [svg.getElementById('notch')], {SETTINGS!r})))
""")
    # No geometric tolerance needed on this straight-line fixture: every point agrees exactly.
    assert actual == json.loads(REF.read_text())


@pytest.mark.parametrize("vbit,depth", [("v-30deg-1f", 3), ("v-45deg-1f", 2.74), ("v-60deg-1f", 1.72)])
def test_auto_depth_is_left_to_the_command(vbit, depth):
    data = drawing('<rect x="20" y="20" width="30" height="20"/>', {"vbit": vbit})
    assert data["pocket_depth"] == 0
    spec = read_inlay(data)
    actual = resolve_depths(spec, VProfile.from_tool(load_tools("mill")[vbit]))
    assert actual.pocket == pytest.approx(depth, abs=0.005)


def test_groups_fill_rules_holes_islands_and_metadata_are_resolved():
    # All same winding: evenodd makes a hole and an island; nonzero fills the whole outer rectangle.
    path = 'M10 10H50V50H10Z M20 20H40V40H20Z M25 25H30V30H25Z'
    for rule, count, holes in (("evenodd", 2, 1), ("nonzero", 1, 0)):
        data = drawing(f'<g fill-rule="{rule}" transform="translate(2,3)"><g transform="scale(1.2,0.5)">'
                       f'<path id="a" d="{path}" xmlns:g="{gc_namespace()}" g:kind="engrave" g:depth="99"/>'
                       '</g></g>')
        assert len(data["regions"]) == count
        assert len(data["regions"][0]["holes"]) == holes
        assert data["regions"][0]["outer"][0] == [14, 54]
        assert "depth" not in data["regions"][0]
    reverse_hole = 'M10 10H50V50H10Z M20 20V40H40V20Z'
    assert len(drawing(f'<path d="{reverse_hole}"/>')["regions"][0]["holes"]) == 1
    disjoint = drawing('<path d="M10 10H20V20H10Z M30 30H40V40H30Z"/>')
    assert len(disjoint["regions"]) == 2


def gc_namespace():
    return "https://github.com/MoritzHauer/cnc-gcodile/inkscape"


def test_curves_are_flattened_after_nonuniform_scaling_in_mm():
    data = drawing('<g transform="translate(12,10) scale(5,0.5)"><circle cx="2" cy="10" r="1"/></g>',
                   attrs='width="160mm" height="62mm" viewBox="0 0 80 62"')
    pts = data["regions"][0]["outer"]
    # Ellipse in physical mm: centre 44,47, radii 10,0.5. Bound every polygon chord against the SVG cubic.
    import numpy as np
    xy = np.array(pts)
    assert xy[:, 0].min() == pytest.approx(34, abs=0.002)
    assert xy[:, 0].max() == pytest.approx(54, abs=0.002)
    assert xy[:, 1].min() == pytest.approx(46.5, abs=0.002)
    assert xy[:, 1].max() == pytest.approx(47.5, abs=0.002)
    # SVG's cubic circle approximation itself differs slightly from a mathematical ellipse.
    from shapely import affinity
    from shapely.geometry import Point
    ellipse = affinity.scale(Point(44, 47).buffer(1, quad_segs=2048), 10, 0.5)
    assert Polygon(pts).hausdorff_distance(ellipse) < 0.004


@pytest.mark.parametrize("body,words", [
    ('<text id="words">Hello</text>', "'words' is still text. In Inkscape choose Path → Object to Path"),
    ('<g><text id="nested">Hello</text></g>', "'nested' is still text"),
    ('<path id="open" d="M10 10L20 10L20 20"/>', "'open' must be a closed filled path without crossing edges"),
    ('<path id="cross" d="M10 10L30 30L10 30L30 10Z"/>', "'cross' must be a closed filled path"),
    ('<path id="near" d="M10 10H20V20L10 10.001"/>', "'near' must be a closed filled path"),
    ('<rect id="unfilled" fill="none" x="10" y="10" width="10" height="10"/>', "'unfilled' must be"),
    ('<path id="touch" d="M10 10H30V30H10Z M10 15H20V20H10Z"/>', "'touch' must be"),
])
def test_invalid_selected_geometry_has_exact_labelled_refusal(body, words):
    data = drawing(body)
    assert words in data["refused"][0]["text"]
    assert data["refused"][0]["label"]


@pytest.mark.parametrize("values", [{"base_thickness": 0}, {"plug_thickness": 0},
                                    {"base_thickness": -1}, {"plug_thickness": "nan"}])
def test_both_measured_thicknesses_required(values):
    assert drawing('<rect width="10" height="10"/>', values)["refused"] == [
        "Enter the measured thickness of both boards. No router files were made."]


def test_selection_required_and_group_child_deduplicated():
    data = ext(f"""
import gcodile_inlay_common as ic
xml = b'<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="62mm">'
xml += b'<g id="g"><rect id="r" width="10" height="10"/></g></svg>'
svg = inkex.load_svg(xml).getroot()
out = ic.inlay_data(svg, [svg.getElementById('g'), svg.getElementById('r')], {SETTINGS!r})
try:
    ic.inlay_data(svg, [], {SETTINGS!r})
except gc.Refused as e:
    out['empty_selection'] = e.reasons
print(json.dumps(out))
""")
    assert len(data["regions"]) == 1
    assert "Select the filled drawing" in data["empty_selection"][0]


def test_clearing_and_manual_trim():
    body = '<rect x="20" y="20" width="10" height="10"/>'
    data = drawing(body, {"clearing": False, "around_plug": "cut_out"})
    assert data["clear_tool"] is None and data["cut_carrier"] is False and data["clear_outside"] is False
    data = drawing(body, {"around_plug": "clear_around"})
    assert data["clear_tool"] == "flat-4mm-2f" and data["cut_carrier"] is False and data["clear_outside"] is False


@pytest.mark.parametrize("around, carrier, outside", [("cut_out", True, False), ("clear_around", False, False),
                                                       ("clear_board", False, True)])
def test_around_the_plug_and_facing(around, carrier, outside):
    body = '<rect x="20" y="20" width="10" height="10"/>'
    data = drawing(body, {"around_plug": around, "plug_face_depth": 0.3})
    assert (data["cut_carrier"], data["clear_outside"], data["plug_face_depth"]) == (carrier, outside, 0.3)
    spec = read_inlay(data)                                  # the command takes each choice
    assert (spec.cut_carrier, spec.clear_outside, spec.plug_face_depth) == (carrier, outside, 0.3)
    assert drawing(body)["plug_face_depth"] == 0 and drawing(body)["cut_carrier"] is True
    if outside:      # without clearing the command refuses, naming the option
        with pytest.raises(InlayProblem) as e:
            read_inlay(drawing(body, {"around_plug": around, "clearing": False}))
        assert "'clear_outside'" in e.value.text


def test_independent_menu_defaults_help_and_library_lists():
    tree = ET.parse(EXT / "gcodile_inlay.inx")
    assert tree.find("i:name", NS).text == "V-inlay: make pocket and plug files"   # Inkscape adds the "…"
    assert [p.attrib["gui-text"] for p in tree.findall(".//i:page", NS)] == [
        "Boards", "V-bit and depths", "Clearing and holding", "Output", "Help"]
    assert tree.find(".//i:submenu", NS).attrib["name"] == "G-Codile"
    params = {p.attrib["name"]: p for p in tree.findall(".//i:param", NS)}
    for key in ("base_thickness", "plug_thickness", "pocket_depth"):
        assert float(params[key].text) == 0
    assert params["clearing"].text == "true" and float(params["plug_face_depth"].text) == 0
    assert params["plug_face_depth"].attrib["gui-text"] == "Face the inlay board's top first (mm below Z0; 0 = off)"
    around = params["around_plug"]
    assert around.attrib["gui-text"] == "Around the plug" and around.attrib["appearance"] == "radio"
    assert [(o.attrib["value"], o.text) for o in around.findall("i:option", NS)] == [
        ("cut_out", "Cut it out with holding tabs"), ("clear_around", "Clear 10 mm around only"),
        ("clear_board", "Clear the whole board outside the drawing (no cut-out)")]
    assert "cut_carrier" not in params
    assert params["allow_long_job"].text == "false"
    lib = tools_data("mill", local=False)
    vbits = params["vbit"].findall("i:option", NS)
    assert vbits[0].attrib["value"] == "v-30deg-1f"
    assert {v.attrib["value"] for v in vbits} == {k for k, t in lib.items() if t["type"] == "vbit" and t.get("owned")}
    for v in vbits:
        t = lib[v.attrib["value"]]
        assert f'{t["angle"]:g}°' in v.text and f'{t["tip_flat"]:g} mm flat tip' in v.text
        assert f'{t["flutes"]} flute' in v.text and "VERIFY" in v.text
    assert {v.attrib["value"] for v in params["clear_tool"].findall("i:option", NS)} == {
        k for k, t in lib.items() if t["type"] == "flat" and "wood" in t.get("presets", {})}
    text = " ".join(tree.getroot().itertext()) + " ".join(p.attrib.get("gui-text", "") for p in params.values())
    for words in ("Make a job longer than 2 hours", "90 minutes", "Pocket depth:", "Glue gap:", "Surface gap:",
                  "The plug is mirrored for you", "Leave the plug on its backing", "large tip can lose a sharp point"):
        assert words in text


def test_failure_report_never_uses_a_picture_and_preserves_refusal():
    sentence = "This pair is estimated at 3 h 1 min. Turn on 'Make a job longer than 2 hours'."
    result = {"ok": False, "problems": [{"text": sentence, "label": "Notch"}], "pictures": ["pair_preview.png"]}
    report = ext(f"import gcodile_inlay_common as ic\nprint(json.dumps(ic.result_report({result!r}, '/tmp/out')))")
    assert report[0] == "Inlay pair not made" and report[1] is None
    assert report[2][0][1] == [sentence + " (shape: Notch)"]


def test_cleanup_agrees_with_command_and_preserves_unrelated_files(tmp_path):
    files = [*FIXED, "notch_01_pocket_flat-4mm-2f.nc", "other.nc", "notes.txt", "../outside.txt"]
    for f in files:
        (tmp_path / f).write_text("old")
    (tmp_path / "result.json").write_text(json.dumps({"manifest": {"custom.png": "hash", "../outside.txt": "hash"}}))
    (tmp_path / "custom.png").write_text("old")
    command_names = {p.name for p in owned(tmp_path)}
    result = ext(f"""
import gcodile_inlay_common as ic, os
assert ic.FIXED == {FIXED!r}
assert ic.NC_NAME.pattern == {NC_NAME.pattern!r}
ic.clear({str(tmp_path)!r})
print(json.dumps(os.listdir({str(tmp_path)!r})))
""")
    assert set(result) == {"other.nc", "notes.txt"}
    assert command_names == set(files[:-1]) - {"other.nc", "notes.txt"} | {"custom.png"}
    assert (tmp_path.parent / "outside.txt").read_text() == "old"


@pytest.mark.parametrize("allow", [False, True])
def test_invocation_result_window_and_source_unchanged(tmp_path, allow):
    # A command stand-in records the exact canonical pair and argv, then speaks the real result protocol.
    program = tmp_path / "gcodile"
    saved = tmp_path / "invocation.json"
    result = {"ok": True, "setup": "## 1 Cut the pocket\n- command-owned depths\n## Fit check\n- Checked verbatim.\n",
              "pictures": ["pair_preview.png"], "manifest": {"pair_preview.png": "sha", "SETUP.md": "sha"}}
    program.write_text(f'''#!{sys.executable}
import sys,json
from pathlib import Path
Path({str(saved)!r}).write_text(json.dumps([sys.argv[1:],json.loads(Path(sys.argv[2]).read_text())]))
print(json.dumps({result!r}))
''')
    program.chmod(0o755)
    window = tmp_path / "report.json"
    args = ['--id=notch', '--base_thickness=10', '--plug_thickness=10', f'--out_dir={tmp_path / "out"}',
            f'--allow_long_job={str(allow).lower()}', str(FIXTURE)]
    code = f"""
import gcodile_inlay as action, gcodile_window

def show(*args):
    with open({str(window)!r}, 'w') as f: json.dump(args, f)
    return True

gcodile_window.show = show
action.MakeInlay().run({args!r})
print(json.dumps(True))
"""
    before = FIXTURE.read_bytes()
    run = subprocess.run([_python(), "-c", "import json\n" + code], env={**ENV, "GCODILE": str(program)},
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    argv, pair = json.loads(saved.read_text())
    assert argv[0] == "inlay" and argv[2:5] == ["--out", str(tmp_path / "out"), "--json"]
    assert ("--allow-long-job" in argv) is allow
    assert not Path(argv[1]).exists()  # temporary input removed
    assert pair["vbit"] == "v-30deg-1f" and pair["pocket_depth"] == 0
    assert pair["regions"] == json.loads(REF.read_text())["regions"]
    head, picture, sections, folder = json.loads(window.read_text())
    assert head == "Inlay pair made and checked"
    assert picture == str(tmp_path / "out" / "pair_preview.png") and folder == str(tmp_path / "out")
    assert sections[:2] == [["1 Cut the pocket", ["command-owned depths"]], ["Fit check", ["Checked verbatim."]]]
    assert FIXTURE.read_bytes() == before


def test_installer_copies_inlay_action_to_isolated_profile(tmp_path):
    env = {**os.environ, "INKSCAPE_EXTENSIONS": str(tmp_path)}
    run = subprocess.run(["sh", str(EXT / "install.sh"), str(Path(sys.executable).with_name("gcodile"))],
                         env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    for file in ("gcodile_inlay.py", "gcodile_inlay_common.py", "gcodile_inlay.inx", "gcodile_inlay_help.svg"):
        assert (tmp_path / "gcodile" / file).read_bytes() == (EXT / file).read_bytes()


def test_local_refusal_clears_old_pair_and_window_picture(tmp_path):
    for file in (*FIXED, "notch_02_pocket_v-30deg-1f.nc", "mine.txt"):
        (tmp_path / file).write_text("old")
    args = ['--id=notch', '--base_thickness=10', '--plug_thickness=0', f'--out_dir={tmp_path}', str(FIXTURE)]
    report = ext(f"""
import gcodile_inlay as action, gcodile_window
seen = []
gcodile_window.show = lambda *args: seen.append(args) or True
action.MakeInlay().run({args!r})
print(json.dumps(seen[0]))
""")
    assert report[0] == "Inlay pair not made" and report[1] is None
    assert report[2][0][1] == ["Enter the measured thickness of both boards. No router files were made."]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mine.txt"]


def test_saved_folder_default_and_unsaved_document_message(tmp_path):
    args = ['--id=notch', '--base_thickness=0', '--plug_thickness=0', str(FIXTURE)]
    saved = tmp_path / "my-drawing.svg"
    reports = ext(f"""
import gcodile_inlay as action, gcodile_window, os
seen = []
gcodile_window.show = lambda *args: seen.append(args) or True
os.environ['DOCUMENT_PATH'] = {str(saved)!r}
action.MakeInlay().run({args!r})
os.environ['DOCUMENT_PATH'] = ''
action.MakeInlay().run({args!r})
print(json.dumps(seen))
""")
    assert reports[0][3] == str(tmp_path / "my-drawing-inlay")
    assert reports[1][3] is None
    assert "Save the drawing first, or choose an output folder" in reports[1][2][0][1][0]


def test_command_long_job_refusal_reaches_shared_window_unchanged(tmp_path):
    from gcodile.inlay_model import MESSAGES
    sentence = MESSAGES["INLAY_LONG_JOB"].format(total="3 h 0 min", pocket="1 h 0 min", plug="2 h 0 min")
    result = {"ok": False, "problems": [{"code": "INLAY_LONG_JOB", "text": sentence, "label": "Notch"}],
              "pictures": ["pair_preview.png"]}
    args = ['--id=notch', '--base_thickness=10', '--plug_thickness=10', f'--out_dir={tmp_path}', str(FIXTURE)]
    report = ext(f"""
import gcodile_inlay as action, gcodile_window
from types import SimpleNamespace
seen = []
gcodile_window.show = lambda *args: seen.append(args) or True
action.gc.program = lambda: '/configured/gcodile'
action.subprocess.run = lambda *args, **kwargs: SimpleNamespace(
    stdout=json.dumps({result!r}), stderr='', returncode=1)
action.MakeInlay().run({args!r})
print(json.dumps(seen[0]))
""")
    assert report[0] == "Inlay pair not made" and report[1] is None
    assert report[2][0][1] == [sentence + " (shape: Notch)"]


# ---------------------------------------------------------------- the outline this V-bit can make

THIN = ROOT / "tests" / "fixtures" / "inlay-thin-point.svg"
GCODILE = str(Path(sys.executable).with_name("gcodile"))


def outline_run(svg_in, svg_out, *ids, extra=()):
    """Run the action's outline mode with the real command; returns the window report."""
    args = [*(f"--id={i}" for i in ids), "--action=outline", *extra, f"--output={svg_out}", str(svg_in)]
    code = f"""
import gcodile_inlay as action, gcodile_window
seen = []
gcodile_window.show = lambda *args: seen.append(args) or True
action.MakeInlay().run({args!r})
print(json.dumps(seen[0]))
"""
    run = subprocess.run([_python(), "-c", "import json\n" + code], env={**ENV, "GCODILE": GCODILE},
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def outlines(svg_file):
    root = ET.parse(svg_file).getroot()
    key = "{https://github.com/MoritzHauer/cnc-gcodile/inkscape}outline-of"
    return root, [el for el in root.iter() if key in el.attrib], key


def test_outline_lies_above_the_drawing_in_its_group_and_is_replaced_not_duplicated(tmp_path):
    first, second = tmp_path / "first.svg", tmp_path / "second.svg"
    before = THIN.read_bytes()
    head, picture, sections, folder = outline_run(THIN, first, "leaf")
    assert head == "V-inlay outline added" and picture is None and folder is None
    titles = [s[0] for s in sections]
    assert titles == ["The drawing as it is", "What the outline changes", "Check of the outline", "Next"]
    assert "0.13 mm line" in sections[0][1][0]
    assert any("cannot be cut with this tip" in r for r in sections[1][1])
    assert "passes this tip's width and corner checks" in sections[2][1][0]
    assert THIN.read_bytes() == before
    root, [made], key = outlines(first)
    group = root.find(".//{http://www.w3.org/2000/svg}g")
    kids = list(group)
    assert kids[0].get("id") == "leaf" and kids[1] is made        # directly above, same group
    assert made.get(key) == "leaf" and "transform" not in made.attrib
    assert made.get("{http://www.inkscape.org/namespaces/inkscape}label") == "Leaf (V-inlay outline, 0.2 mm tip)"
    original = ET.parse(THIN).getroot().find(".//{http://www.w3.org/2000/svg}path")
    assert kids[0].attrib == original.attrib                                   # the drawing is unchanged,
    assert group.get("transform") == "translate(6,2) rotate(-12 30 30) scale(1.1)"   # also where it lies
    # applying again replaces the outline (also when it is applied to the outlined document)
    outline_run(first, second, "leaf")
    _, again, _ = outlines(second)
    assert len(again) == 1 and again[0].get("d") == made.get("d")


def test_outline_read_back_in_mm_is_the_commands_outline(tmp_path):
    out = tmp_path / "out.svg"
    outline_run(THIN, out, "leaf")
    _, [made], _ = outlines(out)
    data = ext(f"""
import gcodile_inlay_common as ic
svg = inkex.load_svg({str(THIN)!r}).getroot()
data, sources = ic.outline_data(svg, [svg.getElementById('leaf')], {{"name": "leaf"}})
done = inkex.load_svg({str(out)!r}).getroot()
back = ic.inlay_data(done, [done.getElementById({made.get('id')!r})], {SETTINGS!r})
print(json.dumps([data, back]))
""")
    pair, back = data
    assert pair["base_thickness"] == 0 and pair["regions"][0]["source_id"] == "s0"
    valid("pair", pair)   # what the extension writes for --outline (thicknesses 0) is a pair.json
    valid("pair", back)
    from gcodile.inlay_outline import make_outline
    shape = make_outline(pair)["shapes"][0]
    expected = Polygon(shape["regions"][0]["outer"], shape["regions"][0]["holes"])
    [region] = back["regions"]
    assert region["label"] == "Leaf (V-inlay outline, 0.2 mm tip)" and len(region["holes"]) == 1
    actual = Polygon(region["outer"], region["holes"])
    # the same outline in board mm after the group's rotation and scale, both ways. The path is written with
    # 6 decimals (1e-6 mm here), so only rounding may differ: far below the 0.2 mm tip and the 0.15 mm the
    # pair allows an outline to change. Before the transforms were kept as written, inkex's 6-digit rewrite
    # of the group's transform shifted the drawing by about 1e-4 mm, which this catches.
    assert actual.symmetric_difference(expected).area < 1e-5
    assert actual.hausdorff_distance(expected) < 1e-5


def test_outline_and_its_drawing_never_go_into_one_pair_silently(tmp_path):
    out = tmp_path / "out.svg"
    outline_run(THIN, out, "leaf")
    _, [made], _ = outlines(out)
    oid = made.get("id")
    data = ext(f"""
import gcodile_inlay_common as ic
svg = inkex.load_svg({str(out)!r}).getroot()
answers = {{}}
for name, ids, fn in (("group", ["layer"], ic.inlay_data), ("both", ["leaf", {oid!r}], ic.inlay_data),
                      ("outline", [{oid!r}], ic.inlay_data), ("again", [{oid!r}], ic.outline_data)):
    try:
        r = fn(svg, [svg.getElementById(i) for i in ids], {SETTINGS!r})
        answers[name] = r if isinstance(r, dict) else r[0]
    except gc.Refused as e:
        answers[name] = {{"refused": e.reasons}}
print(json.dumps(answers))
""")
    for name in ("group", "both"):
        assert "and the drawing it was made from are both selected" in data[name]["refused"][0]["text"]
    assert len(data["outline"]["regions"]) == 1          # the outline alone is a normal drawing for the pair
    assert "is already a V-inlay outline" in data["again"]["refused"][0]["text"]


def test_outline_of_a_drawing_without_id_is_replaced_by_position(tmp_path):
    src = tmp_path / "noid.svg"
    src.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="62mm" viewBox="0 0 80 62">'
                   '<g id="g" transform="translate(5,5)"><path d="M10 10H30L20 10.5Z M10 20H30V30H10Z"/></g></svg>')
    first, second = tmp_path / "1.svg", tmp_path / "2.svg"
    head, _, sections, _ = outline_run(src, first, "g")
    assert head == "V-inlay outline added"
    root, [made], key = outlines(first)
    assert made.get(key) == "" and list(root.find("{http://www.w3.org/2000/svg}g"))[1] is made
    assert "id" not in next(iter(root.find("{http://www.w3.org/2000/svg}g"))).attrib
    outline_run(first, second, "g")      # the group holds the drawing and its outline: the outline is made again
    assert len(outlines(second)[1]) == 1
    _, [made], _ = outlines(first)
    head, _, sections, _ = outline_run(first, tmp_path / "3.svg", made.get("id"))
    assert head == "No V-inlay outline added" and "is already a V-inlay outline" in sections[0][1][0]


def test_outline_not_added_when_nothing_is_wide_enough(tmp_path):
    src = tmp_path / "hair.svg"
    src.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="62mm" viewBox="0 0 80 62">'
                   '<path id="hair" d="M10 10H30V10.12H10Z"/></svg>')
    head, _, sections, _ = outline_run(src, tmp_path / "out.svg", "hair")
    assert head == "No V-inlay outline added"
    assert any("No part of 'hair' is as wide as the 0.3 mm" in r for s in sections for r in s[1])
    assert not (tmp_path / "out.svg").exists() or not outlines(tmp_path / "out.svg")[1]


def test_tip_refusal_points_to_the_outline_and_menu_offers_it():
    rows = ext("""
import gcodile_inlay_common as ic
thin = [{"code": "FEATURE_TOO_THIN", "text": "'path690' has a 0.12 mm line.", "label": "path690"}]
long = [{"code": "INLAY_LONG_JOB", "text": "Too long.", "label": ""}]
print(json.dumps([ic.refusal_rows(thin), ic.refusal_rows(long), ic.result_report({"ok": False, "problems": thin}, "/x")]))
""")
    thin, long, report = rows
    assert thin[0] == "'path690' has a 0.12 mm line. (shape: path690)" and "Add the outline this V-bit can make" in thin[1]
    assert long == ["Too long."]
    assert report[2][0][1] == thin
    tree = ET.parse(EXT / "gcodile_inlay.inx")
    action = next(p for p in tree.findall(".//i:param", NS) if p.attrib["name"] == "action")
    options = action.findall("i:option", NS)
    assert [o.attrib["value"] for o in options] == ["make", "outline"]       # the first one is the default
    assert options[1].text.startswith("Add the outline this V-bit can make")


def test_result_window_shows_the_glue_step_of_a_board_cleared_all_over():
    setup = "## 2 Cut the mirrored plug\n- a.nc\n## 3 Glue\n1. Nothing to cut out: the whole inlay board is the plate.\n"
    result = {"ok": True, "setup": setup, "manifest": {"a.nc": "x"}, "pictures": []}
    report = ext(f"import gcodile_inlay_common as ic\nprint(json.dumps(ic.result_report({result!r}, '/tmp/out')))")
    assert [s[0] for s in report[2]][:2] == ["2 Cut the mirrored plug", "3 Glue"]
    assert "Nothing to cut out" in report[2][1][1][0]
