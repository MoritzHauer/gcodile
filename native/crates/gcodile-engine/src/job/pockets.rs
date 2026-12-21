//! Relief a pocket may use, derived from the later through-cuts and the stock edge (`gcodile/ops.py:prepare_pockets`).
//!
//! A pocket that reaches the stock edge, or the kerf of a later through-cut with the same cutter, may be machined
//! out into it: the part's final solid always wins, tabs are protected conservatively. The drawn shapes stay as they
//! are for the parts SVG and the setup sheet; only the pocket's `clearance` is set.

use gcodile_geom::{Cap, GeomError, buffer_paths, covers, difference, intersection, union};
use gcodile_model::{
    JobSpec, LibraryData, OperationSpec, PathSet, Point2, Polygon2D, ProfileSide, Region, Stock,
};

use super::geo::{STYLE, grow, is_empty, polygon_area, polygon_distance, rect, region};

fn fail(e: GeomError) -> String {
    e.to_string()
}

fn unite(parts: &[Region]) -> Result<Region, String> {
    let mut acc = Region {
        polygons: Vec::new(),
    };
    for p in parts {
        acc = union(&acc, p).map_err(fail)?;
    }
    Ok(acc)
}

/// The area of a region is above rounding noise.
fn some(r: &Region) -> bool {
    r.polygons.iter().any(|p| polygon_area(p) > 1e-9)
}

/// `Profile._ring`: the cutter centre's line round a through-cut.
fn cutter_ring(
    shape: &Polygon2D,
    side: ProfileSide,
    r: f64,
    label: &str,
) -> Result<Vec<Point2>, String> {
    let offset = match side {
        ProfileSide::Outside => r,
        ProfileSide::Inside => -r,
        ProfileSide::On => 0.0,
    };
    let geom = if offset == 0.0 {
        region(shape)
    } else {
        grow(&region(shape), offset).map_err(fail)?
    };
    if is_empty(&geom) || geom.polygons.len() != 1 {
        return Err(format!(
            "{label}: contour is too small for the tool or falls apart"
        ));
    }
    Ok(geom.polygons[0].outer.points.clone())
}

/// The operations with every pocket's `clearance` derived.
///
/// # Errors
/// A through-cut whose contour is too small for its tool, and what the geometry refuses.
pub fn prepare_pockets(
    spec: &JobSpec,
    library: &LibraryData,
) -> Result<Vec<OperationSpec>, String> {
    let ops = &spec.operations;
    if !ops.iter().any(|o| matches!(o, OperationSpec::Pocket(_))) {
        return Ok(ops.clone());
    }
    let stock: &Stock = &spec.stock;
    let (x0, y0, x1, y1) = stock.bounds();
    let stock_poly = Polygon2D {
        outer: super::geo::ring(&[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]),
        holes: Vec::new(),
    };
    let _ = rect;
    let stock_region = region(&stock_poly);
    let cuts: Vec<(usize, &gcodile_model::ProfileSpec)> = ops
        .iter()
        .enumerate()
        .filter_map(|(i, o)| match o {
            OperationSpec::Profile(p)
                if p.depth >= stock.thickness && p.side != ProfileSide::On =>
            {
                Some((i, p))
            }
            _ => None,
        })
        .collect();
    let outers: Vec<&Polygon2D> = cuts
        .iter()
        .filter(|(_, p)| p.side == ProfileSide::Outside)
        .map(|(_, p)| &p.shape)
        .collect();
    let holes: Vec<&Polygon2D> = cuts
        .iter()
        .filter(|(_, p)| p.side == ProfileSide::Inside)
        .map(|(_, p)| &p.shape)
        .collect();
    let mut solids: Vec<Region> = Vec::new();
    let bases: Vec<&Polygon2D> = if outers.is_empty() {
        vec![&stock_poly]
    } else {
        outers
    };
    for outer in bases {
        let inner: Vec<Region> = holes
            .iter()
            .filter(|h| covers(outer, h))
            .map(|h| region(h))
            .collect();
        solids.push(difference(&region(outer), &unite(&inner)?).map_err(fail)?);
    }
    let solid = unite(&solids)?;
    let radius_of = |id: &str| -> Result<f64, String> {
        library
            .tools
            .get(id)
            .map(gcodile_model::Tool::radius)
            .ok_or_else(|| format!("unknown tool '{id}'"))
    };
    let mut kerfs: Vec<Option<Region>> = vec![None; ops.len()];
    let mut out = Vec::with_capacity(ops.len());
    for (i, op) in ops.iter().enumerate() {
        let OperationSpec::Pocket(pocket) = op else {
            out.push(op.clone());
            continue;
        };
        let r = radius_of(&pocket.tool)?;
        let nearby = grow(&pocket.shape, 2.0 * r).map_err(fail)?;
        let mut free: Vec<Region> = Vec::new();
        if pocket.open_edges {
            free.push(difference(&nearby, &stock_region).map_err(fail)?);
            for (j, cut) in &cuts {
                let tab_depth = cut.tabs.map_or(cut.depth, |t| stock.thickness - t.height);
                if *j <= i || cut.tool != pocket.tool || pocket.depth > tab_depth {
                    continue;
                }
                // `nearby.intersects(cut.shape.boundary)`: the outline passes through the zone
                let shape = region(&cut.shape);
                if !(some(&intersection(&nearby, &shape).map_err(fail)?)
                    && some(&difference(&nearby, &shape).map_err(fail)?))
                {
                    continue;
                }
                if kerfs[*j].is_none() {
                    let radius = radius_of(&cut.tool)?;
                    let mut ring = cutter_ring(&cut.shape, cut.side, radius, &cut.label)?;
                    ring.push(ring[0]);
                    let line = PathSet { lines: vec![ring] };
                    kerfs[*j] =
                        Some(buffer_paths(&line, radius, &STYLE, Cap::Round).map_err(fail)?);
                }
                free.push(kerfs[*j].clone().unwrap_or(Region {
                    polygons: Vec::new(),
                }));
            }
        }
        let relief = difference(
            &intersection(&unite(&free)?, &nearby).map_err(fail)?,
            &solid,
        )
        .map_err(fail)?;
        // do not machine disconnected waste merely because it is nearby
        let area = union(&pocket.shape, &relief).map_err(fail)?;
        let kept: Vec<Region> = area
            .polygons
            .iter()
            .filter(|p| {
                pocket
                    .shape
                    .polygons
                    .iter()
                    .any(|q| polygon_distance(p, q) == 0.0)
            })
            .map(region)
            .collect();
        let clearance = difference(&unite(&kept)?, &pocket.shape).map_err(fail)?;
        let mut p = pocket.clone();
        p.clearance = Some(clearance);
        out.push(OperationSpec::Pocket(p));
    }
    Ok(out)
}
