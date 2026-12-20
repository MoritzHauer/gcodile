"""S7: `milled.analyse` takes the design as plain data, so it can be checked without a Job or a generator."""
import numpy as np
from shapely.geometry import box

from gcodile.milled import Cut, Design, Reach, analyse

RES = 0.5
POCKET = box(5, 5, 15, 15)


def _design() -> Design:
    return Design("plain", (0.0, 0.0, 20.0, 20.0), 6.0, [Cut("pocket", POCKET, 2.0, 2.0, "pocket")],
                  [Reach("pocket", POCKET, 2.0)])


def _heights(pocket_depth: float) -> np.ndarray:
    n = int(20 / RES) + 1
    xs = np.arange(n) * RES
    inside = (xs[None, :] >= 5) & (xs[None, :] <= 15) & (xs[:, None] >= 5) & (xs[:, None] <= 15)
    return np.where(inside, -pocket_depth, 0.0)


def test_a_milled_pocket_matches_its_design(tmp_path):
    m = analyse(_design(), _heights(2.0), (0.0, 20.0, 0.0, 20.0), RES, tmp_path, view3d=False)
    assert [f.missed for f in m.features] == [0.0]
    assert not [f for f in m.findings if f.level == "WARNING"]
    assert (tmp_path / "plain_milled.png").exists()


def test_an_unmilled_pocket_is_reported(tmp_path):
    m = analyse(_design(), _heights(0.0), (0.0, 20.0, 0.0, 20.0), RES, tmp_path, view3d=False)
    assert m.features[0].missed > 0.9 * (10 - 2 * 1.5 * RES) ** 2
    warnings = [f.text for f in m.findings if f.level == "WARNING"]
    assert any("reachable pocket material remains" in w for w in warnings)
    assert any("cannot reach" in w for w in warnings)
