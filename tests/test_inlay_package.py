"""V-carve inlay, step 6: the command that makes a pair, and what it leaves in the folder. On small coupons;
the public fixture is made for all three owned bits in tests/test_inlay_acceptance.py."""
import json
import os
import shutil
import subprocess
import sys

import pytest
from test_inlay_paths import ELL, MACHINE

from gcodile import gcode, inlay, inlay_package, medial
from gcodile.inlay_model import read_inlay
from gcodile.inlay_package import MADE, MEASURE, NOT_MADE, REZERO, changed_files, make_inlay_package
from gcodile.model import load_schema
from gcodile.problems import Finding

BAR = [[12, 12], [20, 12], [20, 12.9], [12, 12.9]]


def valid(name: str, doc: dict) -> dict:
    """`doc` holds to gcodile/data/schemas/<name>.schema.json ("inlay-result" or "pair")."""
    import jsonschema
    jsonschema.Draft202012Validator(load_schema(name)).validate(doc)
    return doc


def data(regions=(ELL,), vbit="v-60deg-1f", clear="flat-4mm-2f", **more) -> dict:
    return {"format": "gcodile-inlay", "version": 1, "name": "coupon", "machine": MACHINE.id, "stock_xy": [40, 36],
            "base_thickness": 10, "plug_thickness": 10, "vbit": vbit, "clear_tool": clear, "pocket_depth": 1.0,
            "regions": [{"label": f"shape {n}", "outer": r} for n, r in enumerate(regions, 1)], **more}


FOUR = ["coupon_01_pocket_flat-4mm-2f.nc", "coupon_02_pocket_v-60deg-1f.nc", "coupon_03_plug_flat-4mm-2f.nc",
        "coupon_04_plug_v-60deg-1f.nc"]
REST = ["SETUP.md", "checks.json", "fit.png", "pair.json", "pair_preview.png", "plug_milled.png", "pocket_milled.png",
        "result.json"]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """One good pair, made once by the command itself, as a user would."""
    folder = tmp_path_factory.mktemp("pair")
    (folder / "pair.json").write_text(json.dumps(data()))
    run = subprocess.run([sys.executable, "-m", "gcodile", "inlay", str(folder / "pair.json"), "--out",
                          str(folder / "out")], capture_output=True, text=True, timeout=600)
    return run, folder / "out"


@pytest.fixture
def folder(made, tmp_path):
    """A copy of the good pair's folder with a file in it that is not from the command."""
    shutil.copytree(made[1], tmp_path / "out")
    (tmp_path / "out" / "notes.txt").write_text("mine")
    (tmp_path / "out" / "other.nc").write_text("G0 Z5\n")
    return tmp_path / "out"


def names(folder) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_one_command_makes_the_checked_pair(made):
    run, out = made
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.startswith(MADE + "\n")
    for text in ("1 Cut the pocket", "2 Cut the mirrored plug", "Fit check", "Checked on a grid of 0.00625 mm",
                 "maximum overlap including grid margin", "Space under the plug on the flat floor", MEASURE):
        assert text in run.stdout
    assert names(out) == sorted(FOUR + REST)
    res = valid("inlay-result", json.loads((out / "result.json").read_text()))
    assert res["ok"] and res["title"] == MADE and not res["problems"]
    assert [f["name"] for f in res["files"]] == FOUR                          # the order to cut them in
    assert [f["cutter"] for f in res["files"]] == ["flat-4mm-2f", "v-60deg-1f"] * 2
    assert [f["board"] for f in res["files"]] == ["pocket"] * 2 + ["plug"] * 2
    assert res["depths"]["pocket_mm"] == 1.0 and res["depths"]["plug_cut_mm"] == 1.8
    assert [f["deepest_mm"] for f in res["files"]] == pytest.approx([1.0, 1.0, 10.8, 1.8], abs=1e-4)
    assert res["minutes"]["total"] == pytest.approx(sum(f["minutes"] for f in res["files"]), abs=0.11)
    assert 0 < res["fit"]["max_overlap_with_margins_mm"] <= 0.05 and res["fit"]["grid_mm"] == 0.00625
    assert res["fit"]["glue_gap_mm"] == 0.2 and 0.15 <= res["fit"]["floor_gap_mm"][0] <= 0.2
    assert sorted(res["manifest"]) == sorted(set(FOUR + REST) - {"result.json"})
    assert changed_files(out) == []
    for f in res["files"]:      # every file is one the strict reader takes, and starts by going up
        prog = gcode.parse((out / f["name"]).read_text(encoding="ascii"), strict=True)
        assert not prog.problems
        first = prog.segments[0]
        assert first.rapid and first.start[:2] == first.end[:2] and first.end[2] > 0
    sheet = (out / "SETUP.md").read_text()
    assert res["setup"] == sheet
    assert "Backing left on the inlay board: **8.2 mm**" in sheet
    for text in ("Shapeoko 3 XXL", "thickness **10 mm**", "flat tip 0.2 mm", "**VERIFY:** Measure the bit", MEASURE,
                 REZERO, "## 1 Cut the pocket", "## 2 Cut the mirrored plug", "## 3 Remove tabs and glue",
                 "ESTIMATE", "**mirrored**", *FOUR):
        assert text in sheet
    assert sheet.index(FOUR[0]) < sheet.index(FOUR[1]) < sheet.index(FOUR[2]) < sheet.index(FOUR[3])
    assert valid("pair", json.loads((out / "pair.json").read_text())) == data()


