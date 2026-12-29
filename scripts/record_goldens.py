"""Record and verify frozen golden fixtures under `tests/golden/`.

Usage:
    python scripts/record_goldens.py --record [--case <name>]
    python scripts/record_goldens.py --verify [--case <name>]

Privacy and isolation:
    Before importing `gcodile`, this script sets `os.environ["GCODILE_SETTINGS"]` to a
    fresh empty temporary directory so personal `private/settings/` overlays never affect
    recorded fixtures. Every external source path is checked by `validate_source_path()`
    to resolve strictly under committed repo inputs (`projects/`, `tests/fixtures/`, or
    `bench/cases.py`) and explicitly rejects any `private/` path.

On-disk format and checksums:
    - Large generated artefacts (`expected*.nc.gz`, `toolpaths.json.gz`, and
      `medial_paths.json.gz`) are stored with deterministic gzip (`mtime=0`, empty
      embedded filename, fixed compression level 9) in every case that emits them.
    - Structured specs and verification metadata (`input.json`, `parsed.json`,
      `findings.json`, `metrics.json`, `cases.json`, `medial.json`, `geos.json`,
      `prepared.json`, `inlay_spec.json`, `manifest.json`) stay plain UTF-8 JSON.
    - `tests/golden/manifest.json` records the SHA-256 checksum and byte length of each
      golden file's **decompressed** content (plus its stored on-disk byte size), so a
      re-record under a different zlib build does not look like a content change.

Comparison rule (enforced by `tests/test_goldens.py`):
    - Writer and verifier: load recorded toolpaths from `toolpaths.json.gz`, post them
      with `to_gcode`, and require byte-identical output against `expected*.nc.gz`; parse
      and check the recorded G-code and require exact finding levels, codes, and texts
      (with `doc_line` exact whenever `check.cut.too_deep` is emitted) and numeric values
      within `1e-6`.
    - Regenerated geometry: regenerate toolpaths from `input.json` (and medial paths from
      `medial.json`) and require identical structure (tool order, notes, path/move counts,
      junctions, rapid flags, finding codes/levels/texts) with every coordinate, `rho`,
      and feed within `1e-6 mm` (never exact float equality or hashes of float bytes).
"""
from __future__ import annotations

import argparse
import atexit
import dataclasses
import gzip
import hashlib
import importlib.util
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = ROOT / "tests" / "golden"
MANIFEST_PATH = GOLDEN_DIR / "manifest.json"

GZIP_LEVEL = 9
ALL_CASES: tuple[str, ...] = (
    "heart-profile",
    "sign-vengrave",
    "pocket-and-trace",
    "b2-vcarve-plain",
    "b2-vcarve-clear",
    "star-clear",
    "notch-inlay-nc",
    "checker-adversarial",
    "medial-and-geos-edge",
)

_ALLOWED_SOURCE_DIRS: tuple[Path, ...] = (
    (ROOT / "projects").resolve(),
    (ROOT / "tests" / "fixtures").resolve(),
)
_ALLOWED_SOURCE_FILES: tuple[Path, ...] = (
    (ROOT / "bench" / "cases.py").resolve(),
)

_ISOLATED_SETTINGS_DIR: tempfile.TemporaryDirectory[str] | None = None


# ---------------------------------------------------------------- isolation & path guard

def isolate_settings() -> str:
    """Point `GCODILE_SETTINGS` at a fresh empty temporary directory before `gcodile` is imported."""
    global _ISOLATED_SETTINGS_DIR
    if _ISOLATED_SETTINGS_DIR is None:
        _ISOLATED_SETTINGS_DIR = tempfile.TemporaryDirectory(prefix="gcodile-golden-settings-")
        atexit.register(_ISOLATED_SETTINGS_DIR.cleanup)
    os.environ["GCODILE_SETTINGS"] = _ISOLATED_SETTINGS_DIR.name
    return _ISOLATED_SETTINGS_DIR.name


def validate_source_path(path: Path | str) -> Path:
    """Ensure `path` resolves inside committed repo inputs (`projects/`, `tests/fixtures/`, `bench/cases.py`)
    and never under `private/`."""
    raw = Path(path)
    if any(part == "private" for part in raw.parts):
        raise ValueError(f"Refusing private/ source path: {path}")
    resolved = (ROOT / raw).resolve() if not raw.is_absolute() else raw.resolve()
    try:
        rel = resolved.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise ValueError(f"Source path outside repository root: {path}") from exc
    if "private" in rel.parts:
        raise ValueError(f"Refusing private/ source path: {path}")
    if resolved in _ALLOWED_SOURCE_FILES:
        return resolved
    for allowed_dir in _ALLOWED_SOURCE_DIRS:
        try:
            resolved.relative_to(allowed_dir)
            return resolved
        except ValueError:
            continue
    raise ValueError(
        f"Source path {rel.as_posix()!r} is outside allowed golden inputs "
        "(projects/, tests/fixtures/, bench/cases.py)"
    )


# ---------------------------------------------------------------- deterministic I/O & hashing

