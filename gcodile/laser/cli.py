"""`gcodile laser check | burn | stack`: the laser file tools from the shell (they replace the laser/ scripts,
ADR 0007). Locations are printed in mm from the top-left corner, as a drawing program shows them."""
from __future__ import annotations

import argparse
from itertools import product
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import LineString
from shapely.ops import unary_union

from ..config import load_machine, machine_ids
from ..formats.svg import CUT, SvgFile, read_svg
from ..problems import Finding, InputError
from ..raster import rasterize
from . import stack as stk
from .burn import MODES, BurnSettings, burn_image, burn_line, similarity, to_wood
from .check import Limits, check_image, check_svg

IMAGES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")


def add_parser(sub) -> None:
    lp = sub.add_parser("laser", help="laser files: check an SVG or image, simulate the burn, check and connect "
                                      "a layered stack")
    ls = lp.add_subparsers(dest="step", required=True)

    c = ls.add_parser("check", help="check an SVG (cut and engrave rules) or an engrave image (resolution, tone, "
                                    "detail); exit 1 on an ERROR")
    c.add_argument("file", type=Path)
    c.add_argument("--machine", help="a laser profile id (gcodile machines): its work area is the bed")
    c.add_argument("--bed", metavar="WxH", help="the work area in mm, e.g. 400x300 (instead of --machine's)")
    c.add_argument("--cut-color", default=CUT, help=f"stroke colour of cut lines (default {CUT})")
    c.add_argument("--width-mm", type=float, help="images: the final engraved width in mm")
    c.add_argument("--spot", type=float, default=0.1, help="beam diameter in mm (default 0.1)")
    c.add_argument("--min-gap", type=float, default=1.0, help="smallest distance between cut lines in mm (default 1)")
    c.add_argument("--min-feature", type=float, default=1.0,
                   help="smallest part or slit in mm (default 1)")
    c.add_argument("--min-text", type=float, default=1.5, help="smallest readable text height in mm (default 1.5)")
    c.add_argument("--cut-speed", type=float, default=10, help="cut speed in mm/s for the time estimate (default 10)")

    b = ls.add_parser("burn", help="simulate what the laser burns into wood, several settings side by side in one "
                                   "picture")
    b.add_argument("file", type=Path)
    b.add_argument("--width-mm", type=float, help="images: the engraved width in mm (required for images)")
    b.add_argument("--area", metavar="X0,Y0,X1,Y1", help="only this part, mm from the top-left corner")
    b.add_argument("--mode", default="jarvis,gray,line", help=f"comma list of {', '.join(MODES)} "
                                                              "(default jarvis,gray,line; line: SVG only)")
    b.add_argument("--beam", default="0.1", help="comma list of beam diameters in mm (default 0.1)")
    b.add_argument("--dpi", default="254", help="comma list of line intervals as dpi (254 = 0.1 mm)")
    b.add_argument("--max-power", default="1", help="comma list: power for black, 0..1 (default 1)")
    b.add_argument("--min-power", type=float, default=0, help="power for the lightest grey, 0..1 (default 0)")
    b.add_argument("--fire", type=float, default=0.05, help="the tube emits nothing below this power (default 0.05)")
    b.add_argument("--burn", default="2.5", help="comma list: wood darkening per unit dose at 100%% power "
                                                 "(calibrate it with a test strip)")
    b.add_argument("--line-dose", type=float, default=1.5, help="line mode: dose of one pass at 100%% power")
    b.add_argument("--res", type=float, default=40, help="simulation px/mm (default 40)")
    b.add_argument("--view", type=float, default=0.1, help="viewer acuity in mm for the score (0.1 ~ 35 cm)")
    b.add_argument("--out", type=Path, default=Path("private/laser/preview/sim.png"),
                   help="the picture (default private/laser/preview/sim.png)")

    s = ls.add_parser("stack", help="a folder of layered sheets (00 = back): is every sheet one piece? "
                                    "--connect adds hidden struts; exit 1 while a piece floats")
    s.add_argument("folder", type=Path)
    s.add_argument("--connect", action="store_true",
                   help="give each floating piece the shortest strut to the edge that the sheets in front hide, "
                        "and rewrite those SVGs")
    s.add_argument("--width", type=float, default=3.0, help="strut width in mm (default 3)")
    s.add_argument("--cut-color", default=CUT, help=f"stroke colour of cut lines (default {CUT})")


