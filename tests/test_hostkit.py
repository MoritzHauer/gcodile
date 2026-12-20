"""The host kit (`hostkit/gcodile_host.py`): one stdlib-only file add-ons copy, run here against the real engine.

The engine runs as a subprocess (`python -m gcodile` from this checkout), with the test-only methods
(`gcodile/engine/testing.py`). The exit gate of phase 2: a refusal, a cancel and a killed engine each leave no router
file or setup sheet of that job name. The Windows code paths (Job Object, creation flags) are tested with stand-ins;
on Windows and macOS themselves they need a CI matrix (docs/hostkit.md).
"""
from __future__ import annotations

import ast
import ctypes
import importlib.util
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "hostkit" / "gcodile_host.py"

_spec = importlib.util.spec_from_file_location("gcodile_host", KIT)
assert _spec is not None and _spec.loader is not None
gh = importlib.util.module_from_spec(_spec)
sys.modules["gcodile_host"] = gh
_spec.loader.exec_module(gh)

POSIX = os.name == "posix"


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def job(name="hk", pocket_depth=2):
    return {"format": "gcodile-job", "version": 1, "units": "mm", "name": name,
            "stock": {"width": 70, "height": 50, "thickness": 6}, "cutter": "flat-4mm-2f",
            "machine": "shapeoko-3-xxl", "options": {"tabs": True, "air_frame": False},
            "operations": [{"kind": "cut_out", "id": "Outline", "label": "Outline", "open": False,
                            "outer": rect(8, 8, 62, 42), "holes": []},
                           {"kind": "pocket", "id": "Frame", "label": "Frame", "open": False, "depth": pocket_depth,
                            "outer": rect(15, 15, 55, 32), "holes": []}]}


@pytest.fixture
def env(tmp_path):
    return {**os.environ, "PYTHONPATH": str(ROOT), "GCODILE_ENGINE_TEST_METHODS": "1",
            "GCODILE_SETTINGS": str(tmp_path / "settings"), "GCODILE_ENGINE_LOG_DIR": str(tmp_path / "logs"),
            "MPLCONFIGDIR": str(tmp_path / "mpl")}


@pytest.fixture
def engine(env):
    return gh.Engine([sys.executable, "-m", "gcodile"], env=env, cwd=str(ROOT), grace=10)


def router_or_sheet(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*") if p.suffix == ".nc" or p.name == "SETUP.md")


def stages(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob(".gcodile-stage-*"))


def cancel_on_first_progress(flag, kill=False, skip=()):
    def tell(step):
        if step.get("step") not in skip:
            (flag.kill if kill else flag.cancel)()
    return tell


# ---------------------------------------------------------------- the file itself

def test_the_kit_imports_only_the_standard_library_and_parses_as_python_3_8():
    source = KIT.read_text(encoding="utf-8")
    tree = ast.parse(source, feature_version=(3, 8))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree)
              if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
    assert names - {"__future__"} <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)
    assert "gcodile" not in names and not any(isinstance(n, ast.ImportFrom) and n.level for n in ast.walk(tree))
    # standard-library names newer than 3.8 that would parse but fail at run time on an old host Python
    newer = {"removeprefix", "removesuffix", "is_relative_to", "pairwise", "to_thread", "ExceptionGroup", "cache",
             "zoneinfo", "tomllib", "TaskGroup", "batched"}
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    used |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not used & newer
    assert source.isascii()


# ---------------------------------------------------------------- one-shot against the real engine

def test_hello_negotiates_protocol_3(engine):
    info = engine.hello({"name": "test", "version": "0"})
    assert info["protocols"] == [3] and engine.info is info
    assert gh.supports(info, "job", 3) and gh.supports(info, "pair", 1) and not gh.supports(info, "job", 99)
    assert gh.supports({"reads": [1, 2]}, "job", 2) and not gh.supports({"reads": [1, 2]}, "pair", 1)
    with pytest.raises(gh.Incompatible, match="Update gcodile or this add-on"):
        engine.hello(protocols=[99])


def test_an_engine_from_before_protocol_3_is_incompatible(tmp_path):
    old = tmp_path / "old.py"
    old.write_text("import sys\nsys.stderr.write(\"gcodile: error: argument cmd: invalid choice: 'call'\\n\")\n"
                   "sys.exit(2)\n")
    with pytest.raises(gh.Incompatible, match=r"too old for this add-on.*update gcodile"):
        gh.Engine([sys.executable, str(old)]).hello()


