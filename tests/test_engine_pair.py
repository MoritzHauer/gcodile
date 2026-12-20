"""Protocol v3's pair family (`gcodile/engine/pair.py`): the handlers called directly, as a transport calls them.

The safety rule of protocol-v3.md "Output on refusal, cancel and crash": after a refusal only result.json stays; after
a cancel or a crash nothing of the pair; the next run removes stale staging folders. The full build of the notch
fixture against the golden files is slow (about 1.5 min) and runs nightly (tests/conftest.py SLOW)."""
import copy
import gzip
import hashlib
import json
import types
from pathlib import Path

import jsonschema
import pytest
import referencing

import gcodile.engine.pair  # noqa: F401  (registers the pair methods)
from gcodile import inlay_package as pkg
from gcodile.engine import METHODS, BadRequest, Context
from gcodile.inlay import PlannedFile, _tool, load_config
from gcodile.inlay_model import VProfile, read_inlay, resolve_depths
from gcodile.model import load_schema
from gcodile.model.cancel import Cancelled, CancelToken
from gcodile.model.findings import is_known_code

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "notch-inlay-nc"
ROUTERS = ["notch_01_pocket_flat-4mm-2f.nc", "notch_02_pocket_v-30deg-1f.nc", "notch_03_plug_flat-4mm-2f.nc",
           "notch_04_plug_v-30deg-1f.nc"]
FLATS = ROUTERS[::2]


def notch() -> dict:
    return json.loads((ROOT / "tests" / "fixtures" / "inlay-notch.json").read_text())


def valid(answer: dict) -> dict:
    """`answer` holds to pair-result-v3.schema.json (as JSON), and every finding code is registered."""
    schema = load_schema("pair-result-v3")
    registry = referencing.Registry().with_resources(
        (s["$id"], referencing.Resource.from_contents(s)) for s in (load_schema("inlay-result"), schema))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema, registry=registry).validate(json.loads(json.dumps(answer)))
    assert all(is_known_code(f["code"]) for f in answer["findings"])
    return answer


def call(name: str, params: dict, out: Path | None = None, steps: list | None = None, on_step=None,
         cancel: CancelToken | None = None) -> dict:
    def progress(step, cutter=None, fraction=None):
        if steps is not None:
            steps.append((step, cutter))
        if on_step is not None:
            on_step(step)
    ctx = Context(out_dir=out, progress=progress, cancel=cancel or CancelToken())
    return METHODS[name](params, ctx)


def earlier_run(out: Path) -> None:
    """What an earlier pair and a killed run left, and two files that are not the pair's."""
    out.mkdir(parents=True, exist_ok=True)
    for n in [*ROUTERS, "SETUP.md", "fit.png", "pair.json"]:
        (out / n).write_text("old")
    (out / "result.json").write_text(json.dumps({"manifest": {"old_extra.txt": "0" * 64}}))
    (out / "old_extra.txt").write_text("old")
    for stale in (pkg.STAGING + "dead", pkg.OLD_STAGING + "dead"):
        (out / stale).mkdir()
        (out / stale / ROUTERS[0]).write_text("half")
    (out / "notes.txt").write_text("mine")
    (out / "other.nc").write_text("G0 Z5\n")


def names(out: Path) -> list[str]:
    return sorted(p.name for p in out.iterdir())


def golden_plan(spec):
    """The notch pair's plan from its golden flat-cutter files, without the 30 s of planning (and the 5 s of
    parsing the V-bit's files): enough for `_make` to write the files into its staging folder and start checking."""
    config = load_config(spec)
    vbit, _ = _tool(config, spec.vbit, "vbit")
    files = []
    for n, name in enumerate(FLATS, 1):
        role, tool = name.split("_")[2], name.split("_", 3)[3][:-3]
        text = gzip.decompress((GOLDEN / f"expected_{name[len('notch_'):]}.gz").read_bytes()).decode("ascii")
        files.append(PlannedFile(n, role, config.tools[tool], name, text))
    return types.SimpleNamespace(config=config, depths=resolve_depths(spec, VProfile.from_tool(vbit)), notes=[],
                                 files=files)


# ---------------------------------------------------------------- bad requests

@pytest.mark.parametrize("name", ["pair.validate", "pair.package", "pair.outline"])
def test_not_a_pair_document_is_a_bad_request(name, tmp_path):
    for params in ([], {**notch(), "version": 2}, {**notch(), "format": "gcodile-job"},
                   {**notch(), "allow_long_job": "yes"}, {**notch(), "previews": "toolpath"}):
        with pytest.raises(BadRequest) as e:
            call(name, params, tmp_path)   # type: ignore[arg-type]
        assert e.value.code == -32602
    assert names(tmp_path) == []


