"""Checks on a laser file: a parsed SVG (cut and engrave rules, on shapely geometry) and an engrave image.

These are the rules of the retired laser_check.py script (archive/laser/, ADR 0007), with its thresholds as defaults.
Levels as in gcodile.check: ERROR = do not run this file, WARNING = look at it, INFO = facts.
Locations are given in mm from the bottom-left corner of the document, or from the top-left with
`top_left=True` (as `gcodile laser check` prints them, and as an image is measured).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import shapely
from PIL import Image
from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree

from ..config import Machine
from ..formats.svg import SubPath, SvgFile
from ..problems import Finding
from ..raster import erode, label, polygons


@dataclass
class Limits:
    spot: float = 0.1           # mm, beam spot
    min_gap: float = 1.0        # mm between cut lines: closer is a fragile bridge or heat damage
    min_feature: float = 1.0    # mm, the smallest sensible cut shape
    dup_tol: float = 0.05       # mm: lines closer than this lie on each other
    sample: float = 0.2         # mm along cut paths
    min_text: float = 1.5       # mm, the smallest readable text height
    cut_speed: float | None = None  # mm/s: with it, the cut length comes with a time estimate


def check_svg(f: SvgFile, machine: Machine | None = None, limits: Limits | None = None,
              bed: tuple[float, float] | None = None, top_left: bool = False) -> list[Finding]:
    """`bed`: the work area in mm, instead of the machine profile's. `top_left`: locations from the top-left."""
    lim = limits or Limits()
    if top_left:
        f = _flipped(f)
    out: list[Finding] = []
    err = lambda t: out.append(Finding("ERROR", t))
    warn = lambda t: out.append(Finding("WARNING", t))
    info = lambda t: out.append(Finding("INFO", t))
    for p in f.problems:
        err(p)
    if f.problems and not f.width:
        return out  # not an SVG at all
    for w in dict.fromkeys(f.warnings):
        warn(w)
    for n in dict.fromkeys(f.notes):
        info(n)
    info(f"Document {f.width:.1f} x {f.height:.1f} mm")
    area = bed if bed is not None else machine.work_area[:2] if machine is not None else None
    if area is not None and len(area) >= 2:
        bw, bh = area[0], area[1]
        if (f.width > bw or f.height > bh) and (f.width > bh or f.height > bw):
            err(f"document {f.width:.0f} x {f.height:.0f} mm is larger than the work area {bw:g} x {bh:g} mm")
        elif f.width > bw or f.height > bh:
            warn(f"document {f.width:.0f} x {f.height:.0f} mm fits the {bw:g} x {bh:g} mm work area only turned "
                 "by 90 degrees")
    elif machine is not None:
        info(f"{machine.id}: work area unknown (VERIFY in the profile): size not checked")
    small = [t for t in f.texts if t[0] < lim.min_text]
    if small:
        warn(f"{len(small)} texts smaller than {lim.min_text:g} mm: likely unreadable when engraved (first)"
             + _at(small[0][1], small[0][2]))
    _engrave(f, lim, out)
    _cuts(f, lim, out)
    return out


def _flipped(f: SvgFile) -> SvgFile:
    """The same file with Y measured down from the top edge, so locations read as in the drawing program."""
    flip = lambda s: SubPath(np.column_stack([s.points[:, 0], f.height - s.points[:, 1]]), s.closed, s.where)
    return replace(f, cuts=[flip(s) for s in f.cuts], fills=[([flip(s) for s in subs], c) for subs, c in f.fills],
                   lines=[(flip(s), w, c) for s, w, c in f.lines],
                   knockouts=[(k, [flip(s) for s in subs]) for k, subs in f.knockouts],
                   texts=[(size, x, f.height - y) for size, x, y in f.texts])


def _grown(g, d: float) -> Polygon:
    x0, y0, x1, y1 = g.bounds
    return shapely.box(x0 - d, y0 - d, x1 + d, y1 + d)


def _at(x: float, y: float) -> str:
    return f" at ({x:.1f}, {y:.1f}) mm"


def _engrave(f: SvgFile, lim: Limits, out: list[Finding]) -> None:
    thin = [s for s, w, _ in f.lines if 0 < w < lim.spot]
    if thin:
        out.append(Finding("WARNING", f"{len(thin)} engrave lines thinner than the beam ({lim.spot:g} mm): they burn "
                                      f"at beam width, or vanish in fill mode" + _at(*thin[0].points[0])))
    open_fills = [s for subs, _ in f.fills for s in subs if not s.closed and len(s.points) > 2
                  and Polygon(s.points).area > 1]
    if open_fills:
        out.append(Finding("WARNING", f"{len(open_fills)} filled shapes are open paths: fill mode ignores or mis-fills "
                                      f"them" + _at(*open_fills[0].points[0])))
    if f.white:
        out.append(Finding("INFO", "white fills used for hiding: that only works when engraving as an image"))
    fill = f.engrave()
    if not fill.is_empty:
        colors = sorted({c for _, c in f.fills} | {c for *_, c in f.lines})
        out.append(Finding("INFO", f"Engraved area {fill.area:.0f} mm² ({', '.join(colors)})"))
        r = lim.spot / 2
        lost = fill.difference(fill.buffer(-r).buffer(r))
        if fill.area and lost.area / fill.area > 0.05:
            p = lost.representative_point()
            out.append(Finding("WARNING", f"{100 * lost.area / fill.area:.0f} % of the engraved detail is thinner "
                                          f"than the beam ({lim.spot:g} mm): it will blur or vanish" + _at(p.x, p.y)))
    elif f.lines:
        out.append(Finding("INFO", f"{len(f.lines)} engraved lines"))


