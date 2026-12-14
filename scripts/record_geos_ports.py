"""Record shapely's (GEOS 3.14.1's) results for the GEOS ports in `gcodile-geom` (`native/crates/gcodile-geom/src/geos/`):
`native/crates/gcodile-geom/tests/fixtures/geos_ports.json.gz`, which `tests/geos_ports.rs` holds them to vertex for vertex.

Usage:
    .venv/bin/python scripts/record_geos_ports.py           # rewrite the fixture
    .venv/bin/python scripts/record_geos_ports.py --verify  # fail if the fixture differs from a fresh recording

The inputs are every polygon of the golden corpus (`tests/golden/*/input.json`) and of the V-carve parity fixture
(`native/crates/gcodile-vcarve/tests/fixtures/carve.json`: the specs' regions, the V-engravings' regions, the
simplified outlines and the cap regions), plus a seeded random corpus: noisy blobs with and without holes, holes close
to the shell and to each other, combs, grid-aligned outlines with exact distance ties, and slivers. `SEARCHED`
adds inputs, each at one tolerance, that reach the simplifier's rarer branches. Each polygon is
stored once (`polygons`) in `gcodile-model`'s form (rings closed implicitly) and named by its index.

For each polygon it records `shapely.simplify(p, tol, preserve_topology=True)` at the tolerances of `TOLERANCES`
(`tps`; `null` when the result is not a polygon), with what `vcarve.simplify_outline` asks about the two (`checks`,
see `_checks`); whether it is valid (`valid`); its `representative_point` (`interior`, and `interior_pairs` for
each two neighbours as one multipolygon); its `maximum_inscribed_circle` at `MIC_TOLERANCES` (`mic`); and `covers`
both ways between some polygons with holes and variants of them (`covers`, see `_cover_pairs`). Hand-made cases
fail and pass each of `IsValidOp`'s checks.

The JSON is stored with deterministic gzip, as the goldens are (`mtime=0`, no file name, level 9). `--verify`
compares the JSON's bytes, so it assumes the GEOS version under `environment`.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import shapely
import shapely.affinity
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "native" / "crates" / "gcodile-geom" / "tests" / "fixtures" / "geos_ports.json.gz"
GZIP_LEVEL = 9
GOLDEN_DIR = ROOT / "tests" / "golden"
CARVE = ROOT / "native" / "crates" / "gcodile-vcarve" / "tests" / "fixtures" / "carve.json"
GEOS = "3.14.1"
SEED = 20261209
# Inputs that reach the simplifier's rarer branches, each at the one tolerance it needs: a flattening that crosses
# an already flattened segment (`out`), the ring endpoint's jump check (`pair`) and its input check (`ein`). Found by
# a seeded search over random jagged polygons with holes (most of them invalid, which GEOS simplifies all the same)
# for inputs whose result changes when that check is left out.
SEARCHED: list[tuple[str, float, list[list[float]], list[list[list[float]]]]] = [
    ("search-ein-0", 1.0,
     [
         [4.338, 0.1342], [6.2607, 2.7646], [4.1485, 3.4574], [4.5854, 4.3569], [2.2444, 2.5782], [1.899, 3.0854],
         [2.0997, 6.9272], [0.4137, 3.6546], [0.1107, 4.0738], [0.177, 6.5716], [-0.1369, 5.7631], [-4.7483, 5.4126],
         [-2.4835, 1.6929], [-5.838, 3.4984], [-4.8373, 2.3578], [-4.5182, 1.2775], [-5.9838, 0.7093], [-6.1503,
         0.3501], [-6.887, -1.6135], [-2.7077, -1.0188], [-2.4849, -1.011], [-2.6768, -2.0693], [-4.0193, -3.8186],
         [-4.474, -5.1202], [-1.008, -5.0075], [4.8227, -2.4452], [2.4613, -1.2107]
     ],
     [
         [
             [-0.0456, -0.827], [-0.4124, -0.8891], [-0.2452, -1.3253], [-0.3414, -1.3993], [-0.3865, -1.8457],
             [0.2024, -1.8214]
         ],
         [
             [3.544, 2.5961], [3.0629, 3.2507], [3.0745, 3.5689], [1.5783, 2.4879], [1.4922, 1.9862], [3.1557, 1.9633]
         ],
     ]),
    ("search-ein-1", 2.0,
     [
         [6.7986, 1.1011], [6.0205, 2.8238], [2.7732, 3.7815], [-0.3349, 5.2035], [-1.8144, 5.7168], [-2.2912,
         6.3511], [-3.2273, 1.4501], [-2.6983, 0.1409], [-6.5629, 0.1335], [-3.4528, -1.6969], [-1.8639, -2.9992],
         [-0.0618, -7.1374], [0.0703, -4.3597], [0.2723, -4.4354], [1.9537, -1.7013], [5.7519, -1.5389]
     ],
     [
         [
             [-1.2342, -1.0343], [-1.4837, -1.4073], [-1.6878, -2.115], [-1.4732, -3.3906]
         ],
         [
             [-1.9407, 0.9697], [-3.2574, 1.1262], [-3.8506, 1.1379], [-3.7014, 0.469], [-3.3056, 0.3524], [-3.9674,
             0.046], [-3.2939, -0.0618], [-2.7255, -0.3435], [-1.9282, -0.277], [-2.1476, 0.0222], [-2.03, -0.0287]
         ],
         [
             [0.7345, 0.3744], [0.3383, 0.1612], [0.2043, 0.3018], [0.2208, 0.4702], [-1.2337, 1.3823], [-0.9981,
             0.0939], [-1.3748, -0.9878], [-1.1666, -1.3581], [-1.2194, -1.4416], [-0.1255, -1.2168], [0.5528,
             -1.1091]
         ],
     ]),
    ("search-ein-2", 0.5,
     [
         [4.0267, 0.9828], [-1.5473, 3.8783], [-2.0862, -1.7786], [-1.7637, -2.7542], [1.4559, -4.094], [4.8465,
         -0.6289], [4.933, -0.5284]
     ],
     [
         [
             [-2.1574, 1.7444], [-2.5398, 1.7316], [-3.4378, 0.9157], [-3.0324, 0.9062], [-2.1712, 0.6948], [-1.9748,
             0.8671]
         ],
         [
             [1.0737, 2.2883], [0.92, 2.3649], [-0.2132, 3.1542], [-0.8317, 1.9787], [-1.2594, 1.0402], [-1.0117,
             0.5555], [-0.4921, 0.4804], [-0.2489, 0.4061], [0.1575, 0.5533], [0.1874, 0.7118], [0.3848, 1.1395],
             [0.4908, 1.4751]
         ],
         [
             [1.1506, 0.5409], [1.086, 0.9225], [0.4494, 1.5206], [0.0639, 0.972], [0.1935, 1.502]
         ],
     ]),
    ("search-out-0", 0.5,
     [
         [6.6984, 0.9859], [3.6277, 1.2979], [3.3555, 1.5752], [3.702, 2.0395], [5.0387, 3.2776], [0.665, 3.5688],
         [0.8129, 4.642], [0.0438, 4.6455], [-0.4712, 6.4175], [-1.6351, 6.2568], [-2.2139, 4.0865], [-1.3946,
         2.4386], [-1.981, 1.7001], [-3.0919, 1.8328], [-4.3281, 0.8303], [-3.1079, 0.2525], [-2.2923, -1.2242],
         [-4.5141, -2.8481], [-4.2625, -3.4031], [-3.4829, -4.8201], [-3.1667, -5.9123], [-1.0169, -3.3993], [-0.1545,
         -4.0465], [0.714, -2.6483], [2.3621, -6.3295], [2.275, -5.5083], [1.4864, -2.6674], [3.6477, -5.6241],
         [3.6507, -4.7248], [3.8562, -3.0654], [5.2991, -3.6509], [3.3564, -1.9502], [7.4147, -0.066]
     ],
     [
         [
             [1.6977, 1.9423], [1.5993, 2.0118], [1.4945, 2.1047], [0.9425, 1.9818], [0.6789, 1.5688], [1.0616,
             1.6724], [0.8395, 1.379], [1.028, 1.2917], [1.2573, 1.4718], [1.4999, 1.8191]
         ],
         [
             [-0.7129, 3.601], [-0.5766, 4.3549], [-2.5191, 4.1978], [-3.0556, 2.6173], [-2.9036, 2.4091], [-2.6396,
             2.3776], [-2.138, 2.5375], [-0.7697, 2.3888], [-0.7957, 3.1184]
         ],
         [
             [1.2408, 0.6913], [0.4567, 1.6054], [-0.0534, 0.6417], [-0.2195, 0.5884], [-0.3851, 0.5693], [-0.4499,
             0.4104], [-1.4024, 0.6684], [-0.52, -0.8721], [0.6368, -0.7898], [0.9973, -0.309], [0.9641, -0.2742]
         ],
     ]),
    ("search-out-1", 2.0,
     [
         [4.2213, 0.0218], [5.7274, 2.3231], [0.251, 4.1654], [0.2042, 3.8546], [0.0194, 3.2535], [-0.053, 4.4066],
         [-2.7962, 4.5611], [-2.0556, 1.9762], [-6.3688, 2.9135], [-5.6735, 1.0693], [-2.7719, 0.1526], [-5.4329,
         -2.6863], [-4.2196, -4.4044], [-1.855, -2.0662], [-0.7755, -2.6662], [-0.2248, -3.6652], [0.5105, -2.8482],
         [0.9708, -4.9077], [2.9142, -3.4175], [4.766, -4.2366], [3.2998, -2.4572], [6.5265, -2.1467], [7.0128,
         -1.3034]
     ],
     [
         [
             [0.8753, 0.3237], [0.1877, 0.0106], [0.1118, 0.4803], [-0.1111, 0.8713], [-0.1049, 0.7716], [-0.239,
             0.0576], [-0.642, 0.2565], [-0.3382, -1.4204], [0.4105, -1.0541], [0.6751, -1.1299], [0.5796, -0.9242],
             [1.2152, -1.1754], [1.4076, -0.7157]
         ],
         [
             [-1.736, -0.0426], [-1.881, 0.1052], [-2.403, 0.3584], [-2.7417, -0.0616], [-2.8838, -0.1084], [-2.8839,
             -0.1883], [-3.383, -0.0921], [-2.3704, -1.0357], [-1.3863, -0.6094]
         ],
     ]),
    ("search-out-2", 2.0,
     [
         [6.7933, 0.735], [6.2442, 1.2252], [2.8963, 0.6309], [1.9167, 1.7213], [4.7616, 5.3415], [2.2571, 2.7383],
         [0.8071, 3.6208], [0.2205, 3.1745], [-1.2829, 3.3477], [-2.9272, 4.562], [-3.2125, 4.2615], [-3.079, 1.5223],
         [-2.7476, 0.5629], [-2.8242, -0.2751], [-3.0445, -1.0187], [-3.8788, -2.4634], [-2.0041, -1.5394], [-3.136,
         -3.6659], [-4.1817, -6.1248], [-2.0361, -3.3329], [0.1518, -5.6129], [2.7802, -4.4189], [2.3506, -3.7036],
         [7.0845, -2.2909], [4.6073, -0.507], [6.5577, -0.4684], [4.2578, -0.2683]
     ],
     [
         [
             [2.1294, 1.0248], [2.0844, 1.2465], [1.9046, 1.5901], [0.9068, 1.4904], [0.5829, 1.2244], [0.5995,
             1.1766], [-0.1624, 0.6525], [-0.1871, 0.6253], [0.3119, 0.6635], [1.0724, -0.2695], [1.51, 0.2717],
             [1.4195, 0.694], [1.7775, 0.7392]
         ],
         [
             [1.767, 0.2366], [1.4604, 0.9673], [0.7816, 1.0782], [0.2826, -0.5732], [0.6524, -1.3258], [1.3653,
             -1.1299], [0.9505, -0.2531], [1.8797, -0.8582], [1.9054, -0.3513]
         ],
     ]),
    ("search-pair-0", 1.0,
     [
         [2.6285, 0.0973], [6.86, 1.57], [3.6064, 0.8415], [5.0042, 1.49], [7.0279, 2.1377], [4.8263, 2.0473],
         [3.5001, 4.9429], [2.3707, 3.5156], [2.6976, 4.9154], [0.1695, 5.5739], [-0.0546, 3.9372], [-0.1223, 2.712],
         [-6.7776, 2.4065], [-6.2105, 1.9447], [-3.2685, 0.9766], [-2.9098, 0.4927], [-6.1194, -2.8686], [-2.2232,
         -1.5382], [-1.9956, -1.8461], [-3.4118, -3.6879], [-3.8468, -4.3046], [2.6954, -5.9536], [4.3398, -1.4516],
         [3.5709, -0.8013], [6.2974, -0.8015]
     ],
     [
         [
             [-1.676, -0.3854], [-2.4353, -0.6794], [-2.8298, -0.9615], [-3.0523, -1.3588], [-3.4854, -1.2889],
             [-3.0918, -1.9707], [-2.9355, -2.3077], [-2.9002, -2.3524], [-2.5234, -2.6662], [-2.0955, -2.6404],
             [-1.9815, -2.9239], [-1.1301, -2.8358], [-1.5094, -2.1804]
         ],
         [
             [2.3507, 2.881], [1.0364, 3.14], [1.045, 2.1757], [2.2801, 1.4087]
         ],
         [
             [2.6029, 0.2072], [2.5611, 0.4157], [2.4417, 0.2075], [2.1956, 0.0862], [2.0588, 0.106], [2.2238,
             0.0025], [2.0695, -0.077], [2.2267, -0.3038], [2.4186, -0.147], [2.7498, -0.306], [2.7025, -0.0822]
         ],
     ]),
    ("search-pair-1", 2.0,
     [
         [3.1349, 0.6523], [5.1681, 1.4613], [5.8792, 2.7607], [4.7846, 2.8896], [2.5339, 2.0201], [4.8481, 4.3098],
         [2.6745, 2.7345], [3.0915, 3.7455], [1.9505, 3.2667], [1.6874, 3.412], [0.8311, 3.3249], [0.7696, 3.3789],
         [-0.0748, 7.0769], [-4.1458, 4.9143], [-3.1331, 2.1393], [-3.7056, 2.4385], [-2.8144, 1.8266], [-3.7736,
         -0.2563], [-3.3098, -0.3876], [-3.6916, -3.8934], [-1.2193, -6.9655], [4.4722, -2.596]
     ],
     [
         [
             [-1.1049, 0.055], [-1.2855, 0.1403], [-1.6664, -0.0985], [-1.8451, -0.3052], [-2.2748, -0.2532],
             [-1.8621, -0.6824], [-1.7671, -1.2973], [-1.3108, -1.1092], [-1.1146, -0.7495], [-1.2447, -0.5478]
         ],
         [
             [3.9309, -0.2567], [3.889, -0.1596], [3.6655, 0.2227], [3.2465, -0.0013], [2.8951, -0.4098], [2.9753,
             -0.9448], [3.3213, -1.009], [3.5217, -0.7989], [3.531, -0.7665], [3.6467, -0.9056], [3.7342, -1.0],
             [3.8219, -0.9986]
         ],
         [
             [-1.2631, 1.1426], [-1.3578, 1.2599], [-1.3418, 2.1218], [-2.0574, 1.5076], [-2.458, 1.6894], [-2.5707,
             0.925], [-2.1995, 0.9337], [-2.0735, 0.3965], [-0.9815, 0.5456]
         ],
     ]),
    ("search-pair-2", 2.0,
     [
         [2.4651, 0.7829], [4.178, 2.5053], [3.8898, 3.124], [2.1294, 4.9454], [-0.8746, 4.7839], [-1.0367, 2.8354],
         [-4.0714, 5.288], [-7.2134, 1.9836], [-6.2224, -1.3405], [-5.1512, -1.586], [-2.6903, -2.3813], [-3.0544,
         -3.7263], [-1.7921, -3.0511], [1.4199, -4.2765], [4.0685, -1.2024]
     ],
     [
         [
             [-0.2536, 3.8615], [-0.4897, 4.162], [-0.9647, 3.8721], [-1.1099, 3.8636], [-1.3002, 3.4358], [-0.9523,
             3.0764], [-0.822, 3.2634]
         ],
         [
             [3.3878, -0.2051], [3.3697, 0.704], [2.4743, 0.4642], [2.3034, 0.8946], [2.1703, 0.5637], [1.4859,
             0.3692], [0.8265, -0.0195], [2.5998, -1.7043], [2.448, -0.9766], [2.8141, -0.7438], [3.488, -0.7377]
         ],
     ]),
]
# mm: vcarve.OUTLINE / 2 (what simplify_outline uses), and coarser ones that remove more
TOLERANCES = (0.01, 0.05, 0.3, 1.5)
# `maximum_inscribed_circle` tolerances: `vcarve.SPECK`, and shapely's default
MIC_TOLERANCES = (0.005, None)


def _poly_dict(p: Polygon) -> dict[str, Any]:
    def ring(coords: Any) -> dict[str, Any]:
        pts = [[float(x), float(y)] for x, y, *_ in coords]
        if len(pts) > 1 and pts[-1] == pts[0]:
            pts.pop()
        return {"points": pts}
    return {"outer": ring(p.exterior.coords), "holes": [ring(h.coords) for h in p.interiors]}


def _point(p: BaseGeometry) -> list[float] | None:
    return None if p.is_empty else [p.x, p.y]


def _mic(p: Polygon, tol: float | None) -> dict[str, Any] | None:
    """The radius line of `maximum_inscribed_circle` and its length; `None` where GEOS throws."""
    try:
        line = shapely.maximum_inscribed_circle(p, tolerance=tol)
    except shapely.errors.GEOSException:
        return None
    return {"line": [list(c) for c in line.coords], "length": line.length}


def _shapely(d: dict[str, Any]) -> Polygon:
    return Polygon(d["outer"]["points"], [h["points"] for h in d["holes"]])


def _walk(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        if "outer" in node and "holes" in node:
            holes = [{"points": h["points"]} for h in node["holes"]]
            out.append({"outer": {"points": node["outer"]["points"]}, "holes": holes})
            return
        for v in node.values():
            _walk(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk(v, out)


def _blob(rng: np.random.Generator, cx: float, cy: float, r: float, n: int, rough: float) -> list[list[float]]:
    t = np.sort(rng.uniform(0, 2 * math.pi, n))
    rr = r * (1 + rough * rng.uniform(-1, 1, n))
    return [[round(float(cx + a * math.cos(b)), 6), round(float(cy + a * math.sin(b)), 6)] for a, b in zip(rr, t)]


def _random_corpus() -> list[tuple[str, Polygon]]:
    rng = np.random.default_rng(SEED)
    out: list[tuple[str, Polygon]] = []
    for k in range(24):
        n = int(rng.integers(8, 240))
        rough = float(rng.choice([0.002, 0.01, 0.05, 0.2]))
        shell = _blob(rng, 50, 40, float(rng.uniform(3, 30)), n, rough)
        p = Polygon(shell)
        if not p.is_valid:
            p = shapely.make_valid(p)
            p = max(getattr(p, "geoms", [p]), key=lambda g: g.area)
            if not isinstance(p, Polygon):
                continue
        if k % 2:
            p = p.reverse()
        out.append((f"blob-{k}", p))
    for k in range(16):
        r = float(rng.uniform(8, 25))
        shell = _blob(rng, 50, 40, r, int(rng.integers(20, 200)), 0.02)
        holes = []
        for _ in range(int(rng.integers(1, 5))):
            a = rng.uniform(0, 2 * math.pi)
            d = float(rng.uniform(0, 0.7)) * r
            hr = float(rng.uniform(0.05, 0.25)) * r
            holes.append(_blob(rng, 50 + d * math.cos(a), 40 + d * math.sin(a), hr, int(rng.integers(6, 80)), 0.05))
        p = Polygon(shell, holes)
        if not p.is_valid:
            continue
        out.append((f"holes-{k}", p))
    # crowded: jagged holes close to a jagged shell and to each other, at the coarse tolerances
    for k in range(24):
        shell = _blob(rng, 50, 40, 10, int(rng.integers(40, 160)), 0.15)
        holes: list[list[list[float]]] = []
        p = Polygon(shell)
        for _ in range(60):
            if len(holes) >= 8:
                break
            a = rng.uniform(0, 2 * math.pi)
            d = float(rng.uniform(0.3, 0.95)) * 10
            h = _blob(rng, 50 + d * math.cos(a), 40 + d * math.sin(a), float(rng.uniform(0.3, 1.5)),
                      int(rng.integers(5, 40)), 0.4)
            q = Polygon(shell, [*holes, h])
            if q.is_valid:
                holes.append(h)
                p = q
        out.append((f"crowded-{k}", p))
    # a bump of the shell lower than the tolerance with a small hole in it: flattening the bump would jump the hole
    for k, (bump, hole_y) in enumerate(((0.2, 0.1), (0.25, 0.05), (1.0, 0.5))):
        shell = [[0.0, 0.0], [20.0, 0.0], [20.0, 10.0], [12.0, 10.0], [11.0, 10.0 + bump], [9.0, 10.0 + bump],
                 [8.0, 10.0], [0.0, 10.0]]
        y = 10.0 + hole_y
        hole = [[9.8, y - 0.02], [10.2, y - 0.02], [10.2, y + 0.02], [9.8, y + 0.02]]
        out.append((f"jump-{k}", Polygon(shell, [hole])))
        out.append((f"jump-{k}-rot", Polygon(shell[3:] + shell[:3], [hole])))
    # combs: fine teeth along an edge, a hole just inside the teeth (the jump check and the intersection checks)
    for k, (teeth, depth) in enumerate(((40, 0.05), (25, 0.3), (60, 0.02), (12, 1.0))):
        top = [[10 + 30 * i / teeth + (15 / teeth if j else 0), 20 + (depth if j else 0)]
               for i in range(teeth) for j in (0, 1)]
        shell = [[10.0, 10.0], [40.0, 10.0], [40.0, 20.0], *top[::-1], [10.0, 20.0]]
        hole = [[20.0, 19.8], [30.0, 19.8], [30.0, 19.0], [20.0, 19.0]]
        p = Polygon(shell, [hole])
        if p.is_valid:
            out.append((f"comb-{k}", p))
        out.append((f"comb-{k}-solid", Polygon(shell)))
    # grid-aligned outlines: exact ties between the furthest points
    for k in range(6):
        n = 4 + 4 * k
        pts = [[float(i), 0.0] for i in range(n)] + [[float(n), float(i % 2) * 0.01] for i in range(1)]
        pts += [[float(n - i), 5.0 + (0.01 if i % 2 else 0.0)] for i in range(n + 1)]
        out.append((f"grid-{k}", Polygon(pts)))
        out.append((f"grid-{k}-rot", Polygon(pts[k:] + pts[:k])))
    # slivers and near-collapses
    out.append(("sliver", Polygon([[0, 0], [30, 0.01], [30, 0.02], [0, 0.015]])))
    out.append(("needle", Polygon([[0, 0], [10, 0], [10, 1], [5, 1.0005], [5.001, 8], [4.999, 8], [5, 1.0005], [0, 1]])))
    # validity: each of IsValidOp's checks, passed and failed
    sq = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
    out += [
        ("bowtie", Polygon([[0, 0], [10, 10], [10, 0], [0, 10]])),
        ("self-touch", Polygon([[0, 0], [10, 0], [5, 5], [10, 10], [0, 10], [5, 5]])),
        ("spike", Polygon([[0, 0], [10, 0], [10, 5], [15, 5], [10, 5], [10, 10], [0, 10]])),
        ("too-few", Polygon([[0, 0], [10, 0], [0, 0.0]])),
        ("repeats", Polygon([[0, 0], [0, 0], [10, 0], [10, 10], [10, 10], [0, 10]])),
        ("too-few-repeats", Polygon([[0, 0], [0, 0], [10, 0], [10, 0]])),
        ("hole-too-few", Polygon(sq, [[[2, 2], [2, 2], [5, 5], [5, 5]]])),
        ("hole-touch-vertex", Polygon(sq, [[[0, 0], [5, 2], [2, 5]]])),
        ("hole-touch-edge", Polygon(sq, [[[5, 0], [7, 2], [3, 2]]])),
        ("hole-touch-twice", Polygon(sq, [[[0, 0], [10, 0], [5, 5]]])),
        ("hole-along-edge", Polygon(sq, [[[2, 0], [8, 0], [5, 5]]])),
        ("hole-crosses", Polygon(sq, [[[5, -1], [7, 2], [3, 2]]])),
        ("hole-outside", Polygon(sq, [[[20, 20], [22, 20], [21, 22]]])),
        ("hole-is-shell", Polygon(sq, [sq])),
        ("holes-nested", Polygon(sq, [[[1, 1], [9, 1], [9, 9], [1, 9]], [[3, 3], [6, 3], [6, 6], [3, 6]]])),
        ("holes-touch", Polygon(sq, [[[1, 1], [5, 1], [5, 5]], [[5, 5], [9, 5], [9, 9]]])),
        ("holes-touch-twice", Polygon(sq, [[[1, 1], [5, 1], [5, 5], [1, 5]], [[5, 1], [9, 1], [9, 5], [5, 5]]])),
        ("holes-share-edge", Polygon(sq, [[[1, 1], [5, 1], [5, 5], [1, 5]], [[5, 2], [9, 2], [9, 4], [5, 4]]])),
        ("hole-cycle", Polygon(sq, [[[0, 5], [5, 3], [5, 7]], [[5, 3], [10, 5], [5, 7]]])),
        ("hole-chain", Polygon(sq, [[[0, 5], [3, 4], [3, 6]], [[3, 4], [6, 4], [6, 6], [3, 6]]])),
        ("hole-cycle-3", Polygon(sq, [[[2, 2], [5, 2], [3, 4]], [[5, 2], [8, 2], [7, 4]], [[3, 4], [7, 4], [5, 6]]])),
        ("hole-in-dent", Polygon([[0, 0], [10, 0], [10, 10], [6, 10], [5, 4], [4, 10], [0, 10]],
                                 [[[5, 4], [6, 2], [4, 2]]])),
        ("shell-ccw-hole-touch", Polygon(sq[::-1], [[[10, 10], [8, 9], [9, 8]]])),
    ]
    # the scan line of InteriorPointArea on vertices: the heights nearest the middle are one ulp apart
    up = math.nextafter(1.0, 2.0)
    out += [
        ("scan-on-vertex", Polygon([[0, 0], [4, 0], [4, 1], [2, 1], [2, up], [3, 2], [0, 2]])),
        ("scan-on-vertex-v", Polygon([[0, 0], [4, 0], [4, 2], [3, up], [2, 1], [1, 2], [0, 2]])),
        ("scan-on-vertex-ccw", Polygon([[0, 2], [3, 2], [2, up], [2, 1], [4, 1], [4, 0], [0, 0]])),
        ("scan-on-vertex-hole", Polygon([[0, 0], [8, 0], [8, 2], [0, 2]], [[[2, 1], [3, up], [4, 0.5]]])),
    ]
    out += [(f"{name}-rev", p.reverse()) for name, p in out[-4:]]
    # wild: jagged shells with jagged holes, valid or not as they come
    for k in range(30):
        shell = _blob(rng, 0, 0, 5, int(rng.integers(6, 40)), 0.5)
        holes = []
        for _ in range(int(rng.integers(1, 4))):
            a, d = rng.uniform(0, 2 * math.pi), float(rng.uniform(0, 4))
            holes.append(_blob(rng, d * math.cos(a), d * math.sin(a), float(rng.uniform(0.3, 1.5)),
                               int(rng.integers(4, 14)), 0.5))
        out.append((f"wild-{k}", Polygon(shell, holes)))
    # MaximumInscribedCircle: the exact triangles and convex quadrilaterals, quadrilaterals it searches, square
    # symmetry (cells exactly as promising as others), and strokes cut out of shapes as `vcarve._thin` cuts them
    out += [
        ("tri", Polygon([[0, 0], [7, 1], [3, 9]])),
        ("tri-cw", Polygon([[0, 0], [3, 9], [7, 1]])),
        ("quad", Polygon([[0, 0], [8, 1], [9, 6], [1, 5]])),
        ("quad-cw", Polygon([[0, 0], [1, 5], [9, 6], [8, 1]])),
        ("quad-kite", Polygon([[0, 0], [4, -1], [9, 0], [4, 1]])),
        ("quad-trapezoid", Polygon([[0, 0], [10, 0], [7, 3], [3, 3]])),
        ("quad-straight-corner", Polygon([[0, 0], [4, 0], [8, 0], [4, 3]])),
        ("quad-dart", Polygon([[0, 0], [5, 2], [10, 0], [5, 8]])),
        ("square-5", Polygon([[0, 0], [10, 0], [10, 10], [0, 10], [0, 5]])),
        ("disc", Point(0, 0).buffer(5, quad_segs=16)),
        ("annulus", Point(0, 0).buffer(5, quad_segs=16).difference(Point(0, 0).buffer(2, quad_segs=16))),
        # many runs of segments as near as others, side by side: the R-tree's order picks the radius point
        ("ladder", Polygon([[float(x), 0.0] for x in range(61)] + [[float(x), 2.0] for x in range(60, -1, -1)])),
        ("ladder-long", Polygon([[x / 2, 0.0] for x in range(601)] + [[x / 2, 2.0] for x in range(600, -1, -1)])),
        ("ladder-holes", Polygon([[x / 2, 0.0] for x in range(201)] + [[x / 2, 6.0] for x in range(200, -1, -1)],
                                 [[[x + 1.0, 2.0], [x + 2.0, 2.0], [x + 2.0, 4.0], [x + 1.0, 4.0]]
                                  for x in range(0, 96, 3)])),
        # equally good centres all along: the search runs to its iteration limit
        ("strip", Polygon([[0, 0], [1000, 0], [1000, 1], [500, 1], [0, 1]])),
        ("wedge", Polygon([[0, 0], [1000, 0], [1000, 1.3], [500, 1.12], [0, 1]])),
    ]
    blobs = [p for name, p in out if name.startswith(("blob-", "holes-", "comb-")) and p.is_valid]
    for k, p in enumerate(blobs[::3]):
        x0, y0, x1, y1 = p.bounds
        lo = 0.03 * min(x1 - x0, y1 - y0)
        missed = p.difference(p.buffer(-lo, quad_segs=16).buffer(lo, quad_segs=16))
        pieces = sorted(getattr(missed, "geoms", [missed]), key=lambda g: -g.area)
        out += [(f"stroke-{k}-{j}", g) for j, g in enumerate(pieces[:3]) if isinstance(g, Polygon) and not g.is_empty]
    return out


def _checks(p: Polygon, s: Polygon) -> dict[str, Any]:
    """What `simplify_outline` asks about a polygon `p` and its simplification `s`: `s`'s validity, how many of
    `p`'s boundary points `s` contains and how far the furthest of those and of all of them lie from `s`'s
    boundary, whether either covers the other, and for each hole of `p` its distance to each hole of `s` and
    which of `s`'s holes, filled, cover it filled."""
    own = shapely.points(shapely.get_coordinates(p.boundary))
    inside = shapely.contains(s, own)
    dist = shapely.distance(own, s.boundary)
    return {
        "valid": bool(s.is_valid),
        "inside": int(np.sum(inside)),
        "reach": float(np.max(dist[inside])) if inside.any() else None,
        "far": float(np.max(dist)),
        "covers": bool(p.covers(s)),
        "covered": bool(s.covers(p)),
        "holes": [[float(sh.distance(h)) for sh in s.interiors] for h in p.interiors],
        "hole_covers": [[i for i, sh in enumerate(s.interiors) if Polygon(sh).covers(Polygon(h))]
                        for h in p.interiors],
    }


