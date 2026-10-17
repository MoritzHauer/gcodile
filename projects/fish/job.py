"""Example code project: a fish swims in the waves of a framed picture when you push it.

Four sheets, back to front: the back with a wavy groove, the fish riding two pins in that groove next to a spacer
frame, and the front frame whose window shows the sea above a wavy water line. The water band hides the groove
and the pins; the wavy groove rocks the fish as it is pushed along.

What can be changed without editing this file (gcodile.params):
- settings: param() below, e.g. `gcodile code set projects/fish water_line=62`
- objects to redraw in Inkscape: named("fish"), named("track"), named("window"),
  e.g. `gcodile code export projects/fish fish` ... `gcodile code import projects/fish fish fish.svg`
The app (`gcodile app projects/fish`) shows both as fields and buttons. Values and redrawn objects live in
params.json and overrides/ next to this file; the stack derives pin holes, the groove and the spacer's cut-out
from whatever is in place.
"""
import numpy as np
from shapely.geometry import LineString, Point, Polygon, box

from gcodile import Layer, PinTrack, Stack
from gcodile.params import named, param
from gcodile.shapes import cubic_bezier, soften

W, H = 220.0, 150.0          # the picture, mm
BAND = 14.0                  # frame band around the window
CORNER = 6.0                 # outer corner radius
SHEET = 3.0                  # front and fish: multiplex 3 mm (in stock)
SPACER = 4.0                 # the fish's plane: 1 mm thicker than the fish, so it runs freely
BACK = 4.0                   # the groove sheet

WATER_LINE = param("water_line", 58.0, "mm", 45, 80, "mean height of the water line: the top edge of the water band "
                   "that hides the track", step=1)
WAVES = param("wave_height", 4.0, "mm", 0, 8, "how high the water line waves", step=0.5)
TRACK_Y = param("track_height", 38.0, "mm", 28, 50, "mean height of the track the fish rides on", step=1)
ROCK = param("track_wave", 3.0, "mm", 0, 6, "how far the track waves up and down: how much the fish rocks", step=0.5)
FISH_LENGTH = param("fish_length", 110.0, "mm", 85, 130, "the fish from tail to nose", step=1)
TRAVEL = param("travel", 60.0, "mm", 20, 80, "how far the fish swims", step=5)

PIN_X = 60.0                 # the first pin, from the left edge of the picture
PINS = 56.0                  # pin spacing: the lever check wants the fish's height below 1.4 x this
TRACK_DEPTH = 2.5            # groove in the back's front face (of 4 mm)


def water(x):
    return WATER_LINE + WAVES * np.sin(2 * np.pi * (x - BAND) / 64.0)


def track() -> LineString:
    """The centre line of the groove: a gentle wave along the picture."""
    xs = np.linspace(BAND + 4, W - BAND - 4, 361)
    line = LineString(np.column_stack([xs, TRACK_Y + ROCK * np.sin(2 * np.pi * (xs - PIN_X) / 90.0)]))
    return named("track", line, "the groove the fish rides in (an open line, left to right)")


def on_track(line: LineString, x: float) -> tuple[float, float]:
    """Where the track crosses x (the nearest point if it does not): the pins follow a redrawn track."""
    hit = line.intersection(LineString([(x, -1e4), (x, 1e4)]))
    p = min(getattr(hit, "geoms", [hit]), key=lambda g: g.coords[0][1]) if not hit.is_empty else \
        line.interpolate(line.project(Point(x, TRACK_Y)))
    return p.coords[0]


def fish() -> Polygon:
    """A plump fish facing right, swimming above the water line. Drawn with Béziers, rounded for the 4 mm cutter."""
    x0, y0, s = 22.0, 72.0, FISH_LENGTH / 110.0     # tail end, centre line, scale
    p = lambda x, y: (x0 + s * x, y0 + s * y)
    body = np.vstack([
        cubic_bezier(p(26, 0), p(40, 30), p(85, 34), p(110, 4))[:-1],      # back to the nose
        cubic_bezier(p(110, 4), p(112, -2), p(108, -8), p(100, -12))[:-1],  # the mouth
        cubic_bezier(p(100, -12), p(80, -40), p(40, -38), p(26, 0))[:-1],   # belly back to the tail
    ])
    tail = Polygon([p(28, 2), p(0, 24), p(8, 0), p(0, -24), p(28, -2)])
    fin = Polygon(cubic_bezier(p(48, 20), p(58, 36), p(76, 34), p(82, 22)))
    shape = soften(Polygon(body).union(tail).union(fin), 2.6)
    eye = Point(p(92, 8)).buffer(4.0 * s)
    return named("fish", shape.difference(eye), "the fish, seen from the front (outline with the eye as a hole)")


def keel(pins) -> Polygon:
    """The part under the fish that carries the pins, hidden below the water: derived from the pins, so a redrawn
    fish or track keeps working as long as the fish reaches down to it."""
    (x1, y1), (x2, y2) = pins
    top = WATER_LINE - WAVES - 2.0
    return soften(box(x1 - 8, min(y1, y2) - 8, x2 + 8, max(top, max(y1, y2) + 8)), 4.0)


def with_keel(body: Polygon, pins) -> Polygon:
    """The fish and its keel as one part; where they meet, the inside corners get a 3 mm fillet for the cutter."""
    k = keel(pins)
    joined = body.union(k)
    return joined.union(joined.buffer(3.0).buffer(-3.0).intersection(k.buffer(4.0)))


def window() -> Polygon:
    """The sea above the water line, inside the frame band."""
    xs = np.linspace(BAND, W - BAND, 241)
    pts = [(BAND, H - BAND), *zip(xs, water(xs)), (W - BAND, H - BAND)]
    return named("window", soften(Polygon(pts), 4.0), "the window in the front: sea and sky above the water line")


def job() -> Stack:
    outline = soften(box(0, 0, W, H), CORNER)
    line = track()
    pins = (on_track(line, PIN_X), on_track(line, PIN_X + PINS))
    motion = PinTrack(line, pins, travel=TRAVEL, seat="back", pin=8.0, depth=TRACK_DEPTH)
    return Stack(
        "fish", "shapeoko-3-xxl",
        [
            Layer("back", BACK, outline, color="#7fb3d5"),
            (Layer("fish", SHEET, with_keel(fish(), pins), color="#e07a5f", motion=motion),
             Layer("spacer", SPACER, outline, color="#e2cfa8")),
            Layer("front", SHEET, outline.difference(window()), color="#3d6f8e"),
        ],
        material="multiplex", stepdown=2.5, feed=800, plunge=300,   # the heart's cautious first-run values
        positions=(0.0, 0.5, 1.0),
        notes=["Push the fish along the window with a finger: it rocks on the wavy track.",
               "Paint the layers before gluing; keep paint and glue off the faces that slide."],
    )
