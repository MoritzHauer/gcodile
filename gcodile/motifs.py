"""Motifs: shapes to place on a layer (a cloud, a star, a bird), from two libraries, and text.

  tools/motifs/<name>.svg     the shared library, in the repo
  private/motifs/<name>.svg   the owner's own, gitignored like everything in private/

A motif is any SVG in mm: its filled areas and closed outlines (any colour) make the shape, holes included
(even-odd). It is used at its drawn size (scale 1) and placed by its centre. Read with the laser SVG reader, so
Inkscape files work as they are. A motif id names the library: `shared/cloud`, `private/cloud`.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import ROOT
from .laser.svg import read_svg
from .raster import polygons
from .shapes import text as text_shape

LIBRARIES = {"shared": ("tools", "motifs"), "private": ("private", "motifs")}
HOME = ROOT                 # where the libraries are (tests point it elsewhere)
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,48}")


class MotifError(ValueError):
    """A motif that cannot be found or read (the message says why)."""


def library_dir(library: str, root: Path | None = None) -> Path:
    if library not in LIBRARIES:
        raise MotifError(f"no library '{library}' (libraries: {', '.join(LIBRARIES)})")
    return Path(root or HOME).joinpath(*LIBRARIES[library])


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


def motif(motif_id: str, root: Path | None = None) -> BaseGeometry:
    """A motif by id (`shared/cloud`), centred on (0, 0)."""
    library, _, name = motif_id.partition("/")
    if not NAME.fullmatch(name or ""):
        raise MotifError(f"not a motif: {motif_id!r} (shared/<name> or private/<name>)")
    path = library_dir(library, root) / f"{name}.svg"
    if not path.is_file():
        raise MotifError(f"no motif {motif_id} ({'/'.join(LIBRARIES[library])}/{name}.svg is missing)")
    return _load(str(path), path.stat().st_mtime_ns)


def text(s: str, height: float = 10.0) -> BaseGeometry:
    """Text as a shape, `height` mm cap height, centred on (0, 0)."""
    if not s.strip():
        raise MotifError("no text")
    g = text_shape(s, height)
    x0, y0, x1, y1 = g.bounds
    return affinity.translate(g, -(x0 + x1) / 2, -(y0 + y1) / 2)


def listing(root: Path | None = None) -> list[dict]:
    """Both libraries: id, name, library, size in mm, and the shape (for previews)."""
    out = []
    for library in LIBRARIES:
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
                        "size": [round(x1 - x0, 1), round(y1 - y0, 1)], "geom": g})
    return out


def add(library: str, name: str, svg: str | bytes, root: Path | None = None) -> str:
    """Put an SVG into a library as a motif; returns its id. The private library gets its .gitignore first."""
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
