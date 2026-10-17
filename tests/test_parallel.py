"""Jobs built side by side give the same files as one after the other."""
import types

import pytest
from shapely.geometry import box

from gcodile import Job, Stock, parallel
from gcodile.ops import Pocket, Profile, Tabs

CUTS = dict(stepdown=2.5, feed=800, plunge=300)


def jobs(n=3):
    out = []
    for k in range(n):
        part = box(10, 10, 50 + 10 * k, 40)
        out.append(Job(f"j{k}", "shapeoko-3-xxl", Stock(80 + 10 * k, 60, 6),
                       operations=[Pocket(box(20, 20, 35, 30), "flat-4mm-2f", 2, **CUTS),
                                   Profile(part, "flat-4mm-2f", 6.8, "outside", tabs=Tabs(2, 6, 1.5), **CUTS)]))
    return out


def test_side_by_side_is_the_same_as_one_after_the_other(tmp_path, monkeypatch):
    tasks = lambda root: [(j, root / j.name, False) for j in jobs()]
    monkeypatch.setenv("GCODILE_WORKERS", "1")
    one = parallel.build_jobs(tasks(tmp_path / "one"))
    monkeypatch.setenv("GCODILE_WORKERS", "3")
    many = parallel.build_jobs(tasks(tmp_path / "many"))
    assert [b.job.name for b in many] == ["j0", "j1", "j2"]  # in order
    for a, b in zip(one, many):
        assert [o.nc.read_bytes() for o in a.outputs] == [o.nc.read_bytes() for o in b.outputs]
        assert [str(f) for o in a.outputs for f in o.findings] == [str(f) for o in b.outputs for f in o.findings]
        assert a.milled.missed_area == b.milled.missed_area


def test_errors_come_back_in_place_or_are_raised(tmp_path, monkeypatch):
    monkeypatch.setenv("GCODILE_WORKERS", "2")
    bad = jobs(2)
    bad[1].operations[0].tool = "flat-99mm"
    out = parallel.build_jobs([(j, tmp_path / j.name, False) for j in bad], catch=(KeyError,))
    assert out[0].outputs and isinstance(out[1], KeyError) and "flat-99mm" in str(out[1])
    with pytest.raises(KeyError, match="flat-99mm"):
        parallel.build_jobs([(j, tmp_path / j.name, False) for j in bad])


def test_a_script_without_main_guard_builds_in_its_own_process(tmp_path, monkeypatch):
    script = tmp_path / "s.py"
    script.write_text("from gcodile import build\nbuild(...)\n")
    monkeypatch.setitem(__import__("sys").modules, "__main__", types.SimpleNamespace(__file__=str(script), __spec__=None))
    assert not parallel._main_is_safe()
    script.write_text("if __name__ == '__main__':\n    pass\n")
    assert parallel._main_is_safe()
    monkeypatch.setenv("GCODILE_WORKERS", "4")
    script.write_text("x = 1\n")
    assert parallel.start([(j, tmp_path / j.name, False) for j in jobs(2)]).futures is None  # here, one by one