def test_changed_or_missing_file_is_noticed(folder):
    with (folder / FOUR[1]).open("a") as f:
        f.write("G1 X1\n")
    (folder / "SETUP.md").unlink()
    assert changed_files(folder) == ["SETUP.md", FOUR[1]]


def test_rejected_half_leaves_no_file_of_the_pair(folder, monkeypatch):
    """The plug is not mirrored: no pocket file may stay either, of this run or of the good one before."""
    plan = inlay.plan_pair
    monkeypatch.setattr(inlay_package, "plan_pair", lambda spec: plan(spec, omit=("mirror",)))
    res = make_inlay_package(read_inlay(data()), folder)
    assert not res.ok and res.title == NOT_MADE and res.problems[0].code == "INLAY_COLLISION"
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]
    saved = valid("inlay-result", json.loads((folder / "result.json").read_text()))
    assert not saved["ok"] and saved["problems"][0]["code"] == "INLAY_COLLISION" and saved["manifest"] == {}
    assert (folder / "notes.txt").read_text() == "mine"
    assert NOT_MADE in res.summary() and res.problems[0].text in res.summary()


def test_file_that_fails_its_own_check_stops_the_pair(folder, monkeypatch):
    def found(prog, *a, **k):
        return [Finding("ERROR", "deeper than the cutter may go", "check.cut.too_deep", 2.5),
                Finding("ERROR", "N12 G2", "check.gcode.unchecked"), Finding("ERROR", "leaves the board")], "test"

    monkeypatch.setattr(inlay_package.check, "checked", found)
    monkeypatch.setattr(inlay_package, "verify_pair", lambda *a, **k: pytest.fail("checked a pair of bad files"))
    res = make_inlay_package(read_inlay(data()), folder)
    assert [p.code for p in res.problems][:3] == ["INLAY_CUT_TOO_DEEP", "INLAY_UNCHECKED_CODE", "INLAY_CHECK_FAILED"]
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]


def test_missing_engine(folder, monkeypatch):
    def gone():
        raise medial.EngineMissing("pyvoronoi is not installed")

    monkeypatch.setattr(medial, "_engine", gone)
    # the Python walk: the native kernel (ADR 0016) needs no pyvoronoi
    disabled = os.environ.get("GCODILE_NATIVE_DISABLE", "")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", f"{disabled},medial_paths" if disabled else "medial_paths")
    res = make_inlay_package(read_inlay(data()), folder)
    assert [p.code for p in res.problems] == ["INLAY_ENGINE_MISSING"]
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]


def test_long_job_needs_a_yes_and_the_yes_skips_no_check(folder, monkeypatch):
    monkeypatch.setattr(inlay_package, "LONG_JOB", 1.0)
    spec = read_inlay(data())
    res = make_inlay_package(spec, folder)
    assert [p.code for p in res.problems] == ["INLAY_LONG_JOB"]
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]
    assert len(res.files) == 4 and res.minutes() > 1.0             # the times are in the answer
    assert "--allow-long-job" in res.summary() and FOUR[3] in res.summary()
    res = make_inlay_package(spec, folder, allow_long_job=True)
    assert res.ok and res.fit is not None and res.fit.ok
    assert names(folder) == sorted(FOUR + REST + ["notes.txt", "other.nc"]) and changed_files(folder) == []


