"""Canonical, cycle-free plain-data model package for gcodile.

Imports only the Python standard library; zero dependency on `config`, `inlay_model`,
`problems`, `shapely`, or `numpy`.
"""
from __future__ import annotations

from .errors import Finding, InputError, UnknownName, Unsupported, finding_of
from .findings import FINDING_CODES, LEGACY_ALIASES, SEVERITIES, canonical_code, is_known_code
from .geometry import PathSet, Polygon2D, Region, Ring2D
from .operations import (
    JobSpec,
    OperationSpec,
    PocketSpec,
    ProfileSpec,
    TabsSpec,
    TraceSpec,
    VCarveSpec,
    VEngraveSpec,
)
from .previews import DrawingPreview, ToolpathPreview, VerifiedFileSummary
from .schemas import (
    CONTRACT_SCHEMAS,
    findings_schema,
    from_dict,
    load_findings_schema,
    load_model_schema,
    load_schema,
    model_schema,
    operation_from_dict,
    to_dict,
)
from .types import (
    LaserSpec,
    LibraryData,
    Machine,
    Material,
    MillSpec,
    Move,
    PostContext,
    Preset,
    Provenance,
    StockData,
    Tool,
    Toolpath,
)
from .vprofile import DEPTH_RESERVE, MAX_TIP, MIN_BASE_FLOOR, VProfile, mm, vbit_usable_depth

__all__ = [
    "CONTRACT_SCHEMAS",
    "DEPTH_RESERVE",
    "FINDING_CODES",
    "LEGACY_ALIASES",
    "MAX_TIP",
    "MIN_BASE_FLOOR",
    "SEVERITIES",
    "DrawingPreview",
    "Finding",
    "InputError",
    "JobSpec",
    "LaserSpec",
    "LibraryData",
    "Machine",
    "Material",
    "MillSpec",
    "Move",
    "OperationSpec",
    "PathSet",
    "PocketSpec",
    "Polygon2D",
    "PostContext",
    "Preset",
    "ProfileSpec",
    "Provenance",
    "Region",
    "Ring2D",
    "StockData",
    "TabsSpec",
    "Tool",
    "Toolpath",
    "ToolpathPreview",
    "TraceSpec",
    "UnknownName",
    "Unsupported",
    "VCarveSpec",
    "VEngraveSpec",
    "VProfile",
    "VerifiedFileSummary",
    "canonical_code",
    "finding_of",
    "findings_schema",
    "from_dict",
    "is_known_code",
    "load_findings_schema",
    "load_model_schema",
    "load_schema",
    "mm",
    "model_schema",
    "operation_from_dict",
    "to_dict",
    "vbit_usable_depth",
]
