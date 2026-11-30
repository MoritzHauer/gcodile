"""Example V-carving: a small door sign, letters and a border line carved with a 60 degree V-bit.

The V-bit alone carves everything (`VEngrave`): each place as deep as it is wide, so the letters get sharp
inside corners and sloping walls. Its widest cut is about 3.1 mm across, so the letters stay small and the
border is an open line carved as a 1.2 mm groove.

Settings (`gcodile code set projects/sign text=Garage`, or the app): the text and its height.
"""
from shapely import affinity
from shapely.geometry import box

from gcodile import Job, Stock
from gcodile.params import param
from gcodile.shapes import text
from gcodile.vcarve import VEngrave

THICKNESS = 8.0        # mm multiplex - measure the board, adjust and rebuild if it differs
MATERIAL = "multiplex"  # gcodile/data/tools/materials.toml
VBIT = "v-60deg-1f"    # owned; the widest stroke it carves is about 3.1 mm
TEXT = param("text", "Workshop", help="the text on the sign")
HEIGHT = param("text_height", 9.0, "mm", 5, 10, "height of the capital letters. The widest stroke must stay below "
               "3.1 mm: heavy letters (W, M) may be refused above about 9.5 mm, and the build names the place", step=0.5)
MARGIN = 9.0           # mm between the text and the border line
BORDER = 1.2           # mm: top width of the border groove
EDGE = 6.0             # mm between the border line and the stock edge


def job() -> Job:
    letters = text(TEXT, HEIGHT)
    x0, y0, x1, y1 = letters.bounds
    w, h = x1 - x0 + 2 * MARGIN, y1 - y0 + 2 * MARGIN
    stock = Stock(size_x=round(w + 2 * EDGE), size_y=round(h + 2 * EDGE), thickness=THICKNESS, material=MATERIAL)
    letters = affinity.translate(letters, (stock.size_x - (x1 - x0)) / 2 - x0, (stock.size_y - (y1 - y0)) / 2 - y0)
    frame = box(EDGE, EDGE, stock.size_x - EDGE, stock.size_y - EDGE)
    border = frame.buffer(-2.0).buffer(2.0).exterior          # an open line: rounded corners, carved as a groove

    return Job(
        name="sign",
        machine="shapeoko-3-xxl",
        stock=stock,
        parts=[box(0, 0, stock.size_x, stock.size_y), letters],   # the board, with the letters drawn on it
        operations=[
            VEngrave(letters, VBIT, label="letters"),
            VEngrave(border, VBIT, width=BORDER, label="border"),
        ],
        notes=[
            f"V-carving only: nothing is cut through. Clamp the {THICKNESS:g} mm board anywhere outside the border.",
            "Zero Z on the board's top with the V-bit's tip: every depth is measured from there.",
            "The V-bit's feeds are careful first values (ESTIMATE in gcodile/data/tools/mill.toml); try it on scrap first.",
        ],
    )