def test_job_package_succeeds_with_progress_and_artefacts(engine, tmp_path):
    steps: list[dict] = []
    res = engine.call("job.package", job(), out_dir=str(tmp_path / "out"), on_progress=steps.append)
    assert res["ok"] is True and steps and all("step" in s for s in steps)
    roles = {a["role"] for a in res["artefacts"]}
    assert {"router", "setup"} <= roles
    for a in res["artefacts"]:
        assert (tmp_path / "out" / a["name"]).is_file(), a
    assert router_or_sheet(tmp_path / "out") and not stages(tmp_path / "out")


def test_a_refusal_raises_refused_with_findings_and_leaves_no_router_file(engine, tmp_path):
    out = tmp_path / "out"
    engine.call("job.package", job(), out_dir=str(out))   # an earlier good run of the same name
    assert router_or_sheet(out)
    with pytest.raises(gh.Refused) as e:
        engine.call("job.package", job(pocket_depth=9), out_dir=str(out))
    [f] = e.value.findings
    assert f["severity"] == "error" and f["code"] == "job.depth.too_deep" and f["shape_id"] == "Frame"
    assert e.value.result["ok"] is False and gh.findings_by_shape(e.value.result) == {"Frame": [f]}
    assert router_or_sheet(out) == [] and sorted(p.name for p in out.iterdir()) == ["hk.result.json"]


def test_bad_requests_and_faults_are_typed(engine, tmp_path):
    with pytest.raises(gh.BadRequest) as bad:
        engine.call("no.such.method")
    assert bad.value.code == gh.METHOD_NOT_FOUND
    with pytest.raises(gh.BadRequest, match="out_dir") as bad:
        engine.call("job.package", job())
    assert bad.value.code == gh.INVALID_PARAMS
    with pytest.raises(gh.EngineFault) as fault:
        engine.call("test.fault")
    assert fault.value.trace_id and Path(fault.value.log).is_file()
    assert fault.value.trace_id in Path(fault.value.log).name


def test_one_shot_cancel_closes_stdin_and_the_engine_stops_by_itself(engine):
    flag = gh.Cancel()
    t = time.monotonic()
    with pytest.raises(gh.Cancelled) as e:
        engine.call("test.slow", {"seconds": 30}, on_progress=cancel_on_first_progress(flag), cancel=flag)
    assert not e.value.timed_out and time.monotonic() - t < 15
    with pytest.raises(gh.Cancelled) as e:
        engine.call("test.slow", {"seconds": 30}, timeout=1.0)
    assert e.value.timed_out


def test_a_cancelled_job_package_leaves_nothing_of_the_job(engine, tmp_path):
    out = tmp_path / "out"
    flag = gh.Cancel()
    with pytest.raises(gh.Cancelled):
        engine.call("job.package", job(), out_dir=str(out), cancel=flag,
                    on_progress=cancel_on_first_progress(flag, skip=("Reading the drawing",)))
    assert router_or_sheet(out) == [] and not stages(out)


def test_a_killed_job_package_is_cleared_by_the_kit(engine, tmp_path):
    out = tmp_path / "out"
    engine.call("job.package", job(), out_dir=str(out))   # an earlier run's files
    flag = gh.Cancel()
    with pytest.raises(gh.Ended) as e:
        engine.call("job.package", job(), out_dir=str(out), cancel=flag,
                    on_progress=cancel_on_first_progress(flag, kill=True, skip=("Reading the drawing",)))
    assert e.value.forced and e.value.clear_error is None
    assert e.value.cleared is not None and e.value.cleared["ok"] is True
    # killed mid-build: the engine had no chance to clean up, the kit's job.clear removed its staging folder
    assert any(n.startswith(".gcodile-stage-hk-") for n in e.value.cleared["removed"]), e.value.cleared
    assert router_or_sheet(out) == [] and not stages(out)


@pytest.mark.skipif(not POSIX, reason="the process group and /proc are POSIX")
def test_a_forced_end_after_the_grace_period_ends_the_engines_children(tmp_path):
    # A stand-in engine that ignores the cancel and has a child (as the parallel pool would).
    fake = tmp_path / "stubborn.py"
    pid_file = tmp_path / "child.pid"
    fake.write_text(
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "sys.stderr.write('gcodile-progress {\"step\": \"Busy\"}\\n'); sys.stderr.flush()\n"
        "time.sleep(60)\n")
    flag = gh.Cancel()
    started = time.monotonic()
    with pytest.raises(gh.Ended) as e:
        gh.Engine([sys.executable, str(fake)], grace=0.5).call("x.y", on_progress=cancel_on_first_progress(flag),
                                                               cancel=flag)
    assert e.value.forced and time.monotonic() - started < 20
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _running(pid):
        time.sleep(0.05)
    assert not _running(pid)