def test_v_only_pair(folder, monkeypatch):
    """After a pair with clearing, a pair cut with the V-bit alone: the flat cutter's files are gone."""
    spec = read_inlay(data([BAR], clear=None, cut_carrier=False))
    res = make_inlay_package(spec, folder)
    assert res.ok, [p.text for p in res.problems]
    two = ["coupon_02_pocket_v-60deg-1f.nc", "coupon_04_plug_v-60deg-1f.nc"]
    assert names(folder) == sorted(two + REST + ["notes.txt", "other.nc", "plug_trim.svg"])
    assert [f.name for f in res.files] == two and changed_files(folder) == []
    sheet = (folder / "SETUP.md").read_text()
    assert "## 3 Trim and glue" in sheet and "plug_trim.svg" in sheet and "flat-4mm-2f" not in sheet
    assert "<rect" in (folder / "plug_trim.svg").read_text()
    # too long for the V-bit alone: no flag makes it
    monkeypatch.setattr(inlay_package, "VONLY_LIMIT", 0.5)
    res = make_inlay_package(spec, folder, allow_long_job=True)
    assert [p.code for p in res.problems] == ["INLAY_VONLY_TOO_LONG"]
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]


def test_unreadable_pair_file(folder, tmp_path, capsys):
    (tmp_path / "pair.json").write_text("{")
    assert inlay_package.main(tmp_path / "pair.json", folder) == 1
    assert capsys.readouterr().out.startswith(NOT_MADE)
    assert names(folder) == ["notes.txt", "other.nc", "result.json"]
    (tmp_path / "pair.json").write_text(json.dumps({**data(), "vbit": "v-90deg-none"}))
    assert inlay_package.main(tmp_path / "pair.json", folder, as_json=True) == 1
    assert valid("inlay-result", json.loads(capsys.readouterr().out))["problems"][0]["code"] == "INLAY_FILE"


def test_faced_board_cleared_all_over(tmp_path):
    """Both plug board options, with the drawing nearer to the board's edge than a cut-out allows: the pair is
    checked on the whole board, file 03 faces first, and the setup sheet says how to zero and hold the board."""
    near = [[x - 10.4, y] for x, y in ELL]                  # 1.6 mm from the left edge
    spec = read_inlay(data([near], plug_face_depth=0.3, clear_outside=True))
    res = make_inlay_package(spec, tmp_path)
    assert res.ok, [p.text for p in res.problems]
    assert names(tmp_path) == sorted(FOUR + REST)          # no plug_trim.svg: there is nothing to trim
    saved = json.loads((tmp_path / "result.json").read_text())
    assert [f["deepest_mm"] for f in saved["files"]][2:] == pytest.approx([2.1, 1.8], abs=1e-4)
    assert not [c for c in json.loads((tmp_path / "checks.json").read_text())["files"] if c["level"] != "INFO"]
    three = (tmp_path / FOUR[2]).read_text()
    assert "(Material: wood, 40 x 36 x 10 mm)" in three and three.index("(Face the inlay board)") < three.index(
        "(Clearing the board outside the plug)")
    assert "(Material: wood, 40 x 36 x 9.7 mm)" in (tmp_path / FOUR[3]).read_text()
    sheet = (tmp_path / "SETUP.md").read_text()
    for text in ("faced **0.3 mm** down first, which leaves it **9.7 mm** thick", "nothing is cut out",
                 "cannot be clamped on its top", "double-sided tape", "side clamps that stay below the plug's bottom",
                 "The V-bit's file is zeroed on the faced surface: the top of the drawing itself",
                 "Backing left on the inlay board: **7.9 mm**", "## 3 Glue", "Nothing to cut out"):
        assert text in sheet
    assert "## 3 Remove tabs" not in sheet and "plug_trim.svg" not in sheet
    plug = sheet[sheet.index("## 2 Cut the mirrored plug"):sheet.index("## 3 Glue")]
    assert REZERO not in plug and "re-zero Z on the top of the drawing itself" in plug
    # the old rule refuses the same drawing with a cut-out or without the whole board cleared
    for other in ({"cut_carrier": True}, {"cut_carrier": False}):
        res = make_inlay_package(read_inlay(data([near], plug_face_depth=0.3, **other)), tmp_path)
        assert [p.code for p in res.problems] == ["INLAY_OUTSIDE_STOCK"]


def test_faced_board_with_a_cut_out(tmp_path):
    spec = read_inlay(data(plug_face_depth=0.5))
    res = make_inlay_package(spec, tmp_path)
    assert res.ok, [p.text for p in res.problems]
    assert names(tmp_path) == sorted(FOUR + REST)
    sheet = (tmp_path / "SETUP.md").read_text()
    for text in ("faced **0.5 mm** down first", "an untouched part of the faced surface", "## 3 Remove tabs and glue",
                 "10.8 mm deep from the original top", "Clamp each board outside the cutter paths",
                 "Backing left on the inlay board: **7.7 mm**"):
        assert text in sheet
    assert "double-sided tape" not in sheet
