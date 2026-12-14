//! Ports of the GEOS 3.14 algorithms the Python engine's results depend on vertex for vertex, where an
//! approximation within ADR 0016's bound is not enough (`gcodile-vcarve`'s outline simplification and its
//! thin-stroke and widest-place reports). Each file is a port of GEOS code and keeps GEOS's license, the GNU LGPL
//! 2.1 (its header says so); the rest of the crate is MIT.

mod algorithm;
mod interior_point_area;
mod maximum_inscribed_circle;
mod predicates;
mod stl;
mod topology_preserving_simplifier;

pub use interior_point_area::interior_point;
pub use maximum_inscribed_circle::maximum_inscribed_circle;
pub use predicates::{contains_point, covers, distance_to_boundary, is_valid, ring_distance};
pub use topology_preserving_simplifier::topology_preserving_simplify;