def gzip_bytes(raw: bytes) -> bytes:
    """Compress `raw` deterministically: mtime=0, no embedded filename, fixed level."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=GZIP_LEVEL, mtime=0) as gz:
        gz.write(raw)
    return buf.getvalue()


def read_golden_bytes(path: Path) -> bytes:
    """Read a golden file, transparently decompressing `.gz` files."""
    data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def read_golden_text(path: Path, encoding: str = "utf-8") -> str:
    return read_golden_bytes(path).decode(encoding)


def read_golden_json(path: Path) -> Any:
    return json.loads(read_golden_text(path, encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_plain_json(path: Path, data: Any, *, compact: bool = False) -> None:
    if compact:
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True) + "\n"
    else:
        text = json.dumps(data, indent=2, ensure_ascii=True) + "\n"
    path.write_bytes(text.encode("utf-8"))


def write_gzip_json(path: Path, data: Any) -> None:
    raw = (json.dumps(data, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
    path.write_bytes(gzip_bytes(raw))


def write_gzip_ascii(path: Path, text: str) -> None:
    path.write_bytes(gzip_bytes(text.encode("ascii")))


# ---------------------------------------------------------------- model / geometry conversion

def _ring_from_coords(coords: Any) -> Any:
    from gcodile.model import Ring2D

    pts = [(float(p[0]), float(p[1])) for p in coords]
    if len(pts) > 1 and pts[-1] == pts[0]:
        pts.pop()
    return Ring2D(tuple(pts))


def _poly_to_model(poly: Any) -> Any:
    from gcodile.model import Polygon2D

    return Polygon2D(
        outer=_ring_from_coords(poly.exterior.coords),
        holes=tuple(_ring_from_coords(h.coords) for h in poly.interiors),
    )


def _geom_to_region(geom: Any) -> Any:
    from gcodile.medial import polygons
    from gcodile.model import Region

    return Region(tuple(_poly_to_model(p) for p in polygons(geom)))


def _geom_to_pathset(geom: Any) -> Any:
    from gcodile.model import PathSet

    lines: list[tuple[tuple[float, float], ...]] = []

    def walk(g: Any) -> None:
        if g.is_empty:
            return
        if g.geom_type in ("LineString", "LinearRing"):
            lines.append(tuple((float(p[0]), float(p[1])) for p in g.coords))
        elif hasattr(g, "geoms"):
            for part in g.geoms:
                walk(part)

    walk(geom)
    return PathSet(tuple(lines))


def _stock_to_model(stock: Any) -> Any:
    from gcodile.model import StockData

    return StockData(
        size_x=float(stock.size_x),
        size_y=float(stock.size_y),
        thickness=float(stock.thickness),
        material=str(stock.material),
        origin=(float(stock.origin[0]), float(stock.origin[1])),
    )


def _region_to_shapely(region: Any) -> Any:
    from shapely.geometry import MultiPolygon, Polygon

    polys = [
        Polygon(p.outer.points, [h.points for h in p.holes])
        for p in region.polygons
    ]
    if not polys:
        return Polygon()
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


def _poly_to_shapely(poly: Any) -> Any:
    from shapely.geometry import Polygon

    return Polygon(poly.outer.points, [h.points for h in poly.holes])


def _pathset_to_shapely(paths: Any) -> list[Any]:
    from shapely.geometry import LineString

    return [LineString(line) for line in paths.lines]


def job_from_spec(spec: Any) -> Any:
    """Reconstruct a runnable Python `gcodile.job.Job` from a frozen `JobSpec`."""
    from shapely.geometry import GeometryCollection, MultiLineString

    from gcodile.config import Stock, load_machine
    from gcodile.job import Job, resolved
    from gcodile.model import PocketSpec, ProfileSpec, TraceSpec, VCarveSpec, VEngraveSpec
    from gcodile.ops import Pocket, Profile, Tabs, Trace
    from gcodile.vcarve import VCarve, VEngrave

    machine = load_machine(spec.machine_id)
    stock = Stock(
        spec.stock.size_x,
        spec.stock.size_y,
        spec.stock.thickness,
        material=spec.stock.material,
        origin=spec.stock.origin,
    )
    ops: list[Any] = []
    for op in spec.operations:
        if isinstance(op, ProfileSpec):
            tabs = Tabs(op.tabs.count, op.tabs.width, op.tabs.height) if op.tabs else None
            ops.append(Profile(
                shape=_poly_to_shapely(op.shape),
                tool=op.tool,
                depth=op.depth,
                side=op.side,
                direction=op.direction,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                tabs=tabs,
                ramp_length=op.ramp_length,
                label=op.label,
            ))
        elif isinstance(op, PocketSpec):
            clearance = _region_to_shapely(op.clearance) if op.clearance is not None else None
            ops.append(Pocket(
                shape=_region_to_shapely(op.shape),
                tool=op.tool,
                depth=op.depth,
                stepover=op.stepover,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                ramp_length=op.ramp_length,
                label=op.label,
                direction=op.direction,
                link_clearance=op.link_clearance,
                open_edges=op.open_edges,
                clearance=clearance,
            ))
        elif isinstance(op, TraceSpec):
            ops.append(Trace(
                lines=_pathset_to_shapely(op.lines),
                tool=op.tool,
                depth=op.depth,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                label=op.label,
            ))
        elif isinstance(op, VCarveSpec):
            reg = _region_to_shapely(op.region)
            lines = _pathset_to_shapely(op.open_lines)
            geom = GeometryCollection([reg, *lines]) if lines else reg
            ops.append(VCarve(
                region=geom,
                tool=op.tool,
                max_depth=op.max_depth,
                reference_z=op.reference_z,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                label=op.label,
                clearing=op.clearing,
                ridge=op.ridge,
                clear_floor=op.clear_floor,
            ))
        elif isinstance(op, VEngraveSpec):
            reg = _region_to_shapely(op.region)
            lines = _pathset_to_shapely(op.open_lines)
            if not reg.is_empty and lines:
                geom = GeometryCollection([reg, *lines])
            elif lines:
                geom = lines[0] if len(lines) == 1 else MultiLineString(lines)
            else:
                geom = reg
            ops.append(VEngrave(
                shape=geom,
                tool=op.tool,
                width=op.width,
                max_depth=op.max_depth,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                label=op.label,
            ))
        else:
            raise TypeError(f"Unsupported OperationSpec: {type(op).__name__}")
    return resolved(Job(
        name=spec.name,
        machine=machine,
        stock=stock,
        operations=ops,
        notes=list(spec.notes),
        air_frame=spec.air_frame,
        arcs=spec.arcs,
        tool_order=spec.tool_order,
    ))


def _load_project_job(rel_path: str) -> Any:
    path = validate_source_path(ROOT / rel_path)
    spec = importlib.util.spec_from_file_location(f"golden_src_{path.parent.name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from gcodile.job import resolved

    return resolved(mod.job())


def _load_bench_cases() -> Any:
    validate_source_path(ROOT / "bench" / "cases.py")
    from bench import cases

    return cases


# ---------------------------------------------------------------- parse / check / heightmap summaries

def summarize_program(prog: Any, *, strict: bool, include_lengths: bool = False) -> dict[str, Any]:
    pts = prog.points()
    bounds = None
    if len(pts):
        bounds = {
            "min": [float(v) for v in pts.min(axis=0)],
            "max": [float(v) for v in pts.max(axis=0)],
        }
    rapid_count = sum(1 for s in prog.segments if s.rapid)
    cut_count = len(prog.segments) - rapid_count
    lengths_bytes = ",".join(str(n) for n in prog.lengths).encode("ascii")
    out: dict[str, Any] = {
        "strict": strict,
        "segment_count": len(prog.segments),
        "rapid_count": rapid_count,
        "cut_count": cut_count,
        "bounds": bounds,
        "seen": sorted(prog.seen),
        "spindle": [float(v) for v in prog.spindle],
        "line_count": len(prog.lengths),
        "max_line_length": max(prog.lengths, default=0),
        "lengths_sha256": sha256_bytes(lengths_bytes),
        "problems": list(prog.problems),
        "notes": list(prog.notes),
    }
    if include_lengths:
        out["lengths"] = list(prog.lengths)
    return out


def summarize_heightmap(heights: Any, extent: tuple[float, float, float, float], res: float) -> dict[str, Any]:
    return {
        "res": float(res),
        "shape": [int(heights.shape[0]), int(heights.shape[1])],
        "extent": [float(v) for v in extent],
        "min_z": float(heights.min()),
        "max_z": float(heights.max()),
        "mean_z": round(float(heights.mean()), 9),
        "below_zero_cells": int((heights < -1e-9).sum()),
    }


def evaluate_nc_check(
    prog: Any,
    machine: Any,
    stock: Any,
    tool: Any | None,
    preset: Any | None,
    *,
    strict_inlay: bool = False,
    before: list[tuple[Any, Any]] | None = None,
    faced: float = 0.0,
    rpm: int | None = None,
    before_names: list[str] | None = None,
    op_findings: list[Any] | None = None,
    preset_material: str | None = None,
) -> dict[str, Any]:
    from gcodile import check, heightmap
    from gcodile.model import to_dict

    found = check.check(
        prog,
        machine,
        stock,
        tool,
        preset,
        strict_inlay=strict_inlay,
        before=before,
        faced=faced,
        rpm=rpm,
    )
    minutes = float(check.estimate_minutes(prog, machine)) if prog.segments else 0.0
    cut = [s for s in prog.segments if not s.rapid]
    worst_bite: float | None = None
    doc_line: int | None = None
    hmap_summary: dict[str, Any] | None = None

    if preset and tool and cut:
        if tool.type == "vbit" and tool.angle:
            doc, line = check.vbit_engagement(prog, stock, tool, preset.stepdown + check.ENGAGE_TOL, before)
            worst_bite, doc_line = float(doc), int(line)
        elif tool.type in ("flat", "ball"):
            (doc, line), heights, extent = heightmap.depth_and_surface(prog, stock, tool)
            worst_bite, doc_line = float(doc), int(line)
            hmap_summary = summarize_heightmap(heights, extent, res=0.5)

    return {
        "tool_id": None if tool is None else tool.id,
        "preset_material": preset_material,
        "strict_inlay": strict_inlay,
        "before": list(before_names or ()),
        "faced": float(faced),
        "rpm": rpm,
        "op_findings": [to_dict(f) for f in (op_findings or ())],
        "findings": [to_dict(f) for f in found],
        "minutes": round(minutes, 9),
        "worst_bite": None if worst_bite is None else round(worst_bite, 9),
        "doc_line": doc_line,
        "heightmap": hmap_summary,
    }


def _record_milling_job(
    case_dir: Path,
    spec: Any,
    *,
    include_arcs: bool = False,
    compact_input: bool = False,
    vcarve_metrics: tuple[Any, str, float] | None = None,
    record_prepared: bool = False,
) -> None:
    """Record a standard `JobSpec` milling case: `input.json`, `toolpaths.json.gz`,
    `expected*.nc.gz`, `parsed.json`, `findings.json`, and optional `metrics.json`/`prepared.json`."""
    from gcodile import gcode
    from gcodile.job import toolpaths_of
    from gcodile.model import from_dict, to_dict
    from gcodile.ops import Pocket, prepare_pockets
    from gcodile.post import to_gcode

    # Round-trip through JSON to guarantee identical float coordinates as tests will load.
    spec_dict = json.loads(json.dumps(to_dict(spec)))
    write_plain_json(case_dir / "input.json", spec_dict, compact=compact_input)
    frozen_spec = from_dict(type(spec), spec_dict)

    job = prepare_pockets(job_from_spec(frozen_spec))
    if record_prepared:
        prepared_clearances = [
            {
                "index": idx,
                "label": op.label,
                "clearance": None if op.clearance is None else to_dict(_geom_to_region(op.clearance)),
            }
            for idx, op in enumerate(job.operations)
            if isinstance(op, Pocket)
        ]
        write_plain_json(case_dir / "prepared.json", {"pockets": prepared_clearances})

    tps, notes = toolpaths_of(job)
    by_tool: dict[str, list[Any]] = {t: [] for t in job.tool_order}
    for tp in tps:
        by_tool.setdefault(tp.tool_id, []).append(tp)
    by_tool = {t: group for t, group in by_tool.items() if group}

    single = len(by_tool) == 1
    tp_entries: list[dict[str, Any]] = []
    parsed_files: dict[str, Any] = {}
    findings_files: dict[str, Any] = {}

    before_progs: list[tuple[Any, Any]] = []
    before_names: list[str] = []
    nc_for_metrics: list[tuple[Path, Any]] = []

    with tempfile.TemporaryDirectory(prefix="gcodile-golden-metrics-") as tmp_metrics:
        tmp_dir = Path(tmp_metrics)
        for idx, (tool_id, group) in enumerate(by_tool.items(), 1):
            tool = job.tool(tool_id)
            preset = tool.presets.get(job.preset)
            nc_name = "expected.nc.gz" if single else f"expected_{idx:02d}_{tool_id}.nc.gz"
            nc_text = to_gcode(job, group, precision=3, arcs=False)
            write_gzip_ascii(case_dir / nc_name, nc_text)

            entry: dict[str, Any] = {
                "nc_file": nc_name,
                "nc_arcs_file": None,
                "tool_id": tool_id,
                "precision": 3,
                "job_name": job.name,
                "stock": to_dict(_stock_to_model(job.stock)),
                "toolpaths": [to_dict(tp) for tp in group],
            }

            prog = gcode.parse(nc_text, strict=False)
            parsed_files[nc_name] = summarize_program(prog, strict=False)
            op_findings = [f for tp in group for f in tp.findings]
            findings_files[nc_name] = evaluate_nc_check(
                prog,
                job.machine,
                job.stock,
                tool,
                preset,
                before=list(before_progs),
                rpm=group[0].rpm,
                before_names=list(before_names),
                op_findings=op_findings,
                preset_material=job.preset,
            )

            if include_arcs:
                arcs_name = "expected_arcs.nc.gz" if single else f"expected_{idx:02d}_{tool_id}_arcs.nc.gz"
                arcs_text = to_gcode(job, group, precision=3, arcs=True)
                write_gzip_ascii(case_dir / arcs_name, arcs_text)
                entry["nc_arcs_file"] = arcs_name
                prog_arcs = gcode.parse(arcs_text, strict=False)
                parsed_files[arcs_name] = summarize_program(prog_arcs, strict=False)
                findings_files[arcs_name] = evaluate_nc_check(
                    prog_arcs,
                    job.machine,
                    job.stock,
                    tool,
                    preset,
                    before=list(before_progs),
                    rpm=group[0].rpm,
                    before_names=list(before_names),
                    op_findings=op_findings,
                    preset_material=job.preset,
                )

            tp_entries.append(entry)
            before_progs.append((prog, tool))
            before_names.append(nc_name)

            plain_nc = tmp_dir / nc_name.removesuffix(".gz")
            plain_nc.write_text(nc_text, encoding="ascii")
            nc_for_metrics.append((plain_nc, tool))

        if vcarve_metrics is not None:
            from bench import metrics

            region_geom, vtool_id, max_depth = vcarve_metrics
            vtool = job.tool(vtool_id)
            stock_tuple = (float(job.stock.size_x), float(job.stock.size_y), float(job.stock.thickness))
            quality = metrics.quality(nc_for_metrics, region_geom, stock_tuple, vtool, max_depth, cell=0.05)
            eff = metrics.efficiency([p for p, _ in nc_for_metrics])
            vbit_file = next(
                name
                for name, info in findings_files.items()
                if info["tool_id"] == vtool_id and "_arcs" not in name
            )
            write_plain_json(
                case_dir / "metrics.json",
                {
                    **quality,
                    "efficiency": eff,
                    "worst_bite": findings_files[vbit_file]["worst_bite"],
                },
            )

    write_gzip_json(case_dir / "toolpaths.json.gz", {"notes": notes, "files": tp_entries})
    write_plain_json(case_dir / "parsed.json", {"files": parsed_files})
    write_plain_json(case_dir / "findings.json", {"files": findings_files})


# ---------------------------------------------------------------- the 9 golden cases

def record_heart_profile(case_dir: Path) -> None:
    from gcodile.model import JobSpec, ProfileSpec, TabsSpec

    job = _load_project_job("projects/heart/job.py")
    [op] = job.operations
    spec = JobSpec(
        name=job.name,
        machine_id=job.machine.id,
        stock=_stock_to_model(job.stock),
        operations=(
            ProfileSpec(
                shape=_poly_to_model(op.shape),
                tool=op.tool,
                depth=float(op.depth),
                side=op.side,
                direction=op.direction,
                stepdown=op.stepdown,
                feed=op.feed,
                plunge=op.plunge,
                rpm=op.rpm,
                tabs=TabsSpec(op.tabs.count, op.tabs.width, op.tabs.height) if op.tabs else None,
                ramp_length=float(op.ramp_length),
                label=op.label,
            ),
        ),
        notes=tuple(job.notes),
        air_frame=job.air_frame,
        arcs=job.arcs,
        tool_order=tuple(job.tool_order),
    )
    _record_milling_job(case_dir, spec, include_arcs=True)


def record_sign_vengrave(case_dir: Path) -> None:
    from shapely.ops import unary_union

    from gcodile.model import JobSpec, PathSet, Region, VEngraveSpec, VProfile

    job = _load_project_job("projects/sign/job.py")
    letters_op, border_op = job.operations
    spec = JobSpec(
        name=job.name,
        machine_id=job.machine.id,
        stock=_stock_to_model(job.stock),
        operations=(
            VEngraveSpec(
                region=_geom_to_region(letters_op.shape),
                open_lines=PathSet(()),
                tool=letters_op.tool,
                width=letters_op.width,
                max_depth=letters_op.max_depth,
                stepdown=letters_op.stepdown,
                feed=letters_op.feed,
                plunge=letters_op.plunge,
                rpm=letters_op.rpm,
                label=letters_op.label,
            ),
            VEngraveSpec(
                region=Region(()),
                open_lines=_geom_to_pathset(border_op.shape),
                tool=border_op.tool,
                width=border_op.width,
                max_depth=border_op.max_depth,
                stepdown=border_op.stepdown,
                feed=border_op.feed,
                plunge=border_op.plunge,
                rpm=border_op.rpm,
                label=border_op.label,
            ),
        ),
        notes=tuple(job.notes),
        air_frame=job.air_frame,
        arcs=job.arcs,
        tool_order=tuple(job.tool_order),
    )
    # Combined ideal V-carve area and depth limit from the frozen spec.
    frozen_job = job_from_spec(spec)
    combined_region = unary_union([op.region() for op in frozen_job.operations])
    profile = VProfile.from_tool(frozen_job.tool(letters_op.tool))
    max_depth = frozen_job.operations[0].depth_limit(profile, frozen_job.stock.thickness)
    _record_milling_job(
        case_dir,
        spec,
        compact_input=True,
        vcarve_metrics=(combined_region, letters_op.tool, max_depth),
    )


def record_pocket_and_trace(case_dir: Path) -> None:
    from shapely import affinity
    from shapely.geometry import Polygon, box

    from gcodile.model import JobSpec, PocketSpec, ProfileSpec, StockData, TabsSpec, TraceSpec

    cases = _load_bench_cases()
    sail = Polygon([(10.0, 15.0), (10.0, 40.0), (28.0, 15.0)])
    frame = box(10.0, 10.0, 50.0, 45.0)
    wide_poly = affinity.translate(cases.wide().drawing, 50.0, 0.0)
    holes_poly = affinity.translate(cases.holes().drawing, 50.0, 35.0)
    stock_edge_poly = Polygon([(200.0, 55.0), (200.0, 80.0), (182.0, 55.0)])
    open_ln = affinity.translate(cases.open_line().drawing, 115.0, 5.0)

    spec = JobSpec(
        name="pocket-and-trace",
        machine_id="shapeoko-3-xxl",
        stock=StockData(200.0, 95.0, 6.0, material="multiplex"),
        operations=(
            PocketSpec(
                shape=_geom_to_region(sail),
                tool="flat-4mm-2f",
                depth=2.0,
                label="sail pocket with kerf relief",
            ),
            ProfileSpec(
                shape=_poly_to_model(frame),
                tool="flat-4mm-2f",
                depth=6.8,
                side="outside",
                tabs=TabsSpec(4, 6.0, 1.5),
                label="sail frame through cut",
            ),
            PocketSpec(
                shape=_geom_to_region(wide_poly),
                tool="flat-4mm-2f",
                depth=2.0,
                link_clearance=0.2,
                label="wide pocket",
            ),
            PocketSpec(
                shape=_geom_to_region(holes_poly),
                tool="flat-4mm-2f",
                depth=2.0,
                label="holes pocket with islands",
            ),
            PocketSpec(
                shape=_geom_to_region(stock_edge_poly),
                tool="flat-4mm-2f",
                depth=2.0,
                open_edges=True,
                label="right stock-edge relief pocket",
            ),
            TraceSpec(
                lines=_geom_to_pathset(open_ln),
                tool="flat-2mm-2f",
                depth=1.0,
                label="open zig-zag trace",
            ),
        ),
        notes=("Pocket + prepare_pockets kerf/stock-edge relief, islands, link clearance, and Trace.",),
    )
    _record_milling_job(case_dir, spec, record_prepared=True)


def _record_b2_vcarve(case_dir: Path, *, clearing: bool) -> None:
    from gcodile.model import JobSpec, PathSet, VCarveSpec

    cases = _load_bench_cases()
    job = cases.b2_job(clearing)
    [op] = job.operations
    vcarve_op = VCarveSpec(
        region=_geom_to_region(op.region),
        open_lines=PathSet(()),
        tool=op.tool,
        max_depth=float(op.max_depth),
        reference_z=float(op.reference_z),
        stepdown=op.stepdown,
        feed=op.feed,
        plunge=op.plunge,
        rpm=op.rpm,
        label=op.label,
        clearing=tuple(op.clearing),
        ridge=float(op.ridge),
        clear_floor=bool(op.clear_floor),
    )
    spec = JobSpec(
        name=job.name,
        machine_id=job.machine.id,
        stock=_stock_to_model(job.stock),
        operations=(vcarve_op,),
        notes=tuple(job.notes),
        air_frame=job.air_frame,
        arcs=job.arcs,
        tool_order=tuple(job.tool_order),
    )
    frozen_region = _region_to_shapely(vcarve_op.region)
    _record_milling_job(
        case_dir,
        spec,
        include_arcs=not clearing,
        compact_input=True,
        vcarve_metrics=(frozen_region, op.tool, float(op.max_depth)),
    )


def record_b2_vcarve_plain(case_dir: Path) -> None:
    _record_b2_vcarve(case_dir, clearing=False)


def record_b2_vcarve_clear(case_dir: Path) -> None:
    _record_b2_vcarve(case_dir, clearing=True)


def record_star_clear(case_dir: Path) -> None:
    from gcodile.model import JobSpec, PathSet, StockData, VCarveSpec

    cases = _load_bench_cases()
    s = cases.shape("star")
    c = cases.OWNER60
    vcarve_op = VCarveSpec(
        region=_geom_to_region(s.drawing),
        open_lines=PathSet(()),
        tool=c.tool_id,
        max_depth=float(c.max_depth),
        stepdown=float(cases.STEPDOWN),
        feed=float(cases.FEED),
        plunge=float(cases.PLUNGE),
        rpm=int(cases.RPM),
        clearing=(cases.CLEAR_TOOL,),
        clear_floor=True,
    )
    spec = JobSpec(
        name=f"bench-{s.name}",
        machine_id=cases.MACHINE,
        stock=StockData(float(s.stock[0]), float(s.stock[1]), float(s.stock[2]), material="wood"),
        operations=(vcarve_op,),
    )
    frozen_region = _region_to_shapely(vcarve_op.region)
    _record_milling_job(
        case_dir,
        spec,
        vcarve_metrics=(frozen_region, c.tool_id, float(c.max_depth)),
    )


def record_notch_inlay_nc(case_dir: Path) -> None:
    from gcodile import gcode
    from gcodile.inlay import PRECISION, plan_pair
    from gcodile.inlay_model import read_inlay
    from gcodile.model import JobSpec, PathSet, StockData, VCarveSpec, to_dict

    fixture_path = validate_source_path(ROOT / "tests" / "fixtures" / "inlay-notch.json")
    raw_fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    inlay_spec = read_inlay(raw_fixture)
    plan = plan_pair(inlay_spec)
    machine = plan.config.machine

    # Valid JobSpec representing the notch base pocket geometry and machine/stock metadata.
    job_spec = JobSpec(
        name=inlay_spec.name,
        machine_id=inlay_spec.machine,
        stock=StockData(
            float(inlay_spec.stock_x),
            float(inlay_spec.stock_y),
            float(inlay_spec.base_thickness),
            material="wood",
        ),
        operations=(
            VCarveSpec(
                region=_geom_to_region(inlay_spec.shape),
                open_lines=PathSet(()),
                tool=inlay_spec.vbit,
                max_depth=float(plan.depths.pocket),
                clearing=(inlay_spec.clear_tool,) if inlay_spec.clear_tool else (),
                clear_floor=True,
                label="notch inlay base region",
            ),
        ),
        notes=(
            "Recorded from tests/fixtures/inlay-notch.json unmodified (v-30deg-1f).",
            "Exercises precision-5 posting, strict=True parsing, and check(strict_inlay=True).",
        ),
    )
    write_plain_json(case_dir / "input.json", to_dict(job_spec))
    write_plain_json(
        case_dir / "inlay_spec.json",
        {
            "source": "tests/fixtures/inlay-notch.json",
            "precision": PRECISION,
            "pair": raw_fixture,
            "depths": {
                "pocket_mm": round(plan.depths.pocket, 6),
                "insertion_mm": round(plan.depths.insertion, 6),
                "plug_cut_mm": round(plan.depths.plug_cut, 6),
                "glue_gap_mm": plan.depths.glue_gap,
                "backing_gap_mm": plan.depths.backing_gap,
                "automatic": plan.depths.automatic,
            },
        },
    )

    tp_entries: list[dict[str, Any]] = []
    parsed_files: dict[str, Any] = {}
    findings_files: dict[str, Any] = {}
    before_by_role: dict[str, list[tuple[Any, Any]]] = {}
    before_names_by_role: dict[str, list[str]] = {}

    for pf in plan.files:
        nc_name = f"expected_{pf.number:02d}_{pf.role}_{pf.tool.id}.nc.gz"
        write_gzip_ascii(case_dir / nc_name, pf.text)

        stock = pf.stock or (plan.base if pf.role == "pocket" else plan.board)
        preset = pf.tool.preset("wood")
        prog = gcode.parse(pf.text, strict=True)
        parsed_files[nc_name] = summarize_program(prog, strict=True)

        findings_files[nc_name] = {
            "board": pf.role,
            "original_name": pf.name,
            "stock": to_dict(_stock_to_model(stock)),
            **evaluate_nc_check(
                prog,
                machine,
                stock,
                pf.tool,
                preset,
                strict_inlay=True,
                before=list(before_by_role.get(pf.role, ())),
                faced=float(pf.raised),
                rpm=None,
                before_names=list(before_names_by_role.get(pf.role, ())),
                preset_material="wood",
            ),
        }

        tp_entries.append({
            "nc_file": nc_name,
            "nc_arcs_file": None,
            "original_name": pf.name,
            "board": pf.role,
            "tool_id": pf.tool.id,
            "precision": PRECISION,
            "job_name": f"{inlay_spec.name} {pf.role}",
            "stock": to_dict(_stock_to_model(stock)),
            "toolpaths": [to_dict(tp) for tp in pf.toolpaths],
        })

        # Mirror inlay_package._make: raise prog if faced before adding to `before`.
        if pf.raised:
            lift = lambda p, dz=pf.raised: (p[0], p[1], p[2] + dz)
            planned = dataclasses.replace(
                prog,
                segments=[dataclasses.replace(s, start=lift(s.start), end=lift(s.end)) for s in prog.segments],
            )
        else:
            planned = prog
        before_by_role.setdefault(pf.role, []).append((planned, pf.tool))
        before_names_by_role.setdefault(pf.role, []).append(nc_name)

    write_gzip_json(case_dir / "toolpaths.json.gz", {"notes": list(plan.notes), "files": tp_entries})
    write_plain_json(case_dir / "parsed.json", {"files": parsed_files})
    write_plain_json(case_dir / "findings.json", {"files": findings_files})


def _adversarial_cases() -> list[dict[str, Any]]:
    """All 14 `test_checker_catches` cases plus strict/spindle/arcs/G20/G91/R-arc/before cases."""
    header = "G21 G90\nG0 Z5\n"
    strict_good = (
        "G21 G90 G17 G94\nG0 Z5\nM3 S18000\nG4 P3\nG0 X10 Y10\n"
        "G1 Z-0.5 F50\nG1 X20.12345 F180\nG0 Z5\nM5\nM2\n"
    )
    groove = "G0 X10 Y30\nG1 Z{z} F50\nG1 X40 F180\nG0 Z5\n"
    std_stock = [100.0, 100.0, 6.0]
    tall_stock = [100.0, 100.0, 30.0]
    vbit_stock = [60.0, 60.0, 10.0]

    def item(
        name: str,
        nc: str,
        *,
        tool_id: str = "flat-4mm-2f",
        stock: list[float] | None = None,
        machine_overrides: dict[str, Any] | None = None,
        strict: bool = False,
        strict_inlay: bool = False,
        rpm: int | None = None,
        before: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        s = stock or std_stock
        return {
            "name": name,
            "nc": nc,
            "machine_id": "shapeoko-3-xxl",
            "machine_overrides": machine_overrides or {},
            "stock": {"size_x": s[0], "size_y": s[1], "thickness": s[2], "material": "wood", "origin": [0.0, 0.0]},
            "tool_id": tool_id,
            "preset_material": "wood",
            "strict": strict,
            "strict_inlay": strict_inlay,
            "rpm": rpm,
            "before": before or [],
        }

    return [
        # 1-14: exact parametrized cases of tests/test_pipeline.py:70-93
        item("catches-01-spoilboard", header + "G1 X10 Y10 F500\nG1 Z-7.5\nG0 Z5\n"),
        item("catches-02-rapid-plunge", header + "G0 X10 Y10\nG0 Z-1\n"),
        item("catches-03-rapid-xy-in-material", header + "G1 Z-1 F500\nG0 X20\n"),
        item("catches-04-missing-g21", "G90\nG0 Z5\nG1 X10 F500\n"),
        item("catches-05-feed-above-machine", header + "G1 X10 Y10 Z-1 F5000\nG0 Z5\n"),
        item("catches-06-outside-stock", header + "G0 X150 Y10\nG1 Z-1 F500\nG0 Z5\n"),
        item("catches-07-flute-length", header + "G1 X10 Z-23 F500\nG0 Z5\n", stock=tall_stock),
        item(
            "catches-08-thin-floor",
            header + "G0 X20 Y20\nG1 Z-2.9 F300\nG1 X60 F500\nG1 Z-5.7 F300\nG1 X20 F500\nG0 Z5\n",
        ),
        item("catches-09-below-zero-x", header + "G0 X-3 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n"),
        item("catches-10-below-zero-y", header + "G0 X10 Y10\nG1 Z-1 F300\nG1 Y-0.5 F500\nG0 Z5\n"),
        item("catches-11-below-zero-arc-bulge", header + "G0 X10 Y5\nG1 Z-1 F300\nG3 X30 Y5 I10 J0 F500\nG0 Z5\n"),
        item(
            "catches-12-line-too-long",
            header + "(" + "x" * 69 + ")\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
        ),
        item(
            "catches-13-vbit-too-deep",
            header + "G0 X10 Y10\nG1 Z-1.2 F50\nG1 X30 F180\nG0 Z5\n",
            tool_id="v-30deg-1f",
        ),
        item(
            "catches-14-vbit-usable-depth",
            header + "G0 X10 Y10\nG1 Z-5.9 F50\nG0 Z5\n",
            tool_id="v-30deg-1f",
        ),
        # 15-25: arcs, G20/G91/R-arc, spindle control, strict M2, and multi-file V-bit engagement
        item(
            "arcs-unsupported",
            header + "G0 X10 Y5\nG1 Z-1 F300\nG3 X30 Y5 I10 J10 F500\nG0 Z5\n",
            machine_overrides={"arcs": False},
        ),
        item("g20-inches", "G20 G90\nG0 Z5\nG0 X1 Y1\nG1 Z-0.1 F100\nG0 Z5\n"),
        item("g91-incremental", header + "G91\nG0 X10 Y10\nG1 Z-1 F300\nG0 Z5\n"),
        item("r-arc-unsupported", header + "G0 X10 Y10\nG1 Z-1 F300\nG2 X20 Y10 R5 F500\nG0 Z5\n"),
        item(
            "gcode-spindle-missing-s",
            header + "G0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
            machine_overrides={"spindle_control": "gcode"},
        ),
        item(
            "gcode-spindle-out-of-range",
            header + "M3 S30000\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
            machine_overrides={"spindle_control": "gcode"},
            rpm=30000,
        ),
        item(
            "manual-spindle-rpm-violation",
            header + "G0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n",
            rpm=30000,
        ),
        item(
            "strict-post-m2",
            strict_good + "G0 X0 Y0\n",
            tool_id="v-30deg-1f",
            strict=True,
            strict_inlay=True,
        ),
        item(
            "strict-missing-m2",
            strict_good.replace("M5\nM2\n", ""),
            tool_id="v-30deg-1f",
            strict=True,
            strict_inlay=True,
        ),
        item(
            "before-vbit-credited",
            header + groove.format(z=-3.2) + "M2\n",
            tool_id="v-30deg-1f",
            stock=vbit_stock,
            before=[{
                "tool_id": "flat-4mm-2f",
                "nc": header + "G0 X10 Y30\nG1 Z-3 F300\nG1 X40 F1000\nG0 Z5\nM2\n",
            }],
        ),
        item(
            "before-vbit-uncredited",
            header + groove.format(z=-3.2) + "M2\n",
            tool_id="v-30deg-1f",
            stock=vbit_stock,
            before=[{
                "tool_id": "flat-4mm-2f",
                "nc": header + "G0 X10 Y40\nG1 Z-3 F300\nG1 X40 F1000\nG0 Z5\nM2\n",
            }],
        ),
    ]


def record_checker_adversarial(case_dir: Path) -> None:
    from gcodile import gcode
    from gcodile.config import Stock, load_machine, load_tools
    from gcodile.model import JobSpec, StockData, to_dict

    base_machine = load_machine("shapeoko-3-xxl")
    tools = load_tools("mill")
    job_spec = JobSpec(
        name="checker-adversarial",
        machine_id="shapeoko-3-xxl",
        stock=StockData(100.0, 100.0, 6.0, material="wood"),
        operations=(),
        notes=("Adversarial raw G-code snippets for parser and safety checker parity.",),
    )
    write_plain_json(case_dir / "input.json", to_dict(job_spec))

    subcases = _adversarial_cases()
    write_plain_json(case_dir / "cases.json", {"cases": subcases})

    parsed_map: dict[str, Any] = {}
    findings_map: dict[str, Any] = {}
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
        parsed_map[name] = summarize_program(prog, strict=entry["strict"], include_lengths=True)
        findings_map[name] = evaluate_nc_check(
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

    write_plain_json(case_dir / "parsed.json", {"cases": parsed_map})
    write_plain_json(case_dir / "findings.json", {"cases": findings_map})


def _voronoi_topology_counts(region: Any) -> dict[str, int]:
    """Compute exact pyvoronoi (edges, cells, vertices) counts on `Region`, matching `medial.py`."""
    import numpy as np
    import pyvoronoi
    import shapely

    from gcodile.medial import SCALE, _closed_ring_array

    raw_polys: list[list[np.ndarray]] = []
    all_rings: list[np.ndarray] = []
    for poly in region.polygons:
        rings = [_closed_ring_array(poly.outer), *(_closed_ring_array(h) for h in poly.holes)]
        raw_polys.append(rings)
        all_rings.extend(rings)
    stacked = np.vstack(all_rings)
    origin = np.array([
        (float(stacked[:, 0].min()) + float(stacked[:, 0].max())) / 2.0,
        (float(stacked[:, 1].min()) + float(stacked[:, 1].max())) / 2.0,
    ])
    pv = pyvoronoi.Pyvoronoi(SCALE)
    for raw_rings in raw_polys:
        rings_rounded = []
        for raw_pts in raw_rings:
            pts = np.round((raw_pts - origin) * SCALE) / SCALE
            pts = pts[np.concatenate([[True], np.any(pts[1:] != pts[:-1], axis=1)])]
            rings_rounded.append(pts)
        spoly = shapely.Polygon(rings_rounded[0], rings_rounded[1:])
        for ring in [spoly.exterior, *spoly.interiors]:
            pts = np.asarray(ring.coords)
            for a, b in zip(pts[:-1], pts[1:]):
                pv.AddSegment([[float(a[0]), float(a[1])], [float(b[0]), float(b[1])]])
    pv.Construct()
    return {
        "edges": len(pv.GetEdges()),
        "cells": len(pv.GetCells()),
        "vertices": len(pv.GetVertices()),
    }


def _serialize_medial_paths(paths: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "a": int(p.a),
            "b": int(p.b),
            "xy": [[float(x), float(y)] for x, y in p.xy],
            "rho": [float(r) for r in p.rho],
        }
        for p in paths
    ]


def _summarize_medial_paths(paths: list[Any]) -> dict[str, Any]:
    import numpy as np

    total_length = float(sum(np.hypot(*np.diff(p.xy, axis=0).T).sum() for p in paths))
    junctions = {int(n) for p in paths for n in (p.a, p.b)}
    min_rho = float(min((p.rho.min() for p in paths), default=0.0))
    max_rho = float(max((p.rho.max() for p in paths), default=0.0))
    return {
        "path_count": len(paths),
        "total_points": sum(len(p.xy) for p in paths),
        "junction_count": len(junctions),
        "total_length": round(total_length, 9),
        "min_rho": round(min_rho, 9),
        "max_rho_observed": round(max_rho, 9),
    }


def record_medial_and_geos_edge(case_dir: Path) -> None:
    from shapely.geometry import MultiPolygon, Point, Polygon, box

    from gcodile.medial import medial_paths_from_rings, polygons
    from gcodile.model import InputError, JobSpec, PathSet, Polygon2D, Region, Ring2D, StockData, VCarveSpec, to_dict
    from gcodile.ops import SEAM
    from gcodile.vcarve import OUTLINE, QUAD, REACH_QUAD, simplify_outline

    notch_path = validate_source_path(ROOT / "tests" / "fixtures" / "inlay-notch.json")
    notch_data = json.loads(notch_path.read_text(encoding="utf-8"))
    notch_r = notch_data["regions"][0]
    notch_poly = Polygon(notch_r["outer"], notch_r["holes"])
    notch_region = _geom_to_region(notch_poly)

    # Valid JobSpec for input.json
    job_spec = JobSpec(
        name="medial-and-geos-edge",
        machine_id="shapeoko-3-xxl",
        stock=StockData(float(notch_data["stock_xy"][0]), float(notch_data["stock_xy"][1]), 10.0, material="wood"),
        operations=(
            VCarveSpec(
                region=notch_region,
                open_lines=PathSet(()),
                tool="v-60deg-1f",
                max_depth=1.72,
                clear_floor=False,
                label="medial and GEOS edge reference",
            ),
        ),
        notes=("Plain-data medial-axis and GEOS-edge-case oracle shapes.",),
    )
    write_plain_json(case_dir / "input.json", to_dict(job_spec))

    cases = _load_bench_cases()
    b2_simplified_geom = simplify_outline(cases.b2_region(), OUTLINE)

    medial_valid_inputs: list[tuple[str, Any, float, float | None]] = [
        ("rectangle", _geom_to_region(box(0, 0, 10, 6)), 0.0001, None),
        ("acute-triangle", _geom_to_region(Polygon([(0, 0), (20, 0), (0, 5)])), 0.0001, None),
        ("l-concave", _geom_to_region(Polygon([(0, 0), (12, 0), (12, 5), (5, 5), (5, 12), (0, 12)])), 0.0001, None),
        (
            "l-concave-coarse",
            _geom_to_region(Polygon([(0, 0), (12, 0), (12, 5), (5, 5), (5, 12), (0, 12)])),
            0.01,
            None,
        ),
        ("ring-island", _geom_to_region(box(0, 0, 20, 20).difference(box(7, 7, 13, 13))), 0.0001, None),
        (
            "disconnected",
            _geom_to_region(MultiPolygon([box(0, 0, 4, 10), Point(12, 5).buffer(3, quad_segs=16)])),
            0.0001,
            None,
        ),
        ("inlay-notch", notch_region, 0.0001, None),
        ("inlay-notch-capped", notch_region, 0.0001, 0.9),
        ("b2-simplified", _geom_to_region(b2_simplified_geom), 0.0001, None),
    ]

    valid_records: list[dict[str, Any]] = []
    recorded_medial_paths: dict[str, list[dict[str, Any]]] = {}
    for name, reg, xy_err, max_rho in medial_valid_inputs:
        paths = medial_paths_from_rings(reg, xy_error=xy_err, max_rho=max_rho)
        topo = _voronoi_topology_counts(reg)
        valid_records.append({
            "name": name,
            "xy_error": xy_err,
            "max_rho": max_rho,
            "region": to_dict(reg),
            "voronoi": topo,
            **_summarize_medial_paths(paths),
        })
        recorded_medial_paths[name] = _serialize_medial_paths(paths)

    def _raw_ring_region(pts: list[tuple[float, float]]) -> Region:
        return Region((Polygon2D(outer=Ring2D(tuple(pts)), holes=()),))

    invalid_inputs: list[tuple[str, Region, str]] = [
        (
            "invalid-crossing",
            _raw_ring_region([(0.0, 0.0), (10.0, 10.0), (10.0, 0.0), (0.0, 10.0)]),
            "crosses or touches itself",
        ),
        (
            "invalid-touching",
            _raw_ring_region([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (5.0, 0.0), (0.0, 10.0)]),
            "crosses or touches itself",
        ),
        ("invalid-tiny", _raw_ring_region([(0.0, 0.0), (0.000002, 0.0), (0.0, 0.000002)]), "too small"),
        ("invalid-too-large", _raw_ring_region([(0.0, 0.0), (22000.0, 0.0), (22000.0, 10.0), (0.0, 10.0)]), "too large"),
    ]
    invalid_records: list[dict[str, Any]] = []
    for name, reg, expected_sub in invalid_inputs:
        try:
            medial_paths_from_rings(reg)
        except InputError as exc:
            msg = str(exc)
            assert expected_sub in msg, f"{name}: expected {expected_sub!r} in {msg!r}"
            invalid_records.append({
                "name": name,
                "region": to_dict(reg),
                "expected_error_substring": expected_sub,
                "error_message": msg,
            })
        else:
            raise AssertionError(f"Expected InputError for invalid medial case {name!r}")

    write_plain_json(
        case_dir / "medial.json",
        {"valid": valid_records, "invalid": invalid_records},
        compact=True,
    )
    write_gzip_json(case_dir / "medial_paths.json.gz", {"cases": recorded_medial_paths})

    # GEOS-sensitive edge cases
    def geom_summary(g: Any) -> dict[str, Any]:
        polys = polygons(g)
        reg = _geom_to_region(g)
        return {
            "area": round(float(g.area), 9),
            "perimeter": round(float(g.length), 9),
            "bounds": [float(v) for v in g.bounds] if not g.is_empty else None,
            "polygon_count": len(polys),
            "hole_count": sum(len(p.interiors) for p in polys),
            "vertex_count": sum(len(p.outer.points) + sum(len(h.points) for h in p.holes) for p in reg.polygons),
            "region": to_dict(reg),
        }

    quad64_out = notch_poly.buffer(-1.0, quad_segs=QUAD).buffer(0.1, quad_segs=QUAD)
    reach16_out = notch_poly.buffer(-2.0, quad_segs=REACH_QUAD).buffer(2.0, quad_segs=REACH_QUAD)

    seam_sail = Polygon([(10.0, 10.0), (40.0, 10.0), (10.0, 40.0)])
    seam_relief = Polygon([(40.0, 10.0), (40.0, 40.0), (10.0, 40.0), (25.0 + 1e-9, 25.0 + 1e-9)])
    seam_closed = seam_sail.union(seam_relief).buffer(SEAM, join_style="mitre").buffer(-SEAM, join_style="mitre")
    seam_inset = seam_closed.buffer(-2.0, quad_segs=16)

    buffer0_cases_raw: list[tuple[str, Region]] = [
        (
            "bowtie",
            _raw_ring_region([(0.0, 0.0), (30.0, 20.0), (30.0, 0.0), (0.0, 20.0)]),
        ),
        (
            "touching-edge",
            _raw_ring_region([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (5.0, 0.0), (0.0, 10.0)]),
        ),
        (
            "pinched-hole",
            Region((
                Polygon2D(
                    outer=Ring2D(((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
                    holes=(Ring2D(((5.0, 0.0), (15.0, 0.0), (10.0, 10.0))),),
                ),
            )),
        ),
        (
            "zero-width-spike",
            _raw_ring_region([(0.0, 0.0), (10.0, 0.0), (15.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]),
        ),
    ]
    buffer0_records: list[dict[str, Any]] = []
    for name, raw_reg in buffer0_cases_raw:
        raw_poly = _region_to_shapely(raw_reg)
        repaired = raw_poly.buffer(0)
        buffer0_records.append({
            "name": name,
            "input": to_dict(raw_reg),
            "repaired_is_valid": bool(repaired.is_valid),
            **geom_summary(repaired),
        })

    geos_doc = {
        "quad64_cap": {
            "quad_segs": QUAD,
            "steps": [-1.0, 0.1],
            "input": to_dict(notch_region),
            "output": geom_summary(quad64_out),
        },
        "reach_quad16": {
            "quad_segs": REACH_QUAD,
            "steps": [-2.0, 2.0],
            "input": to_dict(notch_region),
            "output": geom_summary(reach16_out),
        },
        "seam_mitre": {
            "seam": SEAM,
            "join_style": "mitre",
            "sail": to_dict(_geom_to_region(seam_sail)),
            "relief": to_dict(_geom_to_region(seam_relief)),
            "closed": geom_summary(seam_closed),
            "inset_minus_2_area": round(float(seam_inset.area), 9),
        },
        "buffer0_repairs": buffer0_records,
    }
    write_plain_json(case_dir / "geos.json", geos_doc, compact=True)


RECORDERS = {
    "heart-profile": record_heart_profile,
    "sign-vengrave": record_sign_vengrave,
    "pocket-and-trace": record_pocket_and_trace,
    "b2-vcarve-plain": record_b2_vcarve_plain,
    "b2-vcarve-clear": record_b2_vcarve_clear,
    "star-clear": record_star_clear,
    "notch-inlay-nc": record_notch_inlay_nc,
    "checker-adversarial": record_checker_adversarial,
    "medial-and-geos-edge": record_medial_and_geos_edge,
}


# ---------------------------------------------------------------- manifest & verification

def _git_sha() -> str:
    res = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _environment_info() -> dict[str, str]:
    import numpy as np
    import shapely

    geos = ".".join(str(v) for v in shapely.geos_version)
    try:
        import pyvoronoi

        pv_ver = str(getattr(pyvoronoi, "__version__", "installed"))
    except ImportError:
        pv_ver = "missing"
    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "shapely": shapely.__version__,
        "geos": geos,
        "pyvoronoi": pv_ver,
    }


def _file_entry(path: Path) -> dict[str, Any]:
    stored = path.stat().st_size
    raw = read_golden_bytes(path)
    return {
        "sha256": sha256_bytes(raw),
        "size_bytes": len(raw),
        "stored_bytes": stored,
        "compressed": path.suffix == ".gz",
    }


def update_manifest(recorded_cases: list[str], golden_dir: Path = GOLDEN_DIR) -> dict[str, Any]:
    manifest_path = golden_dir / "manifest.json"
    existing_files: dict[str, Any] = {}
    if manifest_path.is_file():
        existing_files = dict(json.loads(manifest_path.read_text(encoding="utf-8")).get("files", {}))

    # Drop stale entries for the cases being re-recorded.
    for case in recorded_cases:
        prefix = f"{case}/"
        for key in [k for k in existing_files if k.startswith(prefix)]:
            del existing_files[key]
        case_dir = golden_dir / case
        for p in sorted(case_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(golden_dir).as_posix()
                existing_files[rel] = _file_entry(p)

    manifest = {
        "format": "gcodile-golden-manifest",
        "version": 1,
        "compression": {
            "algorithm": "gzip",
            "level": GZIP_LEVEL,
            "mtime": 0,
            "embedded_filename": False,
            "checksum_scope": "decompressed",
        },
        "recorded_at_git_sha": _git_sha(),
        "environment": _environment_info(),
        "cases": list(ALL_CASES),
        "files": dict(sorted(existing_files.items())),
    }
    write_plain_json(manifest_path, manifest)
    return manifest


def verify_manifest(cases: list[str] | None = None, golden_dir: Path = GOLDEN_DIR) -> list[str]:
    """Verify manifest checksums, file inventory, and schema validity. Returns a list of errors."""
    from jsonschema import Draft202012Validator

    from gcodile.model import load_findings_schema, load_model_schema

    manifest_path = golden_dir / "manifest.json"
    errors: list[str] = []
    if not manifest_path.is_file():
        return [f"Missing manifest: {manifest_path}"]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files_meta: dict[str, Any] = manifest.get("files", {})
    target_cases = cases or list(ALL_CASES)

    if cases is None and manifest.get("cases") != list(ALL_CASES):
        errors.append(f"Manifest cases {manifest.get('cases')} != expected {list(ALL_CASES)}")

    model_validator = Draft202012Validator(load_model_schema())
    finding_validator = Draft202012Validator(load_findings_schema())

    # Check every expected file on disk for the selected cases
    expected_on_disk: set[str] = set()
    for case in target_cases:
        prefix = f"{case}/"
        case_entries = {k: v for k, v in files_meta.items() if k.startswith(prefix)}
        if not case_entries:
            errors.append(f"Case {case!r} has no entries in manifest.json")
            continue
        for rel, meta in case_entries.items():
            expected_on_disk.add(rel)
            p = golden_dir / rel
            if not p.is_file():
                errors.append(f"Missing golden file: {rel}")
                continue
            raw = read_golden_bytes(p)
            digest = sha256_bytes(raw)
            if digest != meta["sha256"]:
                errors.append(f"Checksum mismatch on {rel}: expected {meta['sha256']}, got {digest}")
            if len(raw) != meta["size_bytes"]:
                errors.append(f"Decompressed size mismatch on {rel}: expected {meta['size_bytes']}, got {len(raw)}")

        case_dir = golden_dir / case
        if case_dir.is_dir():
            for p in sorted(case_dir.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(golden_dir).as_posix()
                    if rel not in expected_on_disk:
                        errors.append(f"Unlisted file under tests/golden/: {rel}")

        # Validate input.json against model.schema.json
        inp_path = case_dir / "input.json"
        if inp_path.is_file():
            inp = read_golden_json(inp_path)
            for err in model_validator.iter_errors(inp):
                errors.append(f"{case}/input.json schema error: {err.message}")
        else:
            errors.append(f"Missing {case}/input.json")

        # Validate findings.json against findings.schema.json (if present)
        f_path = case_dir / "findings.json"
        if f_path.is_file():
            fdoc = read_golden_json(f_path)
            container = fdoc.get("files") or fdoc.get("cases") or {}
            for sub_name, sub in container.items():
                for key in ("findings", "op_findings"):
                    for finding in sub.get(key, ()):
                        for err in finding_validator.iter_errors(finding):
                            errors.append(f"{case}/findings.json[{sub_name}].{key} schema error: {err.message}")

    if cases is None:
        all_on_disk = {
            p.relative_to(golden_dir).as_posix()
            for p in golden_dir.rglob("*")
            if p.is_file() and p != manifest_path
        }
        for extra in sorted(all_on_disk - set(files_meta.keys())):
            errors.append(f"Unlisted file under tests/golden/: {extra}")

    return errors


def record_cases(cases: list[str], golden_dir: Path = GOLDEN_DIR) -> dict[str, Any]:
    golden_dir.mkdir(parents=True, exist_ok=True)
    for name in cases:
        case_dir = golden_dir / name
        if case_dir.exists():
            shutil.rmtree(case_dir)
        case_dir.mkdir(parents=True)
        print(f"Recording {name}...", flush=True)
        RECORDERS[name](case_dir)
    manifest = update_manifest(cases, golden_dir=golden_dir)
    errors = verify_manifest(cases, golden_dir=golden_dir)
    if errors:
        raise RuntimeError("Post-record verification failed:\n" + "\n".join(errors))
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record or verify frozen golden fixtures under tests/golden/.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", action="store_true", help="Record golden fixtures from the Python engine.")
    mode.add_argument("--verify", action="store_true", help="Verify manifest checksums and schemas without mutating files.")
    parser.add_argument(
        "--case",
        action="append",
        choices=ALL_CASES,
        help="Restrict to one or more named cases (may be repeated).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=GOLDEN_DIR,
        help="Target golden directory (default: tests/golden).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Isolate GCODILE_SETTINGS before importing gcodile or bench.
    isolate_settings()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    args = parse_args(argv)
    selected = list(args.case) if args.case else list(ALL_CASES)
    golden_dir = args.output_dir.resolve()

    if args.record:
        manifest = record_cases(selected, golden_dir=golden_dir)
        manifest_path = golden_dir / "manifest.json"
        total_stored = sum(v["stored_bytes"] for v in manifest["files"].values()) + manifest_path.stat().st_size
        print(f"Recorded {len(selected)} case(s). Total tests/golden/ stored size: {total_stored / (1024 * 1024):.2f} MiB")
        return 0

    errors = verify_manifest(selected if args.case else None, golden_dir=golden_dir)
    if errors:
        print("Golden verification FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"Verified {len(selected)} golden case(s): OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
