"""The host kit (`hostkit/gcodile_host.py`) drives the Rust engine (`gcodile-engine`) for one job end to end.

The kit starts `<program> engine call ...` and `<program> engine serve`; `gcodile-engine` takes that spelling too, so
`Engine([<binary>])` is all it needs. Skips when the binary is not built (`cargo build -p gcodile-engine` in `native/`,
or `$GCODILE_ENGINE`). The Python engine's version of these tests is `tests/test_hostkit.py`.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "hostkit" / "gcodile_host.py"

_spec = importlib.util.spec_from_file_location("gcodile_host_rust", KIT)
assert _spec is not None and _spec.loader is not None
gh = importlib.util.module_from_spec(_spec)
sys.modules["gcodile_host_rust"] = gh
_spec.loader.exec_module(gh)


def _binary() -> str | None:
    env = os.environ.get("GCODILE_ENGINE")
    if env:
        return env if Path(env).is_file() else None
    for kind in ("release", "debug"):
        p = ROOT / "native" / "target" / kind / "gcodile-engine"
        if p.is_file():
            return str(p)
    return None


BIN = _binary()
pytestmark = pytest.mark.skipif(BIN is None, reason="gcodile-engine is not built (cargo build -p gcodile-engine)")


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def job(name="hk"):
    return {"format": "gcodile-job", "version": 3, "units": "mm", "name": name,
            "stock": {"width": 70, "height": 50, "thickness": 6}, "cutter": "flat-4mm-2f",
            "machine": "shapeoko-3-xxl", "options": {"tabs": True, "air_frame": False},
            "operations": [{"kind": "cut_out", "id": "Outline", "label": "Outline",
                            "segments": [[{"to": p} for p in [*rect(8, 8, 62, 42), [8, 8]]]]},
                           {"kind": "pocket", "id": "Frame", "label": "Frame", "depth": 2,
                            "segments": [[{"to": p} for p in [*rect(15, 15, 55, 32), [15, 15]]]]}]}


@pytest.fixture
def engine(tmp_path):
    env = {**os.environ, "GCODILE_DATA": str(ROOT / "gcodile" / "data"), "GCODILE_ENGINE_TEST_METHODS": "1",
           "GCODILE_ENGINE_LOG_DIR": str(tmp_path / "logs")}
    return gh.Engine([BIN], env=env, cwd=str(ROOT), grace=10)


def stage_or_job_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.suffix == ".nc" or p.name == "SETUP.md"
                  or p.name.startswith(".gcodile-stage-"))


def test_hello_negotiates_protocol_3_and_lists_only_what_the_rust_engine_has(engine):
    info = engine.hello({"name": "test", "version": "0"})
    assert info["protocols"] == [3] and engine.info is info
    assert gh.supports(info, "job", 3) and not gh.supports(info, "pair", 1) and not gh.supports(info, "settings", 1)
    assert "drill" not in info["capabilities"]["ops"] and "vcarve" in info["capabilities"]["ops"]
    with pytest.raises(gh.Incompatible, match="Update gcodile or this add-on"):
        engine.hello(protocols=[99])


def test_one_job_end_to_end_one_shot(engine, tmp_path):
    out = tmp_path / "out"
    steps: list[dict] = []
    res = engine.call("job.package", job(), out_dir=str(out), on_progress=steps.append)
    assert res["ok"] is True and steps and all("step" in s for s in steps)
    assert {a["role"] for a in res["artefacts"]} >= {"router", "setup", "preview", "result"}
    for a in res["artefacts"]:
        assert (out / a["name"]).is_file(), a
    assert stage_or_job_files(out) == ["SETUP.md", "hk.nc"]
    assert gh.findings_by_shape(res).get(None) is not None
    # the same job through the host kit's validate and plan
    assert engine.call("job.validate", job())["ok"] is True
    plan = engine.call("job.plan", job())
    assert plan["ok"] is True and plan["minutes"] > 0 and plan["artefacts"][0]["role"] == "router"


def test_a_refused_job_raises_refused_with_findings_on_its_shapes(engine, tmp_path):
    bad = job("refused")
    bad["operations"][0]["segments"] = [[{"to": p} for p in [*rect(1, 8, 62, 42), [1, 8]]]]
    out = tmp_path / "out"
    with pytest.raises(gh.Refused) as e:
        engine.call("job.package", bad, out_dir=str(out))
    assert e.value.findings and e.value.findings[0]["shape_id"] == "Outline"
    assert e.value.findings[0]["code"] == "job.region.off_stock"
    assert stage_or_job_files(out) == []


def test_one_shot_cancel_closes_stdin_and_the_engine_stops_by_itself(engine):
    flag = gh.Cancel()
    with pytest.raises(gh.Cancelled):
        engine.call("test.slow", {"seconds": 60}, cancel=flag, on_progress=lambda step: flag.cancel())


def test_a_cancelled_job_package_leaves_nothing_of_the_job(engine, tmp_path):
    """Cancelled at the first step after the reading; a build that was already past its last check finishes instead."""
    out = tmp_path / "out"
    engine.call("job.package", job(), out_dir=str(out))   # an earlier run's files
    flag = gh.Cancel()

    def tell(step):
        if step.get("step") != "Reading the drawing":
            flag.cancel()
    try:
        engine.call("job.package", job(), out_dir=str(out), cancel=flag, on_progress=tell)
    except gh.Cancelled:
        assert stage_or_job_files(out) == []
    else:   # too quick to be stopped: the files of the finished run are the whole run's
        assert stage_or_job_files(out) == ["SETUP.md", "hk.nc"]


def test_an_engine_fault_is_a_fault_with_a_trace_id_and_a_log(engine):
    with pytest.raises(gh.EngineFault) as e:
        engine.call("test.fault")
    assert e.value.trace_id and Path(e.value.log).is_file()


def test_session_hello_progress_cancel_and_close(engine, tmp_path):
    out = tmp_path / "out"
    with engine.session() as s:
        info = s.hello({"name": "test", "version": "0"})
        assert info["protocols"] == [3]
        steps: list[dict] = []
        res = s.call("job.package", job("one"), out_dir=str(out), on_progress=steps.append)
        assert res["ok"] and steps
        slow = s.request("test.slow", {"seconds": 60})
        other = s.request("library.get", {"kind": "cutter", "id": "flat-4mm-2f"})
        assert other.result()["data"]["diameter"] == 4
        slow.cancel()
        with pytest.raises(gh.Cancelled):
            slow.result()
        assert s.call("job.validate", job("two"))["ok"]
    assert stage_or_job_files(out) == ["SETUP.md", "one.nc"]


def test_job_clear_removes_a_jobs_files_through_the_kit(engine, tmp_path):
    out = tmp_path / "out"
    engine.call("job.package", job("keep"), out_dir=str(out))
    cleared = engine.call("job.clear", {"name": "keep"}, out_dir=str(out))
    assert cleared["ok"] and "keep.nc" in cleared["removed"]
    assert stage_or_job_files(out) == []