@pytest.mark.skipif(not POSIX, reason="the process group and /proc are POSIX")
def test_a_crashed_engines_left_over_child_does_not_hang_the_kit(tmp_path, monkeypatch):
    monkeypatch.setattr(gh, "DRAIN", 0.3)
    fake = tmp_path / "orphan.py"
    pid_file = tmp_path / "child.pid"
    fake.write_text(   # the child inherits stdout and stderr and keeps them open after the engine is gone
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "sys.exit(3)\n")
    started = time.monotonic()
    with pytest.raises(gh.Ended):
        gh.Engine([sys.executable, str(fake)]).call("x.y")
    assert time.monotonic() - started < 15
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _running(pid):
        time.sleep(0.05)
    assert not _running(pid)


def _running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def test_a_crash_is_ended_and_clears_a_package(tmp_path):
    fake = tmp_path / "crash.py"
    fake.write_text("import sys\nsys.stderr.write('Segmentation fault\\n')\nsys.exit(139)\n")
    with pytest.raises(gh.Ended) as e:
        gh.Engine([sys.executable, str(fake)]).call("job.package", job(), out_dir=str(tmp_path))
    assert not e.value.forced and e.value.returncode == 139 and "Segmentation fault" in str(e.value)
    assert e.value.cleared is None and isinstance(e.value.clear_error, gh.Ended)   # the stand-in cannot clear


# ---------------------------------------------------------------- session

def test_session_hello_progress_cancel_and_close(engine, tmp_path):
    with engine.session() as s:
        assert s.hello({"name": "test"})["protocols"] == [3]
        seen: list[dict] = []
        got = threading.Event()
        slow = s.request("test.slow", {"seconds": 30}, on_progress=lambda p: (seen.append(p), got.set()))
        assert got.wait(30) and seen[0]["token"] == slow.id and seen[0]["step"] == "Waiting"
        slow.cancel()
        with pytest.raises(gh.Cancelled):
            slow.result(30)
        with pytest.raises(gh.Refused):   # the session goes on after a cancel
            s.call("test.refuse")
        res = s.call("job.package", job(), out_dir=str(tmp_path / "out"))
        assert res["ok"] and router_or_sheet(tmp_path / "out")
        with pytest.raises(gh.Cancelled) as e:
            s.call("test.slow", {"seconds": 30}, timeout=0.5)
        assert e.value.timed_out
        running = s.request("test.slow", {"seconds": 30})
    assert not s.alive
    with pytest.raises(gh.Cancelled):   # EOF on close cancels what still runs
        running.result(5)
    with pytest.raises(gh.Ended):
        s.request("engine.hello").result(5)


def test_session_shutdown_lets_requests_finish(engine):
    s = engine.session()
    short = s.request("test.slow", {"seconds": 0.3})
    s.shutdown(timeout=30)
    assert short.result(5) == {"ok": True} and not s.alive


def test_a_killed_session_ends_its_requests_and_clears_a_package(engine, tmp_path):
    out = tmp_path / "out"
    with engine.session() as s:
        flag = gh.Cancel()
        with pytest.raises(gh.Ended) as e:
            s.call("job.package", job(), out_dir=str(out), cancel=flag,
                   on_progress=cancel_on_first_progress(flag, kill=True, skip=("Reading the drawing",)))
    assert e.value.forced and e.value.cleared is not None and e.value.cleared["ok"] is True
    assert any(n.startswith(".gcodile-stage-hk-") for n in e.value.cleared["removed"]), e.value.cleared
    assert router_or_sheet(out) == [] and not stages(out)


# ---------------------------------------------------------------- finding the engine

