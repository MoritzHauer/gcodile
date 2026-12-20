"""Protocol v3 golden fixtures (`tests/golden_v3/`, recorded by `scripts/record_v3_goldens.py`): each stored request
through the real `gcodile engine call` and through an `engine serve` session gives the stored answer, normalized
(engine version, out_dir, hello's V-bits), and the stored bytes of the files it writes.

The v3 translation of the golden v1 job writes the bytes `gcodile package` writes for it (the legacy command the
unchanged Inkscape extension runs). The answers hold to the strict result schemas, and no v3 finding names host UI.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import referencing
from jsonschema import Draft202012Validator

from gcodile.model import load_schema
from gcodile.model.findings import is_known_code

ROOT = Path(__file__).resolve().parents[1]


def _load_recorder():
    spec = importlib.util.spec_from_file_location("record_v3_goldens", ROOT / "scripts" / "record_v3_goldens.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REC = _load_recorder()
STORED = REC.load()
QUICK = [n for n, (m, _, _) in REC.CASES.items() if m not in REC.BUILDS]
BUILDS = [n for n in REC.CASES if n not in QUICK]
HOST_UI = re.compile(r"Inkscape|Path >|Path →|Extensions >|File >|Document Properties|\bpage\b")


@pytest.fixture
def work(tmp_path):
    return tmp_path, REC.env(tmp_path / "settings")


def test_fixtures_are_the_recorders_cases():
    assert sorted(STORED) == sorted(REC.CASES)
    for name, (method, params, writes) in REC.CASES.items():
        rec = STORED[name]
        assert (rec["method"], rec["out_dir"]) == (method, writes), name
        assert rec["params"] == json.loads(json.dumps(params)), f"{name}: re-record (scripts/record_v3_goldens.py)"


@pytest.mark.parametrize("name", list(REC.CASES))
def test_golden_v3_through_engine_call(name, work):
    tmp, environ = work
    rec = STORED[name]
    got = REC.call(name, rec["method"], rec["params"], rec["out_dir"], tmp, environ)
    assert got == rec


@pytest.mark.parametrize("group", ["quick", "builds"])
def test_golden_v3_through_one_serve_session(group, work):
    tmp, environ = work
    names = QUICK if group == "quick" else BUILDS
    got = REC.serve({n: (STORED[n]["method"], STORED[n]["params"], STORED[n]["out_dir"]) for n in names}, tmp,
                    environ)
    for n in names:
        assert got[n] == STORED[n], n


def test_v3_translation_writes_the_bytes_gcodile_package_writes(work):
    tmp, environ = work
    src = tmp / "sign.json"
    src.write_text(json.dumps(REC.SIGN_V1))
    run = subprocess.run([sys.executable, "-m", "gcodile", "package", str(src), "--out", str(tmp / "legacy")],
                         capture_output=True, text=True, env=environ, cwd=ROOT, timeout=120, stdin=subprocess.DEVNULL)
    assert run.returncode == 0, run.stdout + run.stderr
    legacy = REC.files_of(tmp / "legacy")
    assert set(legacy) == {"sign.nc", "sign.svg", "SETUP.md"}
    assert STORED["job-sign-v1-package"]["files"] == legacy
    assert STORED["job-sign-v3-package"]["files"] == legacy
    v1, v3 = STORED["job-sign-v1-package"]["answer"], STORED["job-sign-v3-package"]["answer"]
    assert v3["errors"] == v1["errors"] == json.loads(run.stdout)["errors"]
    assert [(a["role"], a["name"]) for a in v3["artefacts"]] == [(a["role"], a["name"]) for a in v1["artefacts"]]


def _validator(name: str) -> Draft202012Validator:
    schema = load_schema(name)
    if name == "pair-result-v3":
        inlay = load_schema("inlay-result")
        registry = referencing.Registry().with_resources(
            (s["$id"], referencing.Resource.from_contents(s)) for s in (inlay, schema))
        return Draft202012Validator(schema, registry=registry)
    return Draft202012Validator(schema)


def test_stored_answers_hold_the_strict_schemas_and_name_no_host_ui():
    for name, rec in STORED.items():
        answer, method = rec["answer"], rec["method"]
        if "error" in answer:
            assert rec["exit"] == 2 and set(answer) == {"error"}
            continue
        schema = {"engine.hello": "hello", "pair.validate": "pair-result-v3"}.get(method)
        if schema is None and method.startswith("job."):
            schema = "result-v3"
        if schema is not None:   # hello's V-bits are normalized away; test_engine_transport checks them
            _validator(schema).validate({**answer, "vbits": []} if method == "engine.hello" else answer)
        assert rec["exit"] == (0 if answer.get("ok", True) else 1), name
        for f in answer.get("findings", []):
            assert is_known_code(f["code"]), (name, f)
            assert not HOST_UI.search(f["text"]), (name, f["text"])


def test_the_golden_jobs_cover_what_v3_adds():
    curves = REC.CURVES["operations"]
    kinds = {k for op in curves for sub in op["segments"] for seg in sub for k in seg}
    assert {"bulge", "c1", "c2"} <= kinds                                          # an arc and a cubic
    assert any("cutter" in op for op in curves)                                     # a cutter per operation
    arts = STORED["job-curves-v3-package"]["answer"]["artefacts"]
    assert [a["cutter"] for a in arts if a["role"] == "router"] == ["flat-6mm-2f", "flat-4mm-2f"]
    refused = STORED["job-refused-v3-package"]["answer"]
    assert {f["shape_id"] for f in refused["findings"]} == {"edge", "open", "laser"}
    assert [a["role"] for a in refused["artefacts"]] == ["result"]
