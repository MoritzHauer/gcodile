"""Record the protocol v3 golden fixtures: `tests/golden_v3/<case>.json`, one request and its expected answer each.

Usage:
    .venv/bin/python scripts/record_v3_goldens.py           # rewrite the fixtures
    .venv/bin/python scripts/record_v3_goldens.py --verify  # fail if a fixture differs from a fresh recording

Each case is a v3 request (`method`, `params`, whether it writes into an `out_dir`) sent through the real
`gcodile engine call` process. A fixture holds the request, the exit code, the answer normalized (`normalize`: the
engine version, the out_dir in paths and the V-bit list of `engine.hello`, which follows the cutter library) and, for a
method that writes files, the sha256 of every router file, parts SVG and setup sheet it wrote (pictures are not
compared, protocol-v3.md "Previews as data"). `tests/test_golden_v3.py` replays the stored requests through
`engine call` and through one `engine serve` session and compares, and checks that the v3 translation of the golden
v2 job writes the bytes `gcodile package` writes for the v2 job.

The cases: `engine.hello`; three golden jobs (a v1 sign through job.package and its v3 translation with ids as
shape_ids through validate, plan and package; a v3 job with an arc, cubic corners and a cutter per operation; a
V-carving job's plan with a flat and a V-bit file); a refused job; a job that is no v3 message and an unknown method
(bad requests); pair.validate on the notch pair (`tests/fixtures/inlay-notch.json`) and without its thicknesses;
gcode.check on a small program.

Runs as `scripts/record_goldens.py` does: `GCODILE_SETTINGS` points at an empty folder, and `GCODILE_NATIVE=0`, so
the checker, the run-time estimate and the V-carve engines are the Python reference. `--verify` compares bytes and
numbers as written, so it assumes the GEOS, numpy and Python versions of the machine that recorded. Regenerate after
a change to a method's answer, a finding text, `engine.hello`'s capabilities or the files a job writes, in a PR that
says why. The goldens of `tests/golden/` are never touched here.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "golden_v3"
OUT = "<out>"
COMPARED = (".nc", ".svg", ".md")   # the files whose bytes a fixture holds; pictures are named, not compared


def rect(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def segs(ring: list, closed: bool = True) -> list[dict]:
    return [{"to": p} for p in (ring + ring[:1] if closed else ring)]


def job(ops: list, version: int, name: str, w: float = 70, h: float = 50, t: float = 6) -> dict:
    return {"format": "gcodile-job", "version": version, "units": "mm", "name": name,
            "stock": {"width": w, "height": h, "thickness": t}, "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
            "options": {"tabs": True, "air_frame": False}, "operations": ops}


CIRCLE = [[35 + 4 * c, 23.5 + 4 * s] for c, s in ((1, 0), (0.7071, 0.7071), (0, 1), (-0.7071, 0.7071), (-1, 0),
                                                   (-0.7071, -0.7071), (0, -1), (0.7071, -0.7071))]
SIGN_V1 = job([{"kind": "cut_out", "id": "outline", "label": "Outline", "open": False, "outer": rect(8, 8, 62, 42),
                "holes": []},
               {"kind": "pocket", "id": "frame", "label": "Frame", "depth": 2, "open": False,
                "outer": rect(15, 15, 55, 32), "holes": [CIRCLE]},
               {"kind": "engrave", "id": "line", "label": "Line", "depth": 1, "lines": [[[15, 37], [55, 37]]]}],
              1, "sign")


def to_v3(data: dict) -> dict:
    """The v3 translation of a v1/v2 job: every shape as segments, the job's cutter on every operation."""
    out = copy.deepcopy(data)
    out["version"] = 3
    for op in out["operations"]:
        op["cutter"] = data["cutter"]
        if "outer" in op:
            closed = not op.pop("open", False)
            op["segments"] = [segs(op.pop("outer"), closed), *(segs(h) for h in op.pop("holes", []))]
        elif "rings" in op:
            op["segments"] = [segs(r) for r in op.pop("rings")]
            op.pop("open", None)
        elif "lines" in op:
            op["segments"] = [segs(ln, closed=False) for ln in op.pop("lines")]
    return out


