//! SVG bytes to plain data, with no I/O (phase 5b, first slice of the `gcodile-formats` core crate).
//!
//! [`read_svg`] is the twin of the reader in `gcodile/formats/svg.py` (`read_svg`, `document`, the transform, style,
//! colour and path parsing): the same elements, the same flattening rule, the same findings, so a host without Python
//! sees what the laser checker and the drawing import see. Coordinates come back in mm with Y up (0 = bottom edge of
//! the document), like the rest of gcodile. The geometry that Python builds with shapely (even-odd areas,
//! `buffer(0)`, unions) stays with the caller or `gcodile-geom`.
//!
//! DXF is not here yet: Python has no DXF reader to match, so which entities and units to read is an open decision
//! (see `docs/architecture/target/roadmap.md`, phase 5b).

mod color;
mod svg;

pub use svg::{
    CUT, ENGRAVE, Fill, Frame, Knockout, StrokeLine, SubPath, SvgFile, TextMark, read_frame,
    read_svg, read_svg_bytes,
};

use thiserror::Error;

/// A file that cannot be read at all (the reader reports everything else as findings in the result).
#[derive(Debug, Error, PartialEq, Eq)]
pub enum FormatsError {
    #[error("not an SVG file: {0}")]
    NotSvg(String),
}
