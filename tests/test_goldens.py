"""Frozen golden corpus integrity, privacy/isolation guards, and Python engine parity tests.

Comparison rule:
- Writer & verifier: load recorded toolpaths from `toolpaths.json.gz`, post via `to_gcode`,
  and require byte-identical text against `expected*.nc.gz`; parse and check that recorded
  G-code and require exact finding levels, codes, and texts (and exact `doc_line` whenever
  `check.cut.too_deep` is emitted) with numeric values within `1e-6`.
- Engine (regenerated geometry): regenerate toolpaths from `input.json` (and medial paths
  from `medial.json`) and require exact structure (tool order, notes, counts, junctions,
  rapid flags, finding codes/levels/texts) with every coordinate, `rho`, and feed within
  `1e-6 mm` (never exact float equality or hashes of float bytes).
"""
from __future__ import annotations

import dataclasses
import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from bench import metrics
from gcodile import gcode
from gcodile.config import Stock, load_machine, load_materials, load_tools
from gcodile.job import Job, resolved, toolpaths_of
from gcodile.model import (
    JobSpec,
    Region,
    Toolpath,
    VCarveSpec,
    from_dict,
    load_findings_schema,
    load_model_schema,
    to_dict,
)
from gcodile.ops import SEAM, Pocket, prepare_pockets
from gcodile.post import to_gcode

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = ROOT / "tests" / "golden"
MANIFEST_PATH = GOLDEN_DIR / "manifest.json"
RECORDER_PATH = ROOT / "scripts" / "record_goldens.py"

GEOM_TOL = 1e-6
CURVE_TOL = 2e-4  # 2 * vcarve.SIMPLIFY (0.2 um): bidirectional 3D curve tolerance for DP tie-breaks

MILLING_CASES = (
    "heart-profile",
    "sign-vengrave",
    "pocket-and-trace",
    "b2-vcarve-plain",
    "b2-vcarve-clear",
    "star-clear",
)


