"""Entry tests for the places where the Python engine's result depends on GEOS's own behaviour (roadmap phase 5a,
entry gate; docs/architecture/target/geometry-and-tolerances.md, "Entry tests for GEOS-dependent behaviour").

They pin gcodile's behaviour in backend-neutral terms (areas, part and hole counts, gaps closed or not, chord
deviation from the true arc, Hausdorff distance to a recorded reference) that a pure-Rust `gcodile-geom` must
match within ADR 0016's bound. They never compare vertices: no other backend reproduces GEOS's.
"""
import json
import math
import os
from pathlib import Path

import matplotlib
import numpy as np
import pytest
import shapely
from shapely import affinity, wkt
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry

from gcodile import drawing, motifs, vcarve
from gcodile.config import load_tools
from gcodile.formats.svg import read_svg
from gcodile.laser.check import check_svg
from gcodile.milled import _polys
from gcodile.model.vprofile import VProfile
from gcodile.ops import Pocket
from gcodile.pieces import plain_letter, rounded_box
from gcodile.raster import polygons
from gcodile.shapes import text
from gcodile.toolpath import Move
from gcodile.trace import _clean, darkness, trace_array

REFS = json.loads((Path(__file__).parent / "fixtures" / "geos_entry" / "references.json").read_text())
TOOLS = load_tools("mill")
AREA_TOL = 1e-6      # relative: exact repairs (no offset) keep the area
SEAM = 1e-4          # mm, the seam of gcodile/ops.py:160 (0.1 µm), written out so a changed SEAM fails here
QUAD = 64            # segments per quarter circle of the V-carve offsets, gcodile/vcarve.py:37, likewise
REACH_QUAD = 16      # the same for `reached`, gcodile/vcarve.py:45


def bound(offset: float = 0.0) -> float:
    """ADR 0016's diagnostic bound on the Hausdorff distance to a GEOS result: max(0.02 mm, 0.002 x offset)."""
    return max(0.02, 0.002 * offset)


def ref(name: str) -> BaseGeometry:
    return wkt.loads(REFS[name]["wkt"])


def parts(g: BaseGeometry) -> list[Polygon]:
    return [p for p in polygons(g) if p.area > 1e-9]


def same_shape(got: BaseGeometry, want: BaseGeometry, offset: float = 0.0) -> None:
    assert got.is_valid
    assert len(parts(got)) == len(parts(want))
    assert sum(len(p.interiors) for p in parts(got)) == sum(len(p.interiors) for p in parts(want))
    assert got.area == pytest.approx(want.area, rel=1e-4, abs=1e-6)
    assert got.hausdorff_distance(want) <= bound(offset)


# ---------------------------------------------------------------- inputs with a ring defect

# A bow-tie (figure eight): the ring crosses itself at (20, 20) in SVG coordinates. GEOS's buffer(0) keeps one lobe
# and drops the other; a non-zero or even-odd fill would keep both. With the SVG's Y axis flipped
# (Y up, 40 mm page), the kept lobe is the one the ring runs round clockwise: the left one, 100 of 200 mm².
BOWTIE = "M 10 10 L 30 30 L 30 10 L 10 30 Z"
BOWTIE_LOBE = Polygon([(10, 10), (10, 30), (20, 20)])
# A self-touching ring: the outline runs into the square and back out through the same point (15, 25 in SVG
# coordinates), cutting a narrow triangle out of it. buffer(0) turns the inverted triangle into a hole touching the shell.
TOUCH = "M 5 5 L 25 5 L 25 25 L 15 25 L 17 15 L 13 15 L 15 25 L 5 25 Z"
TOUCH_SHAPE = Polygon([(5, 15), (25, 15), (25, 35), (5, 35)], [[(15, 15), (17, 25), (13, 25)]])   # Y up


def svg(d: str, stroke: str = "#ff0000", fill: str = "none") -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="40mm" viewBox="0 0 40 40">'
            f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="0.1"/></svg>')


DEFECTS = [pytest.param(BOWTIE, BOWTIE_LOBE, id="bowtie"), pytest.param(TOUCH, TOUCH_SHAPE, id="self-touching")]


def centred(g: BaseGeometry) -> BaseGeometry:
    x0, y0, x1, y1 = g.bounds
    return affinity.translate(g, -(x0 + x1) / 2, -(y0 + y1) / 2)


# ---------------------------------------------------------------- the 12 buffer(0) repairs

def test_pieces_bars_are_valid_without_repair():
    """gcodile/pieces.py:102: rounded_box(...).buffer(0) for the bars of a narrow letter. rounded_box is a box's
    round buffer and always valid, so the repair is a no-op on every engine path; pinned is the result it feeds."""
    bar = rounded_box(36.0, 8.0, 3.9)
    assert bar.is_valid and bar.buffer(0).area == pytest.approx(bar.area, rel=AREA_TOL)
    outline = plain_letter("I").outline                 # "I" is too narrow even scaled up: it gets the bars
    assert isinstance(outline, Polygon) and not outline.interiors
    x0, _, x1, _ = outline.bounds
    assert x1 - x0 >= 34.0                              # min_size: the bars made it wide enough
    same_shape(outline, ref("plain_letter_I"))


