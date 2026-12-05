"""`gcodile laser check | burn | stack`: every rule of the retired laser_check.py, the burn simulation's options
and layered stacks, on files drawn for the test (ADR 0007). The burn physics are in test_laser.py."""
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from gcodile.__main__ import main
from gcodile.laser import stack as stk
from gcodile.raster import erode, label

R = 'fill="none" stroke="#ff0000" stroke-width="0.1"'
BAD_SVG = f'''<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">
<rect x="5" y="5" width="40" height="40" {R}/>
<rect x="5" y="5" width="40" height="40" {R}/>
<polyline points="60,5 90,5 90,40" {R}/>
<rect x="50" y="10" width="0.5" height="0.5" {R}/>
<rect x="46" y="20" width="10" height="10" {R}/>
<rect x="95" y="45" width="10" height="10" {R}/>
<text x="10" y="48" font-size="1">tiny</text>
<path d="M60,45 L80,45" fill="#000" stroke="#000" stroke-width="0.05"/>
</svg>'''
GOOD_SVG = f'''<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">
<rect x="5" y="5" width="40" height="40" rx="2" {R}/><circle cx="70" cy="25" r="10" {R}/>
<path d="M10,10 H40" stroke="#000" stroke-width="0.2"/></svg>'''
DOC = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="100mm" ' \
      'height="50mm" viewBox="0 0 100 50">{}</svg>'
CUT = f'<rect x="60" y="20" width="20" height="20" {R}/>'


def run(capsys, *argv) -> tuple[int, str]:
    code = main(["laser", *map(str, argv)])
    out = capsys.readouterr()
    return code, out.out + out.err


def svg_file(tmp_path: Path, text: str, name: str = "t.svg") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_check_finds_every_rule_of_laser_check(tmp_path, capsys):
    """The old script's BAD_SVG case: every finding, at the old locations (mm from the top-left)."""
    code, out = run(capsys, "check", svg_file(tmp_path, BAD_SVG), "--bed", "80x80")
    assert code == 1
    for needle in ["[ERROR] duplicate cut path", "[ERROR] open cut path", "[WARNING] tiny cut shape",
                   "[ERROR] cut path extends outside the document at (95.0, 45.0) mm", "<text> element",
                   "1 texts smaller than 1.5 mm: likely unreadable when engraved (first) at (10.0, 48.0) mm",
                   "engrave lines thinner than the beam (0.1 mm): they burn at beam width, or vanish in fill mode "
                   "at (60.0, 45.0) mm",
                   "[ERROR] document 100 x 50 mm is larger than the work area 80 x 80 mm",
                   "Cut 6 paths, 467 mm (~0.8 min at 10 mm/s)", "cut lines closer than 1 mm"]:
        assert needle in out, (needle, out)
    lines = [ln.strip() for ln in out.splitlines()[1:]]
    levels = [ln.split("]")[0] for ln in lines]
    assert levels == sorted(levels, key=["[ERROR", "[WARNING", "[INFO"].index), "ERROR, then WARNING, then INFO"


def test_check_clean_file_and_options(tmp_path, capsys):
    good = svg_file(tmp_path, GOOD_SVG)
    code, out = run(capsys, "check", good)
    assert code == 0 and "[ERROR]" not in out and "[WARNING]" not in out, out
    assert "Cut 2 paths, 219 mm (~0.4 min at 10 mm/s)" in out
    assert "(~0.2 min at 20 mm/s)" in run(capsys, "check", good, "--cut-speed", "20")[1]
    assert "larger than the work area" not in run(capsys, "check", good, "--bed", "120x60")[1]
    assert "only turned by 90 degrees" in run(capsys, "check", good, "--bed", "50x100")[1]
    # the machine profile's work area, and --bed instead of it
    assert run(capsys, "check", good, "--machine", "omtech-max1060")[0] == 0
    assert run(capsys, "check", good, "--machine", "omtech-max1060", "--bed", "80x40")[0] == 1
    # thresholds: --min-text, --min-gap, --min-feature, --spot
    tiny = svg_file(tmp_path, DOC.format(CUT + '<text x="10" y="10" font-size="2">a</text>'), "tiny.svg")
    assert "texts smaller" not in run(capsys, "check", tiny)[1]
    assert "1 texts smaller than 3 mm" in run(capsys, "check", tiny, "--min-text", "3")[1]
    gap = svg_file(tmp_path, DOC.format(f'<rect x="5" y="5" width="20" height="20" {R}/>'
                                        f'<rect x="27" y="5" width="20" height="20" {R}/>'), "gap.svg")
    assert "closer than" not in run(capsys, "check", gap)[1]
    assert "closer than 3 mm" in run(capsys, "check", gap, "--min-gap", "3")[1]
    small = svg_file(tmp_path, DOC.format(CUT + f'<rect x="5" y="5" width="2" height="2" {R}/>'), "small.svg")
    assert "tiny cut shape" not in run(capsys, "check", small)[1]
    assert "tiny cut shape" in run(capsys, "check", small, "--min-feature", "3")[1]
    line = svg_file(tmp_path, DOC.format(CUT + '<path d="M5,5 H40" stroke="#000" stroke-width="0.2"/>'), "l.svg")
    assert "thinner than the beam" not in run(capsys, "check", line)[1]
    assert "thinner than the beam (0.3 mm)" in run(capsys, "check", line, "--spot", "0.3")[1]
    # --cut-color: blue cut lines
    blue = svg_file(tmp_path, GOOD_SVG.replace("#ff0000", "#0000ff"), "blue.svg")
    assert "no cut lines in red (#ff0000)" in run(capsys, "check", blue)[1]
    assert "Cut 2 paths" in run(capsys, "check", blue, "--cut-color", "#0000FF")[1]


