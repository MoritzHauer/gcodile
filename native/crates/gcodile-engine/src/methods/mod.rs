//! The method families this engine has, wired into one registry. A method the Rust core cannot do yet is not
//! registered: it answers method-not-found and is absent from `engine.hello` (pair.*, settings.*, gcode.simulate).

use std::sync::Arc;

use gcodile_protocol::{Registry, RegistryError};

use crate::data::Data;
use crate::job::run;

pub mod gcode;
pub mod hello;
pub mod library;
pub mod testing;

/// The registry of this engine over a data folder.
///
/// # Errors
/// [`RegistryError`] when a name is registered twice (a bug).
pub fn registry(data: &Data) -> Result<Registry, RegistryError> {
    let test_methods = std::env::var(testing::ENV).is_ok_and(|v| v == "1");
    let data = Arc::new(data.clone());
    let mut r = Registry::new();
    let d = data.clone();
    r.register("engine.hello", move |p, c| hello::hello(p, c, &d))?;
    r.register("engine.shutdown", hello::shutdown)?;
    let d = data.clone();
    r.register("library.list", move |p, c| library::list(p, c, &d))?;
    let d = data.clone();
    r.register("library.get", move |p, c| library::get(p, c, &d))?;
    let d = data.clone();
    r.register("gcode.check", move |p, c| gcode::check(p, c, &d))?;
    let d = data.clone();
    r.register("job.validate", move |p, c| run::validate(p, c, &d))?;
    let d = data.clone();
    r.register("job.plan", move |p, c| run::plan(p, c, &d))?;
    let d = data;
    r.register("job.package", move |p, c| run::package(p, c, &d))?;
    r.register("job.clear", run::clear)?;
    if test_methods {
        r.register("test.fault", testing::fault)?;
        r.register("test.slow", testing::slow)?;
        r.register("test.refuse", testing::refuse)?;
    }
    Ok(r)
}
