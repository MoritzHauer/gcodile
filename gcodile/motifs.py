"""Motifs: shapes to place on a layer or a plate (a cloud, a star, a bird), from the libraries, and text.

  gcodile/data/tools/motifs/<name>.svg       the shared library, shipped with the package
  private/motifs/<name>.svg                  the owner's own, in the checkout, gitignored like everything in private/
  gcodile/data/tools/icons/<set>/<name>.svg  bundled icon sets (read-only), fetched by scripts/fetch_bundled.py;
                                             their licences and authors are in gcodile/data/tools/icons/index.json
                                             (`credits()` for the setup sheet)

A motif is any SVG in mm: its filled areas and closed outlines (any colour) make the shape, holes included
(even-odd). It is used at its drawn size (scale 1) and placed by its centre. Read with the laser SVG reader, so
Inkscape files work as they are. A motif id names the library: `shared/cloud`, `private/cloud`, `phosphor/cloud`.
`parts()` splits an SVG by colour instead (each fill or outline colour on its own), for plates, where every
colour can be another operation.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import cast

from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import DATA, ROOT, data_path
from .formats.svg import read_svg
from .problems import InputError
from .raster import polygons
from .shapes import stroke_text
from .shapes import text as text_shape

LIBRARIES = {"shared": ("tools", "motifs"), "private": ("private", "motifs")}   # writable
ICONS = ("tools", "icons")  # one folder per bundled icon set
HOME = ROOT                 # where the private library is (tests point it elsewhere)
SHIPPED = data_path(DATA)   # where the shared library and the icon sets are (tests point it elsewhere)
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,48}")


class MotifError(InputError):
    """A motif that cannot be found or read (the message says why)."""


def icon_sets(root: Path | None = None) -> dict:
    """The bundled icon sets: name -> title, licence, url, attribution (from gcodile/data/tools/icons/index.json)."""
    return _index(root)["sets"]


def _index(root: Path | None = None) -> dict:
    path = Path(root or SHIPPED).joinpath(*ICONS, "index.json")
    if not path.is_file():
        return {"sets": {}, "icons": {}}
    return _read_index(str(path), path.stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _read_index(path: str, mtime: int) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def libraries(root: Path | None = None) -> list[str]:
    return [*LIBRARIES, *icon_sets(root)]


def library_dir(library: str, root: Path | None = None) -> Path:
    if library in LIBRARIES:
        return Path(root or (HOME if library == "private" else SHIPPED)).joinpath(*LIBRARIES[library])
    if library in icon_sets(root):
        return Path(root or SHIPPED).joinpath(*ICONS, library)
    raise MotifError(f"no library '{library}' (libraries: {', '.join(libraries(root))})")


def credits(ids, root: Path | None = None) -> list[str]:
    """The attribution lines the used icons need (CC BY: author and licence), one per icon set."""
    index = _index(root)
    by_set: dict[str, set[str]] = {}
    for mid in ids:
        info = index["icons"].get(mid)
        if info:
            by_set.setdefault(mid.split("/")[0], set()).add(info["author"])
    return [index["sets"][s]["attribution"].format(authors=", ".join(sorted(a))) for s, a in sorted(by_set.items())
            if index["sets"][s].get("attribution")]


def parse(svg: str) -> BaseGeometry:
    """The motif's shape from SVG text, centred on (0, 0), mm."""
    f = read_svg(svg)
    if f.problems:
        raise MotifError("; ".join(f.problems))
    g = f.engrave()  # filled areas
    for s in f.cuts + [line for line, _, _ in f.lines]:
        if s.closed and len(s.points) >= 3:
            g = g.symmetric_difference(Polygon(s.points).buffer(0))
    g = unary_union(polygons(g))
    if g.is_empty or g.area < 1.0:
        raise MotifError("the SVG has no filled area or closed outline")
    x0, y0, x1, y1 = g.bounds
    return affinity.translate(g, -(x0 + x1) / 2, -(y0 + y1) / 2)


@lru_cache(maxsize=128)
def _load(path: str, mtime: int) -> BaseGeometry:
    return parse(Path(path).read_text(encoding="utf-8", errors="replace"))


def parts(svg: str) -> dict[str, BaseGeometry]:
    """The SVG's shape split by colour: colour (#rrggbb) -> its filled areas and closed outlines, centred on the
    whole like `parse`. Fills are painted in order: a later fill covers the other colours under it."""
    f = read_svg(svg)
    if f.problems:
        raise MotifError("; ".join(f.problems))
    out: dict[str, BaseGeometry] = {}
    white = dict(f.knockouts)

    def even_odd(subs):
        g = Polygon()
        for s in subs:
            if len(s.points) >= 3:
                g = g.symmetric_difference(Polygon(s.points).buffer(0))
        return g
    for n, (subs, colour) in enumerate([*f.fills, (None, None)]):
        if n in white:  # a white fill covers what is under it
            g = even_odd(white[n])
            out = {k: v.difference(g) for k, v in out.items()}
        if subs is None:
            break
        colour = cast(str, colour)  # only the closing (None, None) has no colour
        g = even_odd(subs)
        out = {k: v.difference(g) if k != colour else v for k, v in out.items()}
        out[colour] = out.get(colour, Polygon()).union(g)
    for s, _, colour in f.lines:
        if s.closed and len(s.points) >= 3:
            out[colour] = out.get(colour, Polygon()).symmetric_difference(Polygon(s.points).buffer(0))
    out = {k: unary_union(polygons(v)) for k, v in out.items()}
    out = {k: v for k, v in out.items() if not v.is_empty and v.area >= 0.5}
    if not out:
        raise MotifError("the SVG has no filled area or closed outline")
    x0, y0, x1, y1 = unary_union(list(out.values())).bounds
    return {k: affinity.translate(v, -(x0 + x1) / 2, -(y0 + y1) / 2) for k, v in out.items()}


