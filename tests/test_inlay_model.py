"""V-carve inlay, step 1: cutter data, the V-bit's shape, depth rules and the pair.json input."""
import copy
import json
import math
from pathlib import Path

import pytest

from gcodile import settings
from gcodile.config import Preset, Tool, load_tools
from gcodile.inlay_model import InlayProblem, VProfile, read_inlay, resolve_depths

TOOLS = load_tools("mill")
NOTCH = json.loads((Path(__file__).parent / "fixtures" / "inlay-notch.json").read_text())


def pair(**changes) -> dict:
    return {**copy.deepcopy(NOTCH), **changes}


def vbit(angle=30.0, tip=0.2, diameter=3.175, length=6.0) -> Tool:
    return Tool("v-test", "vbit", diameter, 1, length, {"wood": Preset(18000, 180, 50, 0.5)},
                angle=angle, tip_flat=tip)


def test_old_tool_constructors_still_work():
    t = Tool("flat-4mm-2f", "flat", 4.0, 2, 22.0, {}, True)
    assert (t.owned, t.angle, t.tip_flat, t.shank_diameter, t.verify) == (True, None, 0.0, None, "")
    assert TOOLS["flat-4mm-2f"].angle is None


@pytest.mark.parametrize("tool_id, angle, length", [("v-30deg-1f", 30.0, 6.0), ("v-45deg-1f", 45.0, 4.0),
                                                     ("v-60deg-1f", 60.0, 3.0)])
def test_owned_vbits(tool_id, angle, length):
    t = TOOLS[tool_id]
    assert (t.type, t.angle, t.flutes, t.owned, t.tip_flat) == ("vbit", angle, 1, True, 0.2)
    assert (t.diameter, t.shank_diameter, t.flute_length) == (3.175, 3.175, length)
    assert "Measure" in t.verify
    assert t.preset("wood") == Preset(18000, 180, 50, 0.5)
    # no V-bit value is above what the library already allowed for wood
    wood = [x.presets["wood"] for x in TOOLS.values() if x.type != "vbit" and "wood" in x.presets]
    for key in ("rpm", "feed", "plunge", "stepdown"):
        assert getattr(t.preset("wood"), key) <= min(getattr(p, key) for p in wood)


def test_settings_mark_what_is_not_measured():
    fields = {f["key"]: f for t in settings.tools("mill") if t["id"] == "v-30deg-1f" for f in t["fields"]}
    assert fields["diameter"]["flag"] == fields["flute_length"]["flag"] == fields["shank_diameter"]["flag"] == "VERIFY"
    assert "flag" not in fields["tip_flat"] and "owner" in fields["tip_flat"]["note"]
    assert fields["presets.wood.feed"]["flag"] == "ESTIMATE"
    flat = {f["key"]: f for t in settings.tools("mill") if t["id"] == "flat-4mm-2f" for f in t["fields"]}
    assert "FLKA" in flat["presets.wood.feed"]["note"]


@pytest.mark.parametrize("angle", [30.0, 60.0, 90.0])
@pytest.mark.parametrize("tip", [0.0, 0.1, 0.2, 0.3, 0.5])
def test_profile(angle, tip):
    p = VProfile.from_tool(vbit(angle, tip))
    t = math.tan(math.radians(angle / 2))
    assert p.tan == pytest.approx(t) and p.r0 == tip / 2
    assert p.kernel(0) == 0 and p.kernel(tip / 2) == 0                    # flat centre
    assert p.kernel(tip / 2 + 1e-9) == pytest.approx(0, abs=1e-8)         # continuous at the flat's edge
    assert p.kernel(tip / 2 + 0.3) == pytest.approx(0.3 / t)
    assert p.radius_at_depth(1.0) == pytest.approx(tip / 2 + t)
    assert p.kernel(p.radius_at_depth(0.7)) == pytest.approx(0.7)
    assert p.usable_depth == pytest.approx(min(6.0, (3.175 - tip) / (2 * t)))
    assert p.depth_for_width(tip + 2 * t) == pytest.approx(1.0)


