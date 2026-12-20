"""The external contracts' JSON Schemas (`gcodile/data/schemas/`, roadmap phase 1b) and project.json's version.

The writers' own tests validate what they really write: the package result and the progress lines in
tests/test_package.py, the inlay result and pair.json in tests/test_inlay_package.py, the settings answer in
tests/test_settings.py. Here: every schema is valid Draft 2020-12 and ships; project.json as saved by both kinds of
project, the committed projects and the inlay fixtures validate; the schemas list exactly the fields the dataclasses
have; and the version policy of project.json.
"""
import dataclasses
import json
import re
from pathlib import Path

import jsonschema
import pytest
from jsonschema import Draft202012Validator
from test_workflow import picture

from gcodile import plate, plate_layers, plate_service
from gcodile import workflow as wf
from gcodile.model import CONTRACT_SCHEMAS, load_schema

ROOT = Path(__file__).resolve().parents[1]


def valid(name: str, data) -> None:
    """Validate JSON-shaped `data` (as it would be read back) against the shipped schema `name`."""
    Draft202012Validator(load_schema(name)).validate(json.loads(json.dumps(data)))


def test_every_contract_schema_ships_and_is_draft_2020_12():
    shipped = {p.name for p in (ROOT / "gcodile" / "data" / "schemas").glob("*.schema.json")}
    assert {f"{n}.schema.json" for n in CONTRACT_SCHEMAS} <= shipped
    for name in CONTRACT_SCHEMAS:
        schema = load_schema(name)
        Draft202012Validator.check_schema(schema)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert schema["$id"].endswith(f"/{name}.schema.json")
    assert "data/schemas/*.json" in (ROOT / "pyproject.toml").read_text()


def test_pair_fixtures_validate_and_the_schema_refuses_what_the_reader_refuses():
    pair = json.loads((ROOT / "tests" / "fixtures" / "inlay-notch.json").read_text())
    valid("pair", pair)
    valid("pair", {**pair, "base_thickness": 0, "plug_thickness": 0})   # the extension's --outline pair (ic.outline_data)
    valid("pair", json.loads((ROOT / "tests" / "golden" / "notch-inlay-nc" / "inlay_spec.json").read_text())["pair"])
    for bad in ({**pair, "version": 2}, {**pair, "colour": "red"}, {**pair, "regions": []},
                {**pair, "regions": [{"outer": [[0, 0], [1, 0], [1, 1]], "depth": 2}]}):
        with pytest.raises(jsonschema.ValidationError):
            valid("pair", bad)


def full_image_project(tmp_path) -> wf.Project:
    p = wf.create(tmp_path / "img", image=picture(tmp_path / "in.png"), width=150)
    wf.add_object(p, "text:HI", 0, size=12, face=["engrave"])
    wf.set_layer(p, 0, offset="1,2")
    return wf.load(p.folder)


def full_plate(tmp_path) -> plate.Plate:
    p = plate.create(tmp_path / "plate", width=200, length=120, thickness=8)
    plate_service.set_plate(p, measured=8.2)
    plate.add_object(p, "text:HI", x=135, y=80, size=30, colour="C03")
    plate_layers.add_layer(p)
    return plate.load(p.folder)


def test_saved_project_json_of_both_kinds_validates_and_carries_the_version(tmp_path):
    img = full_image_project(tmp_path)
    data = json.loads((img.folder / wf.STATE).read_text())
    assert data["version"] == wf.VERSION == 1 and next(iter(data)) == "version"
    assert data["layers"] and data["objects"] and data["shapes"] is not None
    valid("project", data)
    pl = full_plate(tmp_path)
    data = json.loads((pl.folder / wf.STATE).read_text())
    assert list(data)[:2] == ["kind", "version"] and data["version"] == 1 and data["layers"]
    valid("project", data)
    with pytest.raises(jsonschema.ValidationError):   # a plate's keys are not an image project's
        valid("project", {**data, "kind": "image"})


def test_committed_project_json_files_validate():
    found = sorted(ROOT.glob("projects/*/project.json"))
    assert found
    for path in found:
        valid("project", json.loads(path.read_text()))


@pytest.mark.parametrize("which, classes", [
    ("image", {"": wf.Project, "trace": wf.TraceSettings, "mill": wf.MillSettings, "laser": wf.LaserSettings}),
    ("plate", {"": plate.Plate, "stock": plate.PlateStock, "mill": plate.PlateMill, "laser": plate.PlateLaser}),
])
def test_project_schema_lists_exactly_the_dataclass_fields(which, classes):
    """A field added to the state without the schema (or the other way round) fails here: the contract is frozen."""
    defs = load_schema("project")["$defs"]
    top = defs[which]["properties"]
    for key, cls in classes.items():
        props = top if not key else top[key]["properties"]
        names = {f.name for f in dataclasses.fields(cls)} - {"folder"}
        assert set(props) - {"version"} == names, (which, key)
    items = {"image_layer": wf.LayerSpec, "image_object": wf.ObjectSpec, "plate_colour": plate.Colour,
             "plate_object": plate.PlateObject, "plate_layer": plate.PlateLayer}
    for name, cls in items.items():
        if name.startswith(which):
            assert set(defs[name]["properties"]) == {f.name for f in dataclasses.fields(cls)}, name


def test_project_without_a_version_loads_as_version_1(tmp_path):
    img = full_image_project(tmp_path)
    path = img.folder / wf.STATE
    data = json.loads(path.read_text())
    del data["version"]
    path.write_text(json.dumps(data))
    assert wf.load(img.folder).layers == img.layers
    wf.load(img.folder).save()
    assert json.loads(path.read_text())["version"] == 1
    pl = full_plate(tmp_path)
    path = pl.folder / wf.STATE
    data = json.loads(path.read_text())
    del data["version"]
    path.write_text(json.dumps(data))
    assert plate.load(pl.folder).layers == pl.layers


@pytest.mark.parametrize("version, sentence", [
    (2, "is version 2 of project.json, made by a newer gcodile; this one reads version 1. Update gcodile"),
    ("1", "'version' must be a whole number from 1, not '1'"),
    (0, "'version' must be a whole number from 1, not 0"),
    (True, "'version' must be a whole number from 1, not True"),
])
def test_project_of_another_version_is_one_sentence(tmp_path, version, sentence):
    img = full_image_project(tmp_path)
    pl = full_plate(tmp_path)
    for folder, load in ((img.folder, wf.load), (pl.folder, plate.load)):
        path = folder / wf.STATE
        path.write_text(json.dumps({**json.loads(path.read_text()), "version": version}))
        with pytest.raises(wf.WorkflowError, match=re.escape(sentence)):
            load(folder)