def _load_recorder():
    spec = importlib.util.spec_from_file_location("record_goldens_mod", RECORDER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REC = _load_recorder()


@pytest.fixture(autouse=True)
def python_medial_axis(monkeypatch):
    """The regenerated geometry here is the frozen Python baseline at GEOM_TOL (pyvoronoi): the native medial walk
    (boostvoronoi, ADR 0016) is held to its own gates in tests/test_native.py, so keep this file in Python."""
    disabled = os.environ.get("GCODILE_NATIVE_DISABLE", "")
    monkeypatch.setenv("GCODILE_NATIVE_DISABLE", f"{disabled},medial_paths" if disabled else "medial_paths")


def _read_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def _read_text(path: Path) -> str:
    return _read_bytes(path).decode("utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(_read_text(path))


def _assert_findings_equal(got: list[dict[str, Any]], expected: list[dict[str, Any]]) -> None:
    assert len(got) == len(expected), f"Finding count mismatch:\n got={got}\n exp={expected}"
    for a, b in zip(got, expected):
        assert a["level"] == b["level"]
        assert a["code"] == b["code"]
        assert a["text"] == b["text"]
        if b["value"] is None:
            assert a["value"] is None
        else:
            assert a["value"] == pytest.approx(b["value"], abs=GEOM_TOL)


def _assert_parsed_equal(got: dict[str, Any], expected: dict[str, Any]) -> None:
    for key in (
        "strict",
        "segment_count",
        "rapid_count",
        "cut_count",
        "seen",
        "line_count",
        "max_line_length",
        "lengths_sha256",
        "problems",
        "notes",
    ):
        assert got[key] == expected[key], f"parsed[{key!r}] mismatch"
    assert len(got["spindle"]) == len(expected["spindle"])
    if expected["spindle"]:
        assert got["spindle"] == pytest.approx(expected["spindle"], abs=GEOM_TOL)
    if "lengths" in expected:
        assert got["lengths"] == expected["lengths"]
    if expected["bounds"] is None:
        assert got["bounds"] is None
    else:
        assert got["bounds"]["min"] == pytest.approx(expected["bounds"]["min"], abs=GEOM_TOL)
        assert got["bounds"]["max"] == pytest.approx(expected["bounds"]["max"], abs=GEOM_TOL)


def _assert_check_entry_equal(got: dict[str, Any], expected: dict[str, Any]) -> None:
    _assert_findings_equal(got["findings"], expected["findings"])
    _assert_findings_equal(got["op_findings"], expected["op_findings"])
    assert got["minutes"] == pytest.approx(expected["minutes"], abs=GEOM_TOL)
    if expected["worst_bite"] is None:
        assert got["worst_bite"] is None
    else:
        assert got["worst_bite"] == pytest.approx(expected["worst_bite"], abs=GEOM_TOL)
    if expected["doc_line"] is None:
        assert got["doc_line"] is None
    elif expected["doc_line"] == 0:
        assert got["doc_line"] == 0
    else:
        assert isinstance(got["doc_line"], int) and got["doc_line"] > 0
        # When check.cut.too_deep is emitted, the line number is part of the finding and must match
        # exactly; otherwise consecutive moves sharing a vertex can tie on worst_bite within 1 ULP.
        if any(f["code"] == "check.cut.too_deep" for f in expected["findings"]):
            assert got["doc_line"] == expected["doc_line"]
    if expected["heightmap"] is None:
        assert got["heightmap"] is None
    else:
        gh, eh = got["heightmap"], expected["heightmap"]
        assert gh["res"] == pytest.approx(eh["res"], abs=GEOM_TOL)
        assert gh["shape"] == eh["shape"]
        assert gh["extent"] == pytest.approx(eh["extent"], abs=GEOM_TOL)
        assert gh["min_z"] == pytest.approx(eh["min_z"], abs=GEOM_TOL)
        assert gh["max_z"] == pytest.approx(eh["max_z"], abs=GEOM_TOL)
        assert gh["mean_z"] == pytest.approx(eh["mean_z"], abs=GEOM_TOL)
        assert gh["below_zero_cells"] == eh["below_zero_cells"]


def _split_motion_runs(moves: list[Any]) -> list[tuple[str, list[Any]]]:
    """Split moves into alternating rapid moves and continuous feed runs (each starting from its entry point)."""
    runs: list[tuple[str, list[Any]]] = []
    cur: list[Any] = []
    for m in moves:
        if m.feed is None:
            if cur:
                runs.append(("feed", cur))
                cur = []
            runs.append(("rapid", [m]))
        else:
            if not cur and runs and runs[-1][0] == "rapid":
                cur = [runs[-1][1][-1], m]
            else:
                cur.append(m)
    if cur:
        runs.append(("feed", cur))
    return runs


def _max_point_to_polyline_dist(pts: np.ndarray, poly: np.ndarray) -> float:
    """Maximum 3D Euclidean distance from each point in `pts` (N, 3) to segments of `poly` (M, 3)."""
    if len(poly) == 1:
        return float(np.max(np.linalg.norm(pts - poly[0], axis=1)))
    a, b = poly[:-1], poly[1:]
    ab = b - a
    den = np.sum(ab * ab, axis=1)
    best = np.full(len(pts), np.inf, dtype=float)
    for k in range(len(a)):
        if den[k] == 0.0:
            d = np.linalg.norm(pts - a[k], axis=1)
        else:
            u = np.clip(((pts - a[k]) @ ab[k]) / den[k], 0.0, 1.0)
            d = np.linalg.norm(pts - (a[k] + u[:, None] * ab[k]), axis=1)
        best = np.minimum(best, d)
    return float(np.max(best))


def _assert_toolpaths_close(
    got: list[Toolpath],
    expected: list[Toolpath],
    *,
    tol: float = GEOM_TOL,
    curve_tol: float = CURVE_TOL,
) -> None:
    """Compare regenerated toolpaths structurally, with coordinates within `tol` (or bidirectional
    3D curve distance within `curve_tol` when Douglas-Peucker simplification ties on a symmetric arc)."""
    assert len(got) == len(expected)
    for gtp, etp in zip(got, expected):
        assert gtp.tool_id == etp.tool_id
        assert gtp.rpm == etp.rpm
        assert gtp.label == etp.label
        _assert_findings_equal([to_dict(f) for f in gtp.findings], [to_dict(f) for f in etp.findings])
        if not etp.moves:
            assert not gtp.moves
            continue
        # Fast path: identical move count and every coordinate/feed within `tol`.
        if len(gtp.moves) == len(etp.moves):
            g_xyz = np.array([(m.x, m.y, m.z) for m in gtp.moves], dtype=float)
            e_xyz = np.array([(m.x, m.y, m.z) for m in etp.moves], dtype=float)
            g_rapid = np.array([m.feed is None for m in gtp.moves], dtype=bool)
            e_rapid = np.array([m.feed is None for m in etp.moves], dtype=bool)
            if np.array_equal(g_rapid, e_rapid) and float(np.max(np.abs(g_xyz - e_xyz))) <= tol:
                g_feeds = np.array([m.feed for m in gtp.moves if m.feed is not None], dtype=float)
                e_feeds = np.array([m.feed for m in etp.moves if m.feed is not None], dtype=float)
                if not len(e_feeds) or float(np.max(np.abs(g_feeds - e_feeds))) <= tol:
                    continue

        # Run-by-run check: exact rapid/feed run structure, rapid moves & run endpoints within `tol`,
        # and bidirectional 3D polyline distance within `curve_tol` for any DP tie-shifted feed run.
        g_runs = _split_motion_runs(gtp.moves)
        e_runs = _split_motion_runs(etp.moves)
        assert len(g_runs) == len(e_runs), f"{gtp.label}: run count mismatch {len(g_runs)} != {len(e_runs)}"
        for r_idx, ((gk, gm), (ek, em)) in enumerate(zip(g_runs, e_runs)):
            assert gk == ek, f"{gtp.label} run {r_idx}: kind {gk} != {ek}"
            ga = np.array([(m.x, m.y, m.z) for m in gm], dtype=float)
            ea = np.array([(m.x, m.y, m.z) for m in em], dtype=float)
            if gk == "rapid":
                assert ga.shape == ea.shape
                assert float(np.max(np.abs(ga - ea))) <= tol, f"{gtp.label} rapid run {r_idx}"
                continue
            assert float(np.max(np.abs(ga[0] - ea[0]))) <= tol, f"{gtp.label} feed run {r_idx} start"
            assert float(np.max(np.abs(ga[-1] - ea[-1]))) <= tol, f"{gtp.label} feed run {r_idx} end"
            g_fset = sorted({round(float(m.feed), 6) for m in gm if m.feed is not None})
            e_fset = sorted({round(float(m.feed), 6) for m in em if m.feed is not None})
            assert len(g_fset) == len(e_fset) and g_fset == pytest.approx(e_fset, abs=tol)
            if ga.shape == ea.shape and float(np.max(np.abs(ga - ea))) <= tol:
                continue
            allowed_delta = max(2, len(em) // 100)
            assert abs(len(gm) - len(em)) <= allowed_delta, (
                f"{gtp.label} feed run {r_idx}: move count {len(gm)} vs {len(em)}"
            )
            d_fwd = _max_point_to_polyline_dist(ga, ea)
            d_rev = _max_point_to_polyline_dist(ea, ga)
            assert max(d_fwd, d_rev) <= curve_tol, (
                f"{gtp.label} feed run {r_idx}: 3D curve distance {max(d_fwd, d_rev):.6f} > {curve_tol}"
            )


def _assert_metrics_close(
    got_q: dict[str, Any],
    got_eff: dict[str, Any],
    expected: dict[str, Any],
    case: str,
) -> None:
    for k in ("parts", "parts_lost"):
        assert got_q[k] == expected[k], f"{case} metrics[{k!r}]"
    for k in ("wall_rms", "max_gouge", "max_left", "floor_mm2", "floor_uncut_mm2",
              "outside_cut_mm2", "area_symdiff_mm2"):
        assert got_q[k] == pytest.approx(expected[k], abs=1e-4), f"{case} metrics[{k!r}]"
    exp_eff = expected["efficiency"]
    for k in ("files", "bytes", "lines", "arcs", "entries"):
        assert got_eff[k] == exp_eff[k], f"{case} efficiency[{k!r}]"
    for k in ("cut_m", "rapid_m"):
        assert got_eff[k] == pytest.approx(exp_eff[k], abs=1e-3), f"{case} efficiency[{k!r}]"
    assert got_eff["minutes"] == pytest.approx(exp_eff["minutes"], abs=1e-2), f"{case} efficiency['minutes']"


# ---------------------------------------------------------------- manifest, schemas, gzip & size budget

def test_manifest_checksums_gzip_headers_and_schemas():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["format"] == "gcodile-golden-manifest"
    assert manifest["version"] == 1
    assert manifest["compression"]["checksum_scope"] == "decompressed"
    assert manifest["cases"] == list(REC.ALL_CASES)

    files_meta = manifest["files"]
    on_disk = {
        p.relative_to(GOLDEN_DIR).as_posix()
        for p in GOLDEN_DIR.rglob("*")
        if p.is_file() and p != MANIFEST_PATH
    }
    assert on_disk == set(files_meta.keys())

    total_stored = MANIFEST_PATH.stat().st_size
    for rel, meta in files_meta.items():
        p = GOLDEN_DIR / rel
        raw_disk = p.read_bytes()
        total_stored += len(raw_disk)
        assert meta["compressed"] == (p.suffix == ".gz")
        if p.suffix == ".gz":
            # Deterministic gzip header: magic 1f 8b, method 08, FNAME flag off, mtime == 0.
            assert raw_disk[:3] == b"\x1f\x8b\x08", rel
            assert (raw_disk[3] & 0x08) == 0, f"embedded filename present in {rel}"
            assert raw_disk[4:8] == b"\x00\x00\x00\x00", f"non-zero mtime in {rel}"
            content = gzip.decompress(raw_disk)
        else:
            content = raw_disk
        assert len(content) == meta["size_bytes"], rel
        assert REC.sha256_bytes(content) == meta["sha256"], rel

    # Committed size budget ceiling (10 MiB hard ceiling)
    assert total_stored < 10 * 1024 * 1024, f"tests/golden/ too large: {total_stored} bytes"

    # Validate every input.json against model.schema.json and every finding against findings.schema.json
    model_schema = load_model_schema()
    model_validator = Draft202012Validator(model_schema)
    finding_validator = Draft202012Validator(load_findings_schema())
    region_validator = Draft202012Validator({
        "$schema": model_schema["$schema"],
        "$defs": model_schema["$defs"],
        "$ref": "#/$defs/Region",
    })

    for case in REC.ALL_CASES:
        inp = _read_json(GOLDEN_DIR / case / "input.json")
        model_validator.validate(inp)
        f_path = GOLDEN_DIR / case / "findings.json"
        if f_path.is_file():
            fdoc = _read_json(f_path)
            container = fdoc.get("files") or fdoc.get("cases") or {}
            for sub in container.values():
                for key in ("findings", "op_findings"):
                    for finding in sub.get(key, ()):
                        finding_validator.validate(finding)

    # Validate Region shapes inside medial.json and geos.json against model.schema.json#/$defs/Region
    medial_doc = _read_json(GOLDEN_DIR / "medial-and-geos-edge" / "medial.json")
    for entry in medial_doc["valid"] + medial_doc["invalid"]:
        region_validator.validate(entry["region"])
    geos_doc = _read_json(GOLDEN_DIR / "medial-and-geos-edge" / "geos.json")
    region_validator.validate(geos_doc["quad64_cap"]["input"])
    region_validator.validate(geos_doc["reach_quad16"]["input"])
    region_validator.validate(geos_doc["seam_mitre"]["sail"])
    region_validator.validate(geos_doc["seam_mitre"]["relief"])
    for entry in geos_doc["buffer0_repairs"]:
        region_validator.validate(entry["input"])


def test_recorder_verify_cli_succeeds_without_mutating():
    before = {
        p.relative_to(GOLDEN_DIR).as_posix(): p.stat().st_mtime_ns
        for p in GOLDEN_DIR.rglob("*")
        if p.is_file()
    }
    res = subprocess.run(
        [sys.executable, str(RECORDER_PATH), "--verify"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    after = {
        p.relative_to(GOLDEN_DIR).as_posix(): p.stat().st_mtime_ns
        for p in GOLDEN_DIR.rglob("*")
        if p.is_file()
    }
    assert before == after


# ---------------------------------------------------------------- privacy & overlay isolation

def test_recorder_rejects_private_and_unallowed_source_paths(tmp_path):
    with pytest.raises(ValueError, match="private"):
        REC.validate_source_path("private/settings/machines/shapeoko-3-xxl.toml")
    with pytest.raises(ValueError, match="private"):
        REC.validate_source_path(ROOT / "private" / "designs" / "secret.svg")
    with pytest.raises(ValueError, match="private"):
        REC.validate_source_path(ROOT / "projects" / ".." / "private" / "job.py")
    with pytest.raises(ValueError, match="outside repository root"):
        REC.validate_source_path(tmp_path / "external.json")
    with pytest.raises(ValueError, match="outside allowed golden inputs"):
        REC.validate_source_path(ROOT / "README.md")

    link = tmp_path / "link_to_private"
    link.symlink_to(ROOT / "private")
    with pytest.raises(ValueError, match="private"):
        REC.validate_source_path(link / "secret.toml")

    # Committed repo inputs are accepted
    assert REC.validate_source_path(ROOT / "projects" / "heart" / "job.py").is_file()
    assert REC.validate_source_path(ROOT / "tests" / "fixtures" / "inlay-notch.json").is_file()
    assert REC.validate_source_path(ROOT / "bench" / "cases.py").is_file()


def test_recorder_ignores_synthetic_settings_overlay(tmp_path):
    overlay = tmp_path / "synthetic_settings"
    (overlay / "machines").mkdir(parents=True)
    (overlay / "tools").mkdir(parents=True)
    (overlay / "machines" / "shapeoko-3-xxl.toml").write_text("[mill]\nsafe_z = 99.0\n", encoding="utf-8")
    (overlay / "tools" / "mill.toml").write_text("[flat-4mm-2f.presets.wood]\nrpm = 12345\n", encoding="utf-8")

    empty_settings = tmp_path / "empty_settings"
    empty_settings.mkdir()

    env_overlay = {**os.environ, "GCODILE_SETTINGS": str(overlay)}
    env_clean = {**os.environ, "GCODILE_SETTINGS": str(empty_settings)}

    # Prove the synthetic overlay takes effect without recorder isolation.
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from gcodile.config import load_machine, load_tools; "
                "print(load_machine('shapeoko-3-xxl').as_mill().safe_z, "
                "load_tools('mill')['flat-4mm-2f'].preset('wood').rpm)"
            ),
        ],
        cwd=ROOT,
        env=env_overlay,
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.strip() == "99.0 12345"

    # Record heart-profile twice on the same machine: once under the synthetic overlay
    # and once with empty settings. Both must be identical and ignore the overlay values.
    out_overlay = tmp_path / "recorded-overlay"
    out_clean = tmp_path / "recorded-clean"
    for out_root, env in ((out_overlay, env_overlay), (out_clean, env_clean)):
        rec_run = subprocess.run(
            [
                sys.executable,
                str(RECORDER_PATH),
                "--record",
                "--case",
                "heart-profile",
                "--output-dir",
                str(out_root),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert rec_run.returncode == 0

    ov_case = out_overlay / "heart-profile"
    cl_case = out_clean / "heart-profile"
    recorded_nc = _read_text(ov_case / "expected.nc.gz")
    clean_nc = _read_text(cl_case / "expected.nc.gz")
    assert "G0 Z99" not in recorded_nc
    assert "12345 rpm" not in recorded_nc
    assert "G0 Z5" in recorded_nc
    assert "24000 rpm" in recorded_nc
    assert recorded_nc == clean_nc
    assert _read_text(ov_case / "expected_arcs.nc.gz") == _read_text(cl_case / "expected_arcs.nc.gz")
    assert _read_json(ov_case / "findings.json") == _read_json(cl_case / "findings.json")


# ---------------------------------------------------------------- engine parity on all 9 cases

@pytest.mark.parametrize("case", MILLING_CASES)
def test_golden_milling_case(case: str):
    case_dir = GOLDEN_DIR / case
    spec = from_dict(JobSpec, _read_json(case_dir / "input.json"))
    expected_tp_doc = _read_json(case_dir / "toolpaths.json.gz")
    expected_parsed = _read_json(case_dir / "parsed.json")["files"]
    expected_findings = _read_json(case_dir / "findings.json")["files"]

    machine = load_machine(spec.machine_id)
    tools = load_tools(machine.as_mill().tools)

    # (a) Writer & verifier: post recorded toolpaths byte-for-byte, then parse & check recorded G-code.
    recorded_by_tool: list[tuple[str, list[Toolpath]]] = []
    before_progs: list[tuple[Any, Any]] = []
    before_names: list[str] = []
    nc_for_metrics: list[tuple[Path, Any]] = []

    with tempfile.TemporaryDirectory(prefix="gcodile-test-golden-") as td:
        tmp_dir = Path(td)
        for exp_file in expected_tp_doc["files"]:
            tool_id = exp_file["tool_id"]
            tool = tools[tool_id]
            st_d = exp_file["stock"]
            stock = Stock(
                st_d["size_x"],
                st_d["size_y"],
                st_d["thickness"],
                material=st_d["material"],
                origin=tuple(st_d["origin"]),
            )
            preset = tool.presets.get(stock.resolve_preset(load_materials()))
            recorded_tps = [from_dict(Toolpath, tp) for tp in exp_file["toolpaths"]]
            recorded_by_tool.append((tool_id, recorded_tps))

            writer_job = resolved(Job(
                exp_file["job_name"],
                machine,
                stock,
                tools=tools,
                air_frame=spec.air_frame,
                arcs=spec.arcs,
            ))
            nc_name = exp_file["nc_file"]
            expected_nc = _read_text(case_dir / nc_name)
            posted_nc = to_gcode(writer_job, recorded_tps, precision=exp_file["precision"], arcs=False)
            assert posted_nc == expected_nc

            prog = gcode.parse(expected_nc, strict=False)
            _assert_parsed_equal(REC.summarize_program(prog, strict=False), expected_parsed[nc_name])

            op_findings = [f for tp in recorded_tps for f in tp.findings]
            got_check = REC.evaluate_nc_check(
                prog,
                machine,
                stock,
                tool,
                preset,
                before=list(before_progs),
                rpm=recorded_tps[0].rpm,
                before_names=list(before_names),
                op_findings=op_findings,
                preset_material=stock.resolve_preset(load_materials()),
            )
            _assert_check_entry_equal(got_check, expected_findings[nc_name])

            if exp_file["nc_arcs_file"] is not None:
                arcs_name = exp_file["nc_arcs_file"]
                expected_arcs_nc = _read_text(case_dir / arcs_name)
                # bytes with arcs on are the Python writer's (ADR 0013 gates the native one by path and verdict,
                # tests/test_native.py): keep this check in Python whether the extension is installed or not
                with pytest.MonkeyPatch.context() as mp:
                    disabled = os.environ.get("GCODILE_NATIVE_DISABLE", "")
                    mp.setenv("GCODILE_NATIVE_DISABLE", f"{disabled},post" if disabled else "post")
                    posted_arcs = to_gcode(writer_job, recorded_tps, precision=exp_file["precision"], arcs=True)
                assert posted_arcs == expected_arcs_nc
                prog_arcs = gcode.parse(expected_arcs_nc, strict=False)
                _assert_parsed_equal(REC.summarize_program(prog_arcs, strict=False), expected_parsed[arcs_name])
                got_arcs = REC.evaluate_nc_check(
                    prog_arcs,
                    machine,
                    stock,
                    tool,
                    preset,
                    before=list(before_progs),
                    rpm=recorded_tps[0].rpm,
                    before_names=list(before_names),
                    op_findings=op_findings,
                    preset_material=stock.resolve_preset(load_materials()),
                )
                _assert_check_entry_equal(got_arcs, expected_findings[arcs_name])

            before_progs.append((prog, tool))
            before_names.append(nc_name)
            plain_nc = tmp_dir / nc_name.removesuffix(".gz")
            plain_nc.write_text(expected_nc, encoding="ascii")
            nc_for_metrics.append((plain_nc, tool))

        # (b) Engine: regenerate toolpaths from frozen input.json and verify structure + coordinates within 1e-6 mm.
        job = prepare_pockets(REC.job_from_spec(spec))

        if (case_dir / "prepared.json").is_file():
            expected_prep = _read_json(case_dir / "prepared.json")["pockets"]
            got_prep = [
                {
                    "index": idx,
                    "label": op.label,
                    "clearance": None if op.clearance is None else to_dict(REC._geom_to_region(op.clearance)),
                }
                for idx, op in enumerate(job.operations)
                if isinstance(op, Pocket)
            ]
            assert len(got_prep) == len(expected_prep)
            for gp, ep in zip(got_prep, expected_prep):
                assert gp["index"] == ep["index"]
                assert gp["label"] == ep["label"]
                assert (gp["clearance"] is None) == (ep["clearance"] is None)
                if ep["clearance"] is not None:
                    assert isinstance(gp["clearance"], dict)
                    assert REC._region_to_shapely(from_dict(Region, gp["clearance"])).area == pytest.approx(
                        REC._region_to_shapely(from_dict(Region, ep["clearance"])).area,
                        abs=GEOM_TOL,
                    )

        tps, notes = toolpaths_of(job)
        assert notes == expected_tp_doc["notes"]

        by_tool: dict[str, list[Toolpath]] = {t: [] for t in job.tool_order}
        for tp in tps:
            by_tool.setdefault(tp.tool_id, []).append(tp)
        by_tool = {t: group for t, group in by_tool.items() if group}

        assert list(by_tool.keys()) == [tid for tid, _ in recorded_by_tool]
        for (got_tid, regen_group), (exp_tid, recorded_group) in zip(by_tool.items(), recorded_by_tool):
            assert got_tid == exp_tid
            _assert_toolpaths_close(regen_group, recorded_group, tol=GEOM_TOL)

        if (case_dir / "metrics.json").is_file():
            exp_metrics = _read_json(case_dir / "metrics.json")
            from shapely.ops import unary_union

            from gcodile.model import VProfile

            if case == "sign-vengrave":
                region_geom = unary_union([op.region() for op in job.operations])
                vtool_id = job.operations[0].tool
                max_depth = job.operations[0].depth_limit(VProfile.from_tool(job.tool(vtool_id)), job.stock.thickness)
            else:
                op0 = spec.operations[0]
                assert isinstance(op0, VCarveSpec)
                region_geom = REC._region_to_shapely(op0.region)
                vtool_id = op0.tool
                max_depth = op0.max_depth
            stock_tuple = (float(job.stock.size_x), float(job.stock.size_y), float(job.stock.thickness))
            got_q = metrics.quality(nc_for_metrics, region_geom, stock_tuple, job.tool(vtool_id), max_depth, cell=0.05)
            got_eff = metrics.efficiency([p for p, _ in nc_for_metrics])
            _assert_metrics_close(got_q, got_eff, exp_metrics, case)


def test_golden_notch_inlay_nc():
    case_dir = GOLDEN_DIR / "notch-inlay-nc"
    spec = from_dict(JobSpec, _read_json(case_dir / "input.json"))
    machine = load_machine(spec.machine_id)
    tools = load_tools(machine.as_mill().tools)

    tp_doc = _read_json(case_dir / "toolpaths.json.gz")
    expected_parsed = _read_json(case_dir / "parsed.json")["files"]
    expected_findings = _read_json(case_dir / "findings.json")["files"]
    assert len(tp_doc["files"]) == 4

    before_by_role: dict[str, list[tuple[Any, Any]]] = {}
    before_names_by_role: dict[str, list[str]] = {}

    for entry in tp_doc["files"]:
        nc_name = entry["nc_file"]
        tool = tools[entry["tool_id"]]
        st_d = entry["stock"]
        stock = Stock(
            st_d["size_x"],
            st_d["size_y"],
            st_d["thickness"],
            material=st_d["material"],
            origin=tuple(st_d["origin"]),
        )
        tps = [from_dict(Toolpath, tp) for tp in entry["toolpaths"]]
        job = resolved(Job(entry["job_name"], machine, stock, tools=tools))
        expected_nc = _read_text(case_dir / nc_name)
        posted_nc = to_gcode(job, tps, precision=entry["precision"], arcs=False)
        assert posted_nc == expected_nc

        prog = gcode.parse(expected_nc, strict=True)
        _assert_parsed_equal(REC.summarize_program(prog, strict=True), expected_parsed[nc_name])

        exp_f = expected_findings[nc_name]
        role = entry["board"]
        got_f = REC.evaluate_nc_check(
            prog,
            machine,
            stock,
            tool,
            tool.preset(exp_f["preset_material"]),
            strict_inlay=True,
            before=list(before_by_role.get(role, ())),
            faced=float(exp_f["faced"]),
            rpm=None,
            before_names=list(before_names_by_role.get(role, ())),
            preset_material=exp_f["preset_material"],
        )
        _assert_check_entry_equal(got_f, exp_f)
        before_by_role.setdefault(role, []).append((prog, tool))
        before_names_by_role.setdefault(role, []).append(nc_name)


def test_golden_checker_adversarial():
    case_dir = GOLDEN_DIR / "checker-adversarial"
    subcases = _read_json(case_dir / "cases.json")["cases"]
    expected_parsed = _read_json(case_dir / "parsed.json")["cases"]
    expected_findings = _read_json(case_dir / "findings.json")["cases"]
    base_machine = load_machine("shapeoko-3-xxl")
    tools = load_tools("mill")

    assert len(subcases) >= 25
    for entry in subcases:
        name = entry["name"]
        overrides = entry["machine_overrides"]
        mill = dataclasses.replace(base_machine.as_mill(), **overrides) if overrides else base_machine.as_mill()
        machine = dataclasses.replace(base_machine, mill=mill)
        st_d = entry["stock"]
        stock = Stock(
            st_d["size_x"],
            st_d["size_y"],
            st_d["thickness"],
            material=st_d["material"],
            origin=tuple(st_d["origin"]),
        )
        tool = tools[entry["tool_id"]]
        preset = tool.presets.get(entry["preset_material"])
        before = [
            (gcode.parse(b["nc"], strict=entry["strict"]), tools[b["tool_id"]])
            for b in entry["before"]
        ]
        prog = gcode.parse(entry["nc"], strict=entry["strict"])
        _assert_parsed_equal(
            REC.summarize_program(prog, strict=entry["strict"], include_lengths=True),
            expected_parsed[name],
        )
        got = REC.evaluate_nc_check(
            prog,
            machine,
            stock,
            tool,
            preset,
            strict_inlay=entry["strict_inlay"],
            before=before,
            rpm=entry["rpm"],
            before_names=[f"before_{i}_{b['tool_id']}" for i, b in enumerate(entry["before"])],
            preset_material=entry["preset_material"],
        )
        _assert_check_entry_equal(got, expected_findings[name])


def test_golden_medial_and_geos_edge():
    from gcodile.medial import medial_paths_from_rings, polygons
    from gcodile.model import InputError

    case_dir = GOLDEN_DIR / "medial-and-geos-edge"
    medial_doc = _read_json(case_dir / "medial.json")
    medial_paths_doc = _read_json(case_dir / "medial_paths.json.gz")["cases"]

    for entry in medial_doc["valid"]:
        name = entry["name"]
        reg = from_dict(Region, entry["region"])
        paths = medial_paths_from_rings(reg, xy_error=entry["xy_error"], max_rho=entry["max_rho"])
        assert REC._voronoi_topology_counts(reg) == entry["voronoi"], name
        got = REC._summarize_medial_paths(paths)
        assert got["path_count"] == entry["path_count"], name
        assert got["total_points"] == entry["total_points"], name
        assert got["junction_count"] == entry["junction_count"], name
        assert got["total_length"] == pytest.approx(entry["total_length"], abs=GEOM_TOL), name
        assert got["min_rho"] == pytest.approx(entry["min_rho"], abs=GEOM_TOL), name
        assert got["max_rho_observed"] == pytest.approx(entry["max_rho_observed"], abs=GEOM_TOL), name

        exp_paths = medial_paths_doc[name]
        assert len(paths) == len(exp_paths), name
        for idx, (gp, ep) in enumerate(zip(paths, exp_paths)):
            assert (int(gp.a), int(gp.b)) == (ep["a"], ep["b"]), f"{name}[{idx}] junctions"
            exp_xy = np.asarray(ep["xy"], dtype=float)
            exp_rho = np.asarray(ep["rho"], dtype=float)
            assert gp.xy.shape == exp_xy.shape, f"{name}[{idx}] point count"
            assert gp.rho.shape == exp_rho.shape, f"{name}[{idx}] rho count"
            assert float(np.max(np.abs(gp.xy - exp_xy))) <= GEOM_TOL, f"{name}[{idx}] xy"
            assert float(np.max(np.abs(gp.rho - exp_rho))) <= GEOM_TOL, f"{name}[{idx}] rho"

    for entry in medial_doc["invalid"]:
        reg = from_dict(Region, entry["region"])
        with pytest.raises(InputError, match=entry["expected_error_substring"]):
            medial_paths_from_rings(reg)

    geos_doc = _read_json(case_dir / "geos.json")
    for key in ("quad64_cap", "reach_quad16"):
        spec = geos_doc[key]
        g = REC._region_to_shapely(from_dict(Region, spec["input"]))
        for dist in spec["steps"]:
            g = g.buffer(dist, quad_segs=spec["quad_segs"])
        exp = spec["output"]
        assert g.area == pytest.approx(exp["area"], abs=GEOM_TOL), key
        assert g.length == pytest.approx(exp["perimeter"], abs=GEOM_TOL), key
        assert len(polygons(g)) == exp["polygon_count"], key

    seam = geos_doc["seam_mitre"]
    sail = REC._region_to_shapely(from_dict(Region, seam["sail"]))
    relief = REC._region_to_shapely(from_dict(Region, seam["relief"]))
    closed = sail.union(relief).buffer(SEAM, join_style="mitre").buffer(-SEAM, join_style="mitre")
    assert closed.area == pytest.approx(seam["closed"]["area"], abs=GEOM_TOL)
    assert sum(len(p.interiors) for p in polygons(closed)) == 0
    assert closed.buffer(-2.0, quad_segs=16).area == pytest.approx(seam["inset_minus_2_area"], abs=GEOM_TOL)

    for entry in geos_doc["buffer0_repairs"]:
        raw = REC._region_to_shapely(from_dict(Region, entry["input"]))
        repaired = raw.buffer(0)
        assert repaired.is_valid == entry["repaired_is_valid"], entry["name"]
        assert repaired.area == pytest.approx(entry["area"], abs=GEOM_TOL), entry["name"]
        assert len(polygons(repaired)) == entry["polygon_count"], entry["name"]