@pytest.mark.parametrize("body, level, needle", [
    ('<rect x="5" y="5" width="20" height="20" fill="#00ff00" stroke="#ff0000" stroke-width="0.1"/>',
     "WARNING", "cut shape <rect> also has a fill (#00ff00)"),
    (f'<rect x="5" y="5" width="20" height="20" fill="none" stroke="#ff0000" stroke-width="0.5"/>{CUT}',
     "INFO", "cut stroke 0.50 mm wide"),
    (f'{CUT}<rect x="5" y="5" width="5" height="5" fill="#000" style="display:none"/>', "WARNING", "hidden <rect>"),
    (f'{CUT}<rect x="5" y="5" width="5" height="5" fill="#000" visibility="hidden"/>', "WARNING", "hidden <rect>"),
    (f'{CUT}<defs><clipPath id="c"><rect width="9" height="9"/></clipPath></defs>'
     '<rect x="5" y="5" width="20" height="20" fill="#000" clip-path="url(#c)"/>', "WARNING", "clipPath/mask used"),
    (f'{CUT}<image x="5" y="5" width="9" height="9" xlink:href="data:image/png;base64,AA=="/>', "INFO",
     "embedded raster image"),
    (f'{CUT}<use xlink:href="#x" x="5"/>', "WARNING", "<use> clone"),
    (f'{CUT}<text x="5" y="20" font-size="5">Hi</text>', "WARNING", "<text> element: convert text to paths"),
    (f'{CUT}<path d="M5,5 L30,5 L30,30" fill="#000"/>', "WARNING", "1 filled shapes are open paths: fill mode "
     "ignores or mis-fills them at (5.0, 5.0) mm"),
    (f'{CUT}<rect x="5" y="5" width="20" height="20" fill="#000"/><rect x="8" y="8" width="5" height="5" fill="#fff"/>',
     "INFO", "white fills used for hiding"),
    ('<rect x="5" y="5" width="20" height="20" fill="#000"/>', "WARNING", "no cut lines in red (#ff0000): nothing "
     "will be cut"),
    (f'<rect x="5" y="5" width="40" height="40" {R}/><rect x="45" y="5" width="40" height="40" {R}/>', "WARNING",
     "2 x overlapping cut lines, a shared edge"),
    (f'<rect x="5" y="5" width="40" height="40" {R}/><rect x="5" y="5" width="40" height="40" {R}/>', "ERROR",
     "duplicate cut path"),
    (f'<polyline points="5,5 40,5 40,30" {R}/>', "ERROR", "open cut path"),
    (f'<rect x="90" y="40" width="20" height="20" {R}/>', "ERROR", "cut path extends outside the document at "
     "(90.0, 40.0) mm"),
    (f'<path d="M5,5 H25 V14.75 H35 V5 H55 V25 H35 V15.25 H25 V25 H5 Z" {R}/>', "WARNING", "neck narrower than "
     "1 mm in one cut path: fragile or burnt at (30.0, 15.0) mm"),
])
def test_check_svg_rule(tmp_path, capsys, body, level, needle):
    code, out = run(capsys, "check", svg_file(tmp_path, DOC.format(body)))
    assert f"[{level}] {needle}" in out, out
    assert code == (1 if level == "ERROR" else 0)