class _Spots:
    """Findings of one kind gathered, so a file with many narrow spots gets one line with a count."""

    def __init__(self):
        self.kinds: dict[tuple[str, str], list[tuple[str, tuple[float, float]]]] = {}

    def add(self, level: str, what: str, detail: str, x: float, y: float) -> None:
        self.kinds.setdefault((level, what), []).append((detail, (x, y)))

    def findings(self, show: int = 3) -> list[Finding]:
        out = []
        for (level, what), items in self.kinds.items():
            where = ", ".join(f"({x:.1f}, {y:.1f})" for _, (x, y) in items[:show]) + (" ..." if len(items) > show else "")
            detail = f" ({items[0][0]})" if items[0][0] else ""
            if len(items) == 1:
                out.append(Finding(level, f"{what}{detail} at {where} mm"))
            else:
                out.append(Finding(level, f"{len(items)} x {what}{' (first: ' + items[0][0] + ')' if detail else ''} "
                                          f"at {where} mm"))
        return out


def _cuts(f: SvgFile, lim: Limits, out: list[Finding]) -> None:
    subs = [s for s in f.cuts if len(s.points) >= 2]
    if not subs:
        out.append(Finding("WARNING", f"no cut lines in {'red (#ff0000)' if f.cut_color == '#ff0000' else f.cut_color}: "
                                      "nothing will be cut (wrong colour?)"))
        return
    lines = [LineString(np.vstack([s.points, s.points[:1]]) if s.closed else s.points) for s in subs]
    total = sum(l.length for l in lines)
    time = f" (~{total / lim.cut_speed / 60:.1f} min at {lim.cut_speed:g} mm/s)" if lim.cut_speed else ""
    out.append(Finding("INFO", f"Cut {len(subs)} paths, {total:.0f} mm{time}"))
    spots = _Spots()

    for s, line in zip(subs, lines):
        x0, y0, x1, y1 = line.bounds
        if not s.closed:
            spots.add("ERROR", "open cut path: gap between start and end", f"{line.length:.1f} mm long", *s.points[0])
        elif max(x1 - x0, y1 - y0) < lim.min_feature:
            spots.add("WARNING", f"tiny cut shape, under {lim.min_feature:g} mm: burns away or falls through the grid",
                      f"{x1 - x0:.2f} x {y1 - y0:.2f} mm", x0, y0)
        if x0 < -0.01 or y0 < -0.01 or x1 > f.width + 0.01 or y1 > f.height + 0.01:
            spots.add("ERROR", "cut path extends outside the document", "", x0, y0)

    tree = STRtree(lines)
    # duplicates: samples of one path lying on another path
    near = []
    partner: list[set[int]] = [set() for _ in lines]
    for k, line in enumerate(lines):
        pts = shapely.line_interpolate_point(line, np.arange(0, line.length + 1e-9, lim.sample))
        hit = np.zeros(len(pts), bool)
        for j in tree.query(_grown(line, lim.dup_tol)):
            if j != k:
                close = shapely.distance(pts, lines[j]) < lim.dup_tol
                if close.any():
                    hit |= close
                    partner[k].add(int(j))
        near.append((float(hit.mean()) if len(hit) else 0.0, pts[hit] if hit.any() else None))
    for k, (share, hits) in enumerate(near):
        if share > 0.9 and any(p < k for p in partner[k]):
            continue  # pair already reported from the other side
        if share > 0.9:
            spots.add("ERROR", "duplicate cut path: it gets cut twice (char and fire risk)",
                      f"{share:.0%} on another path", *subs[k].points[0])
        elif share > 0.02 and hits is not None:
            spots.add("WARNING", "overlapping cut lines, a shared edge: merge or delete one", f"{share:.0%} of a path",
                      hits[0].x, hits[0].y)

    # narrow gaps between different paths
    for k, line in enumerate(lines):
        for j in tree.query(_grown(line, lim.min_gap)):
            if j <= k:
                continue
            d = line.distance(lines[j])
            if lim.dup_tol <= d <= lim.min_gap + 1e-9:  # as laser_check.py: at the limit counts
                mid = shapely.shortest_line(line, lines[j]).interpolate(0.5, normalized=True)
                spots.add("WARNING", f"cut lines closer than {lim.min_gap:g} mm: fragile bridge or heat damage",
                          f"{d:.2f} mm", mid.x, mid.y)
    # narrow parts within one path: necks of material and slits narrower than min_gap
    r = lim.min_gap / 2
    for s in subs:
        if not s.closed or len(s.points) < 3:
            continue
        poly = Polygon(s.points).buffer(0)
        for what, lost in (("neck", poly.difference(poly.buffer(-r).buffer(r))),
                           ("slit", poly.buffer(r).buffer(-r).difference(poly))):
            big = [p for p in polygons(lost) if p.area > 0.5 * lim.min_gap ** 2]
            if big:
                p = max(big, key=lambda q: q.area).representative_point()
                spots.add("WARNING", f"{what} narrower than {lim.min_gap:g} mm in one cut path: fragile or burnt", "",
                          p.x, p.y)
    out += spots.findings()


