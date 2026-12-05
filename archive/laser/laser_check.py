#!/usr/bin/env python3
"""Check an SVG or raster image for laser cutting/engraving problems.

    .venv/bin/python laser_check.py design.svg [--bed 400x300] [--cut-color #ff0000]
    .venv/bin/python laser_check.py photo.png --width-mm 80

Convention: strokes in --cut-color are cut lines, everything else is engraving.
Prints metrics + findings (ERROR / WARN / INFO) with locations in mm; exit 1 on ERROR.
"""
import argparse
import re
import sys

import numpy as np
from scipy.ndimage import binary_erosion, label
from scipy.spatial import cKDTree

MM = 25.4 / 96          # svgelements works in px @ 96 dpi


class Report:
    def __init__(self):
        self.metrics, self.findings = {}, []

    def add(self, level, msg, where=None):
        self.findings.append((level, msg, where))

    def print(self):
        for k, v in self.metrics.items():
            print(f"  {k:<28} {v}")
        order = {"ERROR": 0, "WARN": 1, "INFO": 2}
        for level, msg, where in sorted(self.findings, key=lambda f: order[f[0]]):
            loc = f"  @ ({where[0]:.1f}, {where[1]:.1f}) mm" if where else ""
            print(f"{level:<5} {msg}{loc}")
        if not self.findings:
            print("OK    no problems found")
        return any(f[0] == "ERROR" for f in self.findings)


# ---------------------------------------------------------------- SVG

def check_svg(path, a, r):
    import svgelements as se
    raw = open(path, encoding="utf-8", errors="replace").read()
    try:
        svg = se.SVG.parse(path)
    except Exception as e:   # malformed XML: many laser programs refuse or half-import it
        r.add("ERROR", f"invalid SVG/XML: {e}")
        return

    # document size / units
    head = raw[raw.index("<svg"):raw.index(">", raw.index("<svg"))]
    wh = re.findall(r'\b(width|height)="([\d.]+)([a-z%]*)"', head)
    units = {u for _, _, u in wh}
    w, h = svg.width * MM, svg.height * MM
    r.metrics["document size"] = f"{w:.1f} x {h:.1f} mm"
    if not wh or units & {"", "px", "pt", "%"}:
        r.add("WARN", f"document size in {units or 'no units'}: scale depends on the importer's DPI (72 vs 96). Use mm.")
    if a.bed:
        bw, bh = a.bed
        if w > bw or h > bh:
            r.add("ERROR", f"document {w:.0f}x{h:.0f} mm is larger than the bed {bw:.0f}x{bh:.0f} mm")

    # things the laser software may not see the way the browser does
    if n := len(re.findall(r"<text\b", raw)):
        r.add("WARN", f"{n} <text> elements: convert to paths (fonts differ between machines)")
    if n := len(re.findall(r"display\s*[:=]\s*[\"']?none|visibility\s*[:=]\s*[\"']?hidden", raw)):
        r.add("WARN", f"{n} hidden elements: most laser software still cuts/engraves them")
    if re.search(r"<(clipPath|mask)\b", raw):
        r.add("WARN", "clipPath/mask used: vectors are NOT clipped by laser software, hidden parts get burned")
    if n := len(re.findall(r"<image\b", raw)):
        r.add("INFO", f"{n} embedded raster images: engrave as image; check them separately with this tool")
    if "<use" in raw:
        r.add("INFO", "<use> clones found: some importers drop them, unlink clones before export")

    cut, engrave, texts = [], [], []
    cut_hex = a.cut_color.lower()
    for e in svg.elements():
        if isinstance(e, se.Text):
            if e.font_size and e.font_size * abs(e.transform.value_scale_y()) * MM < a.min_text:
                texts.append(e)
            continue
        if not isinstance(e, se.Shape):
            continue
        p = se.Path(e)
        if not len(p):
            continue
        stroke = e.stroke.hex.lower()[:7] if e.stroke is not None and e.stroke.value is not None else None
        fill = e.fill.hex.lower()[:7] if e.fill is not None and e.fill.value is not None else None
        sw = (e.stroke_width or 0) * MM
        if stroke == cut_hex:
            cut.append(p)
            if fill and fill not in ("#ffffff",):
                r.add("WARN", f"cut shape also has a fill ({fill}): may be engraved as well", _pt(p))
            if sw > 0.25:
                r.add("INFO", f"cut stroke {sw:.2f} mm wide: some drivers only cut hairlines (≤0.1 mm)", _pt(p))
        else:
            engrave.append((p, stroke, fill, sw))

    if texts:
        x, y = texts[0].transform.point_in_matrix_space((texts[0].x, texts[0].y))
        r.add("WARN", f"{len(texts)} texts smaller than {a.min_text} mm: likely unreadable when engraved (first)",
              (x * MM, y * MM))
    check_engrave(engrave, a, r)
    check_cuts(cut, a, r, w, h)