SIGN_V3 = to_v3(SIGN_V1)
# a plate with rounded corners (cubics), a round hole (two arcs) cut with its own cutter, and a pocket
ROUNDED = [{"to": [20, 10]}, {"to": [100, 10]}, {"to": [110, 20], "c1": [105.5, 10], "c2": [110, 14.5]},
           {"to": [110, 60]}, {"to": [100, 70], "c1": [110, 65.5], "c2": [105.5, 70]}, {"to": [20, 70]},
           {"to": [10, 60], "c1": [14.5, 70], "c2": [10, 65.5]}, {"to": [10, 20]},
           {"to": [20, 10], "c1": [10, 14.5], "c2": [14.5, 10]}]
CURVES = job([{"kind": "cut_out", "id": "plate", "label": "Plate", "segments": [ROUNDED]},
              {"kind": "cut_hole", "id": "hole", "label": "Hole", "cutter": "flat-6mm-2f",
               "segments": [[{"to": [80, 30]}, {"to": [80, 50], "bulge": 1}, {"to": [80, 30], "bulge": 1}]]},
              {"kind": "pocket", "id": "slot", "label": "Slot", "depth": 2, "segments": [segs(rect(25, 25, 50, 55))]}],
             3, "curves", w=120, h=80, t=8)
CARVED = to_v3(job([{"kind": "cut_out", "id": "outline", "label": "Outline", "open": False,
                     "outer": rect(8, 8, 62, 42), "holes": []},
                    {"kind": "vcarve", "id": "bar", "label": "Bar", "depth": 2.0, "bit": "v-60deg-1f", "clear": True,
                     "open": False, "rings": [rect(35, 15, 55, 21)]}], 2, "carved"))
REFUSED = job([{"kind": "cut_out", "id": "edge", "label": "Edge", "segments": [segs(rect(1, 8, 62, 42))]},
               {"kind": "pocket", "id": "open", "label": "Open", "depth": 2,
                "segments": [segs(rect(15, 15, 30, 30), closed=False)]},
               {"kind": "laser_cut", "id": "laser", "label": "Laser"}], 3, "refused")
NOTCH = json.loads((ROOT / "tests" / "fixtures" / "inlay-notch.json").read_text(encoding="utf-8"))
PROGRAM = "\n".join(["G21", "G90", "G0 Z5", "G0 X10 Y10", "G1 Z-1 F300", "G1 X40 F800", "G1 Y30", "G1 X10",
                     "G1 Y10", "G0 Z5", "M2", ""])

# name -> (method, params, writes files)
CASES: dict[str, tuple[str, Any, bool]] = {
    "engine-hello": ("engine.hello", {"client": {"name": "golden", "version": "0"}, "protocols": [3]}, False),
    "job-sign-v1-package": ("job.package", SIGN_V1, True),
    "job-sign-v3-validate": ("job.validate", SIGN_V3, False),
    "job-sign-v3-plan": ("job.plan", SIGN_V3, False),
    "job-sign-v3-package": ("job.package", SIGN_V3, True),
    "job-curves-v3-package": ("job.package", CURVES, True),
    "job-carved-v3-plan": ("job.plan", CARVED, False),
    "job-refused-v3-package": ("job.package", REFUSED, True),
    "job-bad-request": ("job.validate", {**SIGN_V3, "version": 4}, False),
    "method-unknown": ("job.nope", {}, False),
    "pair-validate": ("pair.validate", NOTCH, False),
    "pair-validate-refused": ("pair.validate", {k: v for k, v in NOTCH.items() if not k.endswith("_thickness")},
                              False),
    "gcode-check": ("gcode.check", {"text": PROGRAM, "machine": "shapeoko-3-xxl", "tool": "flat-4mm-2f",
                                    "stock": {"width": 50, "height": 40, "thickness": 6}, "material": "multiplex"},
                    False),
}
BUILDS = ("job.plan", "job.package")   # the methods that build: seconds each, the rest well under one


def env(settings: Path) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(ROOT), "GCODILE_SETTINGS": str(settings), "GCODILE_NATIVE": "0",
            "MPLCONFIGDIR": str(settings / "mpl"), "GCODILE_ENGINE_LOG_DIR": str(settings / "logs")}


