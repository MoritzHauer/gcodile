import importlib.util
from pathlib import Path

import numpy as np
import pytest

from gcodile import Stock, build, gcode, sim
from gcodile.check import check
from gcodile.config import load_machine, load_tools
from gcodile.post import _num
from gcodile.shapes import heart

ROOT = Path(__file__).resolve().parent.parent
MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
STOCK = Stock(100, 100, 6)
HEADER = "G21 G90\nG0 Z5\n"


def levels(code: str, **kw) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"ERROR": [], "WARNING": [], "INFO": []}
    tool = TOOLS["flat-4mm-2f"]
    for f in check(gcode.parse(code), MACHINE, kw.get("stock", STOCK), tool, tool.presets["wood"]):
        out[f.level].append(f.text)
    return out


def heart_job():
    spec = importlib.util.spec_from_file_location("heart", ROOT / "projects/heart/job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.job()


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
])
def test_checker_catches(code, expected, level):
    stock = Stock(100, 100, 30) if expected == "flute length" else STOCK
    assert any(expected in t for t in levels(code, stock=stock)[level]), levels(code, stock=stock)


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
        build(Job("x", "omtech-max1060", STOCK), tmp_path)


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
    assert any(ln.startswith("(AIR FRAME:") and "spindle off" in ln for ln in lines)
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