# A 5x5 darkness grid traced at the darkness of its 0.5 pixels: where a pixel sits exactly on the threshold,
# contourpy returns a ring that runs out along a zero-width spike and back (GEOS: "Ring Self-intersection").
# buffer(0) removes the spike before the topology-preserving simplify; left in, the spike holds a vertex the
# simplify must keep, and the largest shape comes out 11.64 mm² instead of 12.01 mm².
SADDLE = np.array([[0.25, 0.25, 0.75, 0.25, 0.75], [0.5, 0.75, 0.75, 0.75, 0.25], [0.0, 1.0, 1.0, 0.5, 0.75],
                   [0.0, 0.5, 0.5, 0.75, 0.25], [0.0, 1.0, 0.75, 0.25, 0.75]])


def test_trace_repairs_contour_ring_on_threshold():
    """gcodile/trace.py:130: Polygon(contour rings).buffer(0) on contourpy's filled contour, which touches itself
    when a pixel's darkness equals the threshold."""
    rgb = np.repeat((1 - SADDLE)[..., None], 3, axis=2)
    t = float(darkness(rgb)[1, 0])
    tr = trace_array(rgb, width=5.0, levels=1, thresholds=[t], blur=0, simplify=0.4, min_area=0.0, board=False)
    want = ref("trace_saddle")
    assert len(tr.shapes) == 3 and all(x.geom.is_valid for x in tr.shapes)
    assert tr.shapes[0].geom.area == pytest.approx(max(p.area for p in parts(want)), rel=1e-4)
    same_shape(MultiPolygon([x.geom for x in tr.shapes]), want)


def test_trace_clean_repairs_rings():
    """gcodile/trace.py:145: Polygon(exterior, kept holes).buffer(0) in _clean. From trace_array its input is already
    valid (the topology-preserving simplify comes first), so on that path the repair is a no-op: this calls _clean
    directly with a self-touching ring and a pinhole to pin what it does with a defect. (A symmetric bow-tie never
    gets there: its signed area is 0, so _clean drops it as a speck before the repair.)"""
    touching = Polygon([(5, 35), (25, 35), (25, 15), (15, 15), (17, 25), (13, 25), (15, 15), (5, 15)])  # TOUCH, Y up
    pinhole = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], [[(4, 4), (4.5, 4), (4.5, 4.5), (4, 4.5)]])
    out = _clean([touching, pinhole], min_area=1.0)
    assert len(out) == 2 and all(p.is_valid for p in out)
    same_shape(out[0], TOUCH_SHAPE)
    assert out[1].area == pytest.approx(100.0, rel=AREA_TOL) and not out[1].interiors   # the pinhole is gone


def test_text_repairs_self_intersecting_glyph():
    """gcodile/shapes.py:106: Polygon(glyph ring).buffer(0) before the even-odd fill. cmss10's "g" (bundled with
    matplotlib) flattens into a ring that crosses itself; without the repair the even-odd fill raises."""
    font = os.path.join(matplotlib.get_data_path(), "fonts", "ttf", "cmss10.ttf")
    g = text("g", 20.0, font=font)
    assert isinstance(g, Polygon) and len(g.interiors) == 2
    same_shape(g, ref("text_g_cmss10"))


@pytest.mark.parametrize("d, want", DEFECTS)
def test_motif_parse_repairs_closed_cut_paths(d, want):
    """gcodile/motifs.py:95: Polygon(closed path).buffer(0) for a motif's closed outlines (bow-tie, self-touching)."""
    same_shape(motifs.parse(svg(d)), centred(want))


@pytest.mark.parametrize("d, want", DEFECTS)
def test_motif_parts_repairs_fills(d, want):
    """gcodile/motifs.py:121: Polygon(fill subpath).buffer(0) in parts()' even-odd fill (bow-tie, self-touching)."""
    got = motifs.parts(svg(d, stroke="none", fill="#000000"))
    assert list(got) == ["#000000"]
    same_shape(got["#000000"], centred(want))


@pytest.mark.parametrize("d, want", DEFECTS)
def test_motif_parts_repairs_closed_lines(d, want):
    """gcodile/motifs.py:135: Polygon(closed stroke).buffer(0) for parts()' closed engrave lines (bow-tie,
    self-touching)."""
    got = motifs.parts(svg(d, stroke="#0000ff"))
    assert list(got) == ["#0000ff"]
    same_shape(got["#0000ff"], centred(want))


