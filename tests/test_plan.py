"""Material and tool library, milled result, nesting, plan and viewer. Synthetic shapes only."""
import dataclasses
import re

import numpy as np
import pytest
import shapely
from shapely.geometry import Point, Polygon, box

from gcodile import Job, Layer, Rotary, Stack, Stock, gcode, sim
from gcodile.__main__ import main
from gcodile.check import estimate_minutes
from gcodile.config import Material, load_machine, load_materials, load_tools
from gcodile.job import build_job
from gcodile.nest import Part, check_spacing, nest
from gcodile.ops import Pocket, Profile, Tabs
from gcodile.plan import machine_blank, make_plan, parts_of_stack
from gcodile.project import build_project
from gcodile.shapes import soften

MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
CUTS = dict(stepdown=2.5, feed=800, plunge=300)
LIBRARY = {"multiplex": Material("multiplex", "Plywood", "wood", (3.0, 4.0), (600.0, 1000.0))}  # no 8 mm here


def test_library_knows_what_the_owner_has():
    mats = load_materials()
    assert mats["multiplex"].thicknesses == (3.0, 4.0, 8.0) and mats["multiplex"].sheet == (600.0, 1000.0)
    assert "mdf" in mats and mats["mdf"].verify  # MDF sizes are not known yet
    assert {t for t, tool in TOOLS.items() if tool.owned} == {"flat-4mm-2f", "v-30deg-1f", "v-45deg-1f", "v-60deg-1f"}
    assert TOOLS["flat-4mm-2f"].flute_length == 22.0
    assert Stock(10, 10, 3, "multiplex").preset == "wood" and Stock(10, 10, 3, "foam").preset == "foam"


def test_estimate_counts_acceleration():
    no_accel = dataclasses.replace(MACHINE, mill=dataclasses.replace(MACHINE.mill, acceleration=None))
    line = gcode.parse("G21 G90\nG1 X100 F600\n")
    assert estimate_minutes(line, no_accel) * 60 == pytest.approx(10.0)
    # 400 mm/s² to 10 mm/s and back: 2 x 0.025 s ramps, of which half is lost
    assert estimate_minutes(line, MACHINE) * 60 == pytest.approx(10.025, abs=1e-3)
    # zigzag of 2.24 mm moves along (±2, 1): X limits the acceleration to 400 / 0.894 = 447 mm/s², each corner
    # is taken at 1.9 mm/s (junction deviation 0.01 mm), so a move takes 0.163 s instead of 0.134 s
    zigzag = gcode.parse("G21 G90\n" + "".join(f"G1 X{i % 2 * 2} Y{i} F1000\n" for i in range(1, 100)))
    ratio = estimate_minutes(zigzag, MACHINE) / estimate_minutes(zigzag, no_accel)
    assert ratio == pytest.approx(0.1634 / 0.1342, rel=0.01)


def test_milled_result_shows_what_the_cutter_cannot_reach(tmp_path):
    pocket = box(10, 10, 40, 40).union(box(40, 20, 52, 23))      # a 3 mm slot: the 4 mm cutter cannot enter
    outline = box(5, 5, 75, 55).difference(box(60, 45, 62, 55))  # a 2 mm notch in the outline
    ops = [Pocket(pocket, "flat-4mm-2f", 1.5, label="pocket"),
           Profile(outline, "flat-4mm-2f", 4.8, side="outside", tabs=Tabs(2), label="outline", **CUTS)]
    b = build_job(Job("t", "shapeoko-3-xxl", Stock(80, 60, 4, "multiplex"), operations=ops, parts=[outline]), tmp_path)
    m = b.milled
    edge = 1.5 * m.res  # the comparison keeps this far from every design edge
    want = {"pocket": pocket.difference(pocket.buffer(-2).buffer(2)).intersection(pocket.buffer(-edge)).area,
            "outline": outline.buffer(2).buffer(-2).difference(outline.buffer(edge)).area}
    got = {f.label: f.missed for f in m.features}
    assert got == pytest.approx(want, rel=0.1)  # the simulated G-code leaves exactly what the cutter cannot reach
    assert m.gouged_area == 0
    warnings = [f.text for f in m.findings if f.level == "WARNING"]
    assert len(warnings) == 2 and "pocket" in warnings[0] and "outline" in warnings[1]
    assert m.image.exists() and m.figure.exists() and m.view3d.exists()


