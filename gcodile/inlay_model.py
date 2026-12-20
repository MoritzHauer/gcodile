"""V-carve inlay: the V-bit's shape, the depths of a pair and the `pair.json` input (docs/inlay.md).

A pair is a pocket in the base board and a mirrored plug on a second board, both cut with the same V-bit.
The plug is glued face down into the pocket. Symbols, all in mm, depths positive:

    D  pocket depth          G  glue gap under the plug       C  gap between base surface and plug backing
    E = D - G  how far the plug goes in                       E + C  deepest V cut on the plug board

`pair.json`, version 1 (plain data, X0 Y0 = front-left corner of the base board, Z0 = board top):

    {"format": "gcodile-inlay", "version": 1, "name": "notch", "machine": "shapeoko-3-xxl",
     "stock_xy": [80, 62], "base_thickness": 10, "plug_thickness": 10,
     "vbit": "v-30deg-1f", "clear_tool": "flat-4mm-2f" | null, "cut_carrier": true,
     "plug_face_depth": 0 (0 = off), "clear_outside": false,
     "pocket_depth": 0 (0 = automatic), "glue_gap": 0.2, "backing_gap": 1.0,
     "regions": [{"label": "Notch", "source_id": "path1", "outer": [[x, y], ...], "holes": [[[x, y], ...]]}]}

Nothing is repaired silently: a problem is refused with a plain sentence (`InlayProblem`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import Tool
from .model.findings import LEGACY_ALIASES
from .model.vprofile import DEPTH_RESERVE, MIN_BASE_FLOOR, mm
from .model.vprofile import MAX_TIP as MAX_TIP
from .model.vprofile import VProfile as _ModelVProfile
from .problems import InputError

FORMAT, VERSION = "gcodile-inlay", 1
TIP_MARGIN = 0.10        # mm: a feature must be this much wider than the flat tip
MAX_OUTLINE_CHANGE = 0.15  # mm: how far the flat tip may round the drawn outline
MIN_BACKING = 2.0        # mm of backing left behind the plug
AUTO_DEPTH = 3.0         # mm: automatic pocket depth when everything allows it
GLUE_GAP, BACKING_GAP = 0.2, 1.0
MERGE = 0.02             # mm: a point of the drawing closer than this to the one before it is left out

MESSAGES = {
    "INLAY_FILE": "{why}",
    "INLAY_INPUT": "{why}",
    "THICKNESS_REQUIRED": "Enter the measured thickness of both boards. No router files were made.",
    "BASE_TOO_THIN": "The pocket leaves only {remaining} mm below it. At least 1 mm must remain. Use a thicker "
                     "base or pocket depth {dmax} mm or less.",
    "BACKING_TOO_THIN": "The plug cut leaves only {remaining} mm of backing. At least 2 mm must remain. Use a "
                        "thicker inlay board or pocket depth {dmax} mm or less.",
    "INLAY_DEPTHS": "Use depth 0 for automatic depth, or a positive depth larger than the glue space. Glue space "
                    "and backing gap must be above zero.",
    "VBIT_TOO_SMALL": "'{tool}' can cut {hsafe} mm deep with the entered size and tip. This plug needs {needed} "
                      "mm. With these gaps, the largest pocket depth is {dmax} mm. Enter 0 for automatic depth, "
                      "reduce the depth, or choose another bit.",
    "VBIT_TIP_UNSUPPORTED": "This version supports straight-sided V-bits with a flat tip up to 0.5 mm. '{tool}' "
                            "has {tip}. Enter the measured flat diameter; rounded tips need another cutter.",
    "FEATURE_TOO_THIN": "'{shape}' has a {width} mm line. This {tip} mm tip needs at least {needed} mm here. "
                        "Widen it or choose a smaller tip.",
    "INLAY_CORNER_LOSS": "This tip would change the outline by {loss} mm of '{shape}' near X{x}, Y{y}. The limit "
                         "is 0.15 mm. Use a smaller tip or soften that point.",
    "TEXT_NOT_PATH": "'{shape}' is still text. In Inkscape choose Path → Object to Path, then try again.",
    "INVALID_REGION": "'{shape}' must be a closed filled path without crossing edges. Close or simplify it before "
                      "making an inlay.",
    "INLAY_OUTSIDE_STOCK": "The plug needs room for its carrier, cutter and clamps. Move or shrink the drawing, "
                           "enlarge the board, or move the clamps. See the marked area.",
    "INLAY_ENGINE_MISSING": "The V-inlay engine is missing. Re-run the G-Codile installer for this version, then "
                            "try again. No router files were made.",
    "INLAY_CUT_TOO_DEEP": "This cut would remove {depth} mm at once, above the cutter's {limit} mm limit. No "
                          "router files were made.",
    "INLAY_UNCHECKED_CODE": "A router file contains a command G-Codile cannot check: {line}. The pair was not "
                            "made.",
    "INLAY_COLLISION": "The plug may hit the pocket near X{x}, Y{y}. Overlap including the grid margin is {bound} "
                       "mm; the limit is 0.05 mm. No router files were made.",
    "INLAY_VOID": "The pair would leave a large gap or lose part of '{shape}' near X{x}, Y{y}. No router files "
                  "were made.",
    "INLAY_GLUE_GAP": "The checked space under the plug is {range} mm; it should be {gap} mm within 0.05 mm. No "
                      "router files were made.",
    "INLAY_CHECK_TOO_LARGE": "This pair needs {points} fit-check points; this version allows 100 million. Use a "
                             "smaller drawing. The check was not made coarser.",
    "INLAY_FIT_UNRESOLVED": "The fit could not be checked at this version's accuracy and time limit. Use a "
                            "smaller or simpler drawing. No router files were made.",
    "INLAY_VONLY_TOO_LONG": "Using only the V-bit would take about {time}. Turn on flat-cutter clearing or use a "
                            "smaller drawing; V-only jobs are limited to 90 minutes.",
    "INLAY_LONG_JOB": "This pair is estimated at {total}: pocket {pocket}, plug {plug}. Turn on 'Make a job "
                      "longer than 2 hours' to keep these settings, or use a smaller drawing. A shallower 60° "
                      "inlay may be faster. No router files were made.",
    "INLAY_CHECK_FAILED": "A router file did not pass the safety check: {why} No router files were made.",
}

# The words of a sentence above that belong to the Inkscape extension's UI, and what a protocol v3 finding says
# instead (protocol-v3.md "Results and findings": no host UI text in engine findings). `MESSAGES` stays as it is:
# `gcodile inlay`, its result.json and the extension show today's sentences. The Inkscape adapter's hint for the
# code is data: `gcodile/data/hints/inkscape.json`.
HOST_WORDS = {
    "TEXT_NOT_PATH": ("In Inkscape choose Path → Object to Path, then try again.",
                      "Convert it to a path, then try again."),
    "INLAY_LONG_JOB": ("Turn on 'Make a job longer than 2 hours' to keep these settings",
                       "Allow a job longer than 2 hours to keep these settings"),
}


def host_neutral(code: str, text: str) -> str:
    """The sentence `text` of message `code` (a key of `MESSAGES`, or its v3 code) without the Inkscape extension's
    words, for a protocol v3 finding. It works on a sentence another one wraps (`inlay_outline`'s "{why}")."""
    key = next((k for k, v in LEGACY_ALIASES.items() if v == code), code)
    words = HOST_WORDS.get(key)
    return text.replace(*words) if words else text


def duration(minutes: float) -> str:
    """Minutes as the user reads them: '47 min', '2 h 5 min'."""
    m = round(minutes)
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


class InlayProblem(InputError):
    """Why a pair cannot be made: a stable `code`, the sentence for the user, and the shape it is about."""

    def __init__(self, code: str, label: str = "", at: tuple[float, float] | None = None, **values):
        self.code, self.label, self.at = code, label, at
        self.text = MESSAGES[code].format(**values)
        super().__init__(self.text)

    @classmethod
    def of(cls, e: InputError) -> InlayProblem:
        """Another input problem (a tool the library lacks, a depth the bit cannot reach) as one of the pair's."""
        if isinstance(e, InlayProblem):
            return e
        return cls("INLAY_INPUT", why=str(e))

    def as_dict(self) -> dict:
        d: dict = {"code": self.code, "text": self.text, "label": self.label}
        if self.at is not None:
            d["at"] = [round(self.at[0], 3), round(self.at[1], 3)]
        return d


@dataclass(frozen=True)
class VProfile(_ModelVProfile):
    """A straight-sided V-bit with a flat tip: adds inlay error translation and numpy `.kernel(r)`."""

    @classmethod
    def from_tool(cls, tool: Tool) -> VProfile:
        try:
            p = _ModelVProfile.from_tool(tool)
        except InputError as e:
            if e.code == "VBIT_TIP_UNSUPPORTED":
                if tool.type != "vbit" or tool.angle is None or not 0 < tool.angle < 180:
                    what = "a rounded tip" if tool.type == "ball" else "no V angle"
                    raise InlayProblem("VBIT_TIP_UNSUPPORTED", tool=tool.id, tip=what) from None
                raise InlayProblem("VBIT_TIP_UNSUPPORTED", tool=tool.id,
                                   tip=f"a {mm(tool.tip_flat, 3)} mm flat tip") from None
            raise
        return cls(p.tool_id, p.angle, p.tip, p.diameter, p.length)

    def kernel(self, r):
        """Height of the cutter surface above its tip at distance `r` from the axis (number or array)."""
        return np.maximum(0.0, (np.asarray(r, dtype=float) - self.r0) / self.tan)


@dataclass(frozen=True)
class Region:
    label: str
    source_id: str
    polygon: Polygon


@dataclass(frozen=True)
class InlaySpec:
    name: str
    machine: str
    stock_x: float
    stock_y: float
    base_thickness: float
    plug_thickness: float
    vbit: str
    clear_tool: str | None
    cut_carrier: bool
    pocket_depth: float          # 0 = automatic
    glue_gap: float
    backing_gap: float
    regions: tuple[Region, ...]
    plug_face_depth: float = 0.0     # the flat cutter first faces the whole plug board this far down; 0 = off
    clear_outside: bool = False      # the flat cutter clears the whole plug board outside the drawing
    shape: BaseGeometry = field(repr=False, compare=False, default=None)   # type: ignore[assignment]
    data: dict = field(repr=False, compare=False, default_factory=dict)    # the input as read

    @property
    def plug_board(self) -> float:
        """Thickness of the plug board the pair is planned on: after facing, if it is faced."""
        return self.plug_thickness - self.plug_face_depth

    def label_at(self, x: float, y: float) -> str:
        """The label of the drawn shape at or nearest to a point."""
        p = Point(x, y)
        return min(self.regions, key=lambda r: r.polygon.distance(p)).label

    def mirror_x(self, x):
        """Base board X of a plug board X and back: the plug is cut mirrored left to right."""
        return self.stock_x - x


@dataclass(frozen=True)
class Depths:
    pocket: float        # D
    insertion: float     # E
    glue_gap: float      # G
    backing_gap: float   # C
    automatic: bool
    usable: float        # the bit's usable depth minus the reserve
    largest: float       # largest pocket depth these boards, gaps and this bit allow
    notes: tuple[str, ...] = ()

    @property
    def plug_cut(self) -> float:
        """Deepest V cut on the plug board."""
        return self.insertion + self.backing_gap


KEYS = {"format", "version", "name", "machine", "stock_xy", "base_thickness", "plug_thickness", "vbit",
        "clear_tool", "cut_carrier", "pocket_depth", "glue_gap", "backing_gap", "regions", "plug_face_depth",
        "clear_outside"}
REGION_KEYS = {"label", "source_id", "outer", "holes"}


def _bad(why: str) -> InlayProblem:
    return InlayProblem("INLAY_FILE", why=why)


def _number(data: dict, key: str, default: float | None = None) -> float:
    v = data.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _bad(f"'{key}' must be a number.")
    return float(v)


def _ring(points, label: str) -> list[tuple[float, float]]:
    try:
        ring = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError):
        raise InlayProblem("INVALID_REGION", label, shape=label) from None
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3 or not all(math.isfinite(v) for p in ring for v in p):
        raise InlayProblem("INVALID_REGION", label, shape=label)
    return ring