def test_profile_numbers_of_the_owned_bits():
    p30, p45, p60 = (VProfile.from_tool(TOOLS[x]) for x in ("v-30deg-1f", "v-45deg-1f", "v-60deg-1f"))
    assert p30.usable_depth == pytest.approx(5.551426, abs=1e-6)
    assert p60.usable_depth == pytest.approx(2.576426, abs=1e-6)
    assert p45.usable_depth == pytest.approx(3.591143, abs=1e-6)
    assert p30.depth_for_width(1.0) == pytest.approx(1.49282, abs=1e-5)
    assert p60.depth_for_width(1.0) == pytest.approx(0.69282, abs=1e-5)


@pytest.mark.parametrize("tool, has", [
    (vbit(tip=0.6), "a 0.6 mm flat tip"),
    (Tool("ball-3mm", "ball", 3.0, 2, 10.0), "a rounded tip"),
    (Tool("flat-4mm-2f", "flat", 4.0, 2, 22.0), "no V angle"),
])
def test_unsupported_tips_are_refused(tool, has):
    with pytest.raises(InlayProblem) as e:
        VProfile.from_tool(tool)
    assert e.value.code == "VBIT_TIP_UNSUPPORTED" and has in e.value.text and tool.id in e.value.text
    assert "flat tip up to 0.5 mm" in e.value.text


@pytest.mark.parametrize("tool_id, d, e, plug", [("v-30deg-1f", 3.0, 2.8, 3.8), ("v-45deg-1f", 2.74, 2.54, 3.54),
                                                  ("v-60deg-1f", 1.72, 1.52, 2.52)])
def test_automatic_depth(tool_id, d, e, plug):
    depths = resolve_depths(read_inlay(pair(vbit=tool_id)), VProfile.from_tool(TOOLS[tool_id]))
    assert depths.automatic
    assert (depths.pocket, depths.insertion, depths.plug_cut) == pytest.approx((d, e, plug))
    assert bool(depths.notes) == (d < 3.0)


def test_entered_depth_is_used_or_refused_never_reduced():
    p60 = VProfile.from_tool(TOOLS["v-60deg-1f"])
    assert resolve_depths(read_inlay(pair(pocket_depth=1.5)), p60).pocket == 1.5
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(pocket_depth=2.5)), p60)
    assert e.value.code == "VBIT_TOO_SMALL"
    assert e.value.text == ("'v-60deg-1f' can cut 2.53 mm deep with the entered size and tip. This plug needs "
                            "3.3 mm. With these gaps, the largest pocket depth is 1.72 mm. Enter 0 for automatic "
                            "depth, reduce the depth, or choose another bit.")


def test_board_limits():
    p30 = VProfile.from_tool(TOOLS["v-30deg-1f"])
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(base_thickness=3.5, pocket_depth=3.0)), p30)
    assert e.value.code == "BASE_TOO_THIN" and "only 0.5 mm below" in e.value.text and "depth 2.5 mm" in e.value.text
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(plug_thickness=5.0, pocket_depth=3.0)), p30)
    assert e.value.code == "BACKING_TOO_THIN" and "only 1.2 mm of backing" in e.value.text
    assert "depth 2.2 mm" in e.value.text
    assert resolve_depths(read_inlay(pair(plug_thickness=5.0)), p30).pocket == pytest.approx(2.2)   # automatic adapts
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(base_thickness=1.1)), p30)   # automatic finds nothing
    assert e.value.code == "BASE_TOO_THIN"


@pytest.mark.parametrize("changes", [{"glue_gap": 0}, {"backing_gap": 0}, {"pocket_depth": -1},
                                     {"pocket_depth": 0.2}, {"pocket_depth": 0.1}])
def test_depth_entries(changes):
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(**changes)), VProfile.from_tool(TOOLS["v-30deg-1f"]))
    assert e.value.code == "INLAY_DEPTHS"


def test_read_inlay():
    spec = read_inlay(pair())
    assert (spec.name, spec.machine, spec.stock_x, spec.stock_y) == ("notch", "shapeoko-3-xxl", 80.0, 62.0)
    assert spec.shape.area == pytest.approx(598.0)
    assert spec.label_at(52, 28.5) == "Notch" and spec.mirror_x(20) == 60


def without(*keys, **changes) -> dict:
    data = pair(**changes)
    for k in keys:
        data.pop(k)
    return data