def test_check_svg_document_problems(tmp_path, capsys):
    code, out = run(capsys, "check", svg_file(tmp_path, '<svg xmlns="http://www.w3.org/2000/svg"><rect></svg>'))
    assert code == 1 and "[ERROR] invalid SVG/XML" in out and "no cut lines" not in out, out
    px = svg_file(tmp_path, f'<svg xmlns="http://www.w3.org/2000/svg" width="378" height="189" '
                            f'viewBox="0 0 100 50">{CUT}</svg>', "px.svg")
    assert "[WARNING] document size in no units" in run(capsys, "check", px)[1]
    assert main(["laser", "check", str(tmp_path / "missing.svg")]) == 2
    assert main(["laser", "check", str(px), "--bed", "eighty"]) == 2
    assert main(["laser", "check", str(px), "--machine", "no-such-laser"]) == 2


def png(tmp_path: Path, a: np.ndarray, name: str = "i.png", mode: str | None = None, **info) -> Path:
    p = tmp_path / name
    Image.fromarray(a, mode).save(p, **info)
    return p


def clean_image() -> np.ndarray:
    a = np.full((600, 600), 255, np.uint8)
    a[100:500, 100:500] = 0
    return a


def test_check_image_rules(tmp_path, capsys):
    """The old script's two image cases, then one image per remaining rule, with its thresholds."""
    grey = np.full((300, 300), 150, np.uint8)
    grey[::10, :] = 90
    code, out = run(capsys, "check", png(tmp_path, grey), "--width-mm", 10)  # 762 dpi: beam = 3 px, lines = 1 px
    assert code == 0
    for needle in ["[WARNING] low contrast (60/255)", "[WARNING] background is not white",
                   "[WARNING] 100% of the dark detail is thinner than the beam (0.1 mm): it will blur or merge "
                   "at (0.0, 0.0) mm", "[INFO] 100% mid-grey pixels: engrave with dithering",
                   "Size 10.0 x 10.0 mm at 762 dpi"]:
        assert needle in out, (needle, out)
    code, out = run(capsys, "check", png(tmp_path, clean_image()), "--width-mm", 50)
    assert code == 0 and "[WARNING]" not in out and "isolated specks" not in out, out

    rgba = np.zeros((200, 200, 4), np.uint8)
    rgba[..., 0] = rgba[..., 3] = 255
    rgba[:50, :50, 3] = 0
    out = run(capsys, "check", png(tmp_path, rgba, "rgba.png", "RGBA"), "--width-mm", 20)[1]
    assert "[WARNING] transparency" in out and "[INFO] colour image" in out, out

    out = run(capsys, "check", png(tmp_path, clean_image()), "--width-mm", 100)[1]   # 152 dpi
    assert "[WARNING] 152 dpi: below ~250 dpi" in out, out
    out = run(capsys, "check", png(tmp_path, clean_image()), "--width-mm", 10)[1]    # 1524 dpi
    assert "[INFO] 1524 dpi: far above the beam's resolution" in out, out
    out = run(capsys, "check", png(tmp_path, clean_image(), "dpi.png", dpi=(300, 300)))[1]  # size from the file
    assert "Size 50.8 x 50.8 mm at 300 dpi" in out and "unknown physical size" not in out, out
    out = run(capsys, "check", png(tmp_path, clean_image(), "nodpi.png"))[1]
    assert "[WARNING] unknown physical size" in out, out

    dark = np.full((400, 400), 20, np.uint8)
    dark[:5] = dark[-5:] = dark[:, :5] = dark[:, -5:] = 255
    out = run(capsys, "check", png(tmp_path, dark, "dark.png"), "--width-mm", 20)[1]
    assert "[WARNING] 95% of the area is dark" in out and "background is not white" not in out, out

    specks = clean_image()
    specks[20:80:4, 20:580:8] = 0   # 15 x 70 single pixels
    out = run(capsys, "check", png(tmp_path, specks, "specks.png"), "--width-mm", 50)[1]
    assert "[INFO] 1050 isolated specks smaller than 0.15 mm" in out, out

    code, out = run(capsys, "check", svg_file(tmp_path, "not an image", "x.png"))
    assert code == 1 and "[ERROR] cannot read the image" in out