def _merged(ring) -> list[tuple[float, float]]:
    pts = [tuple(p[:2]) for p in ring.coords[:-1]]
    kept = [pts[0]]
    for p in pts[1:]:
        if math.dist(p, kept[-1]) >= MERGE:
            kept.append(p)
    while len(kept) > 3 and math.dist(kept[-1], kept[0]) < MERGE:
        kept.pop()
    return kept if len(kept) >= 3 else pts


def merge_close_points(shape: BaseGeometry) -> BaseGeometry | None:
    """The drawing without points closer than MERGE to the one before them: its outline moves by less than
    that. Offsets of a drawing with closer points are not exact (see `inlay.flat_tip_sections`), and both
    boards and the fit check must work from one and the same outline. None if the result would cross itself."""
    polys = [Polygon(_merged(p.exterior), [_merged(h) for h in p.interiors])
             for p in getattr(shape, "geoms", [shape])]
    out = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return out if out.is_valid and not out.is_empty else None


def is_pair(data: object) -> bool:
    """`data` says it is a pair.json of the version this engine reads."""
    return isinstance(data, dict) and data.get("format") == FORMAT and data.get("version") == VERSION


def region_label(region: dict, n: int) -> str:
    """The name a drawn shape (the `n`th, from 1) goes by in the pair's sentences."""
    return str(region.get("label") or region.get("source_id") or f"shape {n}")


