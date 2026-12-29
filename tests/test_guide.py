"""The milling guide (`/guide`): its facts are complete and sourced, its numbers are the library's, and what it says
about gcodile is what gcodile does."""
import re
import urllib.request
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Point, box
from test_app import call, server  # noqa: F401  (server is a fixture)

import gcodile
from gcodile import Job, Stock, guide
from gcodile.config import load_machine, load_materials, load_tools
from gcodile.job import resolved
from gcodile.model import FINDING_CODES, Finding
from gcodile.ops import Pocket, Profile
from gcodile.problems import InputError
from gcodile.workflow.build import _jsonable

PAGE = (Path(gcodile.__file__).with_name("guide.html")).read_text(encoding="utf-8")


def test_page_is_self_contained_and_served_with_its_numbers(server):  # noqa: F811
    url, _ = server
    page = urllib.request.urlopen(url + "/guide").read().decode()
    assert page == PAGE and "<title>gcodile milling guide</title>" in page
    assert not re.search(r"""(src|href)=["'](https?:)?//""", page) and "<script src" not in page
    status, r = call(url, "/api/guide")
    assert status == 200 and r["mills"][0]["cutters"][0]["owned"]   # the owner's cutter is the one shown first
    assert 'href="/guide"' in urllib.request.urlopen(url + "/").read().decode()


def test_topics_are_sections_of_the_page_and_the_fault_finder_is_last():
    assert tuple(re.findall(r'<section id="(\w+)"', PAGE)) == guide.TOPICS
    assert guide.TOPICS[-1] == "faults" and all(f'href="#{t}"' in PAGE for t in guide.TOPICS)


def test_facts_are_sourced_and_point_at_things_that_exist():
    f = guide.facts()
    for name, r in f["chip"].items():
        assert 0 < r["low"] < r["high"] and f["provenance"][f"chip.{name}"]["flag"] == "VERIFY"
    assert set(f["cutters"]) <= set(load_tools("mill"))
    assert all(f"cutters.{t}" in f["provenance"] for t in f["cutters"])
    assert set(f["findings"]) <= set(FINDING_CODES) and set(f["findings"].values()) <= set(guide.TOPICS)
    for m in f["materials"].values():
        assert all(m[k] in range(4) for k in ("force", "heat", "wear", "tear"))
        assert "stock" not in m or m["stock"] in load_materials()
    for x in f["faults"].values():
        assert x["picture"] in ("chip", "bend", "spiral") and x["topic"] in guide.TOPICS and len(x["fixes"]) == 3
        assert x["bad"] != x["good"]


def test_numbers_are_the_library_values():
    tools = load_tools("mill")
    rows = guide.view()["mills"][0]["cutters"]
    cylindrical = [t for t in tools.values() if t.type != "vbit"]
    assert {(c["id"], c["preset"]) for c in rows} == {(t.id, k) for t in cylindrical for k in t.presets}
    for c in rows:
        p = tools[c["id"]].presets[c["preset"]]
        assert (c["rpm"], c["feed"], c["stepdown"]) == (p.rpm, p.feed, p.stepdown)
        assert c["chip"] == pytest.approx(p.feed / p.rpm / tools[c["id"]].flutes, abs=1e-4)


def test_guide_never_shows_a_feed_speed_or_depth_above_the_library():
    p = load_tools("mill")["flat-4mm-2f"].presets["wood"]   # the plain cutter of the fault pictures (REF in guide.html)
    for x in guide.facts()["faults"].values():
        for state in (x["bad"], x["good"]):
            assert state.get("feed", 0) <= p.feed and state.get("rpm", 0) <= p.rpm and state.get("depth", 0) <= p.stepdown
    assert '$("c-rpm").max = C.rpm' in PAGE and '$("c-feed").max = C.feed' in PAGE and '$("d-ap").max = C.stepdown' in PAGE


def _turn(op) -> float:
    """Signed area of the moves at the deepest level: > 0 is counter-clockwise."""
    job = resolved(Job("turn", load_machine("shapeoko-3-xxl"), Stock(100, 90, 6), [op]))
    moves = job.operations[0].generate(job).moves
    deep = min(m.z for m in moves)
    pts = np.array([(m.x, m.y) for m in moves if m.z == deep])
    return float(np.sum(pts[:-1, 0] * pts[1:, 1] - pts[1:, 0] * pts[:-1, 1]) / 2)


def _climb_share(op) -> float:
    """How much of the cut climbs at the wall that stays: 1 = all, 0 = none (all conventional). A clockwise tooth on
    the part's side of the cutter climbs when the part lies on the right of travel."""
    job = resolved(Job("turn", load_machine("shapeoko-3-xxl"), Stock(100, 90, 6), [op]))
    moves = job.operations[0].generate(job).moves
    deep, r = min(m.z for m in moves), job.tool(op.tool).radius
    keep = op.shape if isinstance(op, Profile) and op.side == "outside" else box(-50, -50, 150, 150).difference(op.shape)
    climb = total = 0.0
    for a, b in pairwise(moves):
        d = np.array([b.x - a.x, b.y - a.y])
        length = float(np.hypot(*d))
        if a.z != deep or b.z != deep or length < 0.1:
            continue
        mid, right = np.array([a.x + b.x, a.y + b.y]) / 2, np.array([d[1], -d[0]]) / length
        on_right, on_left = (keep.contains(Point(mid + side * (r + 0.1) * right)) for side in (1, -1))
        if on_right != on_left:
            total += length
            climb += length * on_right
    assert total > 40
    return climb / total


def test_direction_says_what_the_cutter_does():
    """Both names hold for outlines, holes, pocket walls and islands, and the default is what the guide says."""
    tool, shape = "flat-4mm-2f", box(20, 20, 60, 50)
    island = shape.difference(box(34, 30, 46, 40))
    ops = [lambda **k: Profile(shape, tool, depth=3, side="outside", **k),
           lambda **k: Profile(shape, tool, depth=3, side="inside", **k),
           lambda **k: Pocket(shape, tool, 3, **k), lambda **k: Pocket(island, tool, 3, **k)]
    for op in ops:
        assert _climb_share(op(direction="climb")) == 1 and _climb_share(op(direction="conventional")) == 0
        assert _climb_share(op()) == 0
        assert _turn(op(direction="climb")) * _turn(op()) < 0
    assert guide.facts()["direction"]["kept_edge"] == "conventional" == Profile(shape, tool, 3).direction
    with pytest.raises(InputError, match="direction"):
        _turn(ops[0](direction="Climb"))


def test_a_finding_keeps_its_code_on_the_way_to_the_app():
    assert _jsonable(Finding("WARNING", "too deep", "check.cut.too_deep"))["code"] == "check.cut.too_deep"
    assert _jsonable(Finding("INFO", "plain")) == {"level": "INFO", "text": "plain"}