@pytest.mark.parametrize("mask, n_parts, n_holes, cells", [
    pytest.param([[1, 0], [0, 1]], 2, 0, 1.0, id="diagonal"),
    pytest.param([[1, 1, 1, 1], [1, 0, 0, 1], [1, 0, 1, 1], [1, 1, 1, 1]], 1, 1, 13.0, id="hole-with-notch"),
    pytest.param([[0, 1, 0], [1, 0, 1], [0, 1, 0]], 4, 0, 2.0, id="saddles"),
])
def test_milled_polys_from_mask(mask, n_parts, n_holes, cells):
    """gcodile/milled.py:309: Polygon(contour rings).buffer(0) on a boolean mask's filled contour. With 0/1 values
    and the 0.5 level no contour vertex lies on a data value, and no defect was found (every 3x3 and 4x4 mask, and
    20,000 random masks up to 15x15: no invalid ring): the repair is a no-op there. Pinned: part and hole counts,
    also at saddles, and the area in cells (the 0.5 contour cuts corners: an isolated cell becomes a diamond of
    half a cell)."""
    m = np.array(mask, bool)
    res = 0.25
    xs, ys = np.arange(m.shape[1]) * res, np.arange(m.shape[0]) * res
    g = _polys(m, xs, ys)
    assert g.is_valid
    ps = parts(g)
    assert len(ps) == n_parts and sum(len(p.interiors) for p in ps) == n_holes
    assert g.area == pytest.approx(cells * res ** 2, rel=1e-9)


@pytest.mark.parametrize("d, want", DEFECTS)
def test_drawing_parse_repairs_closed_paths(d, want):
    """gcodile/drawing.py:163: Polygon(closed path).buffer(0) in a drawn area's even-odd fill (bow-tie,
    self-touching)."""
    g, _ = drawing.parse(svg(d), "area", (0, 0, 40, 40), color="#ff0000")
    same_shape(g, want)


def test_laser_check_judges_repaired_cut_path():
    """gcodile/laser/check.py:201: Polygon(cut path).buffer(0) before the neck and slit tests. Without it the
    narrowing of a bow-tie raises a GEOS TopologyException. A thin bow-tie: only the kept (left) lobe is judged
    and has one neck; a self-touching outline has one slit at the touching point."""
    def found(d: str) -> list[tuple[str, str]]:
        return [(f.level, f.text) for f in check_svg(read_svg(svg(d))) if "narrower" in f.text]

    assert found(BOWTIE) == []
    thin = found("M 10 10 L 30 13 L 30 10 L 10 13 Z")       # crosses at x = 20
    assert len(thin) == 1 and thin[0][0] == "WARNING" and "neck" in thin[0][1]
    x = float(thin[0][1].split("at (")[1].split(",")[0])
    assert 10 < x < 20                                     # in the kept left lobe
    touch = found(TOUCH)
    assert len(touch) == 1 and "slit" in touch[0][1]


@pytest.mark.parametrize("d, want", DEFECTS)
def test_svg_engrave_repairs_fills(d, want):
    """gcodile/formats/svg.py:87: Polygon(fill subpath).buffer(0) in SvgFile.engrave() (bow-tie, self-touching)."""
    same_shape(read_svg(svg(d, stroke="none", fill="#000000")).engrave(), want)


@pytest.mark.parametrize("d, want", DEFECTS)
def test_svg_parts_repairs_cut_paths(d, want):
    """gcodile/formats/svg.py:96: Polygon(cut path).buffer(0) in SvgFile.parts(), the laser sheet's material
    (bow-tie, self-touching)."""
    same_shape(read_svg(svg(d)).parts(), want)


# ---------------------------------------------------------------- the 0.1 µm mitre seam

def seam_pocket(shape: BaseGeometry, clearance: BaseGeometry) -> BaseGeometry:
    return Pocket(shape, "flat-4mm-2f", 2.0, clearance=clearance).cutting_shape()


@pytest.mark.parametrize("gap, closes", [(0.5 * SEAM, True), (1.9 * SEAM, True), (2.1 * SEAM, False), (1e-3, False)])
def test_seam_closes_hairline_gap(gap, closes):
    """gcodile/ops.py:160: buffer(SEAM, mitre).buffer(-SEAM, mitre) on the pocket and its relief. A straight gap
    narrower than 2 x SEAM (0.2 µm) closes into one part; a wider one stays."""
    shape, clearance = box(0, 0, 10, 10), box(10 + gap, 0, 20, 10)
    g = seam_pocket(shape, clearance)
    assert g.is_valid
    assert len(parts(g)) == (1 if closes else 2)
    want = 200.0 - (0.0 if closes else 10 * gap)
    assert g.area == pytest.approx(want, abs=1e-6)
    assert g.hausdorff_distance(shape.union(clearance)) <= 2 * SEAM   # the corners stay where they were (mitre)