def run(a: argparse.Namespace) -> int:
    return {"check": _check, "burn": _burn, "stack": _stack}[a.step](a)


def _floats(option: str, text: str) -> list[float]:
    try:
        return [float(v) for v in text.split(",") if v.strip()]
    except ValueError:
        raise InputError(f"{option}: numbers separated by ',' expected, not {text}") from None


def _print(findings: list[Finding]) -> int:
    order = {"ERROR": 0, "WARNING": 1, "INFO": 2}
    for f in sorted(findings, key=lambda f: order.get(f.level, 3)):
        print(f"  {f}")
    return 1 if any(f.level == "ERROR" for f in findings) else 0


def _check(a: argparse.Namespace) -> int:
    if not a.file.is_file():
        raise InputError(f"{a.file}: no such file")
    lim = Limits(spot=a.spot, min_gap=a.min_gap, min_feature=a.min_feature, min_text=a.min_text,
                 cut_speed=a.cut_speed)
    print(f"== {a.file}")
    if a.file.suffix.lower() != ".svg":
        return _print(check_image(a.file, a.width_mm, lim))
    machine = None
    if a.machine:
        if a.machine not in machine_ids():
            raise InputError(f"--machine {a.machine!r} is not a machine profile (gcodile machines)")
        machine = load_machine(a.machine)
    bed = None
    if a.bed:
        try:
            size = [float(v) for v in a.bed.lower().split("x")]
        except ValueError:
            size = []
        if len(size) != 2:
            raise InputError(f"--bed: width x height in mm, e.g. 400x300 (not {a.bed})")
        bed = (size[0], size[1])
    f = read_svg(a.file, a.cut_color)
    return _print(check_svg(f, machine, lim, bed=bed, top_left=True))


# ---------------------------------------------------------------- burn

def _design(f: SvgFile, res: float) -> np.ndarray:
    """What gets engraved, as darkness (0 white .. 1 black) at res px/mm, row 0 at the top: filled areas and
    engrave lines at their stroke width. Cut lines are not engraving and stay out."""
    lines = [LineString(s.points if not s.closed else np.vstack([s.points, s.points[:1]])).buffer(w / 2)
             for s, w, _ in f.lines if len(s.points) >= 2 and w > 0]
    return rasterize(unary_union([f.engrave(), *lines]), f.width, f.height, res)


def _centerlines(f: SvgFile, res: float) -> np.ndarray:
    """Line mode: every engrave path traced once, 1 px wide (fills ignored, hidden lines burnt too)."""
    img = Image.fromarray(np.zeros((max(1, round(f.height * res)), max(1, round(f.width * res))), np.float32))
    draw = ImageDraw.Draw(img)
    for sub in [x for subs, _ in f.fills for x in subs] + [x for x, *_ in f.lines]:
        pts = [(x * res, (f.height - y) * res) for x, y in sub.points]
        draw.line(pts + (pts[:1] if sub.closed else []), fill=1.0, width=1)
    return np.asarray(img, dtype=np.float32)


def _image(path: Path, width_mm: float | None, res: float) -> np.ndarray:
    if not width_mm:
        raise InputError(f"{path}: an image needs its engraved width, --width-mm")
    try:
        im = Image.open(path).convert("RGBA")
    except OSError as e:
        raise InputError(f"cannot read the image {path}: {e}") from e
    im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("L")
    w = round(width_mm * res)
    im = im.resize((w, max(1, round(im.height * w / im.width))), Image.Resampling.LANCZOS)
    return 1 - np.asarray(im, dtype=np.float32) / 255