def known_keys(data: dict) -> dict:
    """`data` without the keys version 1 does not know, at the top and in each shape: what a v3 reader reads
    (protocol-v3.md "Versions": readers ignore unknown fields). The result is a pair.json the strict reader takes."""
    out = {k: v for k, v in data.items() if k in KEYS}
    if isinstance(out.get("regions"), list):
        out["regions"] = [{k: v for k, v in r.items() if k in REGION_KEYS} if isinstance(r, dict) else r
                          for r in out["regions"]]
    return out


def read_inlay(data: dict, boards: bool = True, strict: bool = True) -> InlaySpec:
    """The pair a `pair.json` describes. Raises InlayProblem for anything unusable. `boards=False` is for the
    outline preview (`inlay_outline`), which does not depend on the boards: their thicknesses may be missing.
    `strict=False` (the protocol v3 reader) leaves unknown keys out instead of refusing them; `gcodile inlay`
    reads strictly."""
    if not is_pair(data):
        raise _bad(f"This is not a {FORMAT} file of version {VERSION}.")
    if not strict:
        data = known_keys(data)
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise _bad(f"Unknown entry '{unknown[0]}' in the inlay file.")
    for key in ("name", "machine", "vbit"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise _bad(f"'{key}' is missing.")
    xy = data.get("stock_xy")
    if (not isinstance(xy, list) or len(xy) != 2
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 for v in xy)):
        raise _bad("'stock_xy' must be the board's width and height in mm.")
    thickness = {}
    for key in ("base_thickness", "plug_thickness"):
        v = data.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            if boards:
                raise InlayProblem("THICKNESS_REQUIRED")
            v = 0.0
        thickness[key] = float(v)
    clear = data.get("clear_tool")
    if clear is not None and (not isinstance(clear, str) or not clear):
        raise _bad("'clear_tool' must be a cutter id or null.")
    outside = data.get("clear_outside", False)
    if not isinstance(outside, bool):
        raise _bad("'clear_outside' must be true or false.")
    carrier = data.get("cut_carrier", clear is not None and not outside)
    if not isinstance(carrier, bool):
        raise _bad("'cut_carrier' must be true or false.")
    if carrier and outside:
        raise _bad("Choose one: cut the plug out ('cut_carrier') or clear the whole board outside the drawing "
                   "('clear_outside'), not both.")
    if carrier and clear is None:
        raise _bad("Cutting the plug out needs a flat cutter: name one in 'clear_tool' or set 'cut_carrier' to false.")
    if outside and clear is None:
        raise _bad("Clearing the whole board outside the drawing ('clear_outside') needs a flat cutter: name one in "
                   "'clear_tool' or set 'clear_outside' to false.")
    face = _number(data, "plug_face_depth", 0.0)
    if face < 0:
        raise _bad("'plug_face_depth' must be 0 (off) or a positive depth in mm.")
    if face > 0 and clear is None:
        raise _bad("Facing the inlay board ('plug_face_depth') needs a flat cutter: name one in 'clear_tool' or set "
                   "'plug_face_depth' to 0.")
    entries = data.get("regions")
    if not isinstance(entries, list) or not entries:
        raise _bad("Nothing to inlay: the file has no shapes.")
    regions = []
    for n, r in enumerate(entries, 1):
        if not isinstance(r, dict):
            raise _bad("Every shape must be an object with an outline.")
        label = region_label(r, n)
        extra = sorted(set(r) - REGION_KEYS)
        if extra:
            raise _bad(f"Unknown entry '{extra[0]}' in shape '{label}'.")
        poly = Polygon(_ring(r.get("outer") or [], label), [_ring(h, label) for h in r.get("holes") or []])
        if not poly.is_valid or poly.area <= 0:
            raise InlayProblem("INVALID_REGION", label, shape=label)
        regions.append(Region(label, str(r.get("source_id") or ""), poly))
    drawn = unary_union([r.polygon for r in regions])
    shape = merge_close_points(drawn)
    if shape is None:
        at = drawn.representative_point()
        label = min(regions, key=lambda r: r.polygon.distance(at)).label
        raise InlayProblem("INVALID_REGION", label, shape=label)
    name = "".join(c if c.isalnum() or c in "-_" else "-" for c in data["name"]).strip("-") or "inlay"
    return InlaySpec(name=name, machine=data["machine"], stock_x=float(xy[0]), stock_y=float(xy[1]),
                     base_thickness=thickness["base_thickness"], plug_thickness=thickness["plug_thickness"],
                     vbit=data["vbit"], clear_tool=clear, cut_carrier=carrier,
                     pocket_depth=_number(data, "pocket_depth", 0.0), glue_gap=_number(data, "glue_gap", GLUE_GAP),
                     backing_gap=_number(data, "backing_gap", BACKING_GAP), regions=tuple(regions),
                     plug_face_depth=face, clear_outside=outside, shape=shape, data=data)


