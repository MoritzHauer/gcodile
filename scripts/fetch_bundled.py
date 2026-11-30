"""Fetch the bundled icon sets and fonts into the package data, gcodile/data/tools/icons/ and .../fonts/
(run once by hand; the app stays offline).

    python3 scripts/fetch_bundled.py

Everything comes from a pinned commit, so a rerun gives the same files. Each set keeps its licence file, and
gcodile/data/tools/icons/index.json records author, licence and source of every icon (the CC BY credits in SETUP.md
come from it).
Icons are normalised: one black fill, 40 mm across, the game-icons black background square removed.
"""
from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "gcodile" / "data" / "tools"
SIZE = 40  # mm, the larger side of an icon at scale 1

GAME_ICONS = "https://raw.githubusercontent.com/game-icons/icons/82d948812bfe3f269ef8f731dcdb07b08160edc4"
PHOSPHOR = "https://raw.githubusercontent.com/phosphor-icons/core/2b75f3ad12b420c9504ef05df8d2564a28f8500e"
GOOGLE_FONTS = "https://raw.githubusercontent.com/google/fonts/45e3d5269e4a17d823f6d84470bc084dc5ae46f6"
HERSHEY = "https://raw.githubusercontent.com/kamalmostafa/hershey-fonts/1356bf2f83d380fcef68c887e88675eb9d445d86"

SETS = {
    "game-icons": {
        "title": "game-icons.net", "licence": "CC BY 3.0", "url": "https://game-icons.net",
        "licence_url": "https://creativecommons.org/licenses/by/3.0/", "licence_file": f"{GAME_ICONS}/license.txt",
        "attribution": "Icons from game-icons.net by {authors}, CC BY 3.0 (https://creativecommons.org/licenses/by/3.0/)",
        "icons": ["lorc/anchor", "delapouite/sailboat", "lorc/owl", "lorc/cat", "delapouite/rabbit", "lorc/bee",
                  "lorc/butterfly", "lorc/pine-tree", "delapouite/oak-leaf", "lorc/maple-leaf", "lorc/rose",
                  "lorc/sun", "lorc/moon", "lorc/crown", "lorc/key", "delapouite/house", "delapouite/castle",
                  "lorc/rocket", "lorc/gears", "lorc/mushroom", "delapouite/carrot", "delapouite/coffee-cup",
                  "lorc/paw-print", "lorc/guitar"],
    },
    "phosphor": {
        "title": "Phosphor Icons (fill)", "licence": "MIT", "url": "https://phosphoricons.com",
        "licence_url": "https://opensource.org/licenses/MIT", "licence_file": f"{PHOSPHOR}/LICENSE",
        "attribution": "",  # MIT: the licence text ships with the files, no credit on the plate needed
        "icons": ["anchor", "sailboat", "fish", "bird", "cat", "dog", "rabbit", "horse", "butterfly", "tree",
                  "flower", "sun", "moon", "cloud", "lightning", "star", "heart", "crown", "key", "house", "rocket",
                  "hammer", "wrench", "skull", "carrot", "bicycle", "car", "train", "paw-print", "snowflake",
                  "note", "guitar"],
    },
}
FONTS = {  # file -> source; licence files next to them
    "AllertaStencil-Regular.ttf": f"{GOOGLE_FONTS}/ofl/allertastencil/AllertaStencil-Regular.ttf",
    "OFL-AllertaStencil.txt": f"{GOOGLE_FONTS}/ofl/allertastencil/OFL.txt",
    "futural.jhf": f"{HERSHEY}/hershey-fonts/futural.jhf",
    "HERSHEY-NOTICE.txt": f"{HERSHEY}/hershey-fonts/hershey.txt",
}


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def normalise(svg: str, note: str) -> str:
    """One black fill, SIZE mm across, a note on where it comes from."""
    svg = svg.replace('<path d="M0 0h512v512H0z"/>', "")      # game-icons: the black background square
    svg = re.sub(r'fill="(#fff|#ffffff|currentColor)"', 'fill="#000000"', svg)
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', svg).group(1).split()]
    k = SIZE / max(vb[2], vb[3])
    svg = svg.replace("<svg ", f'<svg width="{vb[2] * k:g}mm" height="{vb[3] * k:g}mm" ', 1)
    return svg.replace(">", f">\n<!-- {note} -->\n", 1) + "\n"


def main() -> None:
    index = {"sets": {}, "icons": {}}
    for name, s in SETS.items():
        folder = HERE / "icons" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "LICENSE.txt").write_bytes(get(s["licence_file"]))
        index["sets"][name] = {k: v for k, v in s.items() if k not in ("icons", "licence_file")}
        for icon in s["icons"]:
            if name == "game-icons":
                author, base = icon.split("/")
                url, author = f"{GAME_ICONS}/{icon}.svg", author.capitalize()
            else:
                base, author, url = icon, "Phosphor Icons", f"{PHOSPHOR}/assets/fill/{icon}-fill.svg"
            note = f"{s['title']}: {icon}, by {author}, {s['licence']}"
            (folder / f"{base}.svg").write_text(normalise(get(url).decode(), note), encoding="ascii")
            index["icons"][f"{name}/{base}"] = {"author": author, "source": url}
    (HERE / "icons" / "index.json").write_text(json.dumps(index, indent=1) + "\n", encoding="ascii")
    fonts = HERE / "fonts"
    fonts.mkdir(exist_ok=True)
    for file, url in FONTS.items():
        (fonts / file).write_bytes(get(url))


if __name__ == "__main__":
    main()
