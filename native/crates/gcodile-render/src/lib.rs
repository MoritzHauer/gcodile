//! PNG previews with tiny-skia and the removal heightmap export, for hosts without Python.
//!
//! Layer 2 of `docs/architecture/target/README.md`: depends only on `gcodile-model`, builds for
//! `wasm32-unknown-unknown` and does no I/O: every function returns the bytes of a PNG (or raw numbers).
//! Pixels are not a contract (the Python engine renders the same previews with matplotlib); the content is: what
//! `gcodile/sim.py::render` draws, without its text (no font is shipped).
//!
//! The input is preview *data*: the model's [`gcodile_model::Stock`] and [`gcodile_model::Move`] (the moves of a
//! [`gcodile_model::ToolpathPreview`]) for the top view, and a [`HeightGrid`] (the same cells as
//! `gcodile-verify`'s `Heightmap`, copied by the caller: this crate must not depend on the verifier or a
//! generator) for the milled result and the removal export.

mod heightmap;
mod topview;

pub use heightmap::{HeightGrid, removal_depths, removal_gray16_png, shaded_png};
pub use topview::{RenderOptions, View, toolpath_png};

use thiserror::Error;

/// Errors of the renderers.
#[derive(Debug, Error, PartialEq)]
pub enum RenderError {
    /// The input cannot be drawn (non-finite coordinates, a grid whose size does not match its cells, ...).
    #[error("render: {0}")]
    InvalidInput(String),
    /// The PNG encoder failed.
    #[error("render: PNG encoding failed: {0}")]
    Encode(String),
}

/// Encode 8-bit RGBA premultiplied-free pixels as PNG.
pub(crate) fn encode_png(
    width: u32,
    height: u32,
    color: png::ColorType,
    depth: png::BitDepth,
    data: &[u8],
) -> Result<Vec<u8>, RenderError> {
    let mut out = Vec::new();
    let mut enc = png::Encoder::new(&mut out, width, height);
    enc.set_color(color);
    enc.set_depth(depth);
    let mut w = enc
        .write_header()
        .map_err(|e| RenderError::Encode(e.to_string()))?;
    w.write_image_data(data)
        .map_err(|e| RenderError::Encode(e.to_string()))?;
    w.finish().map_err(|e| RenderError::Encode(e.to_string()))?;
    Ok(out)
}