def test_rounded_corners_are_no_warning(tmp_path):
    window = box(20, 15, 60, 45)  # four sharp inside corners
    ops = [Profile(window, "flat-4mm-2f", 3.8, side="inside", tabs=Tabs(2), label="window", **CUTS)]
    b = build_job(Job("t", "shapeoko-3-xxl", Stock(80, 60, 3, "multiplex"), operations=ops), tmp_path)
    [f] = b.milled.features
    assert 0 < f.missed < 4 and not [x for x in b.milled.findings if x.level == "WARNING"]


def test_rebuild_removes_files_of_other_tools(tmp_path):
    ops = [Pocket(box(10, 10, 30, 30), "flat-2mm-2f", 1.0), Profile(box(5, 5, 45, 35), "flat-4mm-2f", 3.8, **CUTS)]
    build_job(Job("j", "shapeoko-3-xxl", Stock(50, 40, 3, "multiplex"), operations=ops), tmp_path, view3d=False)
    assert {p.name for p in tmp_path.glob("*.nc")} == {"j_1_flat-2mm-2f.nc", "j_2_flat-4mm-2f.nc"}
    build_job(Job("j", "shapeoko-3-xxl", Stock(50, 40, 3, "multiplex"), operations=ops[1:]), tmp_path, view3d=False)
    assert {p.name for p in tmp_path.glob("*.nc")} == {"j.nc"}


def test_machine_blank_fits_work_and_clamping_area():
    assert machine_blank((600, 1000), MACHINE) == (600, 820)  # work area 820 x 820
    assert machine_blank((1000, 600), MACHINE) == (820, 600)
    assert machine_blank((300, 200), MACHINE) == (300, 200)


def frame(w, h, band):
    return soften(box(0, 0, w, h), 5).difference(box(band, band, w - band, h - band))


def test_nest_spaces_turns_and_fills_windows():
    parts = [Part("frame", "multiplex", 3, frame(200, 160, 20), [], 4.0),
             Part("long", "multiplex", 3, box(0, 0, 330, 40), [], 4.0),  # only fits the 300 mm board turned
             *[Part(f"small{i}", "multiplex", 3, box(0, 0, 40, 30), [], 4.0) for i in range(4)]]
    sheets, unplaced = nest(parts, (300, 400), margin=10, web=4)
    assert not unplaced and len(sheets) == 1
    [sheet] = sheets
    assert check_spacing(sheet, 10, 4) == []  # 10 mm from the edge, cutter + cutter + web apart
    where = {p.part.name: p for p in sheet.placements}
    assert where["long"].rotation in (90, 270)
    inside = Polygon(where["frame"].shape.exterior)
    assert any(inside.contains(where[f"small{i}"].shape) for i in range(4))  # nested in the window
    assert nest([Part("big", "multiplex", 3, box(0, 0, 500, 500), [], 4.0)], (300, 400))[1]  # fits no sheet


def plate_stack(**kw):
    plate = soften(box(0, 0, 90, 70), 4)
    return Stack("t", "shapeoko-3-xxl", [
        Layer("back", 4, plate),
        (Layer("disc", 3, Point(45, 35).buffer(28), motion=Rotary((45, 35), axle=6, seat="back"),
               pockets=[Pocket(Point(45, 52).buffer(6), "flat-2mm-2f", 1.0, label="dot")]),
         Layer("spacer", 4, plate)),
        Layer("front", 3, plate.difference(soften(box(20, 20, 70, 55), 4))),
        Layer("odd", 5, soften(box(0, 0, 30, 20), 3)),
    ], material="multiplex", **CUTS, **kw)


def test_plan_counts_sheets_tool_changes_and_what_is_missing(tmp_path):
    stack = plate_stack()
    planes, _ = stack.resolve()
    tools = {k: dataclasses.replace(t, owned=k == "flat-4mm-2f") for k, t in TOOLS.items()}
    plan = make_plan("t", MACHINE, parts_of_stack(stack, planes), tools, board=(240, 200), margin=10,
                     materials=LIBRARY)
    assert [(g.thickness, len(g.sheets)) for g in plan.groups] == [(3.0, 1), (4.0, 1), (5.0, 1)]
    assert {p.part.name for p in plan.loads[1].sheet.placements} == {"01-back", "03-spacer"}  # side by side
    load = plan.loads[0]
    assert {p.part.name for p in load.sheet.placements} == {"02-disc", "04-front"}
    for ld in plan.loads:
        ld.built = build_job(ld.job, tmp_path / ld.job.name, view3d=False)
    assert [o.tool.id for o in load.built.outputs] == ["flat-2mm-2f", "flat-4mm-2f"]  # pockets before cuts
    assert plan.tool_changes == 1 and len(plan.files) == 4  # 2 on the 3 mm sheet, 1 on each other
    assert plan.minutes == pytest.approx(sum(o.minutes for o in plan.files))
    texts = [f.text for f in plan.findings if f.level == "WARNING"]
    assert any("Plywood 5 mm: not in stock" in t for t in texts)
    assert any("flat-2mm-2f for 02-disc: not owned" in t for t in texts)
    assert not [f for f in plan.findings if f.level == "ERROR"]


