"""No host UI text in v3 findings (protocol-v3.md "Results and findings"), while the v2 sentences stay as they are.

The v3 `findings[].text` of the job and pair families names no Inkscape menu and no page; the v2-derived `errors`
and `warnings`, `gcodile package` and `gcodile inlay` keep today's exact sentences, because the unchanged extension
shows them. The Inkscape adapter's hints are data by finding code (`gcodile/data/hints/inkscape.json`).
"""
import json
import re

import pytest

import gcodile.engine.job  # noqa: F401  (registers the job methods)
from gcodile import package
from gcodile.engine import METHODS, Context
from gcodile.engine.pair import _finding
from gcodile.inlay_model import HOST_WORDS, MESSAGES, InlayProblem, host_neutral
from gcodile.model.findings import LEGACY_ALIASES, canonical_code, host_hints, is_known_code

HOST_UI = re.compile(r"Inkscape|Path >|Path →|Extensions >|File >|Document Properties|\bpage\b"
                     r"|Make a job longer|Set the machining")


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def job(ops, w=120, h=80, t=8, version=2):
    return {"format": "gcodile-job", "version": version, "units": "mm", "name": "t",
            "stock": {"width": w, "height": h, "thickness": t}, "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
            "options": {"tabs": True, "air_frame": False}, "operations": ops}


def shape(kind, outer, label, **kw):
    return {"kind": kind, "id": label, "label": label, "open": False, "outer": outer, "holes": [], **kw}


BOW = [[20, 20], [60, 60], [60, 20], [20, 60]]
VC = {"kind": "vcarve", "id": "V", "label": "V", "depth": 1, "bit": "v-60deg-1f", "clear": False, "open": False}
# every refusal whose v2 sentence names Inkscape's menus or its page
CASES = {
    "stock-size": job([shape("cut_out", rect(10, 10, 30, 30), "A")], w=0),
    "empty": job([]),
    "open": job([{**shape("pocket", rect(20, 20, 60, 60), "Open", depth=2), "open": True}]),
    "crossing": job([shape("cut_out", BOW, "Bow")]),
    "line-off": job([{"kind": "engrave", "id": "L", "label": "L", "depth": 1, "lines": [[[0.5, 10], [60, 10]]]}]),
    "pocket-off": job([shape("pocket", rect(-5, 20, 60, 60), "P", depth=2)]),
    "cut-off": job([shape("cut_out", rect(1, 20, 60, 60), "C")]),
    "hole-off": job([shape("cut_hole", rect(-5, 20, 60, 60), "H")]),
    "drill-off": job([{"kind": "drill", "id": "D", "label": "D", "depth": 2, "points": [[1, 20]]}], version=3),
    "vcarve-open": job([{**VC, "open": True, "rings": [rect(20, 20, 60, 60)]}]),
    "vcarve-bit": job([{**VC, "bit": "flat-4mm-2f", "rings": [rect(20, 20, 60, 60)]}]),
    "vcarve-crossing": job([{**VC, "rings": [BOW]}]),
    "vcarve-off": job([{**VC, "rings": [rect(-5, 20, 60, 60)]}]),
}


@pytest.mark.parametrize("name", list(CASES))
def test_v3_findings_name_no_host_ui_and_the_v2_fields_keep_todays_text(name):
    data = CASES[name]
    _, legacy = package.to_job(data)   # what `gcodile package` answers, word for word
    assert legacy and HOST_UI.search(legacy[0].text), legacy   # today's sentence has the host's words
    res = METHODS["job.validate"](json.loads(json.dumps(data)), Context())
    assert not res["ok"]
    assert res["errors"] == [p.as_dict() for p in legacy]
    assert [f["code"] for f in res["findings"]] == [p.code for p in legacy]
    for f in res["findings"]:
        assert not HOST_UI.search(f["text"]), f["text"]
        assert f["code"] in host_hints("inkscape")   # the adapter has its hint back by code


def test_todays_package_sentences_are_unchanged():
    # pinned: the installed extension shows these, so they change only with the extension
    texts = {n: package.to_job(CASES[n])[1][0].text for n in ("stock-size", "open", "cut-off", "vcarve-bit")}
    assert texts == {
        "stock-size": "The page has no size. Set the page size in mm (File > Document Properties).",
        "open": "Pocket needs a closed shape, but this one is open. Close it (Path > Join or draw it closed), or use "
                "Engrave along the line.",
        "cut-off": "The cutter would leave the page. Leave at least 2 mm between the shape and the page edge (more "
                   "for clamps), or make the page bigger.",
        "vcarve-bit": "V-carve needs a V-bit of the cutter library; 'flat-4mm-2f' is none. Set the machining again "
                      "and pick a V-bit.",
    }


def test_inlay_sentences_keep_todays_text_and_lose_the_host_words_in_v3():
    p = InlayProblem("TEXT_NOT_PATH", label="Word", shape="Word")
    assert p.text == "'Word' is still text. In Inkscape choose Path → Object to Path, then try again."
    assert p.as_dict()["text"] == p.text   # result.json and `gcodile inlay` keep it
    f = _finding(p.as_dict(), {"Word": "text12"})
    assert f["code"] == "pair.shape.text" and f["shape_id"] == "text12"
    assert f["text"] == "'Word' is still text. Convert it to a path, then try again."
    long = InlayProblem("INLAY_LONG_JOB", total="2 h 5 min", pocket="1 h", plug="1 h 5 min")
    assert "Make a job longer" in long.text
    wrapped = f"The outline still cannot be made: {long.text}"   # inlay_outline wraps sentences
    for text in (host_neutral("INLAY_LONG_JOB", long.text), host_neutral("pair.long_job", wrapped)):
        assert not HOST_UI.search(text) and "Allow a job longer than 2 hours" in text
    for key, (words, _) in HOST_WORDS.items():
        assert words in MESSAGES[key]   # a stale entry would silently stop replacing
        assert canonical_code(key) in host_hints("inkscape")
    for key, text in MESSAGES.items():
        assert not HOST_UI.search(host_neutral(key, text)), key


def test_the_inkscape_hint_table_is_keyed_by_registered_codes():
    hints = host_hints("inkscape")
    assert hints and all(is_known_code(c) and t.strip() for c, t in hints.items())
    assert not set(hints) & set(LEGACY_ALIASES)   # canonical codes only