def test_writing_methods_need_an_output_folder():
    for name in ("pair.package", "pair.clear"):
        with pytest.raises(BadRequest, match="output folder"):
            call(name, notch())


# ---------------------------------------------------------------- validate

def test_validate_reads_unknown_keys_and_answers_the_depths_without_files(tmp_path):
    doc = notch()
    doc["from_a_newer_host"] = {"x": 1}
    doc["regions"][0]["fill"] = "#000"
    steps: list = []
    answer = valid(call("pair.validate", doc, tmp_path, steps))
    assert answer["ok"] and answer["findings"] == [] and answer["artefacts"] == []
    assert answer["depths"]["pocket_mm"] == 3.0 and answer["depths"]["automatic"]
    assert answer["input_digest"].startswith("sha256:") and answer["engine"]
    assert [s for s, _ in steps] == ["Reading the pair", "Checking the pair"]
    assert names(tmp_path) == []
    with pytest.raises(pkg.InputError, match="Unknown entry 'from_a_newer_host'"):
        read_inlay(doc)      # gcodile inlay stays strict


def test_validate_refuses_with_the_v3_code_and_the_shape_id():
    doc = notch()
    del doc["plug_thickness"]
    answer = valid(call("pair.validate", doc))
    assert not answer["ok"] and [f["code"] for f in answer["findings"]] == ["pair.thickness.required"]
    assert answer["findings"][0]["severity"] == "error" and answer["depths"] == {}
    bow = notch()
    bow["regions"][0]["outer"] = [[20, 20], [40, 40], [40, 20], [20, 40]]   # crosses itself
    f = valid(call("pair.validate", bow))["findings"][0]
    assert f["code"] == "pair.invalid_region" and f["shape_id"] == "notch" and f["label"] == "Notch"
    small = {**notch(), "stock_xy": [40, 30]}
    assert [f["code"] for f in valid(call("pair.validate", small))["findings"]] == ["pair.inlay_outside_stock"]


# ---------------------------------------------------------------- package: refusal, cancel, crash

