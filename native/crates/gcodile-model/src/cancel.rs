//! Cooperative cancellation token for long-running operations.

/// Cooperative cancellation interface checked inside long-running kernels.
pub trait CancelToken: Send + Sync {
    fn is_cancelled(&self) -> bool;
}

/// A no-op cancellation token that never cancels.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct NeverCancel;

impl CancelToken for NeverCancel {
    fn is_cancelled(&self) -> bool {
        false
    }
}