# ---------------------------------------------------------------- engrave images

def check_image(path: Path, width_mm: float | None = None, limits: Limits | None = None) -> list[Finding]:
    """An image to engrave (PNG, JPG, ...): resolution for the final width, transparency, tone, background,
    detail thinner than the beam and noise. Locations in mm from the top-left corner of the image."""
    lim = limits or Limits()
    out: list[Finding] = []
    warn = lambda t: out.append(Finding("WARNING", t))
    info = lambda t: out.append(Finding("INFO", t))
    try:
        im: Image.Image = Image.open(path)
        im.load()
    except (OSError, ValueError) as e:
        return [Finding("ERROR", f"cannot read the image {path}: {e}")]
    info(f"Pixels {im.width} x {im.height} ({im.mode})")
    if "A" in im.getbands() or im.info.get("transparency") is not None:
        if (np.asarray(im.convert("RGBA"))[..., 3] < 255).any():
            warn("transparency: some laser software treats transparent as black. Flatten it on white")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im.convert("RGBA"))
    rgb = np.asarray(im.convert("RGB"), dtype=float)
    if np.abs(rgb - rgb.mean(2, keepdims=True)).max() > 8:
        info("colour image: the laser uses brightness only, convert it to greyscale and check the result")
    g = np.asarray(im.convert("L"), dtype=float)

    # physical size and resolution
    dpi = im.width / (width_mm / 25.4) if width_mm else None
    if not dpi and im.info.get("dpi"):
        dpi = float(im.info["dpi"][0])
    px_mm = dpi / 25.4 if dpi else None
    if dpi and px_mm:
        info(f"Size {im.width / px_mm:.1f} x {im.height / px_mm:.1f} mm at {dpi:.0f} dpi")
        if dpi < 250:
            warn(f"{dpi:.0f} dpi: below ~250 dpi detail gets blocky (300 dpi is typical for wood)")
        elif dpi > 1000:
            info(f"{dpi:.0f} dpi: far above the beam's resolution, only slows processing")
    else:
        warn("unknown physical size: give the final engraved width (--width-mm) to check resolution and detail size")

    # tone
    p2, p98 = np.percentile(g, [2, 98])
    dark = float((g < 128).mean())
    mid = float(((g > 64) & (g < 192)).mean())
    info(f"Tonal range (p2..p98) {p2:.0f}..{p98:.0f}, dark coverage {dark:.0%}, mid-grey share {mid:.0%}")
    if p98 - p2 < 120:
        warn(f"low contrast ({p98 - p2:.0f}/255): the engraving will look muddy, stretch the levels first")
    if mid > 0.3:
        info(f"{mid:.0%} mid-grey pixels: engrave with dithering (Jarvis/Stucki), not threshold")
    if dark > 0.5:
        warn(f"{dark:.0%} of the area is dark: a long job, charring and smoke stains. Invert or lighten it?")
    border = np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])
    if (border < 200).mean() > 0.5:
        warn("background is not white: the whole rectangle will be engraved")

    # detail finer than the beam: dark structures that vanish when eroded by the spot size
    mask = g < 128
    if px_mm and mask.any():
        lab, n = label(mask)
        if lim.spot * px_mm >= 2:  # the beam spans 2 px or more, else the image cannot be finer than the beam
            core = erode(mask, max(1, round(lim.spot * px_mm / 2)))
            survives = np.zeros(n + 1, bool)
            survives[np.unique(lab[core])] = True
            thin = ~survives[lab] & mask
            if thin.mean() / max(mask.mean(), 1e-9) > 0.05:
                ys, xs = np.nonzero(thin)
                warn(f"{thin.mean() / mask.mean():.0%} of the dark detail is thinner than the beam ({lim.spot:g} mm): "
                     "it will blur or merge" + _at(xs[0] / px_mm, ys[0] / px_mm))
        if n:
            specks = int((np.bincount(lab.ravel())[1:] < max(2, (0.15 * px_mm) ** 2)).sum())
            if specks > 50:
                info(f"{specks} isolated specks smaller than 0.15 mm: noise, clean it up or blur slightly")
    return out
