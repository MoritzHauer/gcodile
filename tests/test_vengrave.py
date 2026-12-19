"""Plain V-carving of a job (VEngrave in gcodile/vcarve.py): signs, letters and lines, proven through the
simulation of the built G-code and the exact sweep of the V-bit."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import LineString, box

from gcodile import Job, Stock, build, gcode, sim, sweep
from gcodile.check import check
from gcodile.config import load_machine, load_tools
from gcodile.inlay_model import DEPTH_RESERVE, VProfile
from gcodile.job import resolved
from gcodile.post import to_gcode
from gcodile.shapes import stroke_text, text
from gcodile.vcarve import VEngrave

ROOT = Path(__file__).resolve().parent.parent
MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")
OWNED = ["v-30deg-1f", "v-45deg-1f", "v-60deg-1f"]
STOCK = Stock(80, 40, 8)


def sign_job() -> Job:
    spec = importlib.util.spec_from_file_location("sign", ROOT / "projects/sign/job.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.job()


def engrave(op: VEngrave):
    job = resolved(Job("engrave", MACHINE, STOCK, tools=TOOLS))
    tp = op.generate(job)
    prog = gcode.parse(to_gcode(job, [tp]), strict=True)
    return job, tp, prog


def test_the_sign_is_carved_through_the_simulation(tmp_path):
    """The example project: the letters are cut everywhere inside and nowhere outside, as deep as their widest
    stroke allows, the border is a groove of its drawn width, and the build finds nothing to warn about."""
    job = sign_job()
    [out] = build(job, tmp_path)
    assert not [f.text for f in out.findings if f.level != "INFO"]
    milled = (tmp_path / "SETUP.md").read_text()
    assert "WARNING" not in milled and "ERROR" not in milled
    h, (x0, _, y0, _) = sim.simulate(gcode.parse(out.nc.read_text()), job.stock, out.tool, res=0.1)
    ys, xs = np.mgrid[:h.shape[0], :h.shape[1]]
    pts = shapely.points(x0 + xs.ravel() * 0.1, y0 + ys.ravel() * 0.1)
    z = h.ravel()
    letters, border = job.operations[0].region(), job.operations[1].region()
    carved = letters.union(border)
    inside = shapely.covers(carved.buffer(-0.25), pts)
    outside = ~shapely.intersects(carved.buffer(0.25), pts) & shapely.covers(box(*job.stock.bounds), pts)
    assert inside.sum() > 5000 and outside.sum() > 50000
    assert (z[inside] < -0.05).mean() > 0.999          # every stroke is cut, also thin ones and serifs
    assert (z[outside] == 0).all()                     # nothing outside the drawing is touched
    # the deepest place: where the widest stroke is, as deep as the bit sinks into that width
    profile = VProfile.from_tool(out.tool)
    widest = max(2 * shapely.maximum_inscribed_circle(p).length for p in getattr(letters, "geoms", [letters]))
    assert z[shapely.covers(box(*job.stock.bounds), pts)].min() == pytest.approx(
        -profile.depth_for_width(widest), abs=0.05)
    # the border groove is as wide at the top as drawn, within a grid cell of the simulation
    on_border = shapely.covers(border.buffer(-0.15), pts)
    beside = shapely.covers(border.buffer(0.25).difference(border.buffer(0.1)), pts)
    assert (z[on_border] < 0).all() and (z[beside] == 0).all()


@pytest.mark.parametrize("tool_id", OWNED)
@pytest.mark.parametrize("width", [0.6, 1.2, 2.5])
def test_a_groove_is_as_deep_as_its_width_and_the_flat_tip_allow(tool_id, width):
    """An open line becomes a groove `width` wide at the top. Its depth is the V-inlay's depth_for_width:
    (width - tip) / (2 tan(angle / 2)), so the flat tip makes it shallower than a sharp V."""
    profile = VProfile.from_tool(TOOLS[tool_id])
    _, _, prog = engrave(VEngrave(LineString([(10, 20), (60, 20)]), tool_id, width=width))
    cuts = sweep.cuts(prog, TOOLS[tool_id])
    depth = profile.depth_for_width(width)
    assert depth < width / (2 * profile.tan)                 # the tip takes some depth
    across = np.array([(35, 20 + d) for d in (0.0, profile.r0 * 0.5, width / 4, width / 2 + 0.01, width)])
    z = sweep.heights_at(cuts, across)
    assert z[0] == pytest.approx(-depth, abs=2e-3)          # the flat tip at full depth on the line
    assert z[1] == pytest.approx(-depth, abs=2e-3)          # still on the flat of the tip
    assert z[2] == pytest.approx(-(width / 2 - width / 4) / profile.tan, abs=5e-3)   # on the wall
    assert z[3] == 0 and z[4] == 0                           # the groove is no wider than drawn


def test_depth_limits_and_tip_are_respected():
    profile = VProfile.from_tool(TOOLS["v-60deg-1f"])
    op = VEngrave(LineString([(10, 20), (60, 20)]), "v-60deg-1f", width=1.0)
    # the default limit: what the bit cuts, less the reserve the V-inlay keeps, and 1 mm of stock left below
    assert op.depth_limit(profile, 8.0) == pytest.approx(profile.usable_depth - DEPTH_RESERVE)
    assert op.depth_limit(profile, 2.5) == pytest.approx(1.5)
    with pytest.raises(ValueError, match=r"may go 2\.53 mm deep at most, not 2\.6 mm"):
        engrave(VEngrave(op.shape, "v-60deg-1f", width=1.0, max_depth=2.6))
    # a groove no wider than the flat tip would cut nothing
    with pytest.raises(ValueError, match=r"not wider than the 0\.2 mm flat tip"):
        engrave(VEngrave(op.shape, "v-60deg-1f", width=0.2))
    with pytest.raises(ValueError, match="open lines need a groove width"):
        engrave(VEngrave(op.shape, "v-60deg-1f"))
    # wider than the bit carves at the depth limit: refused, the widest place named, no floor left uncut
    with pytest.raises(ValueError, match=r"5\.00 mm wide near X[\d.]+ Y20\.0; v-60deg-1f carves 3\.12 mm wide"):
        engrave(VEngrave(box(10, 17.5, 60, 22.5), "v-60deg-1f"))
    # a lower max_depth narrows what may be carved
    with pytest.raises(ValueError, match=r"carves 1\.35 mm wide at 1\.00 mm"):
        engrave(VEngrave(op.shape, "v-60deg-1f", width=1.5, max_depth=1.0))
    # not a V-bit
    with pytest.raises(ValueError, match="flat-4mm-2f"):
        engrave(VEngrave(op.shape, "flat-4mm-2f", width=1.0))


@pytest.mark.parametrize("tool_id", OWNED)
def test_the_checker_accepts_letters_and_stroke_text(tool_id):
    """Outline text and single-stroke text in one file: ASCII, G21/G90, the first move up, no ERROR or WARNING
    from the checker, and no pass deeper than the stepdown."""
    letters = affinity.translate(text("Hi 8", 7), 6, 22)
    strokes = affinity.translate(stroke_text("CNC", 8, str(ROOT / "gcodile/data/tools/fonts/futural.jhf")), 40, 22)
    job = resolved(Job("check", MACHINE, STOCK, tools=TOOLS))
    tps = [VEngrave(letters, tool_id, label="letters").generate(job),
           VEngrave(strokes, tool_id, width=1.0, label="strokes").generate(job)]
    code = to_gcode(job, tps)
    code.encode("ascii")
    prog = gcode.parse(code, strict=True)
    first = prog.segments[0]
    assert "G21" in code and "G90" in code and first.rapid and first.start[:2] == first.end[:2] and first.end[2] > 0
    tool = TOOLS[tool_id]
    findings = check(prog, MACHINE, STOCK, tool, tool.presets["wood"])
    assert not [f.text for f in findings if f.level != "INFO"]
    assert any("Deepest V-bit cut per pass 0.50 mm" in f.text for f in findings)
    assert prog.points()[:, 2].min() < -0.5                  # more than one level