def _pt(p):
    x, y = p.first_point
    return (x * MM, y * MM)


def check_engrave(items, a, r):
    colors = {s or f for _, s, f, _ in items} - {None}
    r.metrics["engrave objects"] = len(items)
    r.metrics["engrave colors (layers)"] = ", ".join(sorted(colors)) or "-"
    thin = [p for p, s, f, sw in items if s and 0 < sw < a.spot]
    if thin:
        r.add("WARN", f"{len(thin)} engrave lines thinner than the beam ({a.spot} mm): they burn at beam width, "
                      "or vanish in fill mode", _pt(thin[0]))
    open_fills = [p for p, s, f, _ in items if f and f != "#ffffff" and not _all_closed(p) and _area(p) > 1]
    if open_fills:
        r.add("WARN", f"{len(open_fills)} filled shapes are open paths: fill/raster mode ignores or mis-fills them",
              _pt(open_fills[0]))
    if any(f == "#ffffff" for _, _, f, _ in items):
        r.add("INFO", "white fills used for hiding: only works when engraving as an image, not as vectors")


def _area(p):
    # mm² the browser would fill (it closes open paths implicitly); lines have ~0
    xy = np.array([p.point(t) for t in np.linspace(0, 1, 64)], dtype=float) * MM
    x, y = xy.T
    return abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))) / 2


def _all_closed(p):
    return all(_closed(sp) for sp in p.as_subpaths())


def _closed(sp, tol=0.05 / MM):
    import svgelements as se
    segs = list(sp)
    if any(isinstance(s, se.Close) for s in segs):
        return True
    pts = [s.end for s in segs if getattr(s, "end", None) is not None]
    start = segs[0].end if isinstance(segs[0], se.Move) else segs[0].start
    return len(pts) > 1 and abs(complex(*pts[-1]) - complex(*start)) < tol


