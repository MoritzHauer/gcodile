"""`gcodile inlay --outline`: the outline a pair can really have, from the pair's own section geometry."""
import json
import math
import subprocess
import sys

import pytest
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from gcodile.config import load_tools
from gcodile.inlay import Sections, check_outline, flat_tip_sections
from gcodile.inlay_model import TIP_MARGIN, InlayProblem, VProfile, read_inlay
from gcodile.inlay_outline import make_outline, outline_shape

V30 = VProfile.from_tool(load_tools("mill")["v-30deg-1f"])


def leaf(stem=0.12, point=(50, 30.0), hole=True):
    """A round leaf with a point tapering to nothing, a stem `stem` mm wide and a square hole."""
    body = Point(30, 30).buffer(8, quad_segs=16)
    spike = Polygon([(37.858, 31.5), point, (37.858, 28.5)])
    parts = [body, spike]
    if stem:
        parts.append(Polygon([(22.5, 30 + stem / 2), (12, 30 + stem / 2), (12, 30 - stem / 2), (22.5, 30 - stem / 2)]))
    shape = unary_union(parts)
    return [[round(x, 4), round(y, 4)] for x, y in shape.exterior.coords[:-1]], (
        [[[28, 28], [32, 28], [32, 32], [28, 32]]] if hole else [])


def pair(*shapes, vbit="v-30deg-1f", thickness=0):
    regions = [{"label": label, "source_id": sid, "outer": outer, "holes": holes} for label, sid, (outer, holes) in shapes]
    return {"format": "gcodile-inlay", "version": 1, "name": "leaf", "machine": "shapeoko-3-xxl", "stock_xy": [80, 62],
            "base_thickness": thickness, "plug_thickness": thickness, "vbit": vbit, "clear_tool": "flat-4mm-2f",
            "cut_carrier": True, "pocket_depth": 0, "glue_gap": 0.2, "backing_gap": 1.0, "regions": regions}


def polygons(shape):
    return unary_union([Polygon(r["outer"], r["holes"]) for r in shape["regions"]])


def test_thin_point_is_refused_but_its_outline_passes_the_pair_checks():
    data = pair(("Leaf", "path690", leaf()))
    answer = make_outline(data)
    # the drawing itself stays refused, in the pair's own words
    assert answer["drawing"][0]["code"] == "FEATURE_TOO_THIN"
    assert answer["ok"] and not answer["problems"]
    [shape] = answer["shapes"]
    assert shape["source_id"] == "path690" and shape["label"] == "Leaf"
    made = polygons(shape)
    drawn = read_inlay(data, boards=False).shape
    # the stem (10 mm outside the body, 0.12 mm wide) is lost entirely, the point is rounded where it gets
    # narrower than 0.3 mm
    assert shape["loss_mm"] == pytest.approx(10.0, abs=0.05)
    assert made.bounds[0] == pytest.approx(22.0, abs=0.01)
    assert 48.5 < made.bounds[2] < 49.0
    # Nothing is added outside the drawing except where the tip fills an inward corner. A round cutter of
    # radius r reaches no further into a corner than the drawing closed by r (buffer +r, then -r); r here is
    # half the 0.3 mm the opening uses, which is more than the 0.1 mm tip radius. The 0.5 µm allows for the
    # 6-decimal coordinates and the arcs as chords, a thousandth of what the pair lets an outline change.
    r = (V30.tip + TIP_MARGIN) / 2
    reach = drawn.buffer(r, quad_segs=64).buffer(-r, quad_segs=64)
    assert made.difference(reach.buffer(0.0005)).area == 0
    assert 0 < shape["fill_mm"] <= r * (2 ** 0.5 - 1) + 0.002          # a square corner filled by radius r
    assert len(made.interiors) == 1      # the hole stays a hole
    losses = [n for n in answer["notes"] if n["code"] == "OUTLINE_LOSS"]
    assert len(losses) == 2 and "loses up to 9.99 mm near X12" in losses[0]["text"]
    assert "cannot be cut with this tip" in losses[0]["text"]
    assert answer["notes"][-1]["code"] == "OUTLINE_PASSES"


