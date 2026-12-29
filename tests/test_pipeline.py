import importlib.util
from pathlib import Path

import numpy as np
import pytest

from gcodile import Stock, build, gcode, sim
from gcodile.check import check
from gcodile.config import load_machine, load_tools
from gcodile.job import resolved
from gcodile.post import _num
from gcodile.shapes import heart

ROOT = Path(__file__).resolve().parent.parent
MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
STOCK = Stock(100, 100, 6)
HEADER = "G21 G90\nG0 Z5\n"


def levels(code: str, **kw) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"ERROR": [], "WARNING": [], "INFO": []}
    tool = TOOLS[kw.get("tool", "flat-4mm-2f")]
    for f in check(gcode.parse(code), MACHINE, kw.get("stock", STOCK), tool, tool.presets["wood"]):
        out[f.level].append(f.text)
    return out


def heart_job():
    spec = importlib.util.spec_from_file_location("heart", ROOT / "projects/heart/job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return resolved(mod.job())


def test_heart_size():
    minx, miny, maxx, maxy = heart(75).bounds
    assert (minx, miny) == pytest.approx((0, 0))
    assert maxx - minx == pytest.approx(75)
    assert 60 < maxy - miny < 75


def test_heart_builds_clean(tmp_path):
    [out] = build(heart_job(), tmp_path)
    assert not [f for f in out.findings if f.level == "ERROR"]
    prog = gcode.parse(out.nc.read_text())
    z = prog.points()[:, 2]
    assert z.min() == pytest.approx(-8.8)
    # 4 even passes of 2.2 mm, no thin last pass
    assert sorted({round(v, 3) for v in z if v < 0 and abs(v / 2.2 - round(v / 2.2)) < 1e-6}) == [-8.8, -6.6, -4.4, -2.2]
    feeds = {s.feed for s in prog.segments if not s.rapid}
    assert max(feeds) == 800 and min(feeds) == 300  # cautious first-run values, not the table's 1000
    assert (tmp_path / "SETUP.md").exists() and (tmp_path / "heart.svg").exists()


def test_heart_has_tabs_and_cuts_through(tmp_path):
    job = heart_job()
    [out] = build(job, tmp_path)
    h, _ = sim.simulate(gcode.parse(out.nc.read_text()), job.stock, out.tool)
    tab_top = -job.stock.thickness + 1.5
    assert np.isclose(h, tab_top, atol=0.05).sum() > 500   # bridges remain
    assert (h < -job.stock.thickness).sum() > 5000         # rest is cut through


def test_first_move_lifts_z_before_xy(tmp_path):
    [out] = build(heart_job(), tmp_path)
    seg = gcode.parse(out.nc.read_text()).segments[0]
    assert seg.rapid and seg.start[:2] == seg.end[:2] and seg.end[2] > 0


@pytest.mark.parametrize("code, expected, level", [
    (HEADER + "G1 X10 Y10 F500\nG1 Z-7.5\nG0 Z5\n", "spoilboard", "ERROR"),
    (HEADER + "G0 X10 Y10\nG0 Z-1\n", "rapid move", "ERROR"),
    (HEADER + "G1 Z-1 F500\nG0 X20\n", "rapid move", "ERROR"),
    ("G90\nG0 Z5\nG1 X10 F500\n", "G21", "ERROR"),
    (HEADER + "G1 X10 Y10 Z-1 F5000\nG0 Z5\n", "machine limit", "ERROR"),
    (HEADER + "G0 X150 Y10\nG1 Z-1 F500\nG0 Z5\n", "leaves the stock", "ERROR"),
    (HEADER + "G1 X10 Z-23 F500\nG0 Z5\n", "flute length", "ERROR"),  # the 4 mm cutter is 22 mm long
    # a groove that leaves 0.3 mm of the 6 mm stock: through on a thinner sheet (a magnet would show)
    (HEADER + "G0 X20 Y20\nG1 Z-2.9 F300\nG1 X60 F500\nG1 Z-5.7 F300\nG1 X20 F500\nG0 Z5\n", "pocket floor",
     "WARNING"),
    # below X0 or Y0: GRBL soft limits stop the job when the zero sits near the front-left limit
    (HEADER + "G0 X-3 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n", "below X0 or Y0 (smallest X -3.000", "ERROR"),
    (HEADER + "G0 X10 Y10\nG1 Z-1 F300\nG1 Y-0.5 F500\nG0 Z5\n", "Y -0.500 mm), first on line 5", "ERROR"),
    # the arc's ends lie on Y 5, its bulge reaches Y -5
    (HEADER + "G0 X10 Y5\nG1 Z-1 F300\nG3 X30 Y5 I10 J0 F500\nG0 Z5\n", "Y -5.000 mm), first on line 5", "ERROR"),

    # a line longer than the sender lets through at once: 71 characters, a comment
    (HEADER + "(" + "x" * 69 + ")\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
     "line 3 is 71 characters long (limit 70)", "ERROR"),
    # a V-bit that goes 1.2 mm into uncut wood in one pass, and one sent deeper than its cutting edge reaches
    (HEADER + "G0 X10 Y10\nG1 Z-1.2 F50\nG1 X30 F180\nG0 Z5\n", "the V-bit removes 1.20 mm at once", "WARNING"),
    (HEADER + "G0 X10 Y10\nG1 Z-5.9 F50\nG0 Z5\n", "is deeper than v-30deg-1f cuts (5.55 mm", "ERROR"),
])
def test_checker_catches(code, expected, level):
    stock = Stock(100, 100, 30) if expected == "flute length" else STOCK
    kw = {"stock": stock, "tool": "v-30deg-1f" if "V-bit" in expected or "v-30deg" in expected else "flat-4mm-2f"}
    assert any(expected in t for t in levels(code, **kw)[level]), levels(code, **kw)


def test_checker_rejects_arcs_the_controller_does_not_run():
    from dataclasses import replace
    code = HEADER + "G0 X10 Y5\nG1 Z-1 F300\nG3 X30 Y5 I10 J10 F500\nG0 Z5\n"
    tool = TOOLS["flat-4mm-2f"]
    assert MACHINE.as_mill().arcs  # Grbl runs them
    assert not [f for f in check(gcode.parse(code), MACHINE, STOCK, tool) if "G2/G3" in f.text]
    no_arcs = replace(MACHINE, mill=replace(MACHINE.as_mill(), arcs=False))
    found = [f for f in check(gcode.parse(code), no_arcs, STOCK, tool) if "G2/G3" in f.text]
    assert [f.level for f in found] == ["ERROR"]


def test_checker_accepts_moves_on_x0_and_y0():
    on_zero = HEADER + "G0 X0 Y10\nG1 Z-1 F300\nG3 X20 Y10 I10 J0 F500\nG1 Y0\nG0 Z5\n"  # the arc touches Y0
    assert not any("below X0" in t for t in levels(on_zero)["ERROR"])
    tiny = HEADER + "G0 X-0.0005 Y-0.001\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n"  # within 0.001 mm: rounding
    assert not any("below X0" in t for t in levels(tiny)["ERROR"])


def test_checker_accepts_lines_of_70_characters():
    code = HEADER + "(" + "x" * 68 + ")\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n"
    assert max(gcode.parse(code).lengths) == 70
    assert not any("characters long" in t for t in levels(code)["ERROR"])


def test_every_written_line_is_short(tmp_path):
    from shapely.geometry import box

    from gcodile import Job, Layer, Stack
    from gcodile.gcode import MAX_LINE
    from gcodile.ops import Profile
    long_name = "a-very-long-layer-name-that-goes-on-and-on-and-on-well-past-seventy-characters"
    stack = Stack("t", MACHINE, [Layer(long_name, 4, box(0, 0, 60, 40))], air_frame=True)
    plain = resolved(Job(name=long_name, machine=MACHINE, stock=Stock(100, 80, 6), air_frame=True,
                operations=[Profile(box(10, 10, 70, 50), tool="flat-4mm-2f", depth=6.8, side="outside",
                                    label="outline " * 12)]))
    built = [*build(heart_job(), tmp_path / "heart"), *build(stack.layer_job(stack.planes[0], 1)[0], tmp_path / "layer"),
             *build(plain, tmp_path / "plain")]
    assert len(built) == 3
    for out in built:
        text = out.nc.read_text()
        assert max(len(line) for line in text.splitlines()) <= MAX_LINE, out.nc
        assert "AIR FRAME" in text or "heart" in out.nc.name
        assert not [f for f in out.findings if "characters long" in f.text]
    head = (tmp_path / "layer").glob("*.nc").__next__().read_text().splitlines()
    assert sum(line.startswith("(") for line in head[:12]) > 5  # the long comments, wrapped


def test_climb_leaves_the_same_part_and_the_setup_sheet_warns(tmp_path):
    """Climb runs the walls the other way round: the simulated floor is the same, and SETUP.md asks for a test cut."""
    from shapely.geometry import box

    from gcodile import Job
    from gcodile.ops import Pocket, Profile, Tabs
    floors = {}
    for way in ("conventional", "climb"):
        job = resolved(Job(name=way, machine=MACHINE, stock=Stock(100, 80, 6), operations=[
            Pocket(box(25, 20, 55, 40), "flat-4mm-2f", 3, direction=way),
            Profile(box(10, 10, 70, 50), "flat-4mm-2f", depth=6.8, tabs=Tabs(4, 6.0, 1.5), direction=way)]))
        [out] = build(job, tmp_path / way)
        assert not [f for f in out.findings if f.level == "ERROR"]
        floors[way], _ = sim.simulate(gcode.parse(out.nc.read_text()), job.stock, out.tool, res=0.25)
        assert ("test cut" in (tmp_path / way / "SETUP.md").read_text()) == (way == "climb")
    a, b = floors["conventional"], floors["climb"]
    assert (a < -6).any() and np.mean(np.abs(a - b) > 0.01) < 0.02   # only the tabs' slopes may differ


def test_arc_extremes_are_points():
    prog = gcode.parse("G21 G90\nG0 X10 Y5\nG3 X30 Y5 I10 J0 F500\n")
    assert prog.points()[:, 1].min() == pytest.approx(-5)


def test_holding_tabs_are_no_thin_floor(tmp_path):
    [out] = build(heart_job(), tmp_path)  # the cut climbs onto its tabs: slopes, not floors
    assert not any("pocket floor" in f.text for f in out.findings)
    deep = HEADER + "G0 X20 Y20\nG1 Z-2.9 F300\nG1 X60 F500\nG1 Z-5.2 F300\nG1 X20 F500\nG0 Z5\n"
    assert not any("pocket floor" in t for t in levels(deep)["WARNING"])  # 0.8 mm is left: fine


def test_checker_measures_depth_per_pass():
    too_deep = HEADER + "G0 X10 Y10\nG1 Z-6 F300\nG1 X50 F500\nG0 Z5\n"
    assert any("deep in one pass" in w for w in levels(too_deep)["WARNING"])
    two_passes = HEADER + "G0 X10 Y10\nG1 Z-2 F300\nG1 X50 F500\nG1 Z-4 F300\nG1 X10 F500\nG0 Z5\n"
    found = levels(two_passes)
    assert not any("deep in one pass" in w for w in found["WARNING"])
    assert any("Deepest cut per pass 2.00 mm" in i for i in found["INFO"])


def test_vertical_retract_is_ok():
    assert not levels(HEADER + "G0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n")["ERROR"]


def test_arc_parsing():
    prog = gcode.parse("G21 G90\nG0 X10 Y0\nG3 X0 Y10 I-10 J0 F500\n")
    pts = prog.points()
    assert pts[-1][:2] == pytest.approx((0, 10))
    assert np.hypot(pts[1:, 0], pts[1:, 1]) == pytest.approx(10, abs=1e-6)


@pytest.mark.parametrize("r", [0.3, 1.0, 5.0, 100.0])
@pytest.mark.parametrize("move", ["G2", "G3"])
def test_arc_chords_stay_within_the_tolerance(r, move):
    """Small radii too: every chord the parser makes of an arc lies at most CHORD_TOL inside it, so the checker
    judges the arc and not a coarser polygon (a fixed 0.5 mm step was 0.1 mm off at r = 0.3 mm)."""
    sign = -1 if move == "G2" else 1
    # three quarters of a circle around (10, 10), from its right to its bottom (G3) or top (G2), going down in Z
    prog = gcode.parse(f"G21 G90\nG0 X{10 + r} Y10\nG1 Z-1 F100\n{move} X10 Y{10 - sign * r} Z-1.5 I{-r} J0 F500\n")
    arc = [s for s in prog.segments if s.line == 4]
    a, b = np.array([s.start for s in arc]), np.array([s.end for s in arc])
    assert np.hypot(a[:, 0] - 10, a[:, 1] - 10) == pytest.approx(r, abs=1e-9)  # every point on the arc
    mid = (a + b) / 2
    inside = r - np.hypot(mid[:, 0] - 10, mid[:, 1] - 10)
    assert inside.max() <= gcode.CHORD_TOL + 1e-12
    swept = np.unwrap(np.arctan2(b[:, 1] - 10, b[:, 0] - 10) - np.arctan2(a[:, 1] - 10, a[:, 0] - 10))
    assert sign * swept.sum() == pytest.approx(1.5 * np.pi)  # the right way round
    assert b[-1][2] == pytest.approx(-1.5) and np.all(np.diff(np.r_[a[:, 2], -1.5]) <= 0)  # Z linear along it


def test_machine_profiles_load():
    from gcodile.config import load_machine, machine_ids
    ids = machine_ids()
    assert {"shapeoko-3-xxl", "omtech-max1060", "cloudray-mp60"} <= set(ids)
    for mid in ids:
        m = load_machine(mid)
        assert (m.mill is not None) == (m.kind == "mill")
        assert (m.laser is not None) == (m.kind == "laser")
    with pytest.raises(KeyError, match="known: "):
        load_machine("nope")


def test_laser_job_is_not_built_by_the_mill_pipeline(tmp_path):
    from gcodile import Job
    with pytest.raises(NotImplementedError):
        build(resolved(Job("x", "omtech-max1060", STOCK)), tmp_path)


def test_gcode_spindle_control(tmp_path):
    import dataclasses
    job = heart_job()
    job.machine = dataclasses.replace(
        job.machine, mill=dataclasses.replace(job.machine.mill, spindle_control="gcode"))
    [out] = build(job, tmp_path)
    text = out.nc.read_text()
    assert "M3 S24000" in text and "M5" in text
    assert not [f for f in out.findings if f.level == "ERROR"]


def test_rpm_outside_spindle_range():
    code = HEADER + "M3 S30000\nG1 X10 F500\n"
    assert any("outside" in e for e in levels(code)["ERROR"])


def test_checker_catches_manual_spindle_rpm_without_duplicates():
    from dataclasses import replace

    tool = TOOLS["flat-4mm-2f"]
    manual_prog = gcode.parse(HEADER + "G0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n")
    assert MACHINE.as_mill().spindle_control == "manual"
    bad = [f for f in check(manual_prog, MACHINE, STOCK, tool, tool.presets["wood"], rpm=30000)
           if f.code == "check.spindle.out_of_range"]
    assert len(bad) == 1 and bad[0].level == "ERROR"
    ok = [f for f in check(manual_prog, MACHINE, STOCK, tool, tool.presets["wood"], rpm=24000)
          if f.code == "check.spindle.out_of_range"]
    assert not ok

    gcode_machine = replace(MACHINE, mill=replace(MACHINE.as_mill(), spindle_control="gcode"))
    gcode_prog = gcode.parse(HEADER + "M3 S30000\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n")
    gcode_bad = [f for f in check(gcode_prog, gcode_machine, STOCK, tool, tool.presets["wood"], rpm=30000)
                 if f.code == "check.spindle.out_of_range"]
    assert len(gcode_bad) == 1 and gcode_bad[0].level == "ERROR"


def test_air_frame_is_off_by_default(tmp_path):
    [out] = build(heart_job(), tmp_path)
    text = out.nc.read_text()
    assert "AIR FRAME" not in text and "G4" not in text  # the Shapeoko switches its spindle by hand: no wait at all


def frame_lines(text: str) -> list[str]:
    """The G-code from the first lift to the end of the air frame."""
    lines = [ln for ln in text.splitlines() if not ln.startswith("(")]
    start = lines.index("G21 G90 G17 G94") + 1
    return lines[start:lines.index("G4 P3") + 1]


def test_air_frame_traces_the_cut_bounds_above_the_stock(tmp_path):
    job = heart_job()
    job.air_frame = True
    [out] = build(job, tmp_path)
    text = out.nc.read_text()
    assert "AIR FRAME" in text and "press STOP" in text
    # the Shapeoko's spindle is switched on by hand: it may run during the frame, so the file must not claim otherwise
    assert "spindle off" not in text.lower() and "the spindle runs if it was switched on" in text
    prog = gcode.parse(text)
    cut = [s for s in prog.segments if not s.rapid and min(s.start[2], s.end[2]) < 0]
    xy = np.array([p[:2] for s in cut for p in (s.start, s.end)])
    x0, y0 = xy.min(axis=0)
    x1, y1 = xy.max(axis=0)
    feed = next(s.feed for s in cut if s.start[:2] != s.end[:2])
    n = lambda v: _num(float(v))
    assert frame_lines(text) == ["G0 Z5", f"G0 X{n(x0)} Y{n(y0)}", "G0 Z3", f"G1 X{n(x1)} F{n(feed)}",
                                 f"G1 Y{n(y1)}", f"G1 X{n(x0)}", f"G1 Y{n(y0)}", "G0 Z5", "G4 P3"]
    # the frame cuts nothing (never below Z3) and the job after it is the same as without it
    wait = text.splitlines().index("G4 P3") + 1
    assert min(s.end[2] for s in prog.segments if s.line < wait) == pytest.approx(3)
    assert not [f for f in out.findings if f.level == "ERROR"]
    job.air_frame = False
    [plain] = build(job, tmp_path / "plain")
    h_framed, _ = sim.simulate(prog, job.stock, out.tool)
    h_plain, _ = sim.simulate(gcode.parse(plain.nc.read_text()), job.stock, plain.tool)
    assert np.array_equal(h_framed, h_plain)


def test_air_frame_comes_before_the_spindle_starts(tmp_path):
    import dataclasses
    job = heart_job()
    job.air_frame = True
    job.machine = dataclasses.replace(
        job.machine, mill=dataclasses.replace(job.machine.mill, spindle_control="gcode"))
    [out] = build(job, tmp_path)
    lines = out.nc.read_text().splitlines()
    comments = " ".join(ln[1:-1] for ln in lines if ln.startswith("("))  # long comments are wrapped
    assert "AIR FRAME:" in comments and "spindle off" in comments
    assert lines.index("G4 P3") < lines.index("M3 S24000") < len(lines) - 1 - lines[::-1].index("G4 P3")


def test_check_cli_passes_a_file_with_the_air_frame(tmp_path, capsys):
    from gcodile.__main__ import main
    job = heart_job()
    job.air_frame = True
    [out] = build(job, tmp_path)
    st = job.stock
    assert main(["check", str(out.nc), "--machine", "shapeoko-3-xxl", "--tool", out.tool.id,
                 "--stock", f"{st.size_x:g}x{st.size_y:g}x{st.thickness:g}"]) == 0
    assert "ERROR" not in capsys.readouterr().out