def test_refusal_leaves_only_its_result(tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    doc = notch()
    del doc["base_thickness"]
    answer = valid(call("pair.package", doc, out))
    assert not answer["ok"] and answer["findings"][0]["code"] == "pair.thickness.required"
    assert names(out) == ["notes.txt", "other.nc", "result.json"]
    assert answer["artefacts"] == [{"role": "result", "name": "result.json",
                                    "sha256": hashlib.sha256((out / "result.json").read_bytes()).hexdigest()}]
    saved = json.loads((out / "result.json").read_text())
    jsonschema.Draft202012Validator(load_schema("inlay-result")).validate(saved)
    assert not saved["ok"] and saved["problems"][0]["code"] == "THICKNESS_REQUIRED"   # today's result.json
    assert (out / "notes.txt").read_text() == "mine"


def test_refusal_in_the_plan_leaves_only_its_result(tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    answer = valid(call("pair.package", {**notch(), "stock_xy": [40, 30]}, out))
    assert [f["code"] for f in answer["findings"]] == ["pair.inlay_outside_stock"]
    assert names(out) == ["notes.txt", "other.nc", "result.json"]


def test_cancel_before_the_build_leaves_nothing_of_the_pair(tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    token = CancelToken()
    with pytest.raises(Cancelled):
        call("pair.package", notch(), out, on_step=lambda step: token.cancel(), cancel=token)
    assert names(out) == ["notes.txt", "other.nc"]


@pytest.mark.parametrize("stop", ["cancel", "crash"])
def test_cancel_or_crash_with_router_files_staged_leaves_nothing_of_the_pair(stop, tmp_path, monkeypatch):
    out = tmp_path / "out"
    earlier_run(out)
    monkeypatch.setattr(pkg, "plan_pair", golden_plan)
    monkeypatch.setattr(pkg.check, "estimate_minutes", lambda prog, machine: 1.0)    # timing is not under test
    token = CancelToken()
    staged: list[str] = []

    def on_step(step):
        if step.startswith("Checking notch_"):
            staged.extend(p.name for stage in out.glob(pkg.STAGING + "*") for p in stage.iterdir())
            if stop == "cancel":
                token.cancel()
            else:
                raise RuntimeError("a bug in the middle of the build")

    with pytest.raises(Cancelled if stop == "cancel" else RuntimeError):
        call("pair.package", notch(), out, on_step=on_step, cancel=token)
    assert sorted(staged) == FLATS     # the files were written, in the staging folder
    assert names(out) == ["notes.txt", "other.nc"]


def test_crash_while_moving_the_files_in_leaves_nothing_of_the_pair(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()

    def make(spec, stage, res, allow_long_job, step):
        for n in ROUTERS:
            (stage / n).write_text("G0 Z5\n")
    moves = []
    replace = pkg.os.replace

    def failing(a, b):
        moves.append(b)
        if len(moves) == 3:
            raise OSError("disk full")
        replace(a, b)

    monkeypatch.setattr(pkg, "_make", make)
    monkeypatch.setattr(pkg.os, "replace", failing)
    with pytest.raises(OSError):
        call("pair.package", notch(), out)
    assert names(out) == []


# ---------------------------------------------------------------- outline and clear

def test_outline_answers_the_outline_per_shape_without_files(tmp_path):
    doc = notch()
    del doc["base_thickness"], doc["plug_thickness"]     # the outline does not need the boards
    doc["unknown"] = True
    steps: list = []
    answer = valid(call("pair.outline", doc, tmp_path, steps))
    assert answer["ok"] and answer["tip_mm"] == 0.2 and answer["needed_mm"] == 0.3
    assert [s["source_id"] for s in answer["shapes"]] == ["notch"]
    assert {f["code"]: f["severity"] for f in answer["findings"]} == {"pair.outline.small": "info",
                                                                       "pair.outline.passes": "info"}
    assert answer["findings"][0]["shape_id"] == "notch" and answer["artefacts"] == []
    assert steps and names(tmp_path) == []


def test_outline_of_a_line_too_thin_says_what_it_loses():
    doc = notch()
    doc["regions"].append({"label": "Hair", "source_id": "path7", "outer": [[60, 20], [75, 20], [75, 20.25], [60, 20.25]]})
    answer = valid(call("pair.outline", doc))
    gone = [f for f in answer["findings"] if f["code"] == "pair.outline.gone"]
    assert gone and gone[0]["shape_id"] == "path7" and gone[0]["severity"] == "warning"
    assert any(f["severity"] == "warning" and f.get("shape_id") == "path7" and f["code"] == "pair.feature_too_thin"
               for f in answer["findings"])    # why the pair refuses the drawing as it is


def test_clear_removes_the_pairs_files_and_stale_stages_only(tmp_path):
    out = tmp_path / "out"
    earlier_run(out)
    answer = valid(call("pair.clear", {}, out))
    assert answer["ok"] and "notch_01_pocket_flat-4mm-2f.nc" in answer["removed"] and "old_extra.txt" in answer["removed"]
    assert names(out) == ["notes.txt", "other.nc"]
    assert valid(call("pair.clear", {}, tmp_path / "missing"))["removed"] == []


# ---------------------------------------------------------------- package: success (slow)

@pytest.fixture(scope="module")
def made(tmp_path_factory):
    out = tmp_path_factory.mktemp("pair") / "out"
    earlier_run(out)
    doc = copy.deepcopy(notch())
    doc["host_extra"] = "ignored"
    steps: list = []
    return call("pair.package", doc, out, steps), out, steps


def test_package_makes_the_golden_pair(made):
    answer, out, steps = made
    valid(answer)
    assert answer["ok"] and answer["findings"] == []
    routers = [a for a in answer["artefacts"] if a["role"] == "router"]
    assert [a["name"] for a in routers] == ROUTERS and [a["order"] for a in routers] == [1, 2, 3, 4]
    assert [a["board"] for a in routers] == ["pocket"] * 2 + ["plug"] * 2
    for a in routers:
        golden = gzip.decompress((GOLDEN / f"expected_{a['name'][len('notch_'):]}.gz").read_bytes())
        assert (out / a["name"]).read_bytes() == golden
    for a in answer["artefacts"]:
        assert hashlib.sha256((out / a["name"]).read_bytes()).hexdigest() == a["sha256"]
    roles = {a["name"]: a["role"] for a in answer["artefacts"]}
    assert roles["SETUP.md"] == "setup" and roles["pair_preview.png"] == "preview" and roles["pair.json"] == "input"
    assert answer["artefacts"][-1]["name"] == "result.json"
    assert names(out) == sorted([*roles, "notes.txt", "other.nc"])     # nothing of the earlier run, no stage
    assert answer["depths"]["pocket_mm"] == 3.0 and answer["fit"]["glue_gap_mm"] == 0.2
    assert answer["minutes"] == pytest.approx(sum(a["minutes"] for a in routers), abs=0.11)
    assert answer["board_minutes"]["pocket"] + answer["board_minutes"]["plug"] == pytest.approx(answer["minutes"], abs=0.11)
    assert "host_extra" not in json.loads((out / "pair.json").read_text())      # the strict reader takes it again
    read_inlay(json.loads((out / "pair.json").read_text()))
    assert pkg.changed_files(out) == []
    checked = [c for s, c in steps if s.startswith("Checking notch_")]
    assert checked == ["flat-4mm-2f", "v-30deg-1f"] * 2
    assert [s for s, _ in steps][-1] == "Writing the files"