def test_outline_is_the_pairs_common_section_and_reads_back_unchanged():
    data = pair(("Leaf", "a", leaf()))
    spec = read_inlay(data, boards=False)
    made = outline_shape(spec.shape, V30)
    # what both halves are cut to, for the outline as a drawing, is the outline itself
    again = flat_tip_sections(made, V30, 0.0).common
    assert made.symmetric_difference(again).area / made.length < 0.0005
    # read back as a pair.json drawing, it is the same shape and passes the pair's outline checks
    back = make_outline(pair(("Leaf", "a", ([list(p) for p in made.exterior.coords[:-1]],
                                            [[list(p) for p in h.coords[:-1]] for h in made.interiors]))))
    assert back["drawing"] == [] and back["ok"]
    spec2 = read_inlay(pair(("x", "a", ([list(p) for p in made.exterior.coords[:-1]],
                                       [[list(p) for p in h.coords[:-1]] for h in made.interiors]))), boards=False)
    assert spec2.shape.symmetric_difference(made).area < 1e-6
    check_outline(spec2, V30, Sections(spec2.shape, V30))


def test_sharp_point_alone_is_rounded_to_what_the_tip_cuts():
    # no stem: a point too sharp for the tip is refused as corner loss; the outline rounds it off
    data = pair(("Leaf", "a", leaf(stem=0, hole=False)))
    answer = make_outline(data)
    assert answer["drawing"][0]["code"] in ("INLAY_CORNER_LOSS", "FEATURE_TOO_THIN")
    assert answer["ok"]
    [loss] = [n for n in answer["notes"] if n["code"] == "OUTLINE_LOSS"]
    assert loss["at"][0] == pytest.approx(50, abs=0.05)


def test_a_shape_too_thin_everywhere_gets_no_outline_and_says_so():
    line = ([[10, 10], [30, 10], [30, 10.12], [10, 10.12]], [])
    answer = make_outline(pair(("Leaf", "a", leaf()), ("Hair", "b", line)))
    assert [s["source_id"] for s in answer["shapes"]] == ["a"]
    gone = [n for n in answer["notes"] if n["code"] == "OUTLINE_GONE"]
    assert gone and gone[0]["label"] == "Hair" and "0.3 mm" in gone[0]["text"]
    only = make_outline(pair(("Hair", "b", line)))
    assert not only["ok"] and only["shapes"] == []


def test_unchanged_drawing_and_each_shape_keeps_its_own_outline():
    square = ([[10, 10], [20, 10], [20, 20], [10, 20]], [])
    disc = ([[45 + 4 * math.cos(k * math.pi / 16), 40 + 4 * math.sin(k * math.pi / 16)] for k in range(32)], [])
    answer = make_outline(pair(("Square", "s", square), ("Disc", "d", disc)))
    assert answer["ok"] and answer["drawing"] == []
    assert [s["source_id"] for s in answer["shapes"]] == ["s", "d"]
    assert polygons(answer["shapes"][0]).bounds == pytest.approx((10, 10, 20, 20), abs=1e-6)
    assert [n["code"] for n in answer["notes"][:2]] == ["OUTLINE_SMALL", "OUTLINE_SMALL"]


def test_outline_still_refused_keeps_a_clear_refusal(monkeypatch):
    import gcodile.inlay_outline as mod

    def refuse(spec, profile, sections):
        raise InlayProblem("FEATURE_TOO_THIN", "Leaf", (1, 2), shape="Leaf", width="0.29", tip="0.2", needed="0.3")

    monkeypatch.setattr(mod, "check_outline", refuse)
    answer = make_outline(pair(("Leaf", "a", leaf())))
    assert not answer["ok"] and answer["shapes"]
    assert answer["problems"][0]["text"].startswith("The outline still cannot be made: 'Leaf' has a 0.29 mm line")
    assert all(n["code"] != "OUTLINE_PASSES" for n in answer["notes"])


def test_outline_needs_no_thickness_but_the_pair_does():
    data = pair(("Leaf", "a", leaf()))
    with pytest.raises(InlayProblem, match="Enter the measured thickness"):
        read_inlay(data)
    assert make_outline(data)["shapes"]
    assert read_inlay(data, boards=False).base_thickness == 0


def test_command_line(tmp_path):
    f = tmp_path / "pair.json"
    f.write_text(json.dumps(pair(("Leaf", "a", leaf()))))
    run = subprocess.run([sys.executable, "-m", "gcodile", "inlay", str(f), "--outline", "--json"],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["shapes"][0]["source_id"] == "a"
    assert not list(tmp_path.iterdir())[1:]      # no files written
    plain = subprocess.run([sys.executable, "-m", "gcodile", "inlay", str(f), "--outline"], capture_output=True, text=True)
    assert plain.stdout.startswith("Outline made") and "0.12 mm line" in plain.stdout
    missing = subprocess.run([sys.executable, "-m", "gcodile", "inlay", str(f)], capture_output=True, text=True)
    assert missing.returncode == 2 and "--out is required" in missing.stderr