def test_find_engine_order(tmp_path, monkeypatch):
    def program(name):
        p = tmp_path / name
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
        return str(p)

    monkeypatch.delenv("GCODILE", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    nothing = str(tmp_path / "no.conf")
    with pytest.raises(gh.EngineNotFound, match="GCODILE"):
        gh.find_engine(conf=nothing)
    assert gh.find_engine(conf=nothing, python="/opt/py").command == ["/opt/py", "-m", "gcodile"]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    on_path = str(bindir / "gcodile")
    Path(on_path).write_text("#!/bin/sh\n")
    Path(on_path).chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    if POSIX:
        assert gh.find_engine(conf=nothing, python="/opt/py").command == [on_path]
    conf = tmp_path / "gcodile.conf"
    conf.write_text("# written by install.sh\n" + program("from-conf") + "\n")
    assert gh.find_engine(conf=str(conf)).command == [str(tmp_path / "from-conf")]
    monkeypatch.setenv("GCODILE", program("from-env"))
    assert gh.find_engine(conf=str(conf)).command == [str(tmp_path / "from-env")]
    assert gh.find_engine(program("explicit"), conf=str(conf)).command == [str(tmp_path / "explicit")]
    with pytest.raises(gh.EngineNotFound, match="does not exist"):
        gh.find_engine(str(tmp_path / "missing"))


def test_engine_env_drops_the_hosts_pythonpath_and_sets_utf8(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/inkscape/extensions")
    e = gh.Engine(["gcodile"])
    assert "PYTHONPATH" not in e.env and e.env["PYTHONIOENCODING"] == "utf-8" and e.env["PYTHONUTF8"] == "1"
    assert gh.Engine(["gcodile"], env={"PYTHONPATH": "/x"}).env["PYTHONPATH"] == "/x"   # an explicit env is kept


def test_a_missing_engine_program_is_engine_not_found(tmp_path):
    with pytest.raises(gh.EngineNotFound):
        gh.Engine([str(tmp_path / "missing")]).call("engine.hello")


# ---------------------------------------------------------------- Windows paths, with stand-ins

def test_spawn_options_per_system():
    assert gh._spawn_options(windows=False) == {"start_new_session": True}
    win = gh._spawn_options(windows=True)
    assert set(win) == {"creationflags"}
    assert win["creationflags"] & gh.CREATE_NEW_PROCESS_GROUP and win["creationflags"] & gh.CREATE_NO_WINDOW


class FakeKernel32:
    def __init__(self, assign_ok=True):
        self.calls: list[tuple] = []
        self.assign_ok = assign_ok
        self.limit_flags = None

    def CreateJobObjectW(self, attrs, name):
        self.calls.append(("create",))
        return 42

    def SetInformationJobObject(self, handle, cls, info, size):
        self.limit_flags = info._obj.BasicLimitInformation.LimitFlags
        self.calls.append(("set", handle, cls, size))
        return 1

    def AssignProcessToJobObject(self, handle, process):
        self.calls.append(("assign", handle, process))
        return 1 if self.assign_ok else 0

    def TerminateJobObject(self, handle, code):
        self.calls.append(("terminate", handle))
        return 1

    def CloseHandle(self, handle):
        self.calls.append(("close", handle))
        return 1


def test_job_object_kills_on_close():
    k = FakeKernel32()
    job_ = gh._JobObject(k)
    job_.assign(7)
    job_.terminate()
    job_.close()
    job_.close()
    size = ctypes.sizeof(gh._ExtendedLimitInformation)
    assert k.calls == [("create",), ("set", 42, 9, size), ("assign", 42, 7), ("terminate", 42), ("close", 42)]
    assert k.limit_flags == gh.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert size == 144   # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit Windows


class FakePopen:
    def __init__(self, cmd, **kw):
        self.cmd, self.kw = cmd, kw
        self.pid, self._handle, self.killed = 1234, 99, False
        self.stdin = self.stdout = self.stderr = None
        self.returncode = None

    def kill(self):
        self.killed = True

    def poll(self):
        return self.returncode

    def wait(self):
        self.returncode = 1
        return 1


def test_windows_process_runs_in_a_job_object_and_is_ended_through_it():
    k = FakeKernel32()
    p = gh._Process(["gcodile.exe", "engine", "serve"], {}, None, windows=True, popen=FakePopen,
                    job_object=lambda: gh._JobObject(k))
    assert p.proc.kw["creationflags"] == gh.CREATE_NEW_PROCESS_GROUP | gh.CREATE_NO_WINDOW
    assert "start_new_session" not in p.proc.kw and "shell" not in p.proc.kw
    assert ("assign", 42, 99) in k.calls
    p.end()
    assert ("terminate", 42) in k.calls and not p.proc.killed and p.forced
    p.reap([])
    assert k.calls[-1] == ("close", 42) and p.job is None


def test_windows_without_a_job_object_falls_back_to_ending_the_engine():
    k = FakeKernel32(assign_ok=False)
    p = gh._Process(["gcodile.exe"], {}, None, windows=True, popen=FakePopen, job_object=lambda: gh._JobObject(k))
    assert p.job is None and ("close", 42) in k.calls
    p.end()
    assert p.proc.killed

