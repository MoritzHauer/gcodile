"""First test: 2.5D heart, ~75 mm wide, cut out of 8 mm plywood with a 4 mm two-flute end mill.

Deliberately cautious: lower feed and stepdown than the tool library preset.
"""
from shapely import affinity

from gcodile import Job, Stock
from gcodile.ops import Profile, Tabs
from gcodile.shapes import heart

THICKNESS = 8.0  # mm plywood - measure the board, adjust and rebuild if it differs
MATERIAL = "multiplex"  # gcodile/data/tools/materials.toml
OVERCUT = 0.8    # mm into the spoilboard: slightly too deep beats not cutting through
MARGIN = 12.0    # mm around the heart (room for the tool and screws)


def job() -> Job:
    shape = heart(width=75.0)
    _, _, w, h = shape.bounds
    stock = Stock(size_x=round(w + 2 * MARGIN), size_y=round(h + 2 * MARGIN), thickness=THICKNESS, material=MATERIAL)
    shape = affinity.translate(shape, (stock.size_x - w) / 2, (stock.size_y - h) / 2)

    return Job(
        name="heart",
        machine="shapeoko-3-xxl",
        stock=stock,
        parts=[shape],
        operations=[
            Profile(
                shape, tool="flat-4mm-2f", side="outside",
                depth=THICKNESS + OVERCUT,
                stepdown=2.5,            # max per pass, spread evenly (4 x 2.2 mm)
                feed=800, plunge=300,
                tabs=Tabs(count=4, width=6.0, height=1.5),
                label="heart outside profile",
            )
        ],
        notes=[
            "First run: feed 800 mm/min and 2.2 mm stepdown (preset: 1000 / 4 mm). "
            "If it runs smoothly, raise the feed override during the run.",
            f"Cuts {OVERCUT:g} mm into the spoilboard so the heart is surely through. "
            f"If the board is thicker than {THICKNESS + OVERCUT:g} mm, change THICKNESS!",
            "Cut the holding tabs with a knife or saw afterwards and sand them flush.",
            "The top notch gets a 2 mm radius (tool radius) - that is expected.",
        ],
    )