def test_plug_options_default_off_and_old_files_keep_working():
    old = without("clear_outside", "plug_face_depth")
    spec = read_inlay(old)
    assert (spec.plug_face_depth, spec.clear_outside, spec.cut_carrier) == (0.0, False, True)
    assert spec.plug_board == spec.plug_thickness == 10.0
    assert read_inlay(without("cut_carrier")).cut_carrier is True          # with a flat cutter: cut out
    # clearing the whole board: no cut-out, unless asked for, which is refused above
    spec = read_inlay(without("cut_carrier", clear_outside=True, plug_face_depth=0.3))
    assert (spec.clear_outside, spec.cut_carrier, spec.plug_face_depth) == (True, False, 0.3)
    assert spec.plug_board == pytest.approx(9.7)
    assert read_inlay(pair(clear_outside=True, cut_carrier=False)).clear_outside is True


def test_facing_counts_against_the_backing():
    p30 = VProfile.from_tool(TOOLS["v-30deg-1f"])
    # 5.3 mm faced 0.3 mm leaves the 5 mm board of test_board_limits
    assert resolve_depths(read_inlay(pair(plug_thickness=5.3, plug_face_depth=0.3)), p30).pocket == pytest.approx(2.2)
    with pytest.raises(InlayProblem) as e:
        resolve_depths(read_inlay(pair(plug_thickness=5.3, plug_face_depth=0.3, pocket_depth=3.0)), p30)
    assert e.value.code == "BACKING_TOO_THIN" and "only 1.2 mm of backing" in e.value.text


@pytest.mark.parametrize("changes, code, text", [
    ({"version": 2}, "INLAY_FILE", "not a gcodile-inlay file of version 1"),
    ({"colour": "red"}, "INLAY_FILE", "Unknown entry 'colour'"),
    ({"base_thickness": 0}, "THICKNESS_REQUIRED", "measured thickness of both boards"),
    ({"plug_thickness": None}, "THICKNESS_REQUIRED", "No router files were made"),
    ({"glue_gap": float("nan")}, "INLAY_FILE", "'glue_gap' must be a number"),
    ({"clear_tool": None, "cut_carrier": True}, "INLAY_FILE", "needs a flat cutter"),
    ({"clear_outside": True}, "INLAY_FILE", "Choose one"),
    ({"clear_outside": 1}, "INLAY_FILE", "'clear_outside' must be true or false"),
    ({"clear_outside": True, "cut_carrier": False, "clear_tool": None}, "INLAY_FILE",
     "Clearing the whole board outside the drawing ('clear_outside') needs a flat cutter"),
    ({"plug_face_depth": -0.1}, "INLAY_FILE", "'plug_face_depth' must be 0 (off) or a positive depth"),
    ({"plug_face_depth": "0.3"}, "INLAY_FILE", "'plug_face_depth' must be a number"),
    ({"plug_face_depth": 0.3, "cut_carrier": False, "clear_tool": None}, "INLAY_FILE",
     "Facing the inlay board ('plug_face_depth') needs a flat cutter"),
    ({"regions": []}, "INLAY_FILE", "no shapes"),
    ({"regions": [{"label": "Bow", "outer": [[0, 0], [10, 10], [10, 0], [0, 10]]}]}, "INVALID_REGION",
     "'Bow' must be a closed filled path without crossing edges"),
    ({"regions": [{"label": "Line", "outer": [[0, 0], [10, 10]]}]}, "INVALID_REGION", "'Line'"),
    ({"regions": [{"label": "Dot", "outer": [[0, 0], [10, 10], [5, float("inf")]]}]}, "INVALID_REGION", "'Dot'"),
    ({"regions": [{"label": "Odd", "outer": [[0, 0], [9, 0], [9, 9]], "fill": 1}]}, "INLAY_FILE", "'fill'"),
])
def test_read_inlay_refuses(changes, code, text):
    with pytest.raises(InlayProblem) as e:
        read_inlay(pair(**changes))
    assert e.value.code == code and text in e.value.text
    assert e.value.as_dict()["text"] == e.value.text


def test_overlapping_regions_are_joined_and_keep_their_labels():
    spec = read_inlay(pair(regions=[{"label": "Left", "outer": [[10, 10], [30, 10], [30, 30], [10, 30]]},
                                    {"label": "Right", "outer": [[25, 10], [45, 10], [45, 30], [25, 30]]}]))
    assert spec.shape.geom_type == "Polygon" and spec.shape.area == pytest.approx(700)
    assert spec.label_at(12, 20) == "Left" and spec.label_at(44, 20) == "Right"