def check_cuts(paths, a, r, w, h):
    import svgelements as se
    subs = []
    for p in paths:
        for sp in p.as_subpaths():
            sp = se.Path(sp)
            if sp.length() > 0:
                subs.append(sp)
    total = sum(s.length() for s in subs) * MM
    r.metrics["cut paths"] = len(subs)
    r.metrics["cut length"] = f"{total:.0f} mm (~{total / a.cut_speed / 60:.1f} min at {a.cut_speed} mm/s)"
    if not subs:
        r.add("WARN", f"no cut lines in {a.cut_color}: nothing will be cut (wrong color?)")
        return

    pts, ids, arc, lengths = [], [], [], []
    for i, sp in enumerate(subs):
        L = sp.length() * MM
        n = max(8, int(L / a.sample))
        t = np.linspace(0, 1, n)
        xy = np.array([sp.point(ti) for ti in t], dtype=float) * MM
        pts.append(xy); ids.append(np.full(n, i)); arc.append(t * L); lengths.append(L)

        x0, y0 = xy.min(0); x1, y1 = xy.max(0)
        if not _closed(sp):
            r.add("ERROR", f"open cut path ({L:.1f} mm): gap between start and end", tuple(xy[0]))
        elif max(x1 - x0, y1 - y0) < a.min_feature:
            r.add("WARN", f"tiny cut shape {x1 - x0:.2f}x{y1 - y0:.2f} mm (< {a.min_feature} mm): "
                          "burns away or falls through the grid", (x0, y0))
        if x0 < -0.01 or y0 < -0.01 or x1 > w + 0.01 or y1 > h + 0.01:
            r.add("ERROR", "cut path extends outside the document", (x0, y0))

    P, I, S = np.vstack(pts), np.concatenate(ids), np.concatenate(arc)
    tree = cKDTree(P)

    # duplicates: samples of one path lying on another path
    dup = np.zeros(len(P), bool)
    partner = [set() for _ in subs]
    for i, j in tree.query_pairs(a.dup_tol, output_type="ndarray"):
        if I[i] != I[j]:
            dup[i] = dup[j] = True
            partner[I[i]].add(I[j]); partner[I[j]].add(I[i])
    for k in range(len(subs)):
        f = dup[I == k].mean()
        if any(p < k for p in partner[k]) and f > 0.9:
            continue           # pair already reported from the other side
        if f > 0.9:
            r.add("ERROR", f"duplicate cut path: {f:.0%} lies on another path, gets cut twice (char/fire risk)",
                  tuple(P[I == k][0]))
        elif f > 0.02:
            m = (I == k) & dup
            r.add("WARN", f"overlapping cut lines ({f:.0%} of path, shared edge): merge or delete one",
                  tuple(P[m][0]))

    # narrow gaps: different paths, or far-apart parts of the same path, closer than min_gap
    seen = set()
    for i, j in tree.query_pairs(a.min_gap, output_type="ndarray"):
        d = np.hypot(*(P[i] - P[j]))
        if d < a.dup_tol:
            continue
        if I[i] == I[j]:
            s = abs(S[i] - S[j]); L = lengths[I[i]]
            if min(s, L - s) < 3 * a.min_gap:
                continue       # neighbouring samples on the same line
        key = (min(I[i], I[j]), max(I[i], I[j]))
        if key in seen:
            continue
        seen.add(key)
        r.add("WARN", f"cut lines only {d:.2f} mm apart (< {a.min_gap} mm): fragile bridge / heat damage",
              tuple((P[i] + P[j]) / 2))


# ---------------------------------------------------------------- raster