def test_nested_sheet_cuts_every_part_and_keeps_a_web(tmp_path):
    """Simulation: on the sheet every part is cut free on its tabs, its face is untouched, and material
    stays between neighbours for the tabs to hold on to."""
    t = 4.0
    shape = soften(box(0, 0, 50, 40), 3).difference(Point(25, 20).buffer(8))
    ops = lambda: [Profile(Polygon(shape.interiors[0]), "flat-4mm-2f", t + 0.8, side="inside", tabs=Tabs(2),
                           label="hole", **CUTS),
                   Profile(Polygon(shape.exterior), "flat-4mm-2f", t + 0.8, side="outside", tabs=Tabs(3),
                           label="outline", **CUTS)]
    parts = [Part(f"p{i}", "multiplex", t, shape, ops(), 4.0) for i in range(3)]
    plan = make_plan("t", MACHINE, parts, TOOLS, board=(200, 120), margin=10, materials=LIBRARY)
    [ld] = plan.loads
    b = build_job(ld.job, tmp_path, view3d=False)
    assert not [f for o in b.outputs for f in o.findings if f.level == "ERROR"]
    h, (x0, _, y0, _) = sim.simulate(gcode.parse(b.outputs[0].nc.read_text()), ld.job.stock, TOOLS["flat-4mm-2f"])
    x, y = np.meshgrid(x0 + np.arange(h.shape[1]) * 0.2, y0 + np.arange(h.shape[0]) * 0.2)
    placed = [p.shape for p in ld.sheet.placements]
    for g in placed:
        assert np.all(h[shapely.contains_xy(g.buffer(-0.4), x, y)] == 0)              # face untouched
        kerf = shapely.contains_xy(g.exterior.buffer(4).difference(g.buffer(0.4)).buffer(-0.4), x, y)
        tab = np.isclose(h[kerf], -t + 1.5, atol=0.05)
        assert np.mean((h[kerf] < -t) | tab) > 0.98 and 0.05 < np.mean(tab) < 0.2      # cut through, on tabs
    a, c = sorted(placed, key=lambda g: g.bounds[0])[:2]
    gap = shapely.contains_xy(box(a.bounds[2] + 4.5, a.bounds[1] + 5, c.bounds[0] - 4.5, a.bounds[3] - 5), x, y)
    assert gap.any() and np.all(h[gap] == 0)                                           # the web stands


def test_project_build_writes_plan_and_a_self_contained_viewer(tmp_path):
    pb = build_project(plate_stack(), tmp_path, board=(240, 200))
    plan = (tmp_path / "PLAN.md").read_text()
    assert "## Sheet loads, in milling order" in plan and "5 mm: not in stock" in plan
    assert (tmp_path / "sheets" / pb.plan.loads[0].job.name / "SETUP.md").exists()
    page = pb.viewer.read_text()
    for tab in ("plan", "design", "layers", "sheets", "stack", "files"):
        assert f'<section id="tab-{tab}">' in page
    assert 'data-motion="rotary"' in page and "data:image/jpeg;base64," in page
    assert not re.search(r"""(src|href)=["'](https?:)?//""", page)  # no network: nothing is fetched
    assert "<script src" not in page and "<link rel=\"stylesheet\"" not in page


def test_cli_build_with_an_offcut(tmp_path):
    (tmp_path / "job.py").write_text(
        "from shapely.geometry import box\n"
        "from gcodile import Layer, Stack\n"
        "def job():\n"
        "    return Stack('two', 'shapeoko-3-xxl', [Layer('a', 4, box(0, 0, 40, 30)), Layer('b', 4, box(0, 0, 40, 30))],\n"
        "                 material='multiplex')\n")
    assert main(["build", str(tmp_path), "--sheet", "120x90", "--no-viewer"]) == 0
    out = tmp_path / "out"
    assert (out / "PLAN.md").exists() and not (out / "viewer.html").exists()
    assert len(list((out / "sheets").iterdir())) == 1  # both on one 120 x 90 offcut