def test_check_image_spot_option(tmp_path, capsys):
    lines = np.full((400, 400), 255, np.uint8)
    for r in range(50, 350, 20):
        lines[r:r + 3, 50:350] = 0   # 3 px lines at 508 dpi (20 px/mm): 0.15 mm
    assert "thinner than the beam" not in run(capsys, "check", png(tmp_path, lines), "--width-mm", 20)[1]
    out = run(capsys, "check", png(tmp_path, lines), "--width-mm", 20, "--spot", 0.3)[1]
    assert "of the dark detail is thinner than the beam (0.3 mm)" in out, out


def test_raster_label_and_erode():
    m = np.array([[1, 1, 0, 1],
                  [0, 1, 0, 1],
                  [1, 0, 0, 1],
                  [1, 1, 0, 0]], bool)
    lab, n = label(m)
    assert n == 3
    assert lab.tolist() == [[1, 1, 0, 2], [0, 1, 0, 2], [3, 0, 0, 2], [3, 3, 0, 0]]  # no diagonal neighbours
    u = np.zeros((9, 9), bool)
    u[1:8, 1:3] = u[1:8, 6:8] = u[6:8, 1:8] = True   # a U: its arms meet only at the bottom
    lab, n = label(u)
    assert n == 1 and (lab[u] == 1).all()
    assert label(np.zeros((3, 3), bool))[1] == 0
    block = np.zeros((10, 10), bool)
    block[2:8, 2:8] = True
    assert erode(block, 1).sum() == 16 and erode(block, 2).sum() == 4 and erode(block, 3).sum() == 0
    assert erode(np.ones((4, 4), bool), 2).all(), "outside the grid counts as inside the mask"


def test_burn_options(tmp_path, capsys):
    design = svg_file(tmp_path, '<svg xmlns="http://www.w3.org/2000/svg" width="30mm" height="20mm" '
                                'viewBox="0 0 30 20"><rect x="2" y="2" width="8" height="8" fill="#000"/>'
                                '<path d="M2,14 H28" stroke="#000" stroke-width="0.5" fill="none"/>'
                                f'<rect x="1" y="1" width="28" height="18" {R}/></svg>')
    out_png = tmp_path / "sim.png"
    code, out = run(capsys, "burn", design, "--mode", "jarvis,gray,line", "--beam", "0.1,0.2", "--dpi", "254,318",
                    "--max-power", "0.6", "--min-power", 0.1, "--burn", "2,3", "--res", 10, "--out", out_png)
    assert code == 0
    rows = [ln for ln in out.splitlines() if ln.startswith("similarity")]
    # jarvis and gray: 2 beams x 2 dpi x 2 burn; line: 2 beams x 2 burn (no line interval)
    assert len(rows) == 2 * 8 + 4, out
    assert any(r.endswith("jarvis  beam 0.2 mm  318 dpi  power 10%-60%  burn 3") for r in rows), rows
    assert any(r.endswith("line  beam 0.1 mm  power 10%-60%  burn 2") for r in rows), rows
    gray = [r for r in rows if " gray " in r]
    assert all(float(r.split()[1]) > 0.9 for r in gray), gray     # similarity of a plain fill
    assert f"wrote {out_png}  (10 px/mm: 1 mm = 10 px)" in out
    with Image.open(out_png) as im:
        assert im.width == 300 and im.height > 21 * 200        # design + 20 rows of 200 px plus labels

    # --area: 10 x 10 mm from the top-left
    code, out = run(capsys, "burn", design, "--mode", "threshold", "--area", "1,1,11,11", "--res", 10,
                    "--out", out_png)
    with Image.open(out_png) as im:
        assert im.width == 100
    assert code == 0 and float(out.split()[1]) > 0.9, out

    # --fire: power below it emits nothing
    out = run(capsys, "burn", design, "--mode", "gray", "--max-power", 0.04, "--res", 10, "--out", out_png)[1]
    assert "black->0%" in out and "below fire 100%" in out, out

    # images need their width; line mode traces vectors only
    img = png(tmp_path, clean_image())
    assert main(["laser", "burn", str(img), "--out", str(out_png)]) == 2
    code, out = run(capsys, "burn", img, "--width-mm", 20, "--mode", "floyd,stucki,line", "--res", 10,
                    "--out", out_png)
    assert code == 0 and len([ln for ln in out.splitlines() if ln.startswith("similarity")]) == 2, out
    assert main(["laser", "burn", str(design), "--mode", "laserjet"]) == 2
    assert main(["laser", "burn", str(design), "--area", "5,5,1,1"]) == 2


def stack_svg(*paths: str) -> str:
    body = "".join(f'<path d="{p}" fill-rule="evenodd" fill="none" stroke="#ff0000" stroke-width="0.1"/>\n'
                   for p in paths)
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="40mm" viewBox="0 0 60 40">\n{body}</svg>\n'


