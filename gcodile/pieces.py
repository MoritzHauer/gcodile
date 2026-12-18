"""Loose pieces: letters and little shapes, each made a magnet piece, to lay out a name on a picture.

A motif is what a piece looks like from the front: its outline, the area recessed into its front face and
the paint. Letters stand raised on a rounded tile (`letter`, the background is recessed) or come on their own,
chunky (`plain_letter`); shapes are their own outline. Every motif is kept too big to swallow: wider than the
small-parts cylinder in every direction
(`shapes.min_width`), with rounded corners. The recesses are drawn for the cutter: nothing narrower than it.

A magnet piece is two parts glued face to face. The back part has a pocket for a disc magnet in the face
that is glued, the front part covers it: the magnet sits closed in between, with a thin floor towards the
board it sticks to.

    pieces = [magnet_piece(letter(c)) for c in ALPHABET] + [magnet_piece(shape(n)) for n in SHAPES]
    Stack(..., pieces=pieces)        # milled on the nested sheets, shown on <name>_pieces.png
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from shapely import affinity
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import polylabel, unary_union

from .ops import Pocket
from .problems import InputError, UnknownName
from .raster import polygons
from .shapes import heart, min_width, soften, text
from .stack_model import Layer, Piece

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SHAPES = ("heart", "smiley", "star", "moon", "anchor", "boat", "fish", "sun")
INK = "#2f4f6f"        # default paint for marks: letters, eyes


@dataclass
class Motif:
    """A piece seen from the front, drawn around (0, 0)."""
    name: str
    outline: BaseGeometry                       # the piece
    relief: BaseGeometry | None = None          # recessed into the front face
    paint: list[tuple[BaseGeometry, str]] = field(default_factory=list)


@dataclass
class Magnet:
    diameter: float = 10.0
    height: float = 3.0
    title: str = "disc magnet"
    fit: float = 0.2            # the pocket is this much wider and deeper: room for the glue


def rounded_box(w: float, h: float, r: float) -> Polygon:
    """A w x h rectangle centred on (0, 0) with corners of radius r."""
    return box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r).buffer(r, quad_segs=16)


def centred(g: BaseGeometry) -> BaseGeometry:
    minx, miny, maxx, maxy = g.bounds
    return affinity.translate(g, -(minx + maxx) / 2, -(miny + maxy) / 2)


def letter(ch: str, *, height: float = 45.0, cap: float = 28.0, font: str | None = None, rim: float = 3.0,
           gap: float = 5.0, min_size: float = 36.0, corner: float = 8.0, cutter: float = 4.0,
           ink: str = INK) -> Motif:
    """A character standing raised on a rounded tile, `height` mm tall so that a row lines up: `cap` mm tall
    capitals on the middle of the tile, a raised rim `rim` mm wide around the edge, and at least `gap` mm of
    recessed background beside the letter (keep it above the cutter diameter). Above and below, a tail may come
    as close to the rim as the cutter allows: the glyph moves up or down to fit, and is scaled down only when it
    is taller than that. Tiles are at least `min_size` mm."""
    glyph = text(ch, cap, font=font)
    gx0, _gy0, gx1, _gy1 = glyph.bounds
    glyph = affinity.translate(glyph, -(gx0 + gx1) / 2, -cap / 2)  # centred on the cap height, not on its tails
    h = max(min_size, height)
    room = h / 2 - rim - cutter - 0.5  # the glyph stays within -room..room: the cutter passes above and below
    _, y0, _, y1 = glyph.bounds
    if y1 - y0 > 2 * room:
        glyph = affinity.scale(glyph, 2 * room / (y1 - y0), 2 * room / (y1 - y0), origin=(0, 0))
        _, y0, _, y1 = glyph.bounds
    glyph = affinity.translate(glyph, 0, min(0.0, room - y1) + max(0.0, -room - y0))
    gx0, _, gx1, _ = glyph.bounds
    tile = rounded_box(max(min_size, gx1 - gx0 + 2 * (rim + gap)), h, corner)
    return _raised(ch, tile, glyph, rim, cutter, ink)


def plain_letter(ch: str, *, cap: float = 42.0, grow: float = 3.0, font: str | None = None,
                 min_size: float = 34.0, cutter: float = 4.0, ink: str = INK) -> Motif:
    """A capital on its own, no tile: the glyph `cap` mm tall, its strokes grown by `grow` mm all round
    (chunky and rounded, wide enough for a magnet inside). Counters too small for a cutter close up. A letter
    narrower than `min_size` in some direction is scaled up a little, and if that is not enough (I) it gets
    bars at the top and bottom, so no letter fits the small-parts cylinder."""
    glyph = centred(text(ch, cap, font=font))
    r = cutter / 2 + 0.1  # gaps the cutter cannot enter close up; outer corners are round from the growing
    outline = glyph.buffer(grow + r, quad_segs=16).buffer(-r, quad_segs=16)
    w = min_width(outline)
    if min_size * 0.88 <= w < min_size:
        outline = affinity.scale(outline, min_size / w, min_size / w, origin=(0, 0))
    elif w < min_size:
        _, y0, _, y1 = outline.bounds
        bar = 2 * grow + 2.0
        bars = [rounded_box(min_size + 2, bar, bar / 2 - 0.1).buffer(0) for _ in range(2)]
        bars = [affinity.translate(bars[0], 0, y1 - bar / 2), affinity.translate(bars[1], 0, y0 + bar / 2)]
        outline = unary_union([outline, *bars]).buffer(r, quad_segs=16).buffer(-r, quad_segs=16)
    # a counter the cutter cannot go round stays closed
    room = cutter / 2 + 0.3
    outline = Polygon(outline.exterior, [h for h in outline.interiors if not Polygon(h).buffer(-room).is_empty])
    return Motif(ch, outline, paint=[(outline, ink)])


def shape(name: str, *, cutter: float = 4.0, ink: str = INK, color: str = "#c8553d") -> Motif:
    """A little shape for a magnet piece: heart, smiley, star, moon, anchor, boat, fish, sun (`SHAPES`).
    `color` paints the shapes that are all one colour, `ink` the marks (eyes, a hull)."""
    if name == "heart":
        return _motif(name, soften(heart(54.0), 3.0), paint=lambda g: [(g, color)])
    if name == "smiley":
        eyes = unary_union([Point(x, 7).buffer(3.8, quad_segs=16) for x in (-9, 9)])
        mouth = soften(Point(0, 2).buffer(16, quad_segs=32).difference(Point(0, 2).buffer(11, quad_segs=32))
                       .intersection(box(-17, -20, 17, -3)), 2.4)
        relief = unary_union([eyes, mouth])
        return _motif(name, Point(0, 0).buffer(25, quad_segs=32), relief, lambda g: [(relief, ink)])
    if name == "star":
        a = np.radians(90 + np.arange(10) * 36)
        rr = np.where(np.arange(10) % 2 == 0, 30.0, 15.0)
        return _motif(name, soften(Polygon(np.column_stack([rr * np.cos(a), rr * np.sin(a)])), 3.0),
                      paint=lambda g: [(g, color)])
    if name == "moon":
        crescent = Point(0, 0).buffer(27, quad_segs=48).difference(Point(15, 8).buffer(21, quad_segs=48))
        return _motif(name, soften(crescent, 3.0))
    if name == "anchor":
        ring = Point(0, 13).buffer(6, quad_segs=24).difference(Point(0, 13).buffer(2.6, quad_segs=24))
        arms = Point(0, -2).buffer(15, quad_segs=32).difference(Point(0, -2).buffer(10, quad_segs=32)) \
            .intersection(box(-16, -20, 16, -4))
        flukes = [Polygon([(s * 9.5, -6.5), (s * 16.5, -6.5), (s * 13, -1.5)]) for s in (-1, 1)]
        anchor = soften(unary_union([ring, box(-2.5, -15, 2.5, 8), box(-10, 3.5, 10, 7.5), arms, *flukes]), 1.0)
        return _raised(name, Point(0, 0).buffer(26, quad_segs=48), anchor, 3.0, cutter, ink)
    if name == "boat":
        hull = Polygon([(-29, 2), (29, 2), (20, -12), (-20, -12)])
        sails = unary_union([Polygon([(2, 4), (2, 36), (24, 4)]), Polygon([(-2, 4), (-2, 30), (-20, 4)])])
        outline = soften(unary_union([hull, sails.buffer(2), box(-2, 2, 2, 36)]), 3.0)
        return _motif(name, outline, paint=lambda g: [(g.intersection(hull.buffer(0.5)), color)])
    if name == "fish":
        body = affinity.scale(Point(0, 0).buffer(1, quad_segs=48), 27, 19)
        eye = Point(-14, 4).buffer(3.2, quad_segs=16)
        return _motif(name, soften(unary_union([body, Polygon([(18, 0), (37, 15), (37, -15)])]), 3.0), eye,
                      lambda g: [(eye, ink)])
    if name == "sun":
        rays = [affinity.rotate(Polygon([(-6, 14), (6, 14), (0, 27)]), k * 45, origin=(0, 0)) for k in range(8)]
        return _motif(name, soften(unary_union([Point(0, 0).buffer(17, quad_segs=48), *rays]), 2.5),
                      paint=lambda g: [(g, "#e8b54a")])
    raise UnknownName(f"unknown shape '{name}' (known: {', '.join(SHAPES)})")


def _motif(name: str, outline: BaseGeometry, relief: BaseGeometry | None = None, paint=None) -> Motif:
    """Centre the outline, and the relief and paint with it, on (0, 0)."""
    minx, miny, maxx, maxy = outline.bounds
    move = lambda g: affinity.translate(g, -(minx + maxx) / 2, -(miny + maxy) / 2)
    return Motif(name, move(outline), move(relief) if relief is not None else None,
                 [(move(g), c) for g, c in (paint(outline) if paint else [])])


def _raised(name: str, tile: BaseGeometry, mark: BaseGeometry, rim: float, cutter: float, ink: str) -> Motif:
    """`mark` stands raised inside a rim: the background between them is recessed, and kept wide enough for
    the cutter (narrower gaps stay raised, so what is milled is what is drawn)."""
    inner = tile.buffer(-rim, quad_segs=16)
    r = cutter / 2 + 0.1
    relief = inner.difference(mark).buffer(-r, quad_segs=16).buffer(r, quad_segs=16)  # where the cutter reaches
    return Motif(name, tile, relief, [(inner.difference(relief), ink)])


def magnet_piece(motif: Motif, *, front: float = 3.0, back: float = 4.0, magnet: Magnet | None = None,
                 relief_depth: float = 1.2, tool: str = "flat-4mm-2f", cuts: dict | None = None,
                 color: str = "#efe6d2", back_color: str = "#c9b28c", wall: float = 3.0,
                 min_floor: float = 0.6) -> Piece:
    """The motif as a two-part magnet piece: `<name>-back` (`back` mm, with the magnet pocket in its front
    face) glued under `<name>-front` (`front` mm, with the relief). The pocket sits at the centre of the
    piece when the walls around it are at least `wall` mm, else where the piece is widest. `magnet`: Magnet()
    when not given."""
    magnet = magnet or Magnet()
    cuts = cuts or {}
    outline = motif.outline
    r = (magnet.diameter + magnet.fit) / 2
    center = outline.centroid
    if not outline.buffer(-(r + wall)).contains(center):
        widest = max(polygons(outline), key=lambda q: q.area)  # a Polygon: the outline's largest part
        center = polylabel(widest, tolerance=0.1)
        if not outline.buffer(-(r + wall)).contains(center):
            raise InputError(f"{motif.name}: too small for a {magnet.diameter:g} mm magnet with {wall:g} mm walls")
    depth = magnet.height + magnet.fit
    if back - depth < min_floor:
        raise InputError(f"{motif.name}: a {depth:g} mm magnet pocket leaves {back - depth:.2f} mm of the "
                         f"{back:g} mm back part, less than {min_floor:g} mm")
    pocket = Point(center).buffer(r, quad_segs=32)
    back_layer = Layer(f"{motif.name}-back", back, outline, color=back_color,
                       pockets=[Pocket(pocket, tool, depth, label="magnet", **cuts)])
    front_layer = Layer(f"{motif.name}-front", front, outline, color=color,
                        pockets=[Pocket(motif.relief, tool, relief_depth, label="relief", **cuts)]
                        if motif.relief is not None and not motif.relief.is_empty else [],
                        paint=[(g, c) for g, c in motif.paint if not g.is_empty])
    return Piece(motif.name, [back_layer, front_layer],
                 hardware=[f"{magnet.title} {magnet.diameter:g} x {magnet.height:g} mm (one per magnet piece)"])


def row(motifs: list[Motif], width: float, gap: float = 4.0) -> list[tuple[float, float]]:
    """Where to put motifs side by side, centred on a line `width` mm long: the (x, y) of each one's
    origin, with the line from x = 0 and y = 0 through the middle of the row. More than fits is an error."""
    widths = [m.outline.bounds[2] - m.outline.bounds[0] for m in motifs]
    total = sum(widths) + gap * (len(motifs) - 1)
    if total > width + 1e-6:
        raise InputError(f"{len(motifs)} pieces need {total:.0f} mm, only {width:g} mm are there")
    x, out = (width - total) / 2, []
    for m, w in zip(motifs, widths):
        out.append((x - m.outline.bounds[0], 0.0))
        x += w + gap
    return out
