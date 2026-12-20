"""Protocol v3 transports through the real CLI: `gcodile engine call` (one-shot) and `gcodile engine serve` (session).

The test-only methods (`gcodile/engine/testing.py`: test.fault, test.slow) are registered through
GCODILE_ENGINE_TEST_METHODS; local settings go to a temp folder (GCODILE_SETTINGS), fault logs too.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from gcodile.model import load_schema

ROOT = Path(__file__).resolve().parents[1]
HEART = ROOT / "projects" / "heart" / "out" / "heart.nc"
CHECK = {"machine": "shapeoko-3-xxl", "tool": "flat-4mm-2f", "stock": {"width": 99, "height": 91, "thickness": 8},
         "material": "multiplex"}


@pytest.fixture
def env(tmp_path):
    return {**os.environ, "PYTHONPATH": str(ROOT), "GCODILE_ENGINE_TEST_METHODS": "1",
            "GCODILE_SETTINGS": str(tmp_path / "settings"), "GCODILE_ENGINE_LOG_DIR": str(tmp_path / "logs"),
            "MPLCONFIGDIR": str(tmp_path / "mpl")}


def call(env, method: str, params=None, *args: str, stdin_text: str | None = None, params_file: Path | None = None):
    cmd = [sys.executable, "-m", "gcodile", "engine", "call", method, *args]
    if params_file is not None:
        params_file.write_text(json.dumps(params))
        cmd += ["--params", str(params_file)]
        stdin_text = None
    elif stdin_text is None:
        stdin_text = json.dumps(params or {})
    run = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, env=env, cwd=ROOT, timeout=60,
                         stdin=None if stdin_text is not None else subprocess.DEVNULL)
    lines = run.stdout.splitlines()
    assert len(lines) == 1, run.stdout + run.stderr   # one JSON object, one line
    return run.returncode, json.loads(lines[0]), run.stderr


def test_call_hello_matches_the_schema_and_keeps_the_handshake(env):
    code, out, _ = call(env, "engine.hello", {"client": {"name": "test", "version": "0"}, "protocols": [3, 4]})
    assert code == 0
    Draft202012Validator(load_schema("hello")).validate(out)
    plain = subprocess.run([sys.executable, "-m", "gcodile", "engine"], capture_output=True, text=True, env=env,
                           cwd=ROOT, timeout=60)
    handshake = json.loads(plain.stdout)
    assert set(handshake) == {"format", "reads", "progress", "settings", "vbits"}   # `gcodile engine` is unchanged
    assert {k: out[k] for k in handshake} == handshake
    assert out["protocols"] == [3] and out["documents"]["job"] == [1, 2, 3] and handshake["reads"] == [1, 2]


def test_call_errors_have_their_exit_codes_and_shapes(env, tmp_path):
    code, out, _ = call(env, "engine.hello", {"protocols": [4]})
    assert code == 2 and out["error"]["code"] == -32602 and "[3]" in out["error"]["message"]
    code, out, _ = call(env, "no.such")
    assert code == 2 and out["error"]["code"] == -32601
    code, out, _ = call(env, "engine.hello", stdin_text="{not json")
    assert code == 2 and out["error"]["code"] == -32700
    code, out, _ = call(env, "engine.hello", stdin_text="[1, 2]")
    assert code == 2 and out["error"]["code"] == -32602
    code, out, _ = call(env, "test.fault")
    assert code == 3 and out["error"]["code"] == -32603
    log = Path(out["error"]["data"]["log"])
    assert out["error"]["data"]["trace_id"] in log.name and str(log) in out["error"]["message"]
    assert "RuntimeError: a deliberate fault" in log.read_text() and log.parent == tmp_path / "logs"
    code, out, _ = call(env, "test.refuse")
    assert code == 1 and out["ok"] is False


def test_call_settings_round_trip_gives_the_settings_command_s_answers(env):
    code, out, _ = call(env, "settings.set", {"scope": "tool", "name": "flat-4mm-2f@mill", "key": "flute_length",
                                              "value": 13.5})
    assert code == 0 and out["ok"] is True
    Draft202012Validator(load_schema("settings")).validate(out)
    tool = next(t for t in out["settings"]["tools"]["mill"] if t["id"] == "flat-4mm-2f")
    assert json.dumps(tool).count("13.5")
    cli = subprocess.run([sys.executable, "-m", "gcodile", "settings"], capture_output=True, text=True, env=env,
                         cwd=ROOT, timeout=60)
    assert json.loads(cli.stdout) == out   # the same answer as `gcodile settings`
    code, out, _ = call(env, "settings.set", {"scope": "tool", "name": "flat-4mm-2f@mill", "key": "flute_length",
                                              "value": "much"})
    assert code == 1 and out["ok"] is False and out["key"] == "flute_length"   # refused: a result, nothing written
    Draft202012Validator(load_schema("settings")).validate(out)
    code, out, _ = call(env, "settings.reset", {"scope": "tool", "name": "flat-4mm-2f@mill", "key": "flute_length"})
    assert code == 0 and "13.5" not in json.dumps(out)
    code, out, _ = call(env, "settings.reset", {"scope": "tool"})
    assert code == 2


def test_call_gcode_check_answers_the_v3_result_with_check_codes(env, tmp_path):
    params = {"text": HEART.read_text(), **CHECK}
    code, out, err = call(env, "gcode.check", params, params_file=tmp_path / "p.json")
    assert code == 0 and out["ok"] is True, out
    assert {"ok", "findings", "artefacts", "previews", "minutes", "zero_point", "input_digest", "engine"} <= set(out)
    assert out["findings"] and all(f["code"].startswith("check.") for f in out["findings"])
    assert out["minutes"] > 0 and out["checker"]
    line = next(ln for ln in err.splitlines() if ln.startswith("gcodile-progress "))
    Draft202012Validator(load_schema("progress")).validate(json.loads(line.removeprefix("gcodile-progress ")))
    code, out, _ = call(env, "gcode.check", {**params, "stock": {"width": 99, "height": 91, "thickness": 6}})
    assert code == 1 and any(f["code"] == "check.depth.spoilboard" and f["severity"] == "error" for f in out["findings"])
    code, out, _ = call(env, "gcode.check", {**params, "tool": "no-such-bit"})
    assert code == 2 and out["error"]["data"]["findings"][0]["code"] == "job.input"


def test_call_cancels_when_the_host_closes_stdin(env, tmp_path):
    p = tmp_path / "p.json"
    p.write_text("{}")
    proc = subprocess.Popen([sys.executable, "-m", "gcodile", "engine", "call", "test.slow", "--params", str(p)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                            cwd=ROOT)
    assert proc.stderr is not None and proc.stdin is not None and proc.stdout is not None
    assert proc.stderr.readline().startswith("gcodile-progress ")   # the method runs
    proc.stdin.close()
    assert proc.wait(timeout=30) == 4
    out = proc.stdout.read()
    proc.stdout.close()
    proc.stderr.close()
    assert json.loads(out) == {"error": {"code": -32800, "message": "cancelled"}}


class Serve:
    def __init__(self, env):
        self.proc = subprocess.Popen([sys.executable, "-m", "gcodile", "engine", "serve"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)
        self.pending: list[dict] = []

    def send(self, msg) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((msg if isinstance(msg, str) else json.dumps(msg)) + "\n")
        self.proc.stdin.flush()

    def request(self, rid, method, params=None) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params is not None else {})})

    def read(self) -> dict:
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        assert line, self.proc.stderr.read() if self.proc.stderr else ""
        return json.loads(line)

    def answer(self, rid) -> dict:
        for i, m in enumerate(self.pending):
            if m.get("id") == rid and "method" not in m:
                return self.pending.pop(i)
        while True:
            m = self.read()
            if m.get("id") == rid and "method" not in m:
                return m
            self.pending.append(m)

    def progress(self, token) -> dict:
        while True:
            m = self.read()
            if m.get("method") == "$/progress" and m["params"]["token"] == token:
                return m
            self.pending.append(m)


def test_serve_session_hello_errors_cancel_and_eof(env):
    s = Serve(env)
    try:
        s.request(1, "engine.hello", {"client": {"name": "test"}, "protocols": [3]})
        hello = s.answer(1)
        assert hello["jsonrpc"] == "2.0"
        Draft202012Validator(load_schema("hello")).validate(hello["result"])
        s.send("this is not json")
        assert s.answer(None)["error"]["code"] == -32700
        s.send({"id": 2, "method": "engine.hello"})   # no "jsonrpc": "2.0"
        assert s.answer(2)["error"]["code"] == -32600
        s.send({"jsonrpc": "2.0", "method": "settings.get"})   # a notification: no answer
        s.request(3, "test.slow")
        assert s.progress(3)["params"]["fraction"] == 0.0
        s.request(4, "settings.get")   # runs beside the slow request
        assert s.answer(4)["result"]["ok"] is True
        s.request(5, "no.such")
        assert s.answer(5)["error"]["code"] == -32601
        s.send({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 3}})
        assert s.answer(3)["error"] == {"code": -32800, "message": "cancelled"}
        s.request(6, "test.slow")
        s.progress(6)
        assert s.proc.stdin is not None
        s.proc.stdin.close()   # EOF: the session cancels what runs and ends
        assert s.answer(6)["error"]["code"] == -32800
        assert s.proc.wait(timeout=30) == 0
        assert not [m for m in s.pending if "id" in m and m["id"] is None], s.pending   # nothing answered the notification
    finally:
        s.proc.kill()
        s.proc.wait()


def test_serve_shutdown_ends_the_session_cleanly(env):
    s = Serve(env)
    try:
        start = time.monotonic()
        s.request("a", "test.slow", {"seconds": 0.3})
        s.request("b", "engine.shutdown")
        assert s.answer("b")["result"] == {"ok": True}
        assert s.answer("a")["result"] == {"ok": True}   # shutdown lets running requests finish
        assert s.proc.wait(timeout=30) == 0 and time.monotonic() - start >= 0.3
    finally:
        s.proc.kill()
        s.proc.wait()
