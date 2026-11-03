"""Loose pieces: the letter and shape library, magnet pieces, and pieces in a stack. Synthetic shapes only."""
import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import Point, Polygon, box

from gcodile import Layer, Piece, Stack, gcode, sim
from gcodile.job import build_job
from gcodile.pieces import ALPHABET, SHAPES, Magnet, Motif, letter, magnet_piece, plain_letter, row, shape
from gcodile.project import build_project
from gcodile.shapes import SMALL_PARTS, min_width

CUTS = dict(stepdown=2.5, feed=800, plunge=300)  # the cautious first-run values of the heart


def test_min_width_is_the_narrowest_direction():
    bar = box(0, 0, 10, 40)
    assert min_width(bar) == pytest.approx(10)
    assert min_width(affinity.rotate(bar, 33)) == pytest.approx(10)
    assert min_width(Point(0, 0).buffer(20, quad_segs=64)) == pytest.approx(40, rel=1e-3)
    assert min_width(Polygon([(0, 0), (30, 0), (15, 30 * np.sqrt(3) / 2)])) == pytest.approx(15 * np.sqrt(3))
    assert min_width(box(0, 0, 10, 40).union(box(0, 30, 40, 40))) > 10  # an L: its corner props it open


def test_letters_and_shapes_are_too_big_to_swallow():
    motifs = [letter(c) for c in ALPHABET] + [shape(n) for n in SHAPES]
    assert len(motifs) == 26 + len(SHAPES) and {"heart", "smiley"} <= set(SHAPES)
    for m in motifs:
        assert m.outline.geom_type == "Polygon", m.name
        assert min_width(m.outline) > SMALL_PARTS + 2, m.name
        if m.relief is not None:  # recessed into the face, and wide enough for the 4 mm cutter everywhere
            assert m.relief.within(m.outline) and m.relief.difference(m.relief.buffer(-2).buffer(2.01)).area < 0.5, m.name
    heights = {round(m.outline.bounds[3] - m.outline.bounds[1], 1) for m in motifs[:26]}
    assert heights == {45.0}  # one row of tiles lines up
    with pytest.raises(KeyError, match="known"):
        shape("dragon")


def test_plain_letters_are_chunky_enough_for_a_magnet_and_too_big_to_swallow():
    for c in ALPHABET:
        m = plain_letter(c)
        x0, _y0, x1, _y1 = m.outline.bounds
        assert m.outline.geom_type == "Polygon" and m.relief is None, c
        assert min_width(m.outline) >= 34 - 1e-6 and 30 < x1 - x0 < 70, c  # about 40 mm wide (W more), I gets bars
        for hole in m.outline.interiors:  # counters stay only where the cutter goes round them
            assert not Polygon(hole).buffer(-2.3).is_empty, c
        piece = magnet_piece(m, magnet=Magnet(6, 3), wall=2.5)
        assert piece.layers[0].pockets[0].shape.buffer(2.5).within(m.outline), c


def test_magnet_piece_closes_the_magnet_in(tmp_path):
    piece = magnet_piece(letter("I"), cuts=CUTS)
    back, front = piece.layers
    [pocket] = back.pockets
    assert (back.name, front.name) == ("I-back", "I-front") and front.shape.equals(back.shape)  # the front caps it
    assert pocket.depth == pytest.approx(3.2) and back.thickness - pocket.depth == pytest.approx(0.8)
    assert 2 * np.sqrt(pocket.shape.area / np.pi) == pytest.approx(10.2, abs=0.02)
    assert pocket.shape.buffer(3).within(front.shape)  # 3 mm walls all round
    assert piece.hardware == ["disc magnet 10 x 3 mm (one per magnet piece)"]

    # milled: a flat pocket floor 0.8 mm above the back face, the rest of the glue face untouched
    stack = Stack("t", "shapeoko-3-xxl", [Layer("plate", 3, box(0, 0, 60, 60))], pieces=[piece], **CUTS)
    job, (dx, dy) = stack.piece_job(piece, back)
    b = build_job(job, tmp_path, view3d=False)
    assert not [str(f) for o in b.outputs for f in o.findings if f.level != "INFO"]
    h, (x0, _x1, y0, _) = sim.simulate(gcode.parse(b.outputs[0].nc.read_text()), job.stock, b.outputs[0].tool)
    x, y = np.meshgrid(x0 + np.arange(h.shape[1]) * 0.2, y0 + np.arange(h.shape[0]) * 0.2)
    at = lambda g: shapely.contains_xy(affinity.translate(g, dx, dy), x, y)
    assert np.allclose(h[at(pocket.shape.buffer(-0.3))], -3.2, atol=1e-6)
    assert np.all(h[at(back.shape.buffer(-1).difference(pocket.shape.buffer(0.3)))] == 0)

    with pytest.raises(ValueError, match="leaves"):
        magnet_piece(letter("I"), back=3.0)  # 0.2 mm under a 3 mm magnet
    with pytest.raises(ValueError, match="too small"):
        magnet_piece(Motif("dot", Point(0, 0).buffer(7)), magnet=Magnet(10, 2))


def test_stack_mills_and_shows_its_pieces(tmp_path):
    plate = box(0, 0, 160, 90)
    a, heart = letter("A"), shape("heart")
    xa, xh = row([a, heart], 120)
    pieces = [magnet_piece(a, cuts=CUTS), magnet_piece(heart, cuts=CUTS)]
    pieces[0].at, pieces[1].at = (20 + xa[0], 45), (20 + xh[0], 45)
    stack = Stack("t", "shapeoko-3-xxl", [Layer("back", 4, plate), Layer("board", 4, plate)], material="multiplex",
                  pieces=pieces, hardware=["1 x steel sheet 0.5 mm, 120 x 50 mm"], **CUTS)
    pb = build_project(stack, tmp_path, board=(300, 200))
    names = {p.name for p in pb.plan.parts}
    assert {"A-front", "A-back", "heart-front", "heart-back"} <= names
    on_sheets = {pl.part.name for ld in pb.plan.loads for pl in ld.sheet.placements}
    assert names == on_sheets and not [f for f in pb.findings if f.level == "ERROR"]
    assert (tmp_path / "t_pieces.png").exists() and len(pb.stack.view) == 3  # the pieces in front, for the previews
    md = (tmp_path / "STACK.md").read_text()
    assert "## Loose pieces" in md and "2 x disc magnet 10 x 3 mm" in md and "steel sheet" in md
    assert "## Parts to buy" in (tmp_path / "PLAN.md").read_text()

    chip = Piece("chip", [Layer("chip", 3, Point(0, 0).buffer(12))])
    _, found = Stack("t", "shapeoko-3-xxl", [Layer("back", 4, plate)], pieces=[chip]).resolve()
    assert any("small-parts cylinder" in f.text for f in found if f.level == "WARNING")
