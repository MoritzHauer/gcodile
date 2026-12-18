"""Plain-data model (`gcodile.model`), JSON Schemas, round-trips, and canonical finding-code registry."""
from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest
from jsonschema import Draft202012Validator
from shapely.geometry import GeometryCollection, LineString, box

from gcodile import check, gcode, inlay_model
from gcodile.config import Stock, load_machine, load_materials, load_tools, machine_ids
from gcodile.job import Job, resolved
from gcodile.model import (
    FINDING_CODES,
    LEGACY_ALIASES,
    DrawingPreview,
    Finding,
    InputError,
    JobSpec,
    LibraryData,
    Machine,
    Material,
    Move,
    PathSet,
    PocketSpec,
    Polygon2D,
    PostContext,
    ProfileSpec,
    Provenance,
    Region,
    Ring2D,
    StockData,
    TabsSpec,
    Tool,
    Toolpath,
    ToolpathPreview,
    TraceSpec,
    VCarveSpec,
    VEngraveSpec,
    VerifiedFileSummary,
    VProfile,
    canonical_code,
    findings_schema,
    from_dict,
    is_known_code,
    load_findings_schema,
    load_model_schema,
    model_schema,
    operation_from_dict,
    to_dict,
)
from gcodile.vcarve import VCarve

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "gcodile" / "model"
FORBIDDEN_IMPORTS = {"config", "inlay_model", "problems", "shapely", "numpy"}


def _validate_def(schema: dict, def_name: str, instance: dict) -> None:
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"}
    Draft202012Validator(sub).validate(instance)


# ---------------------------------------------------------------- isolation and layering

