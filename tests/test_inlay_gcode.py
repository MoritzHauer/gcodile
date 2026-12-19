"""Strict reading of the files of a V-inlay pair, and five-decimal output."""
import pytest

from gcodile import Job, Stock, gcode
from gcodile.job import resolved
from gcodile.post import to_gcode
from gcodile.toolpath import Move, Toolpath

GOOD = "G21 G90 G17 G94\nG0 Z5\nM3 S18000\nG4 P3\nG0 X10 Y10\nG1 Z-0.5 F50\nG1 X20.12345 F180\nG0 Z5\nM5\nM2\n"


def problems(text: str) -> list[str]:
    return gcode.parse(text, strict=True).problems


def test_strict_accepts_plain_g0_g1_files():
    assert problems(GOOD) == []
    assert problems("(a comment)\n" + GOOD) == []


@pytest.mark.parametrize("text, why", [
    (GOOD.replace("G1 X20.12345 F180", "G2 X20 Y10 I5 J0 F180"), "G2 is not allowed"),
    (GOOD.replace("G1 X20.12345 F180", "G3 X20 Y10 I5 J0 F180"), "word I5 is not allowed"),
    (GOOD.replace("G0 X10 Y10", "G54\nG0 X10 Y10"), "G54 is not allowed"),
    (GOOD.replace("G0 X10 Y10", "G55 G0 X10 Y10"), "G55 is not allowed"),
    (GOOD.replace("G0 X10 Y10", "G43 H1\nG0 X10 Y10"), "G43 is not allowed"),
    (GOOD.replace("G0 X10 Y10", "G91\nG0 X10 Y10"), "G91 is not allowed"),
    (GOOD.replace("M3 S18000", "T2 M6"), "M6 is not allowed"),
    (GOOD.replace("M3 S18000", "T2"), "word T2 is not allowed"),
    (GOOD.replace("G0 X10 Y10", "N10 G0 X10 Y10"), "word N10 is not allowed"),
    (GOOD.replace("G1 Z-0.5 F50", "G1 Z-0.5 F50 A3"), "word A3 is not allowed"),
    (GOOD.replace("G1 Z-0.5 F50", "G1 Z-0.5 F50 P2"), "P is only allowed with G4"),
    (GOOD.replace("G1 Z-0.5 F50", "G1 Z-0.5 F50 $H"), "not understood"),
    (GOOD.replace("G21 G90 G17 G94\n", "G90\n"), "move before G21 and G90"),
    (GOOD.replace("G21 G90 G17 G94\n", "G21\n"), "move before G21 and G90"),
    (GOOD + "G0 X0 Y0\n", "after the program end"),
    (GOOD + "M2\n", "after the program end"),
    (GOOD.replace("M5\nM2\n", ""), "does not end with M2"),          # cut short
    (GOOD[:GOOD.index("G1 X20")], "does not end with M2"),
    ("%\n" + GOOD, "not allowed here"),
])
def test_strict_rejects(text, why):
    assert any(why in p for p in problems(text)), problems(text)


def test_ordinary_parsing_is_unchanged():
    loose = gcode.parse(GOOD.replace("G0 X10 Y10", "N10 G54 G0 X10 Y10 T1") + "G0 X0\n")
    assert loose.problems == [] and len(loose.segments) == 6


def test_five_decimals_are_written_on_request():
    job = resolved(Job(name="p", machine="shapeoko-3-xxl", stock=Stock(50, 50, 10)))
    moves = [Move(10.123456, 10.0, 5.0), Move(10.123456, 10.0, -0.123456, 50.0),
             Move(10.123466, 10.0, -0.123456, 180.0), Move(10.123466, 10.00004, -0.123456, 180.0),
             Move(10.123466, 10.00004, 5.0)]
    tp = Toolpath("flat-4mm-2f", 24000, moves, label="t")
    fine = to_gcode(job, [tp], precision=5)
    assert "X10.12346 Y10" in fine and "Z-0.12346" in fine
    assert "G1 X10.12347 F180" in fine and "G1 Y10.00004" in fine   # 0.01 um steps survive
    coarse = to_gcode(job, [tp])
    assert coarse == to_gcode(job, [tp], precision=3)
    assert "X10.123 Y10" in coarse and "Z-0.123" in coarse and "10.12346" not in coarse
    prog = gcode.parse(fine, strict=True)
    assert prog.problems == []
    assert prog.segments[-1].line > 0 and any(abs(s.end[2] + 0.12346) < 1e-9 for s in prog.segments)