def _burn(a: argparse.Namespace) -> int:
    if not a.file.is_file():
        raise InputError(f"{a.file}: no such file")
    modes = [m.strip() for m in a.mode.split(",") if m.strip()]
    if bad := [m for m in modes if m not in MODES]:
        raise InputError(f"--mode: {', '.join(bad)} unknown (choose from {', '.join(MODES)})")
    svg = a.file.suffix.lower() == ".svg"
    f = None
    if svg:
        f = read_svg(a.file)
        if f.problems:
            raise InputError(f"{a.file}: {f.problems[0]}")
        design = _design(f, a.res)
    else:
        design = _image(a.file, a.width_mm, a.res)
    window = None
    if a.area:
        area = _floats("--area", a.area)
        if len(area) != 4 or area[2] <= area[0] or area[3] <= area[1]:
            raise InputError(f"--area: x0,y0,x1,y1 in mm from the top-left, x1 > x0 and y1 > y0 (not {a.area})")
        window = tuple(round(v * a.res) for v in area)
    crop = (lambda d: d[window[1]:window[3], window[0]:window[2]]) if window else (lambda d: d)
    design = crop(design)
    if not design.size:
        raise InputError(f"--area {a.area} lies outside the design")
    s = BurnSettings(min_power=a.min_power, fire=a.fire, line_dose=a.line_dose, res=a.res, view=a.view)
    rows = [("design", (255 - design * 255).astype(np.uint8))]
    line = None
    for mode, beam, max_p, burn in product(modes, _floats("--beam", a.beam), _floats("--max-power", a.max_power),
                                           _floats("--burn", a.burn)):
        for dpi in (_floats("--dpi", a.dpi) if mode != "line" else [None]):
            if mode == "line":
                if f is None:
                    continue  # line mode traces vector paths: an image has none
                line = line if line is not None else crop(_centerlines(f, a.res))
                (dose, lost), name = burn_line(line, beam, max_p, s), f"line  beam {beam} mm"
            else:
                assert dpi is not None
                (dose, lost), name = (burn_image(design, mode, beam, dpi, max_p, s),
                                      f"{mode}  beam {beam} mm  {dpi:.0f} dpi")
            name += f"  power {a.min_power:.0%}-{max_p:.0%}  burn {burn:g}"
            b, rgb = to_wood(dose, burn)
            score = similarity(design, b, s)
            black = float(b[design > 0.9].mean()) if (design > 0.9).any() else 0.0
            stats = f"similarity {score:.2f}  black->{black:.0%}  below fire {lost:.0%}"
            rows.append((f"{name}  {stats}", rgb))
            print(f"{stats}  {name}")
    h, w = design.shape
    size = max(14, int(a.res * 0.6), w // 70)
    font = ImageFont.load_default(size=size)
    pad = int(size * 1.6)
    sheet = Image.new("RGB", (w, len(rows) * (h + pad)), "white")
    draw = ImageDraw.Draw(sheet)
    for i, (text, img) in enumerate(rows):
        y = i * (h + pad)
        draw.text((4, y + 2), text, fill="black", font=font)
        sheet.paste(Image.fromarray(img), (0, y + pad))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(a.out)
    print(f"wrote {a.out}  ({a.res:g} px/mm: 1 mm = {a.res:g} px)")
    return 0


# ---------------------------------------------------------------- stack

def _stack(a: argparse.Namespace) -> int:
    if not a.folder.is_dir():
        raise InputError(f"{a.folder}: not a folder (one cut SVG per sheet, 00 = back)")
    sheets = stk.sheets(a.folder, a.cut_color)
    print(f"== {a.folder} ({len(sheets)} sheets, 00 = back)")
    findings = []
    if a.connect:
        findings += stk.connect(sheets, a.width, a.cut_color)
    findings += stk.check(sheets)
    for f in findings:
        print(f"  {f}")
    return 1 if any(f.level == "ERROR" for f in findings) else 0

