//! Canonical finding types and the additive finding-code registry.

use std::fmt;

use serde::{Deserialize, Deserializer, Serialize};

/// Severity of a diagnostic finding (`ERROR`, `WARNING`, or `INFO`).
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "UPPERCASE")]
pub enum Severity {
    Error,
    Warning,
    Info,
}

impl fmt::Display for Severity {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Error => f.write_str("ERROR"),
            Self::Warning => f.write_str("WARNING"),
            Self::Info => f.write_str("INFO"),
        }
    }
}

/// A single diagnostic finding from the checker, a generator, or input validation.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Finding {
    pub level: Severity,
    pub text: String,
    /// A registered canonical code (`model.schema.json` `FindingCode`), a registered legacy alias, or `""`.
    ///
    /// Legacy aliases are accepted and kept verbatim (ADR 0010 keeps them until every emitter is canonical:
    /// Python's `InputError.finding()` still emits `"INPUT"`); callers normalize with [`canonical_code`].
    #[serde(default, deserialize_with = "deserialize_code")]
    pub code: String,
    #[serde(default)]
    pub value: Option<f64>,
}

fn deserialize_code<'de, D: Deserializer<'de>>(deserializer: D) -> Result<String, D::Error> {
    let code = String::deserialize(deserializer)?;
    if code.is_empty() || is_known_code(canonical_code(&code)) {
        Ok(code)
    } else {
        Err(serde::de::Error::custom(format!(
            "unknown finding code {code:?} (not in the finding-code registry)"
        )))
    }
}

impl fmt::Display for Finding {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "[{}] {}", self.level, self.text)
    }
}

/// Registered `(canonical_code, legacy_alias)` pairs (`""` when no legacy alias existed).
///
/// Mirrors `gcodile/model/findings.py` (`FINDING_CODES`) and `gcodile/data/schemas/findings.schema.json`.
pub const ALL_FINDING_CODES: &[(&str, &str)] = &[
    // Independent G-code checker
    ("check.gcode.unchecked", "UNCHECKED_CODE"),
    ("check.gcode.arcs_unsupported", ""),
    ("check.gcode.line_too_long", ""),
    ("check.gcode.missing_g21", ""),
    ("check.gcode.inches_g20", ""),
    ("check.gcode.incremental_g91", ""),
    ("check.gcode.no_moves", ""),
    ("check.info.extents", ""),
    ("check.bounds.below_zero", ""),
    ("check.bounds.work_area", ""),
    ("check.bounds.clamp_area", ""),
    ("check.depth.spoilboard", ""),
    ("check.depth.flute_length", ""),
    ("check.depth.vbit_usable", ""),
    ("check.info.not_through", ""),
    ("check.rapid.in_material", ""),
    ("check.bounds.outside_stock", ""),
    ("check.bounds.stock_edge", ""),
    ("check.feed.missing", ""),
    ("check.info.feeds", ""),
    ("check.feed.above_machine", ""),
    ("check.feed.above_preset", ""),
    ("check.plunge.above_preset", ""),
    ("check.cut.too_deep", "CUT_TOO_DEEP"),
    ("check.info.vbit_cut_depth", ""),
    ("check.info.cut_depth", ""),
    ("check.floor.too_thin", ""),
    ("check.spindle.out_of_range", ""),
    ("check.spindle.missing", ""),
    ("check.end.below_safe_z", ""),
    ("check.info.runtime", ""),
    // Toolpath generators
    ("build.vcarve.open_path", "VCARVE_OPEN_PATH"),
    ("build.vcarve.empty", "VCARVE_EMPTY"),
    ("build.vcarve.thin_skipped", "VCARVE_THIN_SKIPPED"),
    // Job input errors
    ("job.input", "INPUT"),
    // Operation registry plugins
    ("job.ops.plugin_broken", ""),
    ("job.ops.plugin_clash", ""),
    // V-inlay pair problems and outline notes
    ("pair.inlay_file", "INLAY_FILE"),
    ("pair.inlay_input", "INLAY_INPUT"),
    ("pair.thickness.required", "THICKNESS_REQUIRED"),
    ("pair.base_too_thin", "BASE_TOO_THIN"),
    ("pair.backing_too_thin", "BACKING_TOO_THIN"),
    ("pair.inlay_depths", "INLAY_DEPTHS"),
    ("pair.vbit_too_small", "VBIT_TOO_SMALL"),
    ("pair.vbit_tip_unsupported", "VBIT_TIP_UNSUPPORTED"),
    ("pair.feature_too_thin", "FEATURE_TOO_THIN"),
    ("pair.inlay_corner_loss", "INLAY_CORNER_LOSS"),
    ("pair.shape.text", "TEXT_NOT_PATH"),
    ("pair.invalid_region", "INVALID_REGION"),
    ("pair.inlay_outside_stock", "INLAY_OUTSIDE_STOCK"),
    ("pair.inlay_engine_missing", "INLAY_ENGINE_MISSING"),
    ("pair.inlay_cut_too_deep", "INLAY_CUT_TOO_DEEP"),
    ("pair.inlay_unchecked_code", "INLAY_UNCHECKED_CODE"),
    ("pair.inlay_collision", "INLAY_COLLISION"),
    ("pair.inlay_void", "INLAY_VOID"),
    ("pair.inlay_glue_gap", "INLAY_GLUE_GAP"),
    ("pair.inlay_check_too_large", "INLAY_CHECK_TOO_LARGE"),
    ("pair.inlay_fit_unresolved", "INLAY_FIT_UNRESOLVED"),
    ("pair.inlay_vonly_too_long", "INLAY_VONLY_TOO_LONG"),
    ("pair.long_job", "INLAY_LONG_JOB"),
    ("pair.inlay_check_failed", "INLAY_CHECK_FAILED"),
    ("pair.outline.loss", "OUTLINE_LOSS"),
    ("pair.outline.filled", "OUTLINE_FILLED"),
    ("pair.outline.small", "OUTLINE_SMALL"),
    ("pair.outline.gone", "OUTLINE_GONE"),
    ("pair.outline.passes", "OUTLINE_PASSES"),
    // Job input problems and build results of the job family (protocol v3)
    ("build.toolpath", ""),
    ("build.milled", ""),
    ("build.hold.tabs", ""),
    ("job.document", ""),
    ("job.stock.size", ""),
    ("job.stock.thickness", ""),
    ("job.cutter.unknown", ""),
    ("job.empty", ""),
    ("job.op.unknown", ""),
    ("job.op.unsupported", ""),
    ("job.line.empty", ""),
    ("job.depth.missing", ""),
    ("job.depth.too_deep", ""),
    ("job.depth.vbit", ""),
    ("job.region.off_stock", ""),
    ("job.region.open", ""),
    ("job.region.invalid", ""),
    ("job.region.narrow", ""),
    ("job.region.gap", ""),
    ("job.region.too_close", ""),
    ("job.region.empty", ""),
    ("job.region.separate", ""),
    ("job.vcarve.bit", ""),
    ("job.dialect", ""),
    ("job.settings.raised", ""),
];

/// Map a legacy finding code to its canonical namespaced code; pass canonical or unknown codes through.
#[must_use]
pub fn canonical_code(code: &str) -> &str {
    for &(canonical, legacy) in ALL_FINDING_CODES {
        if !legacy.is_empty() && legacy == code {
            return canonical;
        }
    }
    code
}

/// Return whether `code` is a registered canonical finding code.
#[must_use]
pub fn is_known_code(code: &str) -> bool {
    ALL_FINDING_CODES
        .iter()
        .any(|&(canonical, _)| canonical == code)
}