def record() -> dict[str, Any]:
    if shapely.geos_version_string != GEOS:
        raise SystemExit(f"recorded with GEOS {GEOS}, this shapely has {shapely.geos_version_string}")
    found: list[tuple[str, dict[str, Any]]] = []
    for case in sorted(p.name for p in GOLDEN_DIR.iterdir() if p.is_dir()):
        polys: list[dict[str, Any]] = []
        _walk(json.loads((GOLDEN_DIR / case / "input.json").read_text(encoding="utf-8")), polys)
        found += [(f"golden {case} {i}", d) for i, d in enumerate(polys)]
    carve: list[dict[str, Any]] = []
    for c in json.loads(CARVE.read_text(encoding="utf-8"))["cases"]:
        polys = []
        _walk({k: c.get(k) for k in ("op", "region", "simple", "cap")}, polys)
        carve += [{"name": f"carve {c['name']} {i}", "poly": d} for i, d in enumerate(polys)]
    found += [(c["name"], c["poly"]) for c in carve]
    found += [(name, _poly_dict(p)) for name, p in _random_corpus()]

    seen: dict[str, int] = {}
    polygons: list[dict[str, Any]] = []
    for name, d in found:
        key = json.dumps(d, separators=(",", ":"))
        p = _shapely(d)
        if key in seen or p.is_empty or len(d["outer"]["points"]) < 3:
            continue
        seen[key] = len(polygons)
        polygons.append({"name": name, "poly": d})

    extra: dict[int, float] = {}
    for name, tol, shell, holes in SEARCHED:
        extra[len(polygons)] = tol
        polygons.append({"name": name, "poly": {"outer": {"points": shell}, "holes": [{"points": h} for h in holes]}})

    tps = []
    for i, entry in enumerate(polygons):
        p = _shapely(entry["poly"])
        for tol in (extra[i],) if i in extra else TOLERANCES:
            s: BaseGeometry = shapely.simplify(p, tol, preserve_topology=True)
            case: dict[str, Any] = {"poly": i, "tol": tol, "want": _poly_dict(s) if isinstance(s, Polygon) else None}
            if isinstance(s, Polygon) and not s.is_empty:
                case["checks"] = _checks(p, s)
            tps.append(case)
    valid = [bool(_shapely(entry["poly"]).is_valid) for entry in polygons]
    # representative_point of each polygon, and of each two neighbours taken together
    interior = [_point(_shapely(entry["poly"]).representative_point()) for entry in polygons]
    interior_pairs = [_point(MultiPolygon([_shapely(polygons[i]["poly"]), _shapely(polygons[i + 1]["poly"])])
                             .representative_point()) for i in range(len(polygons) - 1)]
    mic = [[_mic(_shapely(entry["poly"]), tol) for tol in MIC_TOLERANCES] for entry in polygons]
    return {"format": 1, "environment": {"geos": GEOS}, "polygons": polygons, "valid": valid, "interior": interior,
            "interior_pairs": interior_pairs, "mic": mic, "tps": tps,
            "covers": _cover_pairs(polygons, valid)}


