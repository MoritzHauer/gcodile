"""V-carve inlay, acceptance: one command makes the pocket files and the plug files of the public fixture
(tests/fixtures/inlay-notch.json) for each of the three owned V-bits, and the pair fits. Everything here is
measured on the files the command left in the folder.

The longer qualification runs (cutters with other tips, the plain grid at 30 degrees) only run with
GCODILE_SLOW=1 set."""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from test_inlay_paths import ELL, MACHINE, TOOLS, pair, planned, vbit

from gcodile import gcode, inlay, inlay_fit, inlay_package, sweep
from gcodile.inlay_model import read_inlay
from gcodile.inlay_package import MADE, changed_files, make_inlay_package

FIXTURE = Path(__file__).parent / "fixtures" / "inlay-notch.json"
FLAT = "flat-4mm-2f"
POCKET = {30: 3.0, 45: 2.74, 60: 1.72}  # automatic: the most each bit and a 10 mm board allow
qualification = pytest.mark.skipif(not os.environ.get("GCODILE_SLOW"), reason="qualification run: set GCODILE_SLOW=1")


def fixture(angle: int, **changes) -> dict:
    return {**json.loads(FIXTURE.read_text()), "vbit": f"v-{angle}deg-1f", **changes}


class Made:
    def __init__(self, angle: int, run: subprocess.CompletedProcess, out: Path):
        self.angle, self.run, self.out = angle, run, out
        self.vbit = TOOLS[f"v-{angle}deg-1f"]
        self.tan = math.tan(math.radians(angle / 2))
        self.result = json.loads((out / "result.json").read_text())
        self.spec = read_inlay(fixture(angle))

    def name(self, number: int) -> str:
        role, tool = ("pocket", "plug")[(number - 1) // 2], (FLAT, self.vbit.id)[(number - 1) % 2]
        return f"notch_{number:02}_{role}_{tool}.nc"

    def prog(self, number: int, shift: float = 0.0) -> gcode.Program:
        text = (self.out / self.name(number)).read_text(encoding="ascii")
        if shift:
            text = re.sub(r"X(-?\d+\.\d+)", lambda m: f"X{float(m.group(1)) + shift:.5f}", text)
        return gcode.parse(text, strict=True)

    def files(self, shift: float = 0.0) -> list:
        """The four files as the fit check takes them; `shift` moves the plug's files sideways."""
        return [("pocket" if n < 3 else "plug", self.prog(n, shift if n > 2 else 0.0), TOOLS[FLAT] if n % 2 else self.vbit)
                for n in (1, 2, 3, 4)]

    def heights(self, board: str, points: list, mirrored: bool = True) -> np.ndarray:
        """The board's surface after its two files at `points`. The plug's board as it goes into the pocket
        (mirrored back onto the drawing) or, with mirrored=False, as it lies on the machine."""
        nums = (1, 2) if board == "pocket" else (3, 4)
        flip = self.spec.stock_x if board == "plug" and mirrored else None
        both = sweep.join([sweep.cuts(self.prog(n), TOOLS[FLAT] if n % 2 else self.vbit, mirror_x=flip) for n in nums])
        return sweep.heights_at(both, np.array(points, dtype=float))

    def cutting_z(self, number: int) -> list[float]:
        return [min(s.start[2], s.end[2]) for s in self.prog(number).segments if not s.rapid]


@pytest.fixture(scope="module", params=[30, 45, 60])
def made(request, tmp_path_factory) -> Made:
    """The command, run once for each owned bit, as a user runs it."""
    folder = tmp_path_factory.mktemp(f"notch{request.param}")
    (folder / "pair.json").write_text(json.dumps(fixture(request.param)))
    run = subprocess.run([sys.executable, "-m", "gcodile", "inlay", str(folder / "pair.json"), "--out",
                          str(folder / "out")], capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, run.stdout + run.stderr
    return Made(request.param, run, folder / "out")


def test_fixture_names_an_owned_bit():
    assert json.loads(FIXTURE.read_text())["vbit"] == "v-30deg-1f"
    for angle in (30, 45, 60):
        bit = TOOLS[f"v-{angle}deg-1f"]
        assert bit.owned and bit.flutes == 1 and bit.tip_flat == 0.2 and bit.angle == angle


def test_command_makes_four_files_and_the_pictures(made):
    assert made.run.stdout.startswith(MADE)
    res = made.result
    assert res["ok"] and res["problems"] == [] and res["machine"] == "Shapeoko 3 XXL"
    assert [f["name"] for f in res["files"]] == [made.name(n) for n in (1, 2, 3, 4)]
    assert [f["cutter"] for f in res["files"]] == [FLAT, made.vbit.id, FLAT, made.vbit.id]
    for name in ("pocket_milled.png", "plug_milled.png", "fit.png", "pair_preview.png", "SETUP.md", "checks.json"):
        assert (made.out / name).stat().st_size > 1000, name
    assert not (made.out / "plug_trim.svg").exists()        # the machine cuts the plate out
    # what is in the folder is what was checked
    assert changed_files(made.out) == []
    for f in res["files"]:
        assert hashlib.sha256((made.out / f["name"]).read_bytes()).hexdigest() == f["sha256"] == res["manifest"][f["name"]]
        assert (made.out / f["name"]).read_bytes().isascii()


def test_depths(made):
    d, depth = made.result["depths"], POCKET[made.angle]
    assert d["automatic"] and d["pocket_mm"] == pytest.approx(depth, abs=0.005)
    assert d["plug_cut_mm"] == pytest.approx(depth + 0.8, abs=0.005) and d["insertion_mm"] == pytest.approx(depth - 0.2)
    deepest = [f["deepest_mm"] for f in made.result["files"]]
    assert deepest == pytest.approx([d["pocket_mm"], d["pocket_mm"], 10.8, d["plug_cut_mm"]], abs=1e-4)
    assert -min(made.cutting_z(2)) == pytest.approx(d["pocket_mm"], abs=1e-4)      # read from the file itself
    assert -min(made.cutting_z(4)) == pytest.approx(d["plug_cut_mm"], abs=1e-4)
    assert d["plug_cut_mm"] <= made.vbit.flute_length


def test_flat_cutter_works_down_from_the_true_top(made):
    step = TOOLS[FLAT].preset("wood").stepdown
    for number in (1, 3):
        levels = sorted({round(-z, 4) for z in made.cutting_z(number) if z < 0})
        assert levels[0] <= step + 1e-6
        assert max(b - a for a, b in zip(levels, levels[1:], strict=False)) <= step + 1e-6


def test_plate_is_cut_out_with_tabs(made):
    assert min(made.cutting_z(3)) == pytest.approx(-10.8)               # 0.8 mm into the spoilboard
    on_tabs = [s for s in made.prog(3).segments if s.start[2] == s.end[2] == pytest.approx(-8.0)]
    assert len(on_tabs) >= 4                                            # four tabs, 2 mm high, in the last round
    assert min(made.cutting_z(1)) == pytest.approx(-POCKET[made.angle], abs=0.005)      # the base board stays whole
    assert "Four tabs" in (made.out / "SETUP.md").read_text()


def test_thin_line_and_island_are_kept(made):
    d = made.result["depths"]
    # the line 1 mm wide: the flat tip reaches as deep as the line's width lets it, and no deeper
    line = (0.5 - made.vbit.tip_flat / 2) / made.tan
    assert line == pytest.approx({30: 1.4928, 45: 0.9657, 60: 0.6928}[made.angle], abs=1e-4) and line < d["pocket_mm"]
    spots = [(52.0, 28.5), (31.0, 30.0), (25.0, 24.0), (52.0, 26.0), (15.0, 17.0)]
    #        line          island        body          beside line   outside the plate
    pocket = made.heights("pocket", spots)
    assert pocket[0] == pytest.approx(-line, abs=0.002)
    assert pocket[1] == 0 and pocket[3] == 0 and pocket[4] == 0         # the island stands, nothing is cut outside
    assert pocket[2] == pytest.approx(-d["pocket_mm"], abs=1e-4)
    plug = made.heights("plug", spots)
    assert plug[2] == 0                                                  # the body stands on the plug
    # the line stands too, as high as its place in the pocket is deep
    assert plug[0] == pytest.approx(-(d["insertion_mm"] - line), abs=0.03) and plug[0] > plug[3] + 0.5
    assert plug[1] == pytest.approx(-d["plug_cut_mm"], abs=1e-4)         # the island's place is cleared
    assert plug[3] == pytest.approx(-d["plug_cut_mm"], abs=1e-4)


def test_plug_is_mirrored_on_its_board(made):
    """On the machine the plug's board carries the drawing left to right reversed: the island, drawn at
    X 28..34, is cleared at X 46..52 of the 80 mm board."""
    d = made.result["depths"]
    cut = -d["plug_cut_mm"]
    line = (0.5 - made.vbit.tip_flat / 2) / made.tan
    left_of_line = 25.0 + (1.0 - line)
    body_point_x = 31.0 if made.angle != 45 else 36.0
    lying = made.heights("plug", [(49.0, 30.0), (body_point_x, 30.0), (28.0, 28.5),
                                   (left_of_line, 28.5), (55.0, 28.5)], mirrored=False)
    assert lying[0] == pytest.approx(cut, abs=1e-4) and lying[1] == 0
    # the line, drawn to the right of the body at X 50..54, stands at X 26..30; left of it the board is cleared
    assert lying[2] == pytest.approx(-(d["insertion_mm"] - line), abs=0.03)
    assert lying[3] == pytest.approx(cut, abs=1e-4) and lying[4] == 0


def test_fit(made):
    fit = made.result["fit"]
    assert fit["grid_mm"] == 0.00625 and fit["limit_mm"] == 0.05
    assert 0 <= fit["max_overlap_mm"] < 0.012
    assert fit["max_overlap_mm"] < fit["max_overlap_with_margins_mm"] <= 0.05
    margins = fit["grid_margin_mm"] + fit["numerical_budget_mm"]
    assert fit["max_overlap_with_margins_mm"] <= fit["max_overlap_mm"] + margins + 1e-5
    assert fit["grid_margin_mm"] == pytest.approx(math.sqrt(2) * 0.00625 / made.tan, abs=1e-5)
    assert fit["flat_floor"] and fit["glue_gap_mm"] == 0.2
    low, high = fit["floor_gap_mm"]
    assert 0.15 <= low <= high <= 0.25
    assert fit["outline_change_mm"] <= 0.15
    assert "Checked on a grid of 0.00625 mm" in fit["sentence"] and fit["sentence"] in made.run.stdout
    checks = json.loads((made.out / "checks.json").read_text())
    assert checks["fit"]["problems"] == [] and len(checks["fit"]["sections"]) >= 2 * (POCKET[made.angle] // 0.25)
    assert not [f for f in checks["files"] if f["level"] == "ERROR"]


def test_time(made):
    """The review's target: the four files of the fixture in 90 minutes or less, without the long-job flag."""
    minutes = made.result["minutes"]
    assert minutes["total"] <= 90 and minutes["total"] == pytest.approx(minutes["pocket"] + minutes["plug"], abs=0.11)
    for f in made.result["files"]:
        assert 0 <= f["descent_minutes"] <= 0.15 * f["minutes"] + 0.01
    assert "ESTIMATE" in minutes["note"]


def test_setup_sheet(made):
    sheet = (made.out / "SETUP.md").read_text()
    d = made.result["depths"]
    for text in ("**Machine:** Shapeoko 3 XXL", "**80 x 62 mm**, thickness **10 mm**", f"**{made.vbit.id}**: V-bit",
                 f"{made.angle} degrees, 1 flute, flat tip 0.2 mm", "**VERIFY:** Measure the bit", "**flat-4mm-2f**: flat",
                 f"Pocket: **{d['pocket_mm']:g} mm**", "Re-zero Z on an untouched part of this board's original top",
                 "Measure the actual bits and cut a small wood sample first", "ESTIMATE"):
        assert text in sheet, text


OPTIONS: dict[str, dict] = {"face": {"plug_face_depth": 0.3},
                            "outside": {"clear_outside": True, "cut_carrier": False},
                            "both": {"plug_face_depth": 0.3, "clear_outside": True, "cut_carrier": False}}


@pytest.fixture(scope="module")
def options(tmp_path_factory) -> dict:
    """The fixture with the plug board faced, cleared all over, and both, made side by side by the command."""
    runs = {}
    for key, changes in OPTIONS.items():
        folder = tmp_path_factory.mktemp(f"notch-{key}")
        (folder / "pair.json").write_text(json.dumps(fixture(30, **changes)))
        runs[key] = (folder / "out", subprocess.Popen(
            [sys.executable, "-m", "gcodile", "inlay", str(folder / "pair.json"), "--out", str(folder / "out")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
    done = {}
    for key, (out, proc) in runs.items():
        text, _ = proc.communicate(timeout=900)
        assert proc.returncode == 0, key + ": " + text
        done[key] = (out, json.loads((out / "result.json").read_text()), (out / "SETUP.md").read_text())
    return done


def plug_heights(out: Path, points: list, face: float) -> np.ndarray:
    """The plug board after files 03 and 04, as it lies on the machine, from its faced surface."""
    files = [(inlay_package._raised(gcode.parse((out / f"notch_03_plug_{FLAT}.nc").read_text(), strict=True), face),
              TOOLS[FLAT]),
             (gcode.parse((out / "notch_04_plug_v-30deg-1f.nc").read_text(), strict=True), TOOLS["v-30deg-1f"])]
    return sweep.heights_at(sweep.join([sweep.cuts(p, t) for p, t in files]), np.array(points, dtype=float))


@pytest.mark.parametrize("key", list(OPTIONS))
def test_plug_board_options_on_the_fixture(options, key):
    out, result, sheet = options[key]
    face, outside = OPTIONS[key].get("plug_face_depth", 0.0), OPTIONS[key].get("clear_outside", False)
    assert result["ok"] and result["fit"]["max_overlap_with_margins_mm"] <= 0.05
    checks = json.loads((out / "checks.json").read_text())
    assert checks["fit"]["problems"] == [] and not [f for f in checks["files"] if f["level"] != "INFO"]
    d = result["depths"]
    assert d["pocket_mm"] == 3.0 and d["plug_cut_mm"] == 3.8                  # 10 mm less the facing is enough
    three = gcode.parse((out / f"notch_03_plug_{FLAT}.nc").read_text(), strict=True)
    deepest = -min(min(s.start[2], s.end[2]) for s in three.segments)
    assert deepest == pytest.approx(10.8 if not outside else 3.8 + face, abs=1e-4)   # from the original top
    assert ("faced **0.3 mm** down first" in sheet) == bool(face)
    assert ((out / "plug_trim.svg").exists(), "Four tabs" in sheet) == (False, not outside)
    # spots on the plug's board beyond the 10 mm clearing: a corner, beside it, the far corner; and the body
    lying = plug_heights(out, [(1.0, 1.0), (75.0, 30.0), (79.0, 61.0), (34.0, 30.0)], face)
    if outside:
        assert lying[:3] == pytest.approx([-3.8] * 3, abs=1e-4)              # cleared up to the board's edges
        assert "double-sided tape" in sheet and "## 3 Glue" in sheet
    else:
        assert lying[:3] == pytest.approx([0.0] * 3, abs=1e-9)
    assert lying[3] == 0                                                     # the body stands, at the faced top


def run_plain(made: Made) -> None:
    plain = inlay_fit.verify_pair(made.spec, made.files(), shortcut=False).check()
    fit = made.result["fit"]
    assert plain.tiles == 0 and plain.points > 5 * fit["points"] and fit["exact_squares"] > 0
    assert plain.max_overlap == pytest.approx(fit["max_overlap_mm"], abs=1e-5)
    assert plain.max_bound == pytest.approx(fit["max_overlap_with_margins_mm"], abs=1e-5)
    assert plain.max_overlap_at == pytest.approx(fit["max_overlap_at"], abs=1e-3)
    assert plain.floor_gap == pytest.approx(fit["floor_gap_mm"], abs=1e-5)
    assert plain.refined_cells == fit["refined_cells"]


def test_squares_of_constant_height_give_the_plain_grid_numbers_on_the_fixture(made):
    """Every point of the 0.00625 mm grid evaluated on its own gives the numbers the command reported."""
    if made.angle == 30 and not os.environ.get("GCODILE_SLOW"):
        pytest.skip("the plain grid at 30 degrees takes minutes: set GCODILE_SLOW=1")
    run_plain(made)


def test_shifted_plug_is_refused_on_the_fixture(made):
    if made.angle == 30 and not os.environ.get("GCODILE_SLOW"):
        pytest.skip("the same at 30 degrees: set GCODILE_SLOW=1")
    report = inlay_fit.verify_pair(made.spec, made.files(shift=0.3))
    assert "INLAY_COLLISION" in [p.code for p in report.problems]


def test_v_bit_alone_takes_too_long_for_the_fixture(tmp_path):
    """Without the flat cutter the fixture is hours of V-bit work: refused, and no flag changes that."""
    (tmp_path / "old.nc").write_text("G0 Z5\n")
    res = make_inlay_package(read_inlay(fixture(60, clear_tool=None, cut_carrier=False)), tmp_path, allow_long_job=True)
    assert [p.code for p in res.problems] == ["INLAY_VONLY_TOO_LONG"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old.nc", "result.json"]
    assert res.minutes() > 90 and "flat" in res.problems[0].text.lower()


# ---------------------------------------------------------------- qualification (GCODILE_SLOW=1)

def corner_loss(angle: float, tip: float) -> float:
    """How far a square corner cut without corner passes stands in the way: r0 * (1 - 1/sqrt 2) / tan."""
    return tip / 2 * (1 - 1 / math.sqrt(2)) / math.tan(math.radians(angle / 2))


@qualification
@pytest.mark.parametrize("angle", [30.0, 60.0])
@pytest.mark.parametrize("tip", [0.1, 0.2, 0.3, 0.5])
def test_corner_coupons(angle, tip):
    def report(omit=()):
        plan = planned("ell", angle, tip, omit)
        files = [(f.role, gcode.parse(f.text, strict=True), f.tool) for f in plan.files]
        return inlay_fit.verify_pair(plan.spec, files)

    assert report().ok
    bare = report(("plug_corners",))
    loss = corner_loss(angle, tip)
    assert bare.max_overlap == pytest.approx(loss, abs=0.004)
    # a 0.1 mm tip at 60 degrees loses 0.025 mm: inside the limit also without the passes
    assert ("INLAY_COLLISION" in [p.code for p in bare.problems]) == (loss > 0.05)


# Known gap: with a 0.1 mm tip at 60 degrees one floor-clearing pass on the plug meets 0.54 mm of wood, above the
# 0.5 mm per pass the checker allows. The pair is refused (INLAY_CUT_TOO_DEEP), as it must be; the planner
# should not get there. Neither owned bit has that tip.
TIPS: list = [(a, t) for a in (30.0, 60.0) for t in (0.1, 0.3, 0.5) if (a, t) != (60.0, 0.1)]
TIPS.append(pytest.param(60.0, 0.1, marks=pytest.mark.xfail(strict=True, reason="floor pass 0.54 mm deep: refused")))


@qualification
@pytest.mark.parametrize("angle, tip", TIPS)
def test_fixture_with_other_tips(angle, tip, tmp_path, monkeypatch):
    config = inlay.PairConfig(MACHINE, {**TOOLS, "v-test": vbit(angle, tip)})
    plan = inlay.plan_pair
    monkeypatch.setattr(inlay_package, "plan_pair", lambda spec: plan(spec, config))
    res = make_inlay_package(read_inlay(fixture(30, vbit="v-test")), tmp_path, allow_long_job=True)
    assert res.ok, [p.text for p in res.problems]
    assert res.fit is not None and res.fit.max_bound <= 0.05


@qualification
def test_coupon_pair_helper_is_the_public_format():
    assert pair([ELL]).name == "coupon"