def test_model_package_has_no_forbidden_imports():
    """`gcodile/model/` uses only the standard library: no config, inlay_model, problems, shapely, or numpy."""
    for py in sorted(MODEL_DIR.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in FORBIDDEN_IMPORTS, f"{py.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    assert top not in FORBIDDEN_IMPORTS, f"{py.name} imports from {node.module}"
                elif node.level >= 2 and node.module:
                    top = node.module.split(".")[0]
                    assert top not in FORBIDDEN_IMPORTS, f"{py.name} imports from {'.' * node.level}{node.module}"


def test_stock_data_resolves_preset_without_io():
    mats = {"multiplex": Material("multiplex", "Multiplex", "wood", (3.0, 4.0, 8.0), (600.0, 1000.0))}
    s = StockData(100.0, 60.0, 8.0, material="multiplex")
    assert s.resolve_preset(mats) == "wood"
    assert StockData(100.0, 60.0, 8.0, material="foam").resolve_preset(mats) == "foam"
    assert isinstance(Stock(100.0, 60.0, 8.0, material="multiplex"), StockData)
    assert Stock(100.0, 60.0, 8.0, material="multiplex").resolve_preset(load_materials()) == "wood"


def test_vprofile_model_and_inlay_subclass():
    tools = load_tools("mill")
    p_model = VProfile.from_tool(tools["v-60deg-1f"])
    p_inlay = inlay_model.VProfile.from_tool(tools["v-60deg-1f"])
    assert isinstance(p_inlay, VProfile)
    assert p_model.usable_depth == pytest.approx(p_inlay.usable_depth)
    assert p_model.depth_for_width(1.0) == pytest.approx(p_inlay.depth_for_width(1.0))
    assert p_inlay.kernel(p_inlay.r0 + 0.5) == pytest.approx(0.5 / p_inlay.tan)

    bad_flat = tools["flat-4mm-2f"]
    with pytest.raises(InputError) as e_model:
        VProfile.from_tool(bad_flat)
    assert e_model.value.code == "VBIT_TIP_UNSUPPORTED"
    assert not isinstance(e_model.value, inlay_model.InlayProblem)

    with pytest.raises(inlay_model.InlayProblem) as e_inlay:
        inlay_model.VProfile.from_tool(bad_flat)
    assert e_inlay.value.code == "VBIT_TIP_UNSUPPORTED"


# ---------------------------------------------------------------- JSON Schemas and round-trips

def test_shipped_schemas_match_builders_and_are_valid_draft_2020_12():
    ms = load_model_schema()
    fs = load_findings_schema()
    Draft202012Validator.check_schema(ms)
    Draft202012Validator.check_schema(fs)
    assert ms == model_schema()
    assert fs == findings_schema()


def model_samples() -> tuple[list[tuple[str, type, object]], JobSpec, Finding]:
    """One instance of every model type as `(schema $def, class, instance)`, plus the job and the finding.

    Shared with `tests/test_native.py`, which sends the same `to_dict()` payloads through the Rust model.
    """
    ring = Ring2D(((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0)))
    hole = Ring2D(((10.0, 10.0), (20.0, 10.0), (20.0, 20.0), (10.0, 20.0)))
    poly = Polygon2D(outer=ring, holes=(hole,))
    reg = Region((poly,))
    paths = PathSet((((5.0, 5.0), (35.0, 5.0)),))
    stock = StockData(100.0, 80.0, 12.0, material="multiplex", origin=(2.0, 3.0))
    machine = load_machine("shapeoko-3-xxl")
    tools = load_tools("mill")
    mats = load_materials()
    tool = tools["v-60deg-1f"]
    vprof = VProfile.from_tool(tool)
    move = Move(10.0, 20.0, -1.5, 800.0)
    rapid = Move(10.0, 20.0, 5.0, None)
    finding = Finding("WARNING", "removes 1.00 mm at once", "check.cut.too_deep", 1.0)
    tp = Toolpath(tool.id, 18000, [rapid, move], "carve", [finding])
    post_ctx = PostContext("sample", machine, stock, tool, air_frame=True, arcs=True, precision=5)
    lib = LibraryData(machine, tools, mats)
    prov = Provenance("mm/min, ESTIMATE", "ESTIMATE")

    ops = (
        ProfileSpec(poly, "flat-4mm-2f", 12.8, tabs=TabsSpec(4, 6.0, 1.5), label="outer"),
        PocketSpec(reg, "flat-4mm-2f", 4.0, clearance=reg, label="tray"),
        TraceSpec(paths, "flat-2mm-2f", 1.0, label="score"),
        VCarveSpec(reg, PathSet(()), "v-60deg-1f", 2.5, clearing=("flat-4mm-2f",), label="title"),
        VEngraveSpec(reg, paths, "v-60deg-1f", width=1.2, max_depth=2.0, label="border"),
    )
    job = JobSpec("sign", "shapeoko-3-xxl", stock, ops, notes=("check zero",), arcs=True, tool_order=("flat-4mm-2f",))
    summary = VerifiedFileSummary("sign.nc", "v-60deg-1f", 18000, 4.2, (finding,))
    draw_prev = DrawingPreview(stock, (("outer", reg),))
    tp_prev = ToolpathPreview("v-60deg-1f", (rapid, move))

    cases: list[tuple[str, type, object]] = [
        ("Ring2D", Ring2D, ring),
        ("Polygon2D", Polygon2D, poly),
        ("Region", Region, reg),
        ("PathSet", PathSet, paths),
        ("Provenance", Provenance, prov),
        ("MillSpec", type(machine.mill), machine.mill),
        ("Machine", Machine, machine),
        ("Material", Material, mats["multiplex"]),
        ("StockData", StockData, stock),
        ("Preset", type(tool.presets["wood"]), tool.presets["wood"]),
        ("Tool", Tool, tool),
        ("Move", Move, move),
        ("Move", Move, rapid),
        ("Finding", Finding, finding),
        ("Toolpath", Toolpath, tp),
        ("PostContext", PostContext, post_ctx),
        ("LibraryData", LibraryData, lib),
        ("VProfile", VProfile, vprof),
        ("TabsSpec", TabsSpec, TabsSpec()),
        ("ProfileSpec", ProfileSpec, ops[0]),
        ("PocketSpec", PocketSpec, ops[1]),
        ("TraceSpec", TraceSpec, ops[2]),
        ("VCarveSpec", VCarveSpec, ops[3]),
        ("VEngraveSpec", VEngraveSpec, ops[4]),
        ("JobSpec", JobSpec, job),
        ("VerifiedFileSummary", VerifiedFileSummary, summary),
        ("DrawingPreview", DrawingPreview, draw_prev),
        ("ToolpathPreview", ToolpathPreview, tp_prev),
    ]
    return cases, job, finding


def test_every_model_type_validates_and_roundtrips() -> None:
    ms = load_model_schema()
    fs = load_findings_schema()
    cases, job, finding = model_samples()
    ops = job.operations

    for def_name, cls, inst in cases:
        raw = json.loads(json.dumps(to_dict(inst)))
        _validate_def(ms, def_name, raw)
        assert from_dict(cls, raw) == inst

    # Root of model.schema.json validates JobSpec directly
    Draft202012Validator(ms).validate(json.loads(json.dumps(to_dict(job))))
    # OperationSpec union validates and round-trips every operation variant
    for op in ops:
        raw_op = json.loads(json.dumps(to_dict(op)))
        _validate_def(ms, "OperationSpec", raw_op)
        assert operation_from_dict(raw_op) == op
    # Root of findings.schema.json validates canonical Finding and rejects unregistered codes
    Draft202012Validator(fs).validate(json.loads(json.dumps(to_dict(finding))))
    with pytest.raises(jsonschema.ValidationError):
        Draft202012Validator(fs).validate({"level": "ERROR", "text": "x", "code": "NOT_A_CODE", "value": None})


def test_every_shipped_machine_tool_and_material_roundtrips_and_validates():
    ms = load_model_schema()
    for mid in machine_ids():
        m = load_machine(mid)
        raw = json.loads(json.dumps(to_dict(m)))
        _validate_def(ms, "Machine", raw)
        assert from_dict(Machine, raw) == m
    for tid, tool in load_tools("mill").items():
        raw = json.loads(json.dumps(to_dict(tool)))
        _validate_def(ms, "Tool", raw)
        assert from_dict(Tool, raw) == tool
        assert tool.id == tid
    for mid, mat in load_materials().items():
        raw = json.loads(json.dumps(to_dict(mat)))
        _validate_def(ms, "Material", raw)
        assert from_dict(Material, raw) == mat
        assert mat.id == mid


# ---------------------------------------------------------------- finding-code registry

def test_finding_code_registry_consistency_and_aliases():
    non_empty_aliases = [alias for alias in FINDING_CODES.values() if alias]
    assert len(non_empty_aliases) == len(set(non_empty_aliases))
    assert len(LEGACY_ALIASES) == len(non_empty_aliases)
    for canonical, legacy in FINDING_CODES.items():
        assert is_known_code(canonical)
        assert canonical_code(canonical) == canonical
        if legacy:
            assert canonical_code(legacy) == canonical
    assert canonical_code("CUT_TOO_DEEP") == "check.cut.too_deep"
    assert canonical_code("UNCHECKED_CODE") == "check.gcode.unchecked"
    assert canonical_code("VCARVE_OPEN_PATH") == "build.vcarve.open_path"
    assert canonical_code("VCARVE_EMPTY") == "build.vcarve.empty"
    assert canonical_code("VCARVE_THIN_SKIPPED") == "build.vcarve.thin_skipped"
    assert canonical_code("INPUT") == "job.input"
    # Every InlayProblem message key has a registered alias
    for key in inlay_model.MESSAGES:
        assert key in LEGACY_ALIASES, f"inlay_model.MESSAGES key {key!r} missing from FINDING_CODES"
        assert is_known_code(canonical_code(key))


def test_every_check_and_vcarve_finding_has_a_registered_canonical_code() -> None:
    fs = load_findings_schema()
    validator = Draft202012Validator(fs)
    machine = load_machine("shapeoko-3-xxl")
    gcode_spindle = replace(machine, mill=replace(machine.as_mill(), spindle_control="gcode", arcs=False))
    tools = load_tools("mill")
    flat = tools["flat-4mm-2f"]
    vbit = tools["v-60deg-1f"]
    stock = Stock(100, 100, 6, material="multiplex")
    hdr = "G21 G90 G17 G94\nG0 Z5\n"

    samples: list[list[Finding]] = [
        # Normal pass (flat & vbit)
        check.check(gcode.parse(hdr + "G0 X10 Y10\nG1 Z-1 F300\nG1 X40 F500\nG0 Z5\nM2\n"),
                    machine, stock, flat, flat.preset("wood")),
        check.check(gcode.parse(hdr + "G0 X10 Y10\nG1 Z-0.4 F50\nG1 X40 F180\nG0 Z5\nM2\n"),
                    machine, stock, vbit, vbit.preset("wood")),
        # Empty / missing G21 / G20 / G91 / long line / unchecked strict code
        check.check(gcode.parse("G20\nG91\n(" + "x" * 70 + ")\nG54\n", strict=True), machine, stock, flat),
        # Arcs unsupported + gcode spindle missing + out-of-range S + not ending at safe Z
        check.check(gcode.parse(hdr + "G0 X10 Y10\nG1 Z-1 F300\nG3 X30 Y10 I10 J0 F500\nG1 Z-1\n"),
                    gcode_spindle, stock, flat, flat.preset("wood")),
        check.check(gcode.parse(hdr + "M3 S1000\nG0 X10 Y10\nG1 Z-1 F300\nG1 X40 F500\nG0 Z5\n"),
                    gcode_spindle, stock, flat, flat.preset("wood")),
        # Bounds, clamp area, spoilboard, flute length, vbit usable depth, rapid in material, stock edge, feeds, plunges
        check.check(gcode.parse(hdr + "G0 X-5 Y10\nG0 Z-1\nG1 X900 Z-25 F5000\nG1 Z-26\n"),
                    machine, Stock(950, 100, 6), flat, flat.preset("wood")),
        check.check(gcode.parse(hdr + "G0 X10 Y10\nG1 Z-3 F50\nG1 X40 F180\nG0 Z5\n"),
                    machine, stock, vbit, vbit.preset("wood")),
        # Flat cut too deep + thin floor + edge reach + above preset feed/plunge
        check.check(gcode.parse(hdr + "G0 X1 Y20\nG1 Z-5.7 F500\nG1 X60 F1500\nG0 Z5\n"),
                    machine, stock, flat, flat.preset("wood")),
        # G1 without feed
        check.check(gcode.parse(hdr + "G0 X10 Y10\nG1 Z-1\nG0 Z5\n"), machine, stock, flat),
    ]

    # VCarve findings (thin skipped + open path)
    region = GeometryCollection([
        box(5, 5, 5.15, 35),
        box(10, 5, 18, 35),
        LineString([(25, 5), (35, 10)]),
    ])
    op = VCarve(region, "v-60deg-1f", 2.0, clear_floor=False)
    job = resolved(Job("vc", machine, Stock(50, 50, 12, material="multiplex"), [op]))
    samples.append(op.plan(job).toolpaths[-1].findings)

    seen_codes: set[str] = set()
    for found in samples:
        assert found
        for item in found:
            assert item.code, f"Finding emitted with empty code: {item!r}"
            assert is_known_code(item.code), f"Unregistered finding code {item.code!r} on {item!r}"
            validator.validate(to_dict(item))
            seen_codes.add(item.code)

    # Ensure we exercised both check.* and build.* codes
    assert "check.cut.too_deep" in seen_codes
    assert "check.gcode.unchecked" in seen_codes
    assert "check.spindle.out_of_range" in seen_codes
    assert "build.vcarve.open_path" in seen_codes
    assert "build.vcarve.thin_skipped" in seen_codes
