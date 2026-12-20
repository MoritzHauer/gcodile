"""Reading the job document of protocol v3 (versions 1, 2 and 3) into the job.json that `package.to_job` reads.

Versions 1 and 2 are read as `gcodile package` reads them (ADR 0006), so a v2 job answers the same through either.
Version 3 (protocol-v3.md "How v3 generalizes job.json v2") adds, all optional:

- `dialect`: the controller dialect the host expects; refused when the machine writes another one.
- operation `id`: the host's object, the `shape_id` findings point at.
- `segments` instead of `outer`/`holes`, `lines` or `rings`: subpaths of lines, arcs and cubics
  (`gcodile.model.segments`), flattened to within `tolerance` (default 0.05 mm) and closed within `close`
  (default 0.01 mm). Both may be set on the job and on an operation. The core groups the rings (the extension's
  rule, now the same for every host): an engraving follows every subpath, a V-carving fills its rings even-odd, and
  a cut or pocket takes the largest ring as its outline and the others as holes.
- `cutter` per operation (the job's `cutter` may then be left out).

A v3 reader ignores keys it does not know (the strict `job-v3.schema.json` is for the producers' tests) but refuses
an operation kind it does not know with a finding. Not a job document at all (format, version, units, the types of
the keys it needs) is a `BadRequest`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .. import package
from ..model import segments
from ..package import Problem
from . import BadRequest

JOB_VERSIONS = (1, 2, 3)
MILL_KINDS = ("cut_out", "cut_hole", "pocket", "engrave", "vcarve")
V3_KINDS = (*MILL_KINDS, "drill")   # what version 3 runs; any other kind is refused with a finding (`package.to_job`)


@dataclass
class JobDoc:
    """A read job document: `data` is what `package.to_job` reads, `ops` the request's own operations
    (`data["operations"][k]` is `ops[index[k]]`), `problems` the refusals found while reading (index into `ops`)."""
    params: dict
    data: dict
    index: list[int]
    problems: list[Problem] = field(default_factory=list)

    @property
    def version(self) -> int:
        return int(self.params["version"])

    @property
    def name(self) -> str:
        return package._name(self.data.get("name", "router"))

    @property
    def ops(self) -> list[dict]:
        return self.params.get("operations", [])


def _bad(text: str) -> BadRequest:
    return BadRequest(text, [{"severity": "error", "code": "job.document", "text": text}])


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _need(obj: dict, key: str, kind: type | tuple[type, ...], where: str, optional: bool = False) -> Any:
    if key not in obj:
        if optional:
            return None
        raise _bad(f"{where} has no '{key}'")
    v = obj[key]
    if kind is float:
        if not _num(v):
            raise _bad(f"{where} '{key}' must be a number")
    elif kind is bool:
        if not isinstance(v, bool):
            raise _bad(f"{where} '{key}' must be true or false")
    elif not isinstance(v, kind) or isinstance(v, bool):
        raise _bad(f"{where} '{key}' has the wrong type")
    return v


def _points(v: Any, where: str) -> None:
    if not isinstance(v, list) or not all(isinstance(p, list) and len(p) == 2 and all(_num(c) for c in p) for p in v):
        raise _bad(f"{where} must be a list of points [x, y]")


def _rings(v: Any, where: str) -> None:
    if not isinstance(v, list):
        raise _bad(f"{where} must be a list of point lists")
    for k, r in enumerate(v):
        _points(r, f"{where} {k}")


def _legacy_geometry(op: dict, kind: str, where: str) -> None:
    """The v1/v2 keys an operation of `kind` needs to be read (their types; the values the engine judges)."""
    if kind == "engrave":
        _rings(op.get("lines", []), f"{where} 'lines'")
    elif kind == "vcarve":
        _rings(op.get("rings", []), f"{where} 'rings'")
    elif kind in MILL_KINDS:
        if op.get("open"):
            return
        if "outer" not in op:
            raise _bad(f"{where} has no 'outer'")
        _points(op["outer"], f"{where} 'outer'")
        _rings(op.get("holes", []), f"{where} 'holes'")


def read(params: Any) -> JobDoc:
    """The job document `params` read, or `BadRequest` when it is not one this engine reads."""
    if not isinstance(params, dict):
        raise _bad("the params must be a job document (a JSON object)")
    if params.get("format") != package.FORMAT:
        raise _bad(f"not a {package.FORMAT} document (format {params.get('format')!r})")
    version = params.get("version")
    if isinstance(version, bool) or version not in JOB_VERSIONS:
        raise _bad(f"job version {version!r} is not one this engine reads ({', '.join(map(str, JOB_VERSIONS))})")
    if params.get("units") != "mm":
        raise _bad("units must be mm")
    stock = _need(params, "stock", dict, "the job")
    for key in ("width", "height", "thickness"):
        _need(stock, key, float, "the stock")
    _need(params, "machine", str, "the job")
    ops = _need(params, "operations", list, "the job")
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise _bad(f"operation {i} must be an object")
        _need(op, "kind", str, f"operation {i}")
        if op.get("depth") is not None:   # every version: a depth is a number (null or missing: the default)
            _need(op, "depth", float, f"operation {i}")
    _need(params, "name", str, "the job", optional=True)
    _need(params, "options", dict, "the job", optional=True)
    if version in (1, 2):
        _need(params, "cutter", str, "the job")
        for i, op in enumerate(ops):
            _legacy_geometry(op, op["kind"], f"operation {i}")
        # as `gcodile package` reads it: the same dict, the same answer
        return JobDoc(params, params, list(range(len(ops))))
    return _read_v3(params, ops)


def _read_v3(params: dict, ops: list[dict]) -> JobDoc:
    cutter = _need(params, "cutter", str, "the job", optional=True)
    _need(params, "name", str, "the job", optional=True)
    _need(params, "dialect", str, "the job", optional=True)
    opts = _need(params, "options", dict, "the job", optional=True) or {}
    for key in ("tabs", "air_frame"):
        _need(opts, key, bool, "the options", optional=True)
    tol = _positive(params, "tolerance", "the job", segments.TOLERANCE)
    close = _positive(params, "close", "the job", segments.CLOSE)
    data: dict[str, Any] = {
        "format": package.FORMAT, "version": 3, "units": "mm", "name": params.get("name", "router"),
        "stock": {k: params["stock"][k] for k in ("width", "height", "thickness")},
        "cutter": cutter or "", "machine": params["machine"],
        "options": {"tabs": opts.get("tabs", True), "air_frame": opts.get("air_frame", False)},
        "operations": []}
    doc = JobDoc(params, data, [])
    for i, op in enumerate(ops):
        where = f"operation {i}"
        kind = op["kind"]
        sid = op.get("id")
        if sid is not None and not isinstance(sid, str):
            raise _bad(f"{where} 'id' must be a string")
        label = _need(op, "label", str, where, optional=True) or sid or ""
        out: dict[str, Any] = {"kind": kind, "id": sid, "label": label}
        if kind not in V3_KINDS:   # refused by to_job with a finding, whatever else it holds
            doc.data["operations"].append(out)
            doc.index.append(i)
            continue
        own = _need(op, "cutter", str, where, optional=True)
        if own:
            out["cutter"] = own
        elif not cutter:
            raise _bad(f"{where} names no cutter, and the job has none")
        for key in ("depth",):
            if _need(op, key, float, where, optional=True) is not None:
                out[key] = op[key]
        if kind == "drill":
            _points(op.get("points", []), f"{where} 'points'")
            out["points"] = op.get("points", [])
            if _need(op, "through", bool, where, optional=True) is not None:
                out["through"] = op["through"]
            peck = op.get("peck")
            if peck is not None and not _num(peck):
                raise _bad(f"{where} 'peck' must be a number or null")
            out["peck"] = peck
            doc.data["operations"].append(out)
            doc.index.append(i)
            continue
        if kind == "vcarve":
            out["bit"] = _need(op, "bit", str, where, optional=True) or ""
            out["clear"] = op["clear"] if _need(op, "clear", bool, where, optional=True) is not None else True
        if "segments" in op:
            try:
                found = segments.rings(op["segments"], _positive(op, "tolerance", where, tol),
                                       _positive(op, "close", where, close))
            except segments.SegmentError as e:
                raise _bad(f"{where}: {e}") from e
            if not _shape(out, kind, found, label, i, doc):
                continue
        else:
            _legacy_geometry(op, kind, where)
            for key in ("outer", "holes", "lines", "rings", "open"):
                if key in op:
                    out[key] = op[key]
        doc.data["operations"].append(out)
        doc.index.append(i)
    return doc


def _positive(obj: dict, key: str, where: str, default: float) -> float:
    v = _need(obj, key, float, where, optional=True)
    if v is None:
        return default
    if v <= 0:
        raise _bad(f"{where} '{key}' must be above 0 mm")
    return float(v)


def _shape(out: dict, kind: str, found: list, label: str, i: int, doc: JobDoc) -> bool:
    """Put the flattened rings into `out` as the kind reads them; False (with the refusal) when they cannot be."""
    if not found:
        doc.problems.append(Problem("The shape is empty.", label, "job.region.empty", i))
        return False
    if kind == "engrave":
        out["lines"] = [[list(p) for p in (pts + pts[:1] if closed else pts)] for pts, closed in found]
        return True
    if kind == "vcarve":
        out["open"] = not all(closed for _, closed in found)
        out["rings"] = [[list(p) for p in pts] for pts, _ in found]
        return True
    region = segments.region_of(found)
    assert region is not None
    if region.separate:
        doc.problems.append(Problem("It holds several separate shapes. Give each its own operation.", label,
                                    "job.region.separate", i))
        return False
    out["open"] = region.open
    out["outer"] = [list(p) for p in region.outer]
    out["holes"] = [[list(p) for p in h] for h in region.holes]
    return True
