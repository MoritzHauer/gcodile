//! The cancel token: a flag a transport sets and a handler's long loops read (`gcodile.model.cancel`).

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use gcodile_model::CancelToken;

/// What a handler returns when its request was cancelled (`Cancelled` in Python).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Cancelled;

/// A shared cancel flag. Clones see the same flag.
#[derive(Debug, Clone, Default)]
pub struct CancelFlag(Arc<AtomicBool>);

impl CancelFlag {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Ask the request to stop at its next check.
    pub fn cancel(&self) {
        self.0.store(true, Ordering::SeqCst);
    }

    #[must_use]
    pub fn is_cancelled(&self) -> bool {
        self.0.load(Ordering::SeqCst)
    }

    /// `Err(Cancelled)` once the flag is set: `flag.check()?` between a handler's steps.
    ///
    /// # Errors
    /// [`Cancelled`] when the request was cancelled.
    pub fn check(&self) -> Result<(), Cancelled> {
        if self.is_cancelled() {
            Err(Cancelled)
        } else {
            Ok(())
        }
    }
}

impl CancelToken for CancelFlag {
    fn is_cancelled(&self) -> bool {
        Self::is_cancelled(self)
    }
}
