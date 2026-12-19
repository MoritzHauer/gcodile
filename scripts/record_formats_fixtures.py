"""Record the Python reference for the `gcodile-formats` parity test:
`native/crates/gcodile-formats/tests/fixtures/formats.json`.

Usage:
    .venv/bin/python scripts/record_formats_fixtures.py           # rewrite the fixture
    .venv/bin/python scripts/record_formats_fixtures.py --verify  # fail if the fixture differs from a fresh recording

Runs under the same isolation as `scripts/record_goldens.py` (`GCODILE_SETTINGS` points at an empty directory).

Cases, each an SVG text (the files are copied into the fixture, so the Rust test needs no repo path) and what
`gcodile.formats.svg.read_svg` made of it:
- `svg`: every SVG of `tests/fixtures/` (the Inkscape files, the inlay files), every sixth motif icon of
  `gcodile/data/tools/icons/`, and synthetic documents for what no file reaches: units and viewBox forms, every
  path command, relative and smooth commands, arcs with both flags, rounded and plain rects, circles, ellipses,
  polylines, nested transforms, styles and inheritance, colour spellings, hidden and unsupported elements, and bad
  input (that Python reports as a `problems` line; input that makes Python raise is not recorded, `gcodile-formats`
  reports it as a problem instead);
- `frame`: `gcodile.drawing.origin` on the drawing-origin cases, called with a fallback that no file can mimic, so
  the answer says whether the file's own origin was read.

Not recorded: the text of an XML syntax error (the parsers word it differently, only the `invalid SVG/XML: ` prefix
is compared) and DXF (Python has no DXF reader).

`--verify` compares bytes, so it assumes the Python and matplotlib versions the fixture names under `environment`
(matplotlib resolves colour names). Regenerate after a change to `gcodile/formats/svg.py` or `gcodile/drawing.py`, in a
PR that says why. The goldens are never touched here.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "native" / "crates" / "gcodile-formats" / "tests" / "fixtures" / "formats.json"
FIXTURE_DIR = ROOT / "tests" / "fixtures"
ICON_DIR = ROOT / "gcodile" / "data" / "tools" / "icons"
ICON_EVERY = 6   # every sixth icon, in path order, keeps the fixture small
FALLBACK = (7.5, 8.5, 17.5, 18.5)   # a drawing.origin fallback no file names: x, y, then the far corner

NS = 'xmlns="http://www.w3.org/2000/svg"'


def _doc(body: str, attrs: str = 'width="100mm" height="50mm" viewBox="0 0 100 50"') -> str:
    return f'<svg {NS} {attrs}>{body}</svg>'


def _stroke(body: str) -> str:
    return _doc(f'<g stroke="#ff0000" stroke-width="0.1" fill="none">{body}</g>')


def synthetic() -> list[tuple[str, str, str]]:
    """(name, svg text, cut colour)."""
    cases: list[tuple[str, str, str]] = []

    def add(name: str, text: str, cut: str = "#ff0000") -> None:
        cases.append((name, text, cut))

    add("empty", _doc(""))
    add("rect", _stroke('<rect id="r" x="10" y="5" width="20" height="10"/>'))
    add("rect-rounded", _stroke('<rect x="10" y="10" width="20" height="10" rx="2"/>'
                                '<rect x="40" y="10" width="20" height="10" ry="3"/>'
                                '<rect x="70" y="10" width="20" height="10" rx="9" ry="1"/>'
                                '<rect x="5" y="30" width="0" height="10"/>'))
    add("circle-ellipse", _stroke('<circle cx="50" cy="25" r="10"/><circle cx="10" cy="10" r="0.2"/>'
                                  '<ellipse cx="50" cy="25" rx="4" ry="2"/><circle r="0"/>'))
    add("line-polyline-polygon", _stroke('<line x1="1" y1="2" x2="30" y2="2"/>'
                                         '<polyline points="1,1 2,2 3,1 1,1"/><polygon points="10 10 20 10 20 20"/>'
                                         '<polyline points="1 1"/>'))
    add("path-lines", _stroke('<path d="m 10 10 10 0 0 10 h -5 v -5 z"/><path d="M 1 1 H 5 V 9 L 1 9 Z M 20 20 L 30 30"/>'
                              '<path d="M 10 10 L 20 10 L 20 20 L 10.04 10"/><path d="M 10 10 L 20 10 L 20 20 L 10 10"/>'))
    add("path-cubic-smooth", _stroke('<path d="M0 0 C 0 10 10 10 10 0 S 20 -10 20 0"/>'
                                     '<path d="m 30 30 c 0 5 5 5 5 0 s 5 -5 5 0"/><path d="M 50 5 S 60 10 70 5"/>'))
    add("path-quadratic-smooth", _stroke('<path d="M0 0 Q 5 10 10 0 T 20 0"/><path d="M 30 5 T 40 5"/>'
                                         '<path d="m 50 5 q 5 10 10 0 t 10 0"/>'))
    add("path-arcs", _stroke('<path d="M 10 0 A 10 10 0 0 1 0 10"/><path d="M 10 0 A 10 10 0 1 1 0 10"/>'
                             '<path d="M 10 0 A 10 10 0 1 0 0 10"/><path d="M 10 0 a 10 10 0 0 0 -10 10"/>'
                             '<path d="M 0 0 A 3 8 30 0 1 20 5"/><path d="M 0 0 A 1 1 0 0 1 20 0"/>'
                             '<path d="M 0 0 A 0 5 0 0 1 10 0"/><path d="M 5 5 A 4 4 0 0 1 5 5"/>'))
    add("path-implicit-repeat", _stroke('<path d="M 0 0 L 5 5 10 0 15 5"/><path d="M 0 10 C 1 12 2 12 3 10 4 8 5 8 6 10"/>'
                                        '<path d="M1e1,2 L 3E0 .5.5 7"/><path d="M-1-2L+3+4"/>'))
    add("path-bad", _stroke('<path d="M0,0 X3"/><path d="M 0 0 L 5 5 L 7"/><path d="L 1 1"/><path d="5 5 L 1 1"/>'
                            '<path d=""/><path/>'))
    add("transforms", _stroke('<g transform="translate(10,0) scale(2)"><path d="M 0 0 L 5 0 L 5 5 Z"/></g>'
                              '<line x1="20" y1="10" x2="20" y2="10.5" transform="rotate(90,10,10)"/>'
                              '<line x1="1" y1="2" x2="3" y2="2" transform="matrix(1 0 0 2 5 1)"/>'
                              '<g transform="skewX(30)"><rect x="40" y="10" width="5" height="5"/></g>'
                              '<g transform="skewY(-10) translate(5)"><rect x="60" y="10" width="5" height="5"/></g>'
                              '<g transform="scale(2 3)"><rect x="5" y="2" width="3" height="3"/></g>'
                              '<g transform="rotate(30) translate(3, 4)"><circle cx="20" cy="5" r="2"/></g>'))
    add("transform-bad", _stroke('<g transform="skewZ(3)"><rect width="5" height="5"/></g>'
                                 '<g transform="matrix(1 2 3)"><rect width="5" height="5"/></g>'))
    add("units-mm", _doc('<rect x="10" y="10" width="10" height="10" stroke="#ff0000" stroke-width="0.05" fill="none"/>',
                         'width="200mm" height="100mm" viewBox="0 0 100 50"'))
    add("units-inch-no-viewbox", _doc('<line x1="0" y1="0" x2="96" y2="0" stroke="#ff0000" stroke-width="0.1"/>',
                                      'width="2in" height="1in"'))
    add("units-cm-pt-pc", _doc('<line x1="1cm" y1="0" x2="2cm" y2="1pt" stroke="#ff0000" stroke-width="0.1"/>'
                               '<rect x="1pc" y="2in" width="3mm" height="4px" stroke="#ff0000" '
                               'fill="none" stroke-width="0.1"/>',
                               'width="10cm" height="5cm" viewBox="0 0 100 50"'))
    add("units-px-no-units", _doc('<rect width="10" height="10" stroke="#ff0000"/>', 'width="100" height="50"'))
    add("units-pt-warning", _doc('<rect width="10" height="10" stroke="#ff0000"/>', 'width="100pt" height="50pt"'))
    add("viewbox-only", _doc('<rect width="10" height="10" stroke="#ff0000" stroke-width="0.1"/>', 'viewBox="0 0 10 10"'))
    add("viewbox-offset", _doc('<rect x="5" y="5" width="10" height="10" stroke="#ff0000" stroke-width="0.1"/>',
                               'width="50mm" height="50mm" viewBox="5 5 20 20"'))
    add("viewbox-commas", _doc('<rect width="10" height="10" stroke="#ff0000" stroke-width="0.1"/>',
                               'width="40mm" height="20mm" viewBox="0,0,20,10"'))
    add("viewbox-three-numbers", _doc('<rect width="10" height="10" stroke="#ff0000"/>',
                                      'width="40mm" height="20mm" viewBox="0 0 20"'))
    add("no-size", _doc('<rect width="10" height="10" stroke="#ff0000"/>', ""))
    add("width-only", _doc('<rect width="10" height="10" stroke="#ff0000"/>', 'width="50mm" viewBox="0 0 100 50"'))
    add("style-routing", _doc('<g style="stroke:#0000ff;stroke-width:2">'
                              '<rect id="a" x="0" y="0" width="5" height="5" style="fill:red"/>'
                              '<rect id="b" x="10" y="0" width="5" height="5" fill="#fff" stroke="none"/>'
                              '<polyline id="c" points="0,0 5,5" fill="#00ff00"/></g>'
                              '<path id="d" d="M 0 0 L 9 9" style="stroke:RED;fill:none"/>'
                              '<path id="e" d="M 1 1 L 9 1" stroke="#ff0000" fill="#00ff00" stroke-width="0.5"/>'))
    add("colour-spellings", _doc(''.join(
        f'<rect id="c{i}" x="{i * 6}" y="0" width="5" height="5" fill="{c}" stroke="none"/>'
        for i, c in enumerate(["red", "Red", "#F00", "#ff0000", "#ff000080", "#f008", "rgb(255,0,0)", "rgb(100%, 0%, 0%)",
                               "rgb(50%,50%,50%)", "rgb(300,0,0)", "cornflowerblue", "r", "g", "tab:blue", "C3", "0.5",
                               "url(#grad)", "currentColor", "transparent", "none", "#12", "darkSlateGrey", "R"]))))
    add("colour-cut-spellings", _doc(
        '<path d="M 0 0 L 9 0" stroke="red" stroke-width="0.1"/><path d="M 0 1 L 9 1" stroke="#F00" stroke-width="0.1"/>'
        '<path d="M 0 2 L 9 2" stroke="rgb(255,0,0)" stroke-width="0.1"/>'))
    add("custom-cut-colour", _doc('<path d="M 0 0 L 9 9" stroke="#0044AA" stroke-width="0.1"/>'
                                  '<path d="M 0 3 L 9 3" stroke="blue" stroke-width="0.1"/>'), "#0044AA")
    add("stroke-width-units", _doc('<path d="M 0 0 L 9 9" stroke="#ff0000" stroke-width="1mm"/>'
                                   '<path d="M 0 3 L 9 3" stroke="#ff0000" stroke-width="0.3"/>'
                                   '<path d="M 0 4 L 9 4" stroke="#000000" stroke-width="2px"/>'))
    add("not-read", _doc('<defs><clipPath id="c"/></defs><style>.a{}</style><text x="10" y="20" font-size="4">hi</text>'
                         '<text x="1" y="2" font-size="medium">x</text><text x="3mm" y="4" style="font-size:2mm">y</text>'
                         '<use href="#x"/><image href="a.png"/><foreignObject/>'
                         '<g display="none"><rect width="1" height="1"/></g><g visibility="hidden"/>'
                         '<metadata/><title>t</title><desc>d</desc>'))
    add("mask-and-clip-nested", _doc('<g><clipPath id="c"/></g><defs><mask id="m"/></defs>'))
    add("nested-svg-and-links", _stroke('<a><rect width="5" height="5"/></a>'
                                        '<switch><rect x="10" width="5" height="5"/></switch>'
                                        '<svg><rect x="20" width="5" height="5"/></svg>'))
    add("root-transform-is-ignored", _doc('<rect width="5" height="5" stroke="#ff0000"/>',
                                          'width="100mm" height="50mm" viewBox="0 0 100 50" transform="translate(50 50)"'))
    add("namespaced-elements", f'<svg {NS} xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
                               'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="10mm" height="10mm" '
                               'viewBox="0 0 10 10"><sodipodi:namedview id="nv"/><g inkscape:groupmode="layer">'
                               '<path d="M 0 0 L 5 5" stroke="#ff0000" stroke-width="0.1"/></g></svg>')
    add("doctype", '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
                   '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n' + _stroke('<rect width="5" height="5"/>'))
    add("invalid-xml", "<svg")
    return cases


def collect_files() -> list[tuple[str, str, str]]:
    paths = [*sorted(FIXTURE_DIR.rglob("*.svg")), *sorted(ICON_DIR.rglob("*.svg"))[::ICON_EVERY]]
    return [(p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8", errors="replace"), "#ff0000") for p in paths]


def frame_cases() -> list[tuple[str, str]]:
    ns = "https://github.com/MoritzHauer/cnc-gcodile"
    head = f'<svg {NS} xmlns:gcodile="{ns}" width="120mm" height="70mm" viewBox="0 0 120 70"'
    return [
        ("origin-and-size", f'{head} gcodile:origin="-10 12.5" gcodile:size="120 70"/>'),
        ("origin-only", f'{head} gcodile:origin="3 4"/>'),
        ("data-attribute", f'<svg {NS} width="10mm" height="10mm" viewBox="0 0 10 10" data-gcodile-origin="1 2"/>'),
        ("none", f'<svg {NS} width="10mm" height="10mm" viewBox="0 0 10 10"/>'),
        ("inkscape-namespace-is-not-the-drawings",
         f'<svg {NS} xmlns:gcodile="{ns}/inkscape" width="10mm" height="10mm" viewBox="0 0 10 10" gcodile:origin="1 2"/>'),
    ]


def _subpath(s: Any) -> dict[str, Any]:
    return {"points": [[float(x), float(y)] for x, y in s.points], "closed": bool(s.closed), "where": s.where}


def _expected(f: Any) -> dict[str, Any]:
    return {
        "width": float(f.width), "height": float(f.height),
        "cuts": [_subpath(s) for s in f.cuts],
        "fills": [{"subpaths": [_subpath(s) for s in subs], "color": color} for subs, color in f.fills],
        "lines": [{"path": _subpath(s), "width": float(w), "color": color} for s, w, color in f.lines],
        "problems": list(f.problems), "warnings": list(f.warnings), "notes": list(f.notes),
        "white": int(f.white),
        "knockouts": [{"fills_before": int(n), "subpaths": [_subpath(s) for s in subs]} for n, subs in f.knockouts],
        "texts": [{"size": float(a), "x": float(b), "y": float(c)} for a, b, c in f.texts],
        "cut_color": f.cut_color,
    }


def _load_recorder() -> Any:
    spec = importlib.util.spec_from_file_location("record_goldens", ROOT / "scripts" / "record_goldens.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["record_goldens"] = module
    spec.loader.exec_module(module)
    return module


def record() -> dict[str, Any]:
    rec = _load_recorder()
    rec.isolate_settings()
    from gcodile import drawing
    from gcodile.formats.svg import read_svg

    svg = []
    for name, text, cut in [*collect_files(), *synthetic()]:
        svg.append({"name": name, "text": text, "cut_color": cut, "expected": _expected(read_svg(text, cut))})
    frames = []
    for name, text in frame_cases():
        (ox, oy), _notes = drawing.origin(text, FALLBACK)
        frames.append({"name": name, "text": text, "fallback": list(FALLBACK[:2]), "origin": [ox, oy]})
    return {
        "format": "gcodile-formats-fixture",
        "version": 1,
        "recorded_by": "scripts/record_formats_fixtures.py",
        "environment": rec._environment_info(),
        "svg": svg,
        "frame": frames,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare with the committed fixture, write nothing")
    args = parser.parse_args()
    text = json.dumps(record(), separators=(",", ":"), ensure_ascii=False) + "\n"
    if args.verify:
        if not FIXTURE.exists() or FIXTURE.read_text(encoding="utf-8") != text:
            print(f"{FIXTURE.relative_to(ROOT)} differs from a fresh recording", file=sys.stderr)
            return 1
        print("fixture up to date")
        return 0
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(text, encoding="utf-8")
    print(f"wrote {FIXTURE.relative_to(ROOT)} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
