"""What a V-carving tells about its own result: strokes it leaves uncut, open paths it leaves out, and no file
at all when nothing is left to cut. Inputs without such problems carve exactly as before."""
import hashlib
import importlib.util
from pathlib import Path

import pytest
from shapely import affinity
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, box

from gcodile.__main__ import main
from gcodile.config import Stock, load_machine
from gcodile.job import Job, build_job, resolved, toolpaths_of
from gcodile.post import to_gcode
from gcodile.problems import InputError
from gcodile.shapes import text
from gcodile.vcarve import VCarve, VEngrave

ROOT = Path(__file__).resolve().parent.parent
VBIT = "v-60deg-1f"      # 0.2 mm flat tip


def _job(region, *ops, name="t") -> Job:
    _, _, x1, y1 = region.bounds
    return resolved(Job(name, load_machine("shapeoko-3-xxl"), Stock(x1 + 10, y1 + 10, 12, material="multiplex"), list(ops)))


def _findings(region, **kw):
    op = VCarve(region, VBIT, 2.5, clear_floor=False, **kw)
    return op.plan(_job(region, op)).toolpaths[-1].findings


def _codes(found, code):
    return [f for f in found if f.code == code]


def test_strokes_narrower_than_the_flat_tip_are_named():
    bars = MultiPolygon([box(5 + 6 * i, 5, 5 + 6 * i + w, 35) for i, w in enumerate((0.15, 0.3, 0.6, 1.2))])
    [w] = _codes(_findings(bars), "build.vcarve.thin_skipped")
    assert w.level == "WARNING" and w.value == 1
    assert "1 stroke narrower than the 0.20 mm flat tip of v-60deg-1f is not cut: " in w.text
    assert "X5.1 Y20.0 (at most 0.15 mm wide)" in w.text


def test_a_wall_thinner_than_the_tip_is_one_uncut_stroke():
    frame = box(25, 5, 45, 25).difference(box(25.05, 5.05, 44.95, 24.95))
    region = MultiPolygon([box(5, 5, 15, 15), frame])
    [w] = _codes(_findings(region), "build.vcarve.thin_skipped")
    assert w.value == 1 and "X25.0 Y15.0 (at most 0.06 mm wide)" in w.text   # the corners hold 0.06 mm


def test_shapes_wide_enough_and_sharp_corners_warn_nothing():
    star = Polygon([(20, 5), (23, 15), (35, 17), (24, 22), (26, 35), (20, 26), (14, 35), (16, 22), (5, 17),
                    (17, 15)])
    assert _findings(MultiPolygon([star, box(40, 5, 41, 35)])) == []


def test_open_paths_are_left_out_with_a_warning():
    region = GeometryCollection([box(5, 5, 15, 15), LineString([(20, 5), (30, 10), (40, 5)])])
    [w] = _codes(_findings(region), "build.vcarve.open_path")
    assert w.level == "WARNING" and w.value == 1 and "starting at X20.0 Y5.0" in w.text


def test_warnings_reach_the_files_findings_and_the_setup_sheet(tmp_path, capsys):
    bars = MultiPolygon([box(5, 5, 5.15, 35), box(10, 5, 12, 35)])
    built = build_job(_job(bars, VCarve(bars, VBIT, 2.5, clear_floor=False)), tmp_path, view3d=False)
    [o] = built.outputs
    assert [f.code for f in o.findings if f.code == "build.vcarve.thin_skipped"] == ["build.vcarve.thin_skipped"]
    assert "narrower than the 0.20 mm flat tip" in (tmp_path / "SETUP.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("region", [box(5, 5, 35, 5.1), LineString([(5, 5), (20, 15), (35, 5)])],
                         ids=["too-thin", "open-line"])
def test_nothing_to_cut_is_an_error_and_writes_no_file(tmp_path, region):
    job = _job(region, VCarve(region, VBIT, 2.5, clear_floor=False), name="empty")
    with pytest.raises(InputError, match="nothing to cut with v-60deg-1f, so no file is made") as e:
        build_job(job, tmp_path, view3d=False)
    assert e.value.code == "build.vcarve.empty"
    assert not list(tmp_path.glob("*.nc"))


def test_nothing_to_cut_on_the_command_line(tmp_path, capsys):
    folder = tmp_path / "empty"
    folder.mkdir()
    (folder / "job.py").write_text(
        "from shapely.geometry import box\nfrom gcodile import Job, Stock\nfrom gcodile.vcarve import VEngrave\n\n"
        "def job():\n    return Job(name='empty', machine='shapeoko-3-xxl', stock=Stock(40, 20, 12),\n"
        "               operations=[VEngrave(box(5, 5, 35, 5.1), 'v-60deg-1f')])\n", encoding="utf-8")
    assert main(["build", str(folder)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("[ERROR] V engraving: nothing to cut") and "Traceback" not in err
    assert not list(folder.rglob("*.nc"))


def test_vengrave_passes_the_warnings_on():
    bars = MultiPolygon([box(5, 5, 5.15, 35), box(10, 5, 11, 35)])
    tp = VEngrave(bars, VBIT).generate(_job(bars))
    assert [f.code for f in tp.findings] == ["build.vcarve.thin_skipped"]


# ---------------------------------------------------------------- unchanged output

def test_heart_gcode_is_unchanged():
    spec = importlib.util.spec_from_file_location("heart_job", ROOT / "projects/heart/job.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    job = resolved(mod.job())
    tps, _ = toolpaths_of(job)
    assert to_gcode(job, tps) == (ROOT / "projects/heart/out/heart.nc").read_text(encoding="ascii")


def test_lettering_gcode_is_unchanged():
    """The bench's B2 lettering (bench/cases.py b2_job, plain): the warnings change no move. The bytes are the
    same on every CPU since shapes.cubic_bezier multiplies instead of using `**` (see its comment)."""
    g = text("GCODE", 30)
    x0, y0, x1, y1 = g.bounds
    g = affinity.translate(g, (200 - (x1 - x0)) / 2 - x0, (60 - (y1 - y0)) / 2 - y0)
    job = resolved(Job("bench-b2-plain", load_machine("shapeoko-3-xxl"), Stock(200, 60, 12, material="multiplex"),
              [VCarve(g, VBIT, 2.5, clear_floor=False)]))
    tps, _ = toolpaths_of(job)
    assert tps[-1].findings == []
    digest = hashlib.sha256(to_gcode(job, tps).encode()).hexdigest()
    assert digest == "f0034ddca664d02a8474b8ac5aedf9ce40e1ec59e02a19bf78b97a04413c5385"