def test_seam_closes_hairline_hole():
    """gcodile/ops.py:160: the same seam fills a hairline hole left between the pocket and its relief, so the
    inward buffer does not mill round it like an island; a hole wider than 2 x SEAM stays."""
    shape = Polygon([(0, 0), (20, 0), (20, 10), (0, 10)], [[(5, 4), (15, 4), (15, 6), (5, 6)]])
    for w, holes in ((0.5 * SEAM, 0), (1e-3, 1)):
        clearance = box(5, 4, 15, 6 - w)        # fills the pocket's hole up to a hairline strip of width w
        g = seam_pocket(shape, clearance)
        assert isinstance(g, Polygon) and len(g.interiors) == holes
        assert g.area == pytest.approx(200.0 - (0 if holes == 0 else 10 * w), abs=1e-6)


def test_seam_keeps_sharp_corners():
    """gcodile/ops.py:160: the seam's mitre joins: a 10 degree spike keeps its tip where it was. Round joins pull it
    back by about 9e-7 mm, bevel joins by about 9e-5 mm (measured on GEOS 3.14.1)."""
    spike = Polygon([(0, 0), (20, 0), (20, 20 * math.tan(math.radians(10)))])
    g = seam_pocket(spike, Polygon())
    assert isinstance(g, Polygon)
    tip = shapely.Point(0, 0)
    assert g.distance(tip) <= 1e-7
    assert g.hausdorff_distance(spike) <= 2 * SEAM


# ---------------------------------------------------------------- round caps: QUAD and REACH_QUAD

def chord_error(segments_per_quarter: int) -> float:
    """How far a round offset's chords fall short of the true arc, per mm of radius."""
    return 1 - math.cos(math.pi / (4 * segments_per_quarter))


def test_cap_region_arc_within_quad_chord_error():
    """gcodile/vcarve.py:37 (QUAD = 64): cap_region's inward offset keeps the offset radius from a reflex corner,
    along an arc. Its chords cut across that arc by at most radius x (1 - cos(pi / 256)) (vcarve.ARC), and only
    toward the corner: the cap region covers the true offset (the clearing end mills keep `inset * ARC` more
    room for it, `VCarve._mill`)."""
    profile = VProfile.from_tool(TOOLS["v-60deg-1f"])
    region = Polygon([(0, 0), (30, 0), (30, 12), (12, 12), (12, 30), (0, 30)])     # reflex corner at (12, 12)
    depth = 3.0
    d = profile.r0 + depth * profile.tan
    cap = vcarve.cap_region(region, profile, depth)
    exact = region.buffer(-d, quad_segs=4096)
    assert cap.is_valid and isinstance(cap, Polygon)
    assert cap.buffer(1e-9).covers(exact)                     # the chords only add area, toward the corner
    assert cap.hausdorff_distance(exact) <= d * chord_error(QUAD) + 1e-9
    # the arc is there: the cap boundary keeps the offset distance from the corner, to the chord error
    corner = shapely.Point(12, 12)
    assert cap.exterior.distance(corner) == pytest.approx(d, abs=d * chord_error(QUAD) + 1e-9)
    assert 0 <= cap.area - exact.area <= cap.length * d * chord_error(QUAD)


def test_reached_caps_within_reach_quad_chord_error():
    """gcodile/vcarve.py:45 (REACH_QUAD = 16): reached() buffers a feed move with round caps of 16 segments a
    quarter. They fall short of the true stadium by at most r x (1 - cos(pi / 64)), about 0.0012 mm per mm, and
    never reach beyond it: the uncut floor note counts a little more uncut floor, never less."""
    r = 3.0
    moves = [Move(0, 0, 5), Move(0, 0, -1, 100), Move(20, 0, -1, 100), Move(20, 0, 5)]
    got = vcarve.reached(moves, -0.5, r)
    exact = LineString([(0, 0), (20, 0)]).buffer(r, quad_segs=4096)
    assert isinstance(got, Polygon) and got.is_valid
    assert exact.buffer(1e-9).covers(got)
    assert got.hausdorff_distance(exact) <= r * chord_error(REACH_QUAD) + 1e-9
    assert got.area <= exact.area
    assert got.area == pytest.approx(exact.area, rel=2 * chord_error(REACH_QUAD))


def test_reached_union_is_one_part():
    """gcodile/vcarve.py:45: two crossing rows of moves at the same radius merge into one reached area."""
    moves = [Move(0, 0, -1, 100), Move(20, 0, -1, 100), Move(20, 0, 5), Move(10, -10, 5),
             Move(10, -10, -1, 100), Move(10, 10, -1, 100)]
    got = vcarve.reached(moves, -0.5, 1.0)
    assert isinstance(got, Polygon) and not isinstance(got, MultiPolygon) and got.is_valid
