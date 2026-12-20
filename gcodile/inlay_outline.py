"""`gcodile inlay pair.json --outline`: the outline a V-inlay pair of this drawing would really have.

A drawing with a point or line too thin for the V-bit's flat tip is refused by the pair (`inlay.check_outline`).
This shows what the tip can make instead, from the same geometry the pair is planned with:

    M = the drawing opened by half of (tip + TIP_MARGIN)   parts narrower than that go, sharp points get round
    O = the common section of M at the surface             `inlay.flat_tip_sections(M, h=0).common`: what both
                                                           halves are cut to; inward corners filled by the tip

O is given per drawn shape (`source_id` of the input), with how much of the drawing it loses and where, and
checked again with the pair's width and corner checks. It writes no file and needs no board thicknesses. It is a
preview, not a pair: making the pair from O runs every check of `gcodile inlay` again.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .inlay import QUAD, Sections, _far, _real, _tool, check_outline, flat_tip_sections, load_config
from .inlay_model import (
    MAX_OUTLINE_CHANGE,
    TIP_MARGIN,
    InlayProblem,
    InlaySpec,
    Region,
    VProfile,
    merge_close_points,
    mm,
    read_inlay,
)
from .medial import polygons
from .problems import InputError

PLACES = 3   # most places of a shape whose loss is named

SENTENCES = {
    "OUTLINE_LOSS": "The outline of '{shape}' loses up to {loss} mm near X{x}, Y{y}: there the drawing is narrower "
                    "than the {needed} mm this {tip} mm tip needs. That detail cannot be cut with this tip.",
    "OUTLINE_FILLED": "The outline of '{shape}' fills inward corners by up to {fill} mm near X{x}, Y{y}: the {tip} mm "
                      "tip cannot reach further into them.",
    "OUTLINE_SMALL": "The outline of '{shape}' differs from the drawing by at most {change} mm: the tip only rounds "
                     "its corners.",
    "OUTLINE_GONE": "No part of '{shape}' is as wide as the {needed} mm this {tip} mm tip needs. It cannot be "
                    "inlaid with this tip; no outline was made for it.",
    "OUTLINE_PASSES": "The outline passes this tip's width and corner checks. Make the pair from the outline alone: "
                      "every other check runs then.",
    "OUTLINE_REFUSED": "The outline still cannot be made: {why}",
}


def _note(code: str, label: str, at: tuple[float, float] | None = None, **values) -> dict:
    d: dict = {"code": code, "text": SENTENCES[code].format(shape=label, **values), "label": label}
    if at is not None:
        d["at"] = [round(at[0], 3), round(at[1], 3)]
    return d


def outline_shape(shape: BaseGeometry, profile: VProfile) -> BaseGeometry:
    """The outline a pair of `shape` can have with this tip (module text), without points closer than MERGE:
    read back as a drawing it stays the same shape. Empty if nothing is wide enough."""
    half = (profile.tip + TIP_MARGIN) / 2
    opened = _real(shape.buffer(-half, quad_segs=QUAD).buffer(half, quad_segs=QUAD))
    if opened.is_empty:
        return opened
    common = _real(flat_tip_sections(opened, profile, 0.0).common)
    if common.is_empty:
        return common
    return merge_close_points(common) or common


def _ring(coords) -> list[list[float]]:
    return [[round(x, 6), round(y, 6)] for x, y in list(coords)[:-1]]


def outline(spec: InlaySpec, profile: VProfile) -> dict:
    """The outline per drawn shape, what it changes, and whether the pair's outline checks accept it."""
    tip, needed = mm(profile.tip), mm(profile.tip + TIP_MARGIN)
    result = outline_shape(spec.shape, profile)
    pieces = polygons(result)
    owner = [max(range(len(spec.regions)), key=lambda k: p.intersection(spec.regions[k].polygon).area)
             for p in pieces]
    shapes, notes = [], []
    keys = list(dict.fromkeys((r.source_id, r.label) for r in spec.regions))
    for source_id, label in keys:
        mine = [p for p, k in zip(pieces, owner)
                if (spec.regions[k].source_id, spec.regions[k].label) == (source_id, label)]
        drawn = unary_union([r.polygon for r in spec.regions if (r.source_id, r.label) == (source_id, label)])
        if not mine:
            notes.append(_note("OUTLINE_GONE", label, tip=tip, needed=needed))
            continue
        made = unary_union(mine)
        lost = [_far(p, made) for p in polygons(_real(drawn.difference(made)))]
        filled = [_far(p, drawn) for p in polygons(_real(made.difference(drawn)))]
        loss = max((d for d, _ in lost), default=0.0)
        fill, fill_at = max(filled, default=(0.0, (0.0, 0.0)))
        for d, at in sorted(lost, reverse=True)[:PLACES]:
            if d > MAX_OUTLINE_CHANGE:
                notes.append(_note("OUTLINE_LOSS", label, at, loss=mm(d), x=mm(at[0], 1), y=mm(at[1], 1),
                                   needed=needed, tip=tip))
        if fill > MAX_OUTLINE_CHANGE:
            notes.append(_note("OUTLINE_FILLED", label, fill_at, fill=mm(fill), x=mm(fill_at[0], 1),
                               y=mm(fill_at[1], 1), tip=tip))
        if max(loss, fill) <= MAX_OUTLINE_CHANGE:
            notes.append(_note("OUTLINE_SMALL", label, change=mm(max(loss, fill), 3)))
        shapes.append({"source_id": source_id, "label": label, "loss_mm": round(loss, 4), "fill_mm": round(fill, 4),
                       "regions": [{"outer": _ring(p.exterior.coords), "holes": [_ring(h.coords) for h in p.interiors]}
                                   for p in mine]})
    problems = []
    if pieces:
        regions = tuple(Region(spec.regions[k].label, spec.regions[k].source_id, p) for p, k in zip(pieces, owner))
        again = replace(spec, regions=regions, shape=result)
        try:
            check_outline(again, profile, Sections(result, profile))
        except InlayProblem as e:
            problems.append({**e.as_dict(), "text": SENTENCES["OUTLINE_REFUSED"].format(why=e.text)})
    if pieces and not problems:
        notes.append({"code": "OUTLINE_PASSES", "text": SENTENCES["OUTLINE_PASSES"], "label": ""})
    return {"ok": bool(pieces) and not problems, "tip_mm": profile.tip, "needed_mm": round(profile.tip + TIP_MARGIN, 4),
            "shapes": shapes, "notes": notes, "problems": problems}


