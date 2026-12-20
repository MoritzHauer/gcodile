"""The v3 result shape, shared by every method family (protocol-v3.md "Results and findings").

    {"ok", "findings": [{"severity", "code", "text", "shape_id"?, "op"?, "label"?}], "artefacts": [...],
     "previews": {...}, "minutes", "zero_point", "input_digest", "engine"}

Families build their answers with these helpers so the shape is the same for a job, a pair or a G-code check.
"""
from __future__ import annotations

import hashlib
import json
from importlib import metadata
from typing import Any

from ..model.errors import Finding
from ..model.findings import canonical_code

SEVERITY = {"ERROR": "error", "WARNING": "warning", "INFO": "info"}


def engine_version() -> str:
    try:
        return metadata.version("gcodile")
    except metadata.PackageNotFoundError:   # a source checkout that is not installed
        return "0+unknown"


def finding(severity: str, code: str, text: str, *, shape_id: str | None = None, op: int | None = None,
            label: str | None = None) -> dict:
    """One v3 finding. `severity` is error, warning or info (the checker's uppercase levels are accepted); `code` is
    mapped from a legacy alias to its canonical name (`gcodile.model.findings`)."""
    out: dict[str, Any] = {"severity": SEVERITY.get(severity, severity), "code": canonical_code(code), "text": text}
    if shape_id is not None:
        out["shape_id"] = shape_id
    if op is not None:
        out["op"] = op
    if label is not None:
        out["label"] = label
    return out


def from_model(f: Finding, default_code: str, **where: Any) -> dict:
    """A `model.errors.Finding` as a v3 finding; `default_code` names it when the finding has no code of its own."""
    return finding(f.level, f.code or default_code, f.text, **where)


def digest(params: Any) -> str:
    """`input_digest`: sha256 of the canonical JSON of the request's params, so a host can tell stale files."""
    text = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def result(ok: bool, findings: list[dict], *, artefacts: list[dict] | None = None, previews: dict | None = None,
           minutes: float | None = None, zero_point: str | None = None, input_digest: str | None = None,
           **extra: Any) -> dict:
    """A v3 result. `extra` carries a family's own keys (and the derived v2 fields while hosts read v2)."""
    return {"ok": ok, "findings": findings, "artefacts": artefacts or [], "previews": previews or {},
            "minutes": minutes, "zero_point": zero_point, "input_digest": input_digest, "engine": engine_version(),
            **extra}