def _cover_pairs(polygons: list[dict[str, Any]], valid: list[bool]) -> list[dict[str, Any]]:
    """`covers` both ways between valid polygons with holes and their own variants: grown and shrunk a little (the
    1e-9 of `_same_part` and more), holes filled, moved by a hair, rings started elsewhere, moved beside or far
    away, and the first hole filled, as it is and shrunk into it."""
    out = []
    picked = [i for i, e in enumerate(polygons) if valid[i] and e["poly"]["holes"]
              and len(e["poly"]["outer"]["points"]) < 300][::6]
    for i in picked:
        p = _shapely(polygons[i]["poly"])
        variants = [
            p.buffer(1e-9, quad_segs=2), p.buffer(-1e-9, quad_segs=2), p.buffer(0.05, quad_segs=2),
            p.buffer(-0.05, quad_segs=2), Polygon(p.exterior), shapely.affinity.translate(p, 1e-9, 0),
            shapely.affinity.translate(p, 0.0, 0.05), shapely.normalize(p),
            shapely.affinity.translate(p, p.bounds[2] - p.bounds[0], 0), shapely.affinity.translate(p, 0, 1e3),
            Polygon(p.interiors[0]), Polygon(p.interiors[0]).buffer(-0.01, quad_segs=2),
        ]
        for v in variants:
            if isinstance(v, Polygon) and not v.is_empty and v.is_valid:
                out.append({"a": i, "b": _poly_dict(v), "covers": bool(p.covers(v)), "covered": bool(v.covers(p))})
    return out


def _gzip(raw: bytes) -> bytes:
    """Compress `raw` deterministically, as `record_goldens.gzip_bytes` does: mtime=0, no file name, level 9."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=GZIP_LEVEL, mtime=0) as gz:
        gz.write(raw)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare with the committed fixture, write nothing")
    args = parser.parse_args()
    text = json.dumps(record(), separators=(",", ":")) + "\n"
    if args.verify:
        if not FIXTURE.exists() or gzip.decompress(FIXTURE.read_bytes()).decode("utf-8") != text:
            print(f"{FIXTURE.relative_to(ROOT)} differs from a fresh recording", file=sys.stderr)
            return 1
        print("fixture up to date")
        return 0
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    data = _gzip(text.encode("utf-8"))
    FIXTURE.write_bytes(data)
    print(f"wrote {FIXTURE.relative_to(ROOT)} ({len(data)} bytes, {len(text)} uncompressed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