def rect(x0, y0, x1, y1) -> str:
    return f"M{x0},{y0} L{x1},{y0} L{x1},{y1} L{x0},{y1} Z"


def shadow_box(folder: Path) -> Path:
    """Back plate; a middle frame with a disc floating in its window; a front frame whose lower band hides the
    space under the disc, and a square floating in the front window (nothing in front of it can hide a strut)."""
    folder.mkdir()
    disc = "M" + " L".join(f"{30 + 5 * math.cos(2 * math.pi * i / 64):.3f},"
                           f"{20 + 5 * math.sin(2 * math.pi * i / 64):.3f}" for i in range(64)) + " Z"
    (folder / "00-back.svg").write_text(stack_svg(rect(0, 0, 60, 40)))
    (folder / "01-middle.svg").write_text(stack_svg(f"{rect(0, 0, 60, 40)} {rect(5, 5, 55, 35)} {disc}"))
    (folder / "02-front.svg").write_text(stack_svg(f"{rect(0, 0, 60, 40)} {rect(5, 5, 55, 20)} {rect(10, 10, 14, 14)}"))
    return folder


def test_stack_finds_floating_pieces(tmp_path, capsys):
    folder = shadow_box(tmp_path / "box")
    before = {p.name: p.read_text() for p in folder.iterdir()}
    code, out = run(capsys, "stack", folder)
    assert code == 1
    assert "[INFO] 00-back.svg: one piece" in out
    assert "[ERROR] 01-middle.svg: floating piece 78 mm² at (30, 20) mm" in out
    assert "[ERROR] 02-front.svg: floating piece 16 mm² at (12, 12) mm" in out
    assert {p.name: p.read_text() for p in folder.iterdir()} == before, "without --connect nothing is written"
    (folder / "02-front.svg").write_text(stack_svg(f"{rect(0, 0, 60, 40)} {rect(5, 5, 55, 20)}"))
    (folder / "01-middle.svg").write_text(stack_svg(f"{rect(0, 0, 60, 40)} {rect(5, 5, 55, 35)}"))
    assert run(capsys, "stack", folder)[0] == 0
    assert main(["laser", "stack", str(tmp_path / "empty")]) == 2


def test_stack_connect_adds_a_hidden_strut(tmp_path, capsys):
    folder = shadow_box(tmp_path / "box")
    front = (folder / "02-front.svg").read_text()
    code, out = run(capsys, "stack", folder, "--connect")
    assert code == 1, "the front square has no route"
    assert "[INFO] 01-middle.svg: piece at (30, 20) mm -> 3.0 x 15.3 mm strut, hidden" in out, out
    assert "[ERROR] 02-front.svg: the piece at (12, 12) mm has no hidden route to the frame" in out, out
    assert "[INFO] 01-middle.svg: one piece" in out
    assert (folder / "02-front.svg").read_text() == front, "a sheet without a strut is not rewritten"
    # the rewritten sheet: one piece, the strut straight down under the disc and behind the front frame
    sheets = stk.sheets(folder)
    middle, cover = sheets[1], sheets[2].parts
    assert not stk.floating(middle)
    strut = middle.parts.difference(stk.sheets(shadow_box(tmp_path / "again"))[1].parts)
    x0, y0, x1, y1 = strut.bounds
    assert x1 - x0 == pytest.approx(3.0, abs=0.1) and y0 == pytest.approx(5.0) and y1 == pytest.approx(15.3, abs=0.1)
    assert strut.difference(cover).area < 1e-3, "every bit of new material is hidden"
    assert run(capsys, "stack", folder, "--width", 2, "--connect")[1].count("strut, hidden") == 0


def test_stack_connect_keeps_other_content(tmp_path, capsys):
    """Engraving and other elements of a rewritten sheet stay; only the cut paths are replaced."""
    folder = shadow_box(tmp_path / "box")
    middle = folder / "01-middle.svg"
    middle.write_text(middle.read_text().replace("</svg>", '<g><rect x="20" y="8" width="2" height="2" fill="#000"/>'
                                                           '</g>\n</svg>'))
    run(capsys, "stack", folder, "--connect")
    text = middle.read_text()
    assert '<rect x="20" y="8" width="2" height="2" fill="#000"' in text and "ns0:" not in text, text
    from gcodile.laser import read_svg
    f = read_svg(middle)
    assert len(f.fills) == 1 and not f.problems and len(f.cuts) == 2