@lru_cache(maxsize=128)
def _load_parts(path: str, mtime: int) -> dict[str, BaseGeometry]:
    return parts(Path(path).read_text(encoding="utf-8", errors="replace"))


def path_of(motif_id: str, root: Path | None = None) -> Path:
    library, _, name = motif_id.partition("/")
    if not NAME.fullmatch(name or ""):
        raise MotifError(f"not a motif: {motif_id!r} (<library>/<name>, libraries: {', '.join(libraries(root))})")
    path = library_dir(library, root) / f"{name}.svg"
    if not path.is_file():
        raise MotifError(f"no motif {motif_id} ({name}.svg is missing in {library})")
    return path


def motif(motif_id: str, root: Path | None = None) -> BaseGeometry:
    """A motif by id (`shared/cloud`), centred on (0, 0)."""
    path = path_of(motif_id, root)
    return _load(str(path), path.stat().st_mtime_ns)


def motif_parts(motif_id: str, root: Path | None = None) -> dict[str, BaseGeometry]:
    """A motif split by colour (`parts`)."""
    path = path_of(motif_id, root)
    return _load_parts(str(path), path.stat().st_mtime_ns)


def file_parts(path: Path) -> dict[str, BaseGeometry]:
    return _load_parts(str(path), path.stat().st_mtime_ns)


FONTS = {  # purpose -> font file under gcodile/data/tools/fonts/ (None: DejaVu Sans Bold, which ships with matplotlib)
    "sans": None,                          # bold letters to pocket or to stand up
    "stencil": "AllertaStencil-Regular.ttf",  # bridges keep the counters (o, a, e) when letters are cut through
    "stroke": "futural.jhf",               # single-stroke (Hershey): lines for a groove as wide as the cutter
}


def font_path(font: str) -> str | None:
    if font not in FONTS:
        raise MotifError(f"no font {font!r} (fonts: {', '.join(FONTS)})")
    name = FONTS[font]
    return str(data_path(DATA.joinpath("tools", "fonts", name))) if name else None


def text(s: str, height: float = 10.0, font: str = "sans") -> BaseGeometry:
    """Text as a shape, `height` mm cap height, centred on (0, 0). The stroke font gives lines, the others areas."""
    if not s.strip():
        raise MotifError("no text")
    path = font_path(font)
    g = stroke_text(s, height, cast(str, path)) if font == "stroke" else text_shape(s, height, font=path)
    x0, y0, x1, y1 = g.bounds
    return affinity.translate(g, -(x0 + x1) / 2, -(y0 + y1) / 2)


def signature(root: Path | None = None) -> tuple:
    """Changes when a library file is added, removed or changed (for caches of `listing`)."""
    return tuple((str(f), f.stat().st_mtime_ns) for lib in libraries(root)
                 for f in sorted(library_dir(lib, root).glob("*.svg")))


def listing(root: Path | None = None) -> list[dict]:
    """All libraries: id, name, library, size in mm, and the shape (for previews). Icons also say their licence."""
    out: list[dict] = []
    sets = icon_sets(root)
    for library in libraries(root):
        for path in sorted(library_dir(library, root).glob("*.svg")):
            if not NAME.fullmatch(path.stem):
                continue
            try:
                g = _load(str(path), path.stat().st_mtime_ns)
            except (MotifError, OSError) as e:
                out.append({"id": f"{library}/{path.stem}", "name": path.stem, "library": library, "error": str(e)})
                continue
            x0, y0, x1, y1 = g.bounds
            out.append({"id": f"{library}/{path.stem}", "name": path.stem, "library": library,
                        "size": [round(x1 - x0, 1), round(y1 - y0, 1)], "geom": g}
                       | ({"licence": sets[library]["licence"]} if library in sets else {}))
    return out


def add(library: str, name: str, svg: str | bytes, root: Path | None = None) -> str:
    """Put an SVG into a library as a motif; returns its id. The private library gets its .gitignore first."""
    if library not in LIBRARIES:
        raise MotifError(f"motifs go into {' or '.join(LIBRARIES)}, not {library!r}")
    if isinstance(svg, bytes):
        svg = svg.decode("utf-8", errors="replace")
    if re.search(r"[/\\]|\.\.", name):
        raise MotifError(f"not a motif name: {name!r} (a name, not a path)")
    name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    if not NAME.fullmatch(name):
        raise MotifError(f"not a motif name: {name!r} (letters, digits, '-' and '_')")
    parse(svg)  # it must make a shape
    folder = library_dir(library, root)
    if library == "private":
        guard = folder.parent / ".gitignore"
        if not guard.exists():
            folder.parent.mkdir(parents=True, exist_ok=True)
            guard.write_text("*\n", encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.svg").write_text(svg, encoding="utf-8")
    return f"{library}/{name}"
