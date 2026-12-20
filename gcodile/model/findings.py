"""Canonical finding-code registry and legacy-alias mapping.

Finding codes are stable, namespaced identifiers (`check.*`, `build.*`, `job.*`, `pair.*`).
Additive only: existing codes are never removed or silently renamed; legacy codes map to their
canonical counterparts through `FINDING_CODES` and `canonical_code()`.
"""
from __future__ import annotations

SEVERITIES: tuple[str, ...] = ("ERROR", "WARNING", "INFO")

# Canonical finding code -> legacy alias ("" when no legacy alias existed).
FINDING_CODES: dict[str, str] = {
    # Independent G-code checker (`gcodile/check.py`)
    "check.gcode.unchecked": "UNCHECKED_CODE",
    "check.gcode.arcs_unsupported": "",
    "check.gcode.line_too_long": "",
    "check.gcode.missing_g21": "",
    "check.gcode.inches_g20": "",
    "check.gcode.incremental_g91": "",
    "check.gcode.no_moves": "",
    "check.info.extents": "",
    "check.bounds.below_zero": "",
    "check.bounds.work_area": "",
    "check.bounds.clamp_area": "",
    "check.depth.spoilboard": "",
    "check.depth.flute_length": "",
    "check.depth.vbit_usable": "",
    "check.info.not_through": "",
    "check.rapid.in_material": "",
    "check.bounds.outside_stock": "",
    "check.bounds.stock_edge": "",
    "check.feed.missing": "",
    "check.info.feeds": "",
    "check.feed.above_machine": "",
    "check.feed.above_preset": "",
    "check.plunge.above_preset": "",
    "check.cut.too_deep": "CUT_TOO_DEEP",
    "check.info.vbit_cut_depth": "",
    "check.info.cut_depth": "",
    "check.floor.too_thin": "",
    "check.spindle.out_of_range": "",
    "check.spindle.missing": "",
    "check.end.below_safe_z": "",
    "check.info.runtime": "",
    # Toolpath generators (`gcodile/vcarve.py`)
    "build.vcarve.open_path": "VCARVE_OPEN_PATH",
    "build.vcarve.empty": "VCARVE_EMPTY",
    "build.vcarve.thin_skipped": "VCARVE_THIN_SKIPPED",
    # Job input errors (`gcodile/model/errors.py`)
    "job.input": "INPUT",
    # Operation registry plugins (`gcodile/opkinds.py`, the `gcodile.ops` entry points)
    "job.ops.plugin_broken": "",
    "job.ops.plugin_clash": "",
    # V-inlay pair problems and outline notes (`gcodile/inlay_model.py`, `gcodile/inlay_outline.py`)
    "pair.inlay_file": "INLAY_FILE",
    "pair.inlay_input": "INLAY_INPUT",
    "pair.thickness.required": "THICKNESS_REQUIRED",
    "pair.base_too_thin": "BASE_TOO_THIN",
    "pair.backing_too_thin": "BACKING_TOO_THIN",
    "pair.inlay_depths": "INLAY_DEPTHS",
    "pair.vbit_too_small": "VBIT_TOO_SMALL",
    "pair.vbit_tip_unsupported": "VBIT_TIP_UNSUPPORTED",
    "pair.feature_too_thin": "FEATURE_TOO_THIN",
    "pair.inlay_corner_loss": "INLAY_CORNER_LOSS",
    "pair.shape.text": "TEXT_NOT_PATH",
    "pair.invalid_region": "INVALID_REGION",
    "pair.inlay_outside_stock": "INLAY_OUTSIDE_STOCK",
    "pair.inlay_engine_missing": "INLAY_ENGINE_MISSING",
    "pair.inlay_cut_too_deep": "INLAY_CUT_TOO_DEEP",
    "pair.inlay_unchecked_code": "INLAY_UNCHECKED_CODE",
    "pair.inlay_collision": "INLAY_COLLISION",
    "pair.inlay_void": "INLAY_VOID",
    "pair.inlay_glue_gap": "INLAY_GLUE_GAP",
    "pair.inlay_check_too_large": "INLAY_CHECK_TOO_LARGE",
    "pair.inlay_fit_unresolved": "INLAY_FIT_UNRESOLVED",
    "pair.inlay_vonly_too_long": "INLAY_VONLY_TOO_LONG",
    "pair.long_job": "INLAY_LONG_JOB",
    "pair.inlay_check_failed": "INLAY_CHECK_FAILED",
    "pair.outline.loss": "OUTLINE_LOSS",
    "pair.outline.filled": "OUTLINE_FILLED",
    "pair.outline.small": "OUTLINE_SMALL",
    "pair.outline.gone": "OUTLINE_GONE",
    "pair.outline.passes": "OUTLINE_PASSES",
    # Job input problems and build results of the job family (`gcodile/package.py`, `gcodile/engine/job.py`)
    "build.toolpath": "",
    "build.milled": "",
    "build.hold.tabs": "",
    "job.document": "",
    "job.stock.size": "",
    "job.stock.thickness": "",
    "job.cutter.unknown": "",
    "job.empty": "",
    "job.op.unknown": "",
    "job.op.unsupported": "",
    "job.line.empty": "",
    "job.depth.missing": "",
    "job.depth.too_deep": "",
    "job.depth.vbit": "",
    "job.region.off_stock": "",
    "job.region.open": "",
    "job.region.invalid": "",
    "job.region.narrow": "",
    "job.region.gap": "",
    "job.region.too_close": "",
    "job.region.empty": "",
    "job.region.separate": "",
    "job.vcarve.bit": "",
    "job.dialect": "",
    "job.settings.raised": "",
}

LEGACY_ALIASES: dict[str, str] = {
    legacy: canonical for canonical, legacy in FINDING_CODES.items() if legacy
}


def canonical_code(code: str) -> str:
    """Map a legacy finding code to its canonical namespaced code; pass canonical or unknown codes through."""
    return LEGACY_ALIASES.get(code, code)


def is_known_code(code: str) -> bool:
    """Whether `code` is a registered canonical finding code."""
    return code in FINDING_CODES


def host_hints(host: str) -> dict[str, str]:
    """A host adapter's remediation hints by finding code, `gcodile/data/hints/<host>.json` (e.g. "inkscape").
    v3 findings name no host UI (protocol-v3.md "Results and findings"); the adapter adds its hint by code."""
    import json
    from importlib import resources
    text = resources.files("gcodile").joinpath("data", "hints", f"{host}.json").read_text(encoding="utf-8")
    return dict(json.loads(text)["hints"])
