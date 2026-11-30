"""The error model (gcodile/problems.py): input problems are one finding line and a non-zero exit, bugs keep
their traceback."""
import json
import pickle
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from gcodile import package
from gcodile.__main__ import main
from gcodile.config import load_machine
from gcodile.inlay_model import InlayProblem
from gcodile.problems import Finding, InputError, UnknownName, Unsupported
from gcodile.workflow import WorkflowError

ROOT = Path(__file__).resolve().parent.parent

TOO_DEEP = """
from shapely.geometry import box
from gcodile import Job, Stock
from gcodile.vcarve import VCarve

def job():
    return Job(name="too-deep", machine="shapeoko-3-xxl", stock=Stock(60, 40, 12, material="multiplex"),
               operations=[VCarve(box(10, 10, 50, 30), "v-60deg-1f", 3.0, clear_floor=False)])
"""


def _project(tmp_path: Path, source: str) -> Path:
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "job.py").write_text(textwrap.dedent(source), encoding="utf-8")
    return folder


def test_too_deep_is_one_finding_line_and_no_traceback(tmp_path):
    folder = _project(tmp_path, TOO_DEEP)
    p = subprocess.run([sys.executable, "-m", "gcodile", "build", str(folder)], capture_output=True, text=True,
                       cwd=ROOT, timeout=300)
    assert p.returncode != 0
    assert "Traceback" not in p.stderr + p.stdout
    assert "[ERROR] v-60deg-1f cuts 2.58 mm deep at most, not 3 mm" in p.stderr
    assert not list((folder / "out").glob("*.nc")) if (folder / "out").exists() else True


def test_check_input_problems_are_findings(tmp_path, capsys):
    nc = tmp_path / "a.nc"
    nc.write_text("G21 G90\nG0 Z5\n", encoding="ascii")
    args = ["check", str(nc), "--machine", "shapeoko-3-xxl", "--stock", "100x95x6"]
    assert main([*args, "--tool", "flat-99mm"]) == 2
    assert "[ERROR] unknown tool 'flat-99mm'" in capsys.readouterr().err
    assert main([*args[:-1], "100x95", "--tool", "flat-4mm-2f"]) == 2
    assert "[ERROR] --stock WxDxT" in capsys.readouterr().err
    assert main(["check", str(tmp_path / "missing.nc"), *args[2:], "--tool", "flat-4mm-2f"]) == 2
    assert "[ERROR] cannot read" in capsys.readouterr().err


def test_a_bug_keeps_its_traceback(tmp_path, monkeypatch):
    """Only input problems become finding lines: anything else leaves main() as it was raised."""
    import gcodile.__main__ as cli
    folder = _project(tmp_path, TOO_DEEP)

    def broken(*_a, **_k):
        raise ValueError("a bug")
    monkeypatch.setattr(cli, "build_project", broken)
    with pytest.raises(ValueError, match="a bug"):
        main(["build", str(folder)])


def test_errors_stay_what_callers_caught_before():
    with pytest.raises(KeyError, match="known: "):
        load_machine("no-such-machine")
    assert issubclass(UnknownName, KeyError) and issubclass(Unsupported, NotImplementedError)
    for cls in (WorkflowError, InlayProblem, package.JobFileError, UnknownName, Unsupported):
        assert issubclass(cls, InputError) and issubclass(cls, ValueError)
    e = UnknownName("unknown tool 'x'", code="UNKNOWN_TOOL")
    assert str(e) == "unknown tool 'x'"   # not quoted like a plain KeyError
    assert e.finding() == Finding("ERROR", "unknown tool 'x'", "UNKNOWN_TOOL")


@pytest.mark.parametrize("e", [InputError("too deep", code="X"), UnknownName("unknown tool 'x'"),
                               InlayProblem("INLAY_FILE", label="a", at=(1.0, 2.0), why="no")])
def test_input_errors_cross_worker_processes(e):
    back = pickle.loads(pickle.dumps(e))
    assert type(back) is type(e) and str(back) == str(e) and back.code == e.code
    assert back.__dict__ == e.__dict__


def test_package_answers_with_json_for_an_input_problem(tmp_path, capsys, monkeypatch):
    def refuse(*_a, **_k):
        raise InputError("v-60deg-1f cuts 2.58 mm deep at most, not 3 mm")
    job = {"format": package.FORMAT, "version": package.VERSION, "units": "mm"}
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")
    monkeypatch.setattr(package, "package", refuse)
    assert main(["package", str(tmp_path / "job.json"), "--out", str(tmp_path / "out")]) == 1
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["errors"][0]["text"].startswith("v-60deg-1f cuts 2.58 mm")