def normalize(answer: Any, out: Path | None) -> Any:
    """`answer` without what changes from run to run or machine to machine: the out_dir in paths, the engine version
    and `engine.hello`'s V-bits."""
    def walk(v: Any, key: str = "") -> Any:
        if isinstance(v, dict):
            return {k: walk(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str) and out is not None and str(out) in v:
            return v.replace(str(out), OUT)
        return v
    norm = walk(answer)
    if isinstance(norm, dict):
        if isinstance(norm.get("engine"), str):
            norm["engine"] = "<engine>"
        if "vbits" in norm:
            norm["vbits"] = "<vbits>"
    return norm


def files_of(out: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(out.iterdir()) if p.is_file() and p.suffix in COMPARED}


def call(name: str, method: str, params: Any, writes: bool, work: Path, environ: dict[str, str]) -> dict:
    """One case through `gcodile engine call`, in a fresh out_dir under `work`."""
    out = work / f"call-{name}"
    pfile = work / f"{name}.params.json"
    pfile.write_text(json.dumps(params), encoding="utf-8")
    cmd = [sys.executable, "-m", "gcodile", "engine", "call", method, "--params", str(pfile)]
    if writes:
        cmd += ["--out", str(out)]
    run = subprocess.run(cmd, capture_output=True, text=True, env=environ, cwd=ROOT, timeout=600,
                         stdin=subprocess.DEVNULL)
    lines = run.stdout.splitlines()
    if len(lines) != 1:
        raise RuntimeError(f"{name}: not one JSON line on stdout:\n{run.stdout}\n{run.stderr}")
    answer = json.loads(lines[0])
    return entry_of(name, method, params, writes, run.returncode, answer, out if writes else None)


def entry_of(name: str, method: str, params: Any, writes: bool, code: int, answer: Any, out: Path | None) -> dict:
    rec: dict[str, Any] = {"method": method, "params": params, "out_dir": writes, "exit": code,
                           "answer": normalize(answer, out)}
    if writes and out is not None:
        rec["files"] = files_of(out)
        result = out / f"{params['name']}.result.json" if method == "job.package" else None
        if result is not None and json.loads(result.read_text(encoding="utf-8")) != answer:
            raise RuntimeError(f"{name}: {result.name} is not the answer")
    return rec


EXIT_OF_ERROR = {-32700: 2, -32600: 2, -32601: 2, -32602: 2, -32603: 3, -32800: 4}


def serve(cases: dict[str, tuple[str, Any, bool]], work: Path, environ: dict[str, str]) -> dict[str, dict]:
    """Every case through one `gcodile engine serve` session, one request after the other; the exit code a one-shot
    call would have is derived from the answer (an error's code, or the result's `ok`)."""
    proc = subprocess.Popen([sys.executable, "-m", "gcodile", "engine", "serve"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environ, cwd=ROOT)
    assert proc.stdin is not None and proc.stdout is not None
    got: dict[str, dict] = {}
    try:
        for n, (name, (method, params, writes)) in enumerate(cases.items(), 1):
            out = work / f"serve-{name}"
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": n, "method": method, "params": params}
            if writes:
                msg["out_dir"] = str(out)
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"{name}: the session ended: {proc.stderr.read() if proc.stderr else ''}")
                reply = json.loads(line)
                if reply.get("id") == n and "method" not in reply:
                    break
            if "error" in reply:
                code, answer = EXIT_OF_ERROR.get(reply["error"]["code"], 2), {"error": reply["error"]}
            else:
                answer = reply["result"]
                code = 0 if answer.get("ok", True) else 1
            got[name] = entry_of(name, method, params, writes, code, answer, out if writes else None)
        proc.stdin.close()
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
    return got


def record() -> dict[str, dict]:
    with tempfile.TemporaryDirectory(prefix="gcodile-v3-goldens-") as tmp:
        work = Path(tmp)
        environ = env(work / "settings")
        return {name: call(name, *case, work, environ) for name, case in CASES.items()}


def load() -> dict[str, dict]:
    """The stored fixtures by case name."""
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURES.glob("*.json"))}


def dump(rec: dict) -> str:
    return json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--verify", action="store_true", help="fail if a fixture differs from a fresh recording")
    a = ap.parse_args(argv)
    fresh = record()
    if a.verify:
        stored = load()
        bad = sorted(n for n in set(fresh) | set(stored) if n not in stored or n not in fresh
                     or dump(stored[n]) != dump(fresh[n]))
        for n in bad:
            print(f"differs: tests/golden_v3/{n}.json")
        return 1 if bad else 0
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for p in FIXTURES.glob("*.json"):
        if p.stem not in fresh:
            p.unlink()
    for name, rec in fresh.items():
        (FIXTURES / f"{name}.json").write_text(dump(rec), encoding="utf-8")
    print(f"wrote {len(fresh)} fixtures to {FIXTURES.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
