"""Phase 2 exit gate (roadmap.md): a refusal, a cancel and a killed engine each leave no router file or setup sheet of
that job name, through the real `gcodile engine call` process (protocol-v3.md "Output on refusal, cancel and crash").

tests/test_engine_job.py proves the same rules on the handlers in-process (a crash as an exception); here the host's
view: exit codes 1 and 4, stdin closed mid-run, SIGKILL while files are staged, then `job.clear` or the next run.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import gcodile.engine.job as ej

ROOT = Path(__file__).resolve().parents[1]


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# a job with a flat file and a V-bit file, about 2 s to build: long enough to stop it between its steps
CARVED = {"format": "gcodile-job", "version": 2, "units": "mm", "name": "t",
          "stock": {"width": 70, "height": 50, "thickness": 6}, "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
          "options": {"tabs": True, "air_frame": False},
          "operations": [{"kind": "cut_out", "id": "o", "label": "Outline", "open": False, "outer": rect(8, 8, 62, 42),
                          "holes": []},
                         {"kind": "pocket", "id": "p", "label": "Pocket", "depth": 2, "open": False,
                          "outer": rect(15, 30, 30, 38), "holes": []},
                         {"kind": "vcarve", "id": "v", "label": "Bar", "depth": 2.0, "bit": "v-60deg-1f",
                          "clear": True, "open": False, "rings": [rect(35, 15, 55, 21)]}]}


@pytest.fixture
def env(tmp_path):
    return {**os.environ, "PYTHONPATH": str(ROOT), "GCODILE_SETTINGS": str(tmp_path / "settings"),
            "GCODILE_ENGINE_LOG_DIR": str(tmp_path / "logs"), "MPLCONFIGDIR": str(tmp_path / "mpl")}


def start(env, method: str, params: dict, out: Path, tmp: Path, stdin=subprocess.PIPE) -> subprocess.Popen:
    """`gcodile engine call <method> --params f --out out` with stdin a pipe the test holds, as a host runs it
    (closing it cancels)."""
    f = tmp / f"{method}.json"
    f.write_text(json.dumps(params))
    return subprocess.Popen([sys.executable, "-m", "gcodile", "engine", "call", method, "--params", str(f),
                             "--out", str(out)], stdin=stdin, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)


def run(env, method: str, params: dict, out: Path, tmp: Path) -> tuple[int, dict]:
    p = start(env, method, params, out, tmp, stdin=subprocess.DEVNULL)   # not a pipe: never cancels
    stdout, stderr = p.communicate(timeout=120)
    lines = stdout.splitlines()
    assert len(lines) == 1, stdout + stderr
    return p.returncode, json.loads(lines[0])


def wait_for(p: subprocess.Popen, step: str) -> list[str]:
    """Read progress lines until one whose step starts with `step`; the steps seen."""
    assert p.stderr is not None
    seen = []
    for line in p.stderr:
        if line.startswith("gcodile-progress "):
            seen.append(json.loads(line.removeprefix("gcodile-progress "))["step"])
            if seen[-1].startswith(step):
                return seen
    raise AssertionError(f"the engine ended before '{step}': {seen}")


def runnable(out: Path, name: str = "t") -> list[str]:
    """What could be run by mistake: the job's router files and the setup sheet, in out_dir itself."""
    return sorted(p.name for p in out.iterdir() if p.is_file() and (p.name == "SETUP.md" or (
        p.suffix == ".nc" and (p.stem == name or p.stem.startswith(f"{name}_")))))


def stages(out: Path) -> list[Path]:
    return sorted(out.glob(ej.STAGE + "*"))


def earlier_run(out: Path) -> None:
    """What a finished run of the same job left, and a file that is no part of it."""
    out.mkdir(parents=True, exist_ok=True)
    for n in ("t_1_flat-4mm-2f.nc", "t_2_v-60deg-1f.nc", "SETUP.md", "t.result.json", "t_milled.png"):
        (out / n).write_text("an earlier run")
    (out / "other.nc").write_text("G0 Z5\n")


def test_refusal_through_engine_call_leaves_only_its_result(env, tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    bad = json.loads(json.dumps(CARVED))
    bad["operations"][1]["depth"] = 9
    code, res = run(env, "job.package", bad, out, tmp_path)
    assert code == 1 and res["ok"] is False
    assert [f["code"] for f in res["findings"]] == ["job.depth.too_deep"] and res["findings"][0]["shape_id"] == "p"
    assert runnable(out) == [] and not stages(out)
    assert sorted(p.name for p in out.iterdir()) == ["other.nc", "t.result.json"]
    assert json.loads((out / "t.result.json").read_text()) == res


def test_closing_stdin_mid_build_cancels_and_leaves_nothing_of_the_job(env, tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    p = start(env, "job.package", CARVED, out, tmp_path)
    wait_for(p, "Writing file 1")   # building, in its staging folder
    assert p.stdin is not None
    p.stdin.close()
    assert p.stdout is not None and p.wait(timeout=60) == 4
    stdout = p.stdout.read()
    p.stdout.close()
    p.stderr.close()
    assert p.returncode == 4 and json.loads(stdout) == {"error": {"code": -32800, "message": "cancelled"}}
    assert sorted(p.name for p in out.iterdir()) == ["other.nc"]   # not even the earlier run's files or result


def kill_while_staged(env, out: Path, tmp: Path) -> Path:
    """Start job.package and SIGKILL it once its router files are written into the staging folder."""
    p = start(env, "job.package", CARVED, out, tmp)
    wait_for(p, "Checking file 1")   # both router files are written by now, none moved in
    p.send_signal(signal.SIGKILL)
    p.communicate(timeout=60)
    assert p.returncode == -signal.SIGKILL, p.returncode
    [stage] = stages(out)
    assert sorted(f.name for f in stage.glob("*.nc")) == ["t_1_flat-4mm-2f.nc", "t_2_v-60deg-1f.nc"]
    assert runnable(out) == []   # the start cleared the earlier run; nothing staged was moved in
    return stage


def test_killed_engine_leaves_no_router_file_and_job_clear_removes_its_staging_folder(env, tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    stage = kill_while_staged(env, out, tmp_path)
    code, res = run(env, "job.clear", {"name": "t"}, out, tmp_path)   # what the host kit calls after a forced end
    assert code == 0 and res["ok"] and stage.name in res["removed"]
    assert sorted(p.name for p in out.iterdir()) == ["other.nc"]


def test_stale_staging_folder_of_a_killed_engine_is_removed_by_the_next_run(env, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    stage = kill_while_staged(env, out, tmp_path)
    bad = json.loads(json.dumps(CARVED))
    bad["operations"][0]["outer"] = rect(1, 8, 62, 42)   # refused at once: the next run need not build
    code, res = run(env, "job.package", bad, out, tmp_path)
    assert code == 1 and res["findings"][0]["code"] == "job.region.off_stock"
    assert not stage.exists() and sorted(p.name for p in out.iterdir()) == ["t.result.json"]
