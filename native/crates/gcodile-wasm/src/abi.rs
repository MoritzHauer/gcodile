//! The plain exports of the `.wasm` (wasm32 only): a request buffer in, a status out, the answer in a buffer the
//! harness keeps until the next call. A host needs nothing but the module's own memory: no imports, no glue.
//!
//! ```text
//! ptr = gcodile_wasm_alloc(len)          write the UTF-8 JSON request to memory[ptr .. ptr + len]
//! status = gcodile_wasm_<kernel>(ptr, len)
//! gcodile_wasm_free(ptr, len)
//! answer = memory[gcodile_wasm_output_ptr() .. + gcodile_wasm_output_len()]   status 0: JSON, 1: the message
//! ```

use std::alloc::{Layout, alloc, dealloc};
use std::cell::RefCell;

use crate::api::{self, ABI_VERSION, Answer};
use crate::job;

thread_local! {
    /// The last call's answer or message.
    static OUTPUT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

/// The layout of a request buffer: align 1 and at least one byte, so a zero-length request still gets a pointer of
/// its own; `None` for a length no layout holds (above `isize::MAX`).
fn layout(len: usize) -> Option<Layout> {
    Layout::from_size_align(len.max(1), 1).ok()
}

/// A buffer of `len` bytes for a request; 0 when memory runs out or no buffer can be that long.
#[unsafe(no_mangle)]
pub extern "C" fn gcodile_wasm_alloc(len: usize) -> *mut u8 {
    match layout(len) {
        // SAFETY: the layout has a non-zero size.
        Some(l) => unsafe { alloc(l) },
        None => std::ptr::null_mut(),
    }
}

/// Give back a buffer of [`gcodile_wasm_alloc`].
///
/// # Safety
/// `ptr` and `len` must be a pair that `gcodile_wasm_alloc` returned and not freed yet.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn gcodile_wasm_free(ptr: *mut u8, len: usize) {
    // a null pointer (also what alloc answers for a length without a layout) owns nothing
    if let (false, Some(l)) = (ptr.is_null(), layout(len)) {
        // SAFETY: the caller hands back a buffer of gcodile_wasm_alloc(len), whose layout this is.
        unsafe { dealloc(ptr, l) }
    }
}

/// Where the last call's answer (status 0) or message (status 1) starts.
#[unsafe(no_mangle)]
pub extern "C" fn gcodile_wasm_output_ptr() -> *const u8 {
    OUTPUT.with_borrow(|o| o.as_ptr())
}

/// The length in bytes of the last call's answer or message.
#[unsafe(no_mangle)]
pub extern "C" fn gcodile_wasm_output_len() -> usize {
    OUTPUT.with_borrow(Vec::len)
}

/// [`ABI_VERSION`]: raised when an export or a request changes incompatibly.
#[unsafe(no_mangle)]
pub extern "C" fn gcodile_wasm_abi_version() -> u32 {
    ABI_VERSION
}

/// Run `kernel` on the request at `ptr`, keep its answer, return the status.
///
/// # Safety
/// `ptr` must point to `len` readable bytes (or `len` be 0).
unsafe fn call(ptr: *const u8, len: usize, kernel: fn(&str) -> Answer) -> u32 {
    let bytes = if len == 0 || ptr.is_null() {
        &[][..]
    } else {
        // SAFETY: the caller guarantees `len` readable bytes at `ptr`.
        unsafe { std::slice::from_raw_parts(ptr, len) }
    };
    let (status, out) = match std::str::from_utf8(bytes) {
        Ok(req) => match kernel(req) {
            Ok(answer) => (0, answer),
            Err(message) => (1, message),
        },
        Err(e) => (1, format!("the request is not UTF-8: {e}")),
    };
    OUTPUT.with_borrow_mut(|o| *o = out.into_bytes());
    status
}

macro_rules! kernels {
    ($($export:ident => $kernel:path),* $(,)?) => {
        $(
            #[doc = concat!("Kernel [`", stringify!($kernel), "`]: 0 and its JSON answer, or 1 and a message.")]
            ///
            /// # Safety
            /// `ptr` must point to `len` readable bytes (or `len` be 0).
            #[unsafe(no_mangle)]
            pub unsafe extern "C" fn $export(ptr: *const u8, len: usize) -> u32 {
                // SAFETY: passed on from the caller.
                unsafe { call(ptr, len, $kernel) }
            }
        )*
    };
}

kernels! {
    gcodile_wasm_version => api::version,
    gcodile_wasm_load_machine => api::load_machine,
    gcodile_wasm_load_tools => api::load_tools,
    gcodile_wasm_parse => api::parse,
    gcodile_wasm_check => api::check,
    gcodile_wasm_heightmap => api::heightmap,
    gcodile_wasm_vbit_engagement => api::vbit_engagement,
    gcodile_wasm_post => api::post,
    gcodile_wasm_simplify => api::simplify,
    gcodile_wasm_medial_paths => api::medial_paths,
    gcodile_wasm_build => job::build,
    gcodile_wasm_profile => job::profile,
    gcodile_wasm_pocket => job::pocket,
    gcodile_wasm_trace => job::trace,
    gcodile_wasm_vcarve => job::vcarve,
    gcodile_wasm_vengrave => job::vengrave,
    gcodile_wasm_carved_diff => job::carved_diff,
}