def check_image(path, a, r):
    from PIL import Image
    im = Image.open(path)
    r.metrics["pixels"] = f"{im.width} x {im.height} ({im.mode})"
    if "A" in im.getbands() or im.info.get("transparency") is not None:
        alpha = np.asarray(im.convert("RGBA"))[..., 3]
        if (alpha < 255).any():
            r.add("WARN", "transparency: some laser software treats transparent as black. Flatten on white")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im.convert("RGBA"))
    rgb = np.asarray(im.convert("RGB"), dtype=float)
    if np.abs(rgb - rgb.mean(2, keepdims=True)).max() > 8:
        r.add("INFO", "color image: laser uses brightness only, convert to grayscale and check the result")
    g = np.asarray(im.convert("L"), dtype=float)

    # physical size + resolution
    dpi = a.width_mm and im.width / (a.width_mm / 25.4)
    if not dpi and im.info.get("dpi"):
        dpi = float(im.info["dpi"][0])
    if dpi:
        px_mm = dpi / 25.4
        r.metrics["size / resolution"] = f"{im.width / px_mm:.1f} x {im.height / px_mm:.1f} mm @ {dpi:.0f} dpi"
        if dpi < 250:
            r.add("WARN", f"{dpi:.0f} dpi: below ~250 dpi, detail gets blocky (300 dpi is typical for wood)")
        elif dpi > 1000:
            r.add("INFO", f"{dpi:.0f} dpi: far above beam resolution, only slows processing")
    else:
        px_mm = None
        r.add("WARN", "unknown physical size: pass --width-mm to check resolution and detail size")

    # tone
    p2, p98 = np.percentile(g, [2, 98])
    dark = (g < 128).mean()
    mid = ((g > 64) & (g < 192)).mean()
    r.metrics["tonal range (p2..p98)"] = f"{p2:.0f}..{p98:.0f}"
    r.metrics["dark coverage"] = f"{dark:.0%}"
    r.metrics["mid-grey share"] = f"{mid:.0%}"
    if p98 - p2 < 120:
        r.add("WARN", f"low contrast ({p98 - p2:.0f}/255): engraving will look muddy, stretch levels first")
    if mid > 0.3:
        r.add("INFO", f"{mid:.0%} mid-grey pixels: engrave with dithering (Jarvis/Stucki), not threshold")
    if dark > 0.5:
        r.add("WARN", f"{dark:.0%} of the area is dark: long job, charring/smoke staining. Invert or lighten?")
    border = np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])
    if (border < 200).mean() > 0.5:
        r.add("WARN", "background is not white: the whole rectangle will be engraved")

    # detail finer than the beam: dark structures that vanish when eroded by the spot size
    mask = g < 128
    if px_mm and mask.any():
        rad = max(1, int(round(a.spot * px_mm / 2)))
        if a.spot * px_mm >= 2:   # beam spans >= 2 px, else the image can't be finer than the beam
            k = np.ones((2 * rad + 1, 2 * rad + 1), bool)
            core = binary_erosion(mask, k, border_value=1)
            lab, n = label(mask)
            survives = np.zeros(n + 1, bool)
            survives[np.unique(lab[core])] = True
            thin = ~survives[lab] & mask
            if thin.mean() / max(mask.mean(), 1e-9) > 0.05:
                ys, xs = np.nonzero(thin)
                r.add("WARN", f"{thin.mean() / mask.mean():.0%} of dark detail is thinner than the beam "
                              f"({a.spot} mm): will blur or merge", (xs[0] / px_mm, ys[0] / px_mm))
        lab, n = label(mask)
        if n:
            sizes = np.bincount(lab.ravel())[1:]
            specks = (sizes < max(2, (0.15 * px_mm) ** 2)).sum()
            if specks > 50:
                r.add("INFO", f"{specks} isolated specks smaller than 0.15 mm: noise, clean up or blur slightly")


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--cut-color", default="#ff0000", help="stroke color meaning 'cut' (default #ff0000)")
    ap.add_argument("--bed", type=lambda s: tuple(map(float, s.lower().split("x"))), help="bed size WxH in mm")
    ap.add_argument("--width-mm", type=float, help="images: final engraved width in mm")
    ap.add_argument("--spot", type=float, default=0.1, help="beam spot size in mm (default 0.1)")
    ap.add_argument("--min-gap", type=float, default=1.0, help="min distance between cut lines, mm (default 1.0)")
    ap.add_argument("--min-feature", type=float, default=1.0, help="smallest sensible cut shape, mm (default 1.0)")
    ap.add_argument("--min-text", type=float, default=1.5, help="smallest readable text height, mm (default 1.5)")
    ap.add_argument("--dup-tol", type=float, default=0.05, help="lines closer than this count as duplicates, mm")
    ap.add_argument("--sample", type=float, default=0.2, help="sampling step along cut paths, mm")
    ap.add_argument("--cut-speed", type=float, default=10, help="for time estimate, mm/s (default 10)")
    a = ap.parse_args(argv)

    r = Report()
    print(a.file)
    if a.file.lower().endswith(".svg"):
        check_svg(a.file, a, r)
    else:
        check_image(a.file, a, r)
    return 1 if r.print() else 0


if __name__ == "__main__":
    sys.exit(main())