def drawing_check(spec: InlaySpec, profile: VProfile) -> list[dict]:
    """Why the pair's outline checks refuse the drawing as it is (empty if they accept it)."""
    try:
        check_outline(spec, profile, Sections(spec.shape, profile))
    except InlayProblem as e:
        return [e.as_dict()]
    return []


def make_outline(data: dict, strict: bool = True) -> dict:
    """The command's answer for a pair.json: never raises for a drawing problem. `strict=False` is the protocol
    v3 reader, which leaves unknown keys out (`read_inlay`)."""
    try:
        spec = read_inlay(data, boards=False, strict=strict)
        vbit, _ = _tool(load_config(spec), spec.vbit, "vbit")
        profile = VProfile.from_tool(vbit)
        answer = outline(spec, profile)
        answer["drawing"] = drawing_check(spec, profile)
    except InputError as e:
        return {"ok": False, "shapes": [], "notes": [], "problems": [InlayProblem.of(e).as_dict()], "drawing": []}
    return answer


def main(pair_file: Path, as_json: bool = False) -> int:
    try:
        data = json.loads(pair_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:   # unreadable or not JSON; a drawing problem is make_outline's answer
        problem = InlayProblem("INLAY_FILE", why=f"Cannot read {pair_file.name}: {e}")
        answer: dict = {"ok": False, "shapes": [], "notes": [], "problems": [problem.as_dict()], "drawing": []}
    else:
        answer = make_outline(data)
    if as_json:
        print(json.dumps(answer, indent=1))
    else:
        texts = [p["text"] for key in ("drawing", "notes", "problems") for p in answer[key]]
        print("\n".join(["Outline made" if answer["shapes"] else "No outline made", "", *texts]))
    return 0 if answer["ok"] else 1
