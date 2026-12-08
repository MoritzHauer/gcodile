//! The build's one `getrandom` 0.3 hook (risk K13, ADR 0014). `native/.cargo/config.toml` selects the custom
//! backend for every wasm32 build; getrandom (through boostvoronoi's `ahash`) then calls this function, and without
//! it the linked `.wasm` would import `env.__getrandom_v03_custom`. Only leaf crates define it, never a core crate.
//!
//! A SplitMix64 stream from a fixed seed, deterministic per instance and call order: a fresh instance that makes the
//! same calls in the same order gets the same bytes, on any host, so hash seeds (and any order that follows from
//! them) do not depend on the clock or the host. The bytes are never all zeros.

use std::sync::atomic::{AtomicU64, Ordering};

/// The fixed seed (the golden ratio's 64-bit fraction, SplitMix64's own increment).
const GAMMA: u64 = 0x9E37_79B9_7F4A_7C15;

static STATE: AtomicU64 = AtomicU64::new(GAMMA);

fn next() -> u64 {
    let mut z = STATE
        .fetch_add(GAMMA, Ordering::Relaxed)
        .wrapping_add(GAMMA);
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

/// Fill `len` bytes at `dest` with the next bytes of the stream.
///
/// # Safety
/// getrandom calls it with `len` writable bytes at `dest`.
#[unsafe(no_mangle)]
unsafe extern "Rust" fn __getrandom_v03_custom(
    dest: *mut u8,
    len: usize,
) -> Result<(), getrandom::Error> {
    if len == 0 {
        return Ok(());
    }
    // SAFETY: getrandom hands over `len` writable bytes at `dest`.
    let buf = unsafe { std::slice::from_raw_parts_mut(dest, len) };
    for chunk in buf.chunks_mut(8) {
        let bytes = next().to_le_bytes();
        chunk.copy_from_slice(&bytes[..chunk.len()]);
    }
    if buf.iter().all(|&b| b == 0) {
        buf[0] = 1;
    }
    Ok(())
}