def resolve_depths(spec: InlaySpec, profile: VProfile) -> Depths:
    """The depths that will really be cut. An entered pocket depth is used as it is or refused, never reduced."""
    g, c, d_in = spec.glue_gap, spec.backing_gap, spec.pocket_depth
    if g <= 0 or c <= 0 or d_in < 0 or (d_in > 0 and d_in <= g):
        raise InlayProblem("INLAY_DEPTHS")
    usable = profile.usable_depth - DEPTH_RESERVE
    by_bit = min(usable, usable + g - c)
    by_base = spec.base_thickness - MIN_BASE_FLOOR
    by_backing = spec.plug_board - MIN_BACKING + g - c
    largest = math.floor(100 * min(by_bit, by_base, by_backing) + 1e-9) / 100
    automatic = d_in == 0
    d = math.floor(100 * min(AUTO_DEPTH, largest) + 1e-9) / 100 if automatic else d_in
    probe = max(d, g + 0.01)   # an automatic depth that cannot be found: name the limit a shallow pocket breaks
    if not automatic or d <= g:
        shown = mm(max(largest, 0.0))
        if probe > by_base + 1e-9:
            raise InlayProblem("BASE_TOO_THIN", remaining=mm(spec.base_thickness - probe), dmax=shown)
        if probe > by_backing + 1e-9:
            raise InlayProblem("BACKING_TOO_THIN", remaining=mm(spec.plug_board - (probe - g + c)), dmax=shown)
        if probe > by_bit + 1e-9:
            raise InlayProblem("VBIT_TOO_SMALL", tool=profile.tool_id, hsafe=mm(usable),
                               needed=mm(max(probe, probe - g + c)), dmax=shown)
    notes = []
    if automatic and d < AUTO_DEPTH:
        notes.append(f"Automatic pocket depth is {mm(d)} mm: the most this bit and these boards allow.")
    return Depths(pocket=d, insertion=d - g, glue_gap=g, backing_gap=c, automatic=automatic, usable=usable,
                  largest=largest, notes=tuple(notes))
