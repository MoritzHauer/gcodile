//! The checker's rules, the native twin of `gcodile/check.py` (ADR 0015): safety checks on a parsed G-code file
//! against machine, stock and tool data.
//!
//! Levels: ERROR = do not run this file, WARNING = look at it, INFO = facts. Every rule, its order, its text and its
//! numbers follow the Python checker, the oracle of the parity tests (`tests/test_verify_parity.py`): the same
//! findings in the same order, the same texts, `Finding.value` within the tolerances of ADR 0015. Sums follow
//! numpy's pairwise summation, `min`/`max` Python's builtins, numbers Python's format specs.
//!
//! The checker sees only the parsed file ([`Program`]), never who wrote it.

use std::collections::BTreeSet;

use gcodile_dialect::{Dialect, Program};
use gcodile_model::numeric::Hypot;
use gcodile_model::{
    Finding, Machine, MillSpec, Preset, Severity, SpindleControl, Stock, Tool, ToolType, format_g,
    vbit_usable_depth,
};

use crate::VerifyError;
use crate::heightmap;
use crate::sweep::{self, Cuts};

/// mm: X or Y below `-XY_TOL` is below the zero.
pub const XY_TOL: f64 = 0.001;
/// mm: a pocket floor thinner than this breaks through when the sheet is a little thinner.
pub const MIN_FLOOR: f64 = 0.5;
/// mm: grid of the V-bit engagement check (exact heights at its points).
pub const ENGAGE_CELL: f64 = 0.1;
/// mm above the stepdown that still counts as one stepdown.
pub const ENGAGE_TOL: f64 = 0.02;
/// mm: grid of the flat and ball end mill depth-per-pass and floor check (`heightmap.depth_and_surface`'s default).
pub const DEPTH_RES: f64 = 0.5;

/// The optional inputs of [`check`], as the keyword arguments of `check.check`.
#[derive(Debug, Clone, Copy, Default)]
pub struct CheckOptions<'a> {
    /// The cutter of the file.
    pub tool: Option<&'a Tool>,
    /// The cutter's preset for the material.
    pub preset: Option<&'a Preset>,
    /// For the files of a V-inlay pair, which only fit when cut exactly as planned: feed, plunge and depth per pass
    /// above the cutter's values and cuts at the stock edge are errors, not warnings.
    pub strict_inlay: bool,
    /// The files run earlier on the same stock (their cuts count for the V-bit's depth per pass).
    pub before: &'a [(&'a Program, &'a Tool)],
    /// mm the file itself first faces off the whole stock top: the cutting length a deeper cut needs counts from
    /// there.
    pub faced: f64,
    /// The spindle speed set by hand (or planned) for the file.
    pub rpm: Option<i64>,
}

// ---------------------------------------------------------------- numbers as numpy and Python make them

/// numpy's pairwise summation of a contiguous float64 array (`np.sum`, `DOUBLE_pairwise_sum`).
fn pairwise_sum(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut res = 0.0;
        for &v in a {
            res += v;
        }
        res
    } else if n <= 128 {
        let mut r = [0.0; 8];
        r.copy_from_slice(&a[..8]);
        let full = n - n % 8;
        let mut i = 8;
        while i < full {
            for (j, rj) in r.iter_mut().enumerate() {
                *rj += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for &v in &a[full..] {
            res += v;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise_sum(&a[..n2]) + pairwise_sum(&a[n2..])
    }
}

/// Python's builtin `min(a, b)`: `a` unless `b < a`.
fn py_min(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

/// Python's builtin `max(a, b)`: `a` unless `b > a`.
fn py_max(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// Python's builtin `min` of a non-empty sequence.
fn py_min_of(mut it: impl Iterator<Item = f64>) -> f64 {
    let first = it.next().unwrap_or(f64::NAN);
    it.fold(first, py_min)
}

/// Python's builtin `max` of a non-empty sequence.
fn py_max_of(mut it: impl Iterator<Item = f64>) -> f64 {
    let first = it.next().unwrap_or(f64::NAN);
    it.fold(first, py_max)
}

/// numpy's `np.minimum(a, b)` (and one step of `np.min`): the smaller, NaN wins.
fn np_min(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else if b < a {
        b
    } else {
        a
    }
}

/// numpy's `np.maximum(a, b)` (and one step of `np.max`): the larger, NaN wins.
fn np_max(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else if b > a {
        b
    } else {
        a
    }
}

/// Python's `f"{value:.{places}f}"` (`nan`, `inf` and `-inf` spelt as Python does).
fn fixed(value: f64, places: usize) -> String {
    if value.is_nan() {
        "nan".to_owned()
    } else if value.is_infinite() {
        if value > 0.0 { "inf" } else { "-inf" }.to_owned()
    } else {
        format!("{value:.places$}")
    }
}

/// Python's `repr(value)` of a float (`f"{value}"`): the shortest round-trip digits, `.0` on whole numbers,
/// exponent form below 1e-4 and from 1e16.
fn py_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_owned();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.to_owned();
    }
    let sci = format!("{value:e}");
    let (mantissa, exp) = sci.split_once('e').unwrap_or((sci.as_str(), "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if value == 0.0 || (-4..16).contains(&exp) {
        let plain = format!("{value}");
        if plain.contains('.') {
            plain
        } else {
            plain + ".0"
        }
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{mantissa}e{sign}{:02}", exp.unsigned_abs())
    }
}

/// `x` or the fallback when `x` is missing or 0 (Python's `x or fallback`).
fn or(x: Option<f64>, fallback: f64) -> f64 {
    match x {
        Some(v) if v != 0.0 => v,
        _ => fallback,
    }
}

// ---------------------------------------------------------------- run time

/// Run time in minutes (ESTIMATE, `check.estimate_minutes`). With `acceleration` in the profile it plans the moves
/// like Grbl does: corner speeds from the junction deviation, then trapezoidal speed profiles with full look-ahead.
/// Without it, distance / feed. Spindle spin-up and dwells are not counted.
///
/// # Errors
/// [`VerifyError::NotAMill`] for a machine without a mill section.
pub fn estimate_minutes(prog: &Program, machine: &Machine) -> Result<f64, VerifyError> {
    let m = mill_of(machine)?;
    Ok(minutes(prog, m))
}

#[allow(clippy::many_single_char_names, clippy::similar_names)]
fn minutes(prog: &Program, m: &MillSpec) -> f64 {
    let segs: Vec<_> = prog.segments.iter().filter(|s| s.start != s.end).collect();
    let n = segs.len();
    if n == 0 {
        return 0.0;
    }
    let mut u = Vec::with_capacity(n);
    let mut length = Vec::with_capacity(n);
    for s in &segs {
        let d = [
            s.end[0] - s.start[0],
            s.end[1] - s.start[1],
            s.end[2] - s.start[2],
        ];
        let l = ((d[0] * d[0] + d[1] * d[1]) + d[2] * d[2]).sqrt();
        length.push(l);
        u.push([d[0] / l, d[1] / l, d[2] / l]);
    }
    let rate_xyz = [
        m.rapid_feed / 60.0,
        m.rapid_feed / 60.0,
        or(m.rapid_feed_z, m.rapid_feed) / 60.0,
    ];
    // np.min over an axis of 3: the smallest, NaN wins
    let min3 = |v: [f64; 3]| -> f64 { np_min(np_min(v[0], v[1]), v[2]) };
    let vmax: Vec<f64> = segs
        .iter()
        .zip(&u)
        .map(|(s, ui)| {
            let feed = if s.rapid {
                m.rapid_feed
            } else {
                or(s.feed, m.max_feed)
            } / 60.0;
            let axis = min3([
                rate_xyz[0] / ui[0].abs(),
                rate_xyz[1] / ui[1].abs(),
                rate_xyz[2] / ui[2].abs(),
            ]);
            np_min(feed, axis)
        })
        .collect();
    let Some(a) = m.acceleration.filter(|&a| a != 0.0) else {
        let t: Vec<f64> = length.iter().zip(&vmax).map(|(l, v)| l / v).collect();
        return pairwise_sum(&t) / 60.0;
    };
    let acc_xyz = [a, a, or(m.z_acceleration, a)];
    let acc: Vec<f64> = u
        .iter()
        .map(|ui| {
            min3([
                acc_xyz[0] / ui[0].abs(),
                acc_xyz[1] / ui[1].abs(),
                acc_xyz[2] / ui[2].abs(),
            ])
        })
        .collect();
    let jd = or(m.junction_deviation, 0.01);
    // highest speed through the corner between segment i-1 and i (Grbl's junction deviation model)
    let mut vj = vec![0.0; n + 1]; // vj[i]: speed entering segment i; ends at rest
    for i in 0..n - 1 {
        let (p, q) = (u[i + 1], u[i]);
        let cos_t = -((p[0] * q[0] + p[1] * q[1]) + p[2] * q[2]);
        let sin_half = (0.5 * (1.0 - cos_t)).clamp(0.0, 1.0).sqrt();
        let v2 = if sin_half > 0.999_999 {
            f64::INFINITY
        } else {
            np_min(acc[i + 1], acc[i]) * jd * sin_half / (1.0 - sin_half)
        };
        let vm = np_min(vmax[i + 1], vmax[i]);
        vj[i + 1] = if cos_t > 0.999_999 {
            0.0 // full reversal: stop
        } else {
            np_min(v2, vm * vm).sqrt()
        };
    }
    for i in (0..n).rev() {
        // backward: able to brake in time
        vj[i] = py_min(
            vj[i],
            (vj[i + 1] * vj[i + 1] + 2.0 * acc[i] * length[i]).sqrt(),
        );
    }
    for i in 0..n {
        // forward: able to speed up in time
        vj[i + 1] = py_min(vj[i + 1], (vj[i] * vj[i] + 2.0 * acc[i] * length[i]).sqrt());
    }
    let t: Vec<f64> = (0..n)
        .map(|i| {
            let (v0, v1, vm, ac, l) = (vj[i], vj[i + 1], vmax[i], acc[i], length[i]);
            let d_acc = (vm * vm - v0 * v0) / (2.0 * ac);
            let d_dec = (vm * vm - v1 * v1) / (2.0 * ac);
            let cruise = d_acc + d_dec <= l;
            let peak = if cruise {
                vm
            } else {
                let x = (2.0 * ac * l + v0 * v0 + v1 * v1) / 2.0;
                (if x < 0.0 { 0.0 } else { x }).sqrt()
            };
            (peak - v0) / ac
                + (peak - v1) / ac
                + if cruise {
                    (l - d_acc - d_dec) / vm
                } else {
                    0.0
                }
        })
        .collect();
    pairwise_sum(&t) / 60.0
}

// ---------------------------------------------------------------- V-bit depth per pass

/// The most material (mm, vertically) a V-bit file removes at once and the G-code line of that move
/// (`check.vbit_engagement`). The stock is what the files in `before` really left: a depth that was only planned
/// gives no credit.
///
/// # Errors
/// [`VerifyError::Unsupported`] when the tool or a `before` tool has no exact sweep (a ball end mill, a V-bit
/// without an angle), the errors of [`sweep::surface`] and [`sweep::engagement`].
#[allow(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]
pub fn vbit_engagement(
    prog: &Program,
    stock: &Stock,
    tool: &Tool,
    limit: f64,
    before: &[(&Program, &Tool)],
) -> Result<(f64, usize), VerifyError> {
    let c = sweep::cuts_from_program(prog, tool)?;
    if c.is_empty() {
        return Ok((0.0, 0));
    }
    // np.max(c.r - np.minimum(a_z, b_z) / c.inv_t): NaN propagates as in numpy
    let reach = (0..c.len())
        .map(|s| c.r[s] - np_min(c.a[s][2], c.b[s][2]) / c.inv_t[s])
        .fold(f64::NEG_INFINITY, np_max)
        + ENGAGE_CELL;
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for p in c.a.iter().chain(&c.b) {
        for k in 0..2 {
            lo[k] = np_min(lo[k], p[k]);
            hi[k] = np_max(hi[k], p[k]);
        }
    }
    let lo = [lo[0] - reach, lo[1] - reach];
    let hi = [hi[0] + reach, hi[1] + reach];
    let (w, h) = (hi[0] - lo[0], hi[1] - lo[1]);
    let cell = py_max(ENGAGE_CELL, (w * h / 6e6).sqrt());
    let (fx, fy) = ((w / cell).ceil(), (h / cell).ceil());
    let max_cells = heightmap::MAX_CELLS as f64;
    let grid_ok = lo[0].is_finite()
        && lo[1].is_finite()
        && cell.is_finite()
        && cell > 0.0
        && fx.is_finite()
        && fy.is_finite()
        && fx >= 0.0
        && fy >= 0.0
        && fx <= max_cells
        && fy <= max_cells;
    if !grid_ok {
        return Err(VerifyError::InvalidInput(format!(
            "vbit_engagement: the moves span a grid of {fx} x {fy} cells of {cell} mm (at most {} cells)",
            heightmap::MAX_CELLS
        )));
    }
    // whole numbers in 0..=MAX_CELLS: the casts are exact
    let (nx, ny) = (fx as usize, fy as usize);
    let Some(cells) = nx.checked_mul(ny).filter(|&n| n <= heightmap::MAX_CELLS) else {
        return Err(VerifyError::InvalidInput(format!(
            "vbit_engagement: a grid of {nx} x {ny} cells is too large (at most {})",
            heightmap::MAX_CELLS
        )));
    };
    let (sx0, sy0, sx1, sy1) = stock.bounds();
    let mut heights = Vec::with_capacity(cells);
    for j in 0..ny {
        let y = lo[1] + (j as f64 + 0.5) * cell;
        for i in 0..nx {
            let x = lo[0] + (i as f64 + 0.5) * cell;
            // nothing to cut beside the stock
            let inside = x >= sx0 && x <= sx1 && y >= sy0 && y <= sy1;
            heights.push(if inside { 0.0_f64 } else { -1e9_f64 });
        }
    }
    let earlier = before
        .iter()
        .map(|(p, t)| sweep::cuts_from_program(p, t))
        .collect::<Result<Vec<Cuts>, _>>()?;
    if earlier.iter().any(|e| !e.is_empty()) {
        let joined = Cuts::join(&earlier);
        let surf = sweep::surface(joined.view()?, lo[0], lo[1], cell, nx, ny)?;
        for (hv, s) in heights.iter_mut().zip(surf) {
            *hv = np_min(*hv, s);
        }
    }
    let r = sweep::engagement(
        c.view()?,
        &mut heights,
        nx,
        ny,
        lo[0],
        lo[1],
        cell,
        limit,
        sweep::BATCH,
    )?;
    Ok((r.depth, r.line))
}

// ---------------------------------------------------------------- the checker

fn mill_of(machine: &Machine) -> Result<&MillSpec, VerifyError> {
    machine.mill.as_ref().ok_or_else(|| {
        VerifyError::NotAMill(format!(
            "{} is not a mill; laser checks are not implemented yet",
            machine.id
        ))
    })
}

struct Out {
    findings: Vec<Finding>,
    strict_inlay: bool,
}

impl Out {
    fn push(&mut self, level: Severity, text: String, code: &str, value: Option<f64>) {
        self.findings.push(Finding {
            level,
            text,
            code: code.to_owned(),
            value,
        });
    }
    fn err(&mut self, text: String, code: &str) {
        self.push(Severity::Error, text, code, None);
    }
    /// An error in a V-inlay pair, else a warning.
    fn warn_level(&self) -> Severity {
        if self.strict_inlay {
            Severity::Error
        } else {
            Severity::Warning
        }
    }
    fn warn(&mut self, text: String, code: &str) {
        let level = self.warn_level();
        self.push(level, text, code, None);
    }
    /// Always a warning.
    fn advise(&mut self, text: String, code: &str, value: Option<f64>) {
        self.push(Severity::Warning, text, code, value);
    }
    fn info(&mut self, text: String, code: &str, value: Option<f64>) {
        self.push(Severity::Info, text, code, value);
    }
}

/// Check a parsed file (`check.check`): every rule of `gcodile/check.py`, in its order and with its texts.
/// `dialect` is the machine's `mill.dialect`, loaded by the caller.
///
/// # Errors
/// [`VerifyError::NotAMill`] for a machine without a mill section, [`VerifyError::InvalidInput`] when the work area
/// has fewer than 2 or the clamping area not 3 values, and the errors of the simulations
/// ([`heightmap::depth_and_surface`], [`vbit_engagement`]).
#[allow(clippy::too_many_lines)] // one rule after the other, in the order of gcodile/check.py
pub fn check(
    prog: &Program,
    machine: &Machine,
    stock: &Stock,
    dialect: &Dialect,
    opts: &CheckOptions<'_>,
) -> Result<Vec<Finding>, VerifyError> {
    let m = mill_of(machine)?;
    let &CheckOptions {
        tool,
        preset,
        strict_inlay,
        before,
        faced,
        rpm,
    } = opts;
    let mut f = Out {
        findings: Vec::new(),
        strict_inlay,
    };

    for p in &prog.problems {
        f.err(p.clone(), "check.gcode.unchecked");
    }
    if !m.arcs && (prog.seen.contains("G2") || prog.seen.contains("G3")) {
        f.err(
            format!(
                "arcs (G2/G3) in the file, but the profile of {} does not say that its controller runs them \
                 (arcs = true)",
                machine.id
            ),
            "check.gcode.arcs_unsupported",
        );
    }
    let max_line = dialect.format.max_line;
    if let Some((no, n)) = prog
        .lengths
        .iter()
        .enumerate()
        .find(|&(_, &n)| n > max_line)
    {
        f.err(
            format!(
                "line {} is {n} characters long (limit {max_line}). Senders such as CNCjs only send a line once it \
                 fits in the receive buffer of the controller ({}): a long line can stall the job without an error \
                 message",
                no + 1,
                dialect.title
            ),
            "check.gcode.line_too_long",
        );
    }
    if !prog.seen.contains("G21") {
        f.err(
            "G21 (millimetres) missing".to_owned(),
            "check.gcode.missing_g21",
        );
    }
    if prog.seen.contains("G20") {
        f.err(
            "G20 (inches) in program".to_owned(),
            "check.gcode.inches_g20",
        );
    }
    if prog.seen.contains("G91") {
        f.err(
            "G91 (incremental coordinates) in program - checks and simulation not reliable"
                .to_owned(),
            "check.gcode.incremental_g91",
        );
    }
    if prog.segments.is_empty() {
        f.err("no moves found".to_owned(), "check.gcode.no_moves");
        return Ok(f.findings);
    }

    let r = tool.map_or(0.0, Tool::radius);
    let cut: Vec<_> = prog.segments.iter().filter(|s| !s.rapid).collect();
    let pts = prog.points();
    let mut lo = pts[0];
    let mut hi = pts[0];
    // pts.min(axis=0) / pts.max(axis=0): NaN propagates as in numpy
    for p in &pts[1..] {
        for k in 0..3 {
            lo[k] = np_min(lo[k], p[k]);
            hi[k] = np_max(hi[k], p[k]);
        }
    }
    f.info(
        format!(
            "Extents X {}..{}  Y {}..{}  Z {}..{} mm",
            fixed(lo[0], 1),
            fixed(hi[0], 1),
            fixed(lo[1], 1),
            fixed(hi[1], 1),
            fixed(lo[2], 2),
            fixed(hi[2], 2)
        ),
        "check.info.extents",
        None,
    );

    // Below X0 or Y0: X0 Y0 must be the front-left corner of everything the cutter touches
    let first_below = if pts[0][0] < -XY_TOL || pts[0][1] < -XY_TOL {
        Some(prog.segments[0].line)
    } else {
        prog.segments
            .iter()
            .find(|s| s.end[0] < -XY_TOL || s.end[1] < -XY_TOL)
            .map(|s| s.line)
    };
    if let Some(line) = first_below {
        f.err(
            format!(
                "moves go below X0 or Y0 (smallest X {}, Y {} mm), first on line {line}. With GRBL soft limits on, a \
                 zero near the machine's front-left limit stops the job with an alarm before it moves: X0 Y0 must be \
                 the front-left corner of the cut (where the cutter reaches furthest left and front)",
                fixed(lo[0], 3),
                fixed(lo[1], 3)
            ),
            "check.bounds.below_zero",
        );
    }

    // Machine limits
    let [wx, wy, ..] = machine.work_area[..] else {
        return Err(VerifyError::InvalidInput(format!(
            "{}: work_area needs at least 2 values, got {}",
            machine.id,
            machine.work_area.len()
        )));
    };
    if hi[0] - lo[0] + 2.0 * r > wx || hi[1] - lo[1] + 2.0 * r > wy {
        f.err(
            format!(
                "job is larger than the work area ({} x {} mm)",
                format_g(wx),
                format_g(wy)
            ),
            "check.bounds.work_area",
        );
    }
    let [cx, cy, cz] = m.clamp_area[..] else {
        return Err(VerifyError::InvalidInput(format!(
            "{}: clamp_area needs 3 values, got {}",
            machine.id,
            m.clamp_area.len()
        )));
    };
    if stock.size_x > cx || stock.size_y > cy || stock.thickness > cz {
        f.err(
            format!(
                "stock {} x {} x {} mm does not fit the clamping area {} x {} x {} mm",
                format_g(stock.size_x),
                format_g(stock.size_y),
                format_g(stock.thickness),
                format_g(cx),
                format_g(cy),
                format_g(cz)
            ),
            "check.bounds.clamp_area",
        );
    }

    // Depth
    let floor = -stock.thickness - m.max_spoilboard_cut;
    if lo[2] < floor - 1e-6 {
        f.err(
            format!(
                "cuts {} mm into the spoilboard (allowed {} mm)",
                fixed(-(lo[2] + stock.thickness), 2),
                py_repr(m.max_spoilboard_cut)
            ),
            "check.depth.spoilboard",
        );
    }
    if let Some(t) = tool {
        let vbit_angle = t.tool_type == ToolType::Vbit && t.angle.is_some_and(|a| a != 0.0);
        if -lo[2] - faced > t.flute_length {
            f.err(
                format!(
                    "depth {} mm > flute length {} mm of {}",
                    fixed(-lo[2] - faced, 1),
                    py_repr(t.flute_length),
                    t.id
                ),
                "check.depth.flute_length",
            );
        } else if vbit_angle && -lo[2] > vbit_usable_depth(t) + 1e-9 {
            f.err(
                format!(
                    "depth {} mm is deeper than {} cuts ({} mm with its cutting diameter {} mm and tip {} mm)",
                    fixed(-lo[2], 2),
                    t.id,
                    fixed(vbit_usable_depth(t), 2),
                    format_g(t.diameter),
                    format_g(t.tip_flat)
                ),
                "check.depth.vbit_usable",
            );
        }
    }
    if lo[2] > -stock.thickness + 1e-6 {
        f.info(
            format!(
                "not cut through: deepest point {} mm, stock {} mm",
                fixed(lo[2], 2),
                py_repr(stock.thickness)
            ),
            "check.info.not_through",
            None,
        );
    }

    // Rapids must never touch material (a straight vertical retract out of the cut is fine)
    for s in prog.segments.iter().filter(|s| s.rapid) {
        let moves_xy = (s.start[0] - s.end[0]).abs() + (s.start[1] - s.end[1]).abs() > 1e-6;
        if (moves_xy && py_min(s.start[2], s.end[2]) < 0.5)
            || (s.end[2] < s.start[2] && s.end[2] < 0.5)
        {
            f.err(
                format!(
                    "line {}: rapid move (G0) in or just above the material",
                    s.line
                ),
                "check.rapid.in_material",
            );
            break;
        }
    }

    // Cutting outside the stock -> clamps, screws, tape
    let in_material: Vec<_> = cut
        .iter()
        .filter(|s| py_min(s.start[2], s.end[2]) < 0.0)
        .collect();
    if !in_material.is_empty() {
        let xy = || in_material.iter().flat_map(|s| [s.start, s.end]);
        let (sx0, sy0, sx1, sy1) = stock.bounds();
        // xy[:, k].min() / .max() propagate NaN as numpy does; the outer max is Python's builtin
        let over = py_max_of(
            [
                sx0 - xy().map(|p| p[0]).fold(f64::INFINITY, np_min),
                sy0 - xy().map(|p| p[1]).fold(f64::INFINITY, np_min),
                xy().map(|p| p[0]).fold(f64::NEG_INFINITY, np_max) - sx1,
                xy().map(|p| p[1]).fold(f64::NEG_INFINITY, np_max) - sy1,
            ]
            .into_iter(),
        );
        if over > r + 1e-6 {
            f.err(
                format!(
                    "tool leaves the stock by {} mm (check zero point / stock size)",
                    fixed(over - r, 1)
                ),
                "check.bounds.outside_stock",
            );
        } else if over > 1e-6 {
            f.warn(
                "toolpath reaches the stock edge".to_owned(),
                "check.bounds.stock_edge",
            );
        }
    }

    // Feeds
    if cut.iter().any(|s| s.feed.is_none()) {
        f.err("G1 without feed rate (F)".to_owned(), "check.feed.missing");
    }
    let feeds: Vec<f64> = cut
        .iter()
        .filter_map(|s| s.feed)
        .filter(|&v| v != 0.0)
        .collect();
    if !feeds.is_empty() {
        let (fmin, fmax) = (
            py_min_of(feeds.iter().copied()),
            py_max_of(feeds.iter().copied()),
        );
        f.info(
            format!("Feeds {}..{} mm/min", fixed(fmin, 0), fixed(fmax, 0)),
            "check.info.feeds",
            None,
        );
        if fmax > m.max_feed {
            f.err(
                format!(
                    "feed {} mm/min > machine limit {}",
                    fixed(fmax, 0),
                    fixed(m.max_feed, 0)
                ),
                "check.feed.above_machine",
            );
        } else if let Some(p) = preset.filter(|p| fmax > p.feed * 1.001) {
            f.warn(
                format!(
                    "feed {} mm/min above the recommended {}",
                    fixed(fmax, 0),
                    fixed(p.feed, 0)
                ),
                "check.feed.above_preset",
            );
        }
    }
    if let Some(p) = preset {
        let plunges: Vec<f64> = cut
            .iter()
            .filter_map(|s| {
                let v = s.feed.filter(|&v| v != 0.0)?;
                let down = s.end[2] < s.start[2] - 1e-6
                    && (s.end[0] - s.start[0]).hypot_exact(s.end[1] - s.start[1]) < 1e-6
                    && s.end[2] < 0.0;
                down.then_some(v)
            })
            .collect();
        if !plunges.is_empty() {
            let top = py_max_of(plunges.iter().copied());
            if top > p.plunge * 1.001 {
                f.warn(
                    format!(
                        "plunging at {} mm/min (recommended {})",
                        fixed(top, 0),
                        fixed(p.plunge, 0)
                    ),
                    "check.plunge.above_preset",
                );
            }
        }
    }

    // Depth per pass, measured by carving the stock: what each move really meets
    if let (Some(p), Some(t)) = (preset, tool) {
        let vbit_angle = t.tool_type == ToolType::Vbit && t.angle.is_some_and(|a| a != 0.0);
        if vbit_angle && !cut.is_empty() {
            let (doc, line) = vbit_engagement(prog, stock, t, p.stepdown + ENGAGE_TOL, before)?;
            if doc > p.stepdown + ENGAGE_TOL {
                let level = f.warn_level();
                f.push(
                    level,
                    format!(
                        "line {line}: the V-bit removes {} mm at once (max {} mm)",
                        fixed(doc, 2),
                        format_g(p.stepdown)
                    ),
                    "check.cut.too_deep",
                    Some(doc),
                );
            } else {
                f.info(
                    format!(
                        "Deepest V-bit cut per pass {} mm (max {} mm)",
                        fixed(doc, 2),
                        format_g(p.stepdown)
                    ),
                    "check.info.vbit_cut_depth",
                    Some(doc),
                );
            }
        }
        if matches!(t.tool_type, ToolType::Flat | ToolType::Ball) && !cut.is_empty() {
            floor_checks(&mut f, prog, stock, t, p)?;
        }
    }

    let (lo_rpm, hi_rpm) = (f64::from(m.spindle_rpm[0]), f64::from(m.spindle_rpm[1]));
    // dict.fromkeys(prog.spindle): each speed once in first-seen order (-0.0 is 0.0, the first one seen
    // stays), NaN never equal to itself
    // (a BTreeSet: no random hash seed in a core crate)
    let mut seen_speeds: BTreeSet<u64> = BTreeSet::new();
    let mut speeds: Vec<f64> = Vec::new();
    for &s in &prog.spindle {
        let key = if s == 0.0 {
            0.0_f64.to_bits()
        } else {
            s.to_bits()
        };
        if s.is_nan() || seen_speeds.insert(key) {
            speeds.push(s);
        }
    }
    for s in speeds {
        if !(lo_rpm <= s && s <= hi_rpm) {
            f.err(
                format!(
                    "spindle speed S{} outside {}..{} rpm",
                    fixed(s, 0),
                    m.spindle_rpm[0],
                    m.spindle_rpm[1]
                ),
                "check.spindle.out_of_range",
            );
        }
    }
    if let Some(rpm) = rpm {
        let in_range = i64::from(m.spindle_rpm[0]) <= rpm && rpm <= i64::from(m.spindle_rpm[1]);
        if (m.spindle_control == SpindleControl::Manual || prog.spindle.is_empty()) && !in_range {
            f.err(
                format!(
                    "{rpm} rpm outside the spindle range {}..{}",
                    m.spindle_rpm[0], m.spindle_rpm[1]
                ),
                "check.spindle.out_of_range",
            );
        }
    }
    if m.spindle_control == SpindleControl::Gcode && prog.spindle.is_empty() {
        f.advise(
            "spindle is G-code controlled but the program sets no speed (S)".to_owned(),
            "check.spindle.missing",
            None,
        );
    }

    // End
    let last_z = pts[pts.len() - 1][2];
    if last_z < m.safe_z - 1e-6 {
        f.warn(
            format!(
                "program does not end at safe height (Z={})",
                fixed(last_z, 2)
            ),
            "check.end.below_safe_z",
        );
    }

    let accel = if m.acceleration.is_some_and(|a| a != 0.0) {
        ", with acceleration)"
    } else {
        ", ignores acceleration)"
    };
    f.info(
        format!(
            "Estimated run time {} min (ESTIMATE{accel}",
            fixed(minutes(prog, m), 1)
        ),
        "check.info.runtime",
        None,
    );
    Ok(f.findings)
}

/// Depth per pass of a flat or ball end mill and the floors it leaves under pockets and grooves.
#[allow(clippy::cast_precision_loss)]
fn floor_checks(
    f: &mut Out,
    prog: &Program,
    stock: &Stock,
    tool: &Tool,
    preset: &Preset,
) -> Result<(), VerifyError> {
    let (worst, hm) = heightmap::depth_and_surface(prog, stock, tool, DEPTH_RES)?;
    let doc = worst.depth;
    if doc > preset.stepdown + 0.01 {
        let level = f.warn_level();
        f.push(
            level,
            format!(
                "line {}: cuts {} mm deep in one pass (recommended max {} mm)",
                worst.line,
                fixed(doc, 2),
                format_g(preset.stepdown)
            ),
            "check.cut.too_deep",
            Some(doc),
        );
    } else {
        f.info(
            format!(
                "Deepest cut per pass {} mm (recommended max {} mm)",
                fixed(doc, 2),
                format_g(preset.stepdown)
            ),
            "check.info.cut_depth",
            Some(doc),
        );
    }
    // Floors left under pockets and grooves: too thin, and they break through on a thinner sheet.
    // Only areas count: the slopes where a cut climbs onto a holding tab are one cell wide.
    let (nx, ny) = (hm.nx, hm.ny);
    let (x0, x1, y0, _) = hm.extent;
    let left: Vec<f64> = hm.heights.iter().map(|h| h + stock.thickness).collect();
    let raw: Vec<bool> = left.iter().map(|&l| l > 0.02 && l < MIN_FLOOR).collect();
    let at = |iy: usize, ix: usize| raw[iy * nx + ix];
    let mut count = 0usize;
    let mut best: Option<(usize, usize)> = None;
    let mut best_left = f64::INFINITY;
    for iy in 0..ny {
        for ix in 0..nx {
            let thin = at(iy, ix)
                && iy > 0
                && at(iy - 1, ix)
                && iy + 1 < ny
                && at(iy + 1, ix)
                && ix > 0
                && at(iy, ix - 1)
                && ix + 1 < nx
                && at(iy, ix + 1);
            if thin {
                count += 1;
                // np.argmin: the first of the smallest
                let l = left[iy * nx + ix];
                if best.is_none() || l < best_left {
                    best = Some((iy, ix));
                    best_left = l;
                }
            }
        }
    }
    let res = (x1 - x0) / nx as f64;
    let area = count as f64 * res * res;
    if area > 1.0
        && let Some((iy, ix)) = best
    {
        f.advise(
            format!(
                "pocket floor only {} mm thick over {} mm\u{b2} (near X {} Y {}): it breaks through if the sheet is \
                 thinner than {} mm",
                fixed(best_left, 2),
                fixed(area, 0),
                fixed(x0 + ix as f64 * res, 1),
                fixed(y0 + iy as f64 * res, 1),
                format_g(stock.thickness)
            ),
            "check.floor.too_thin",
            Some(area),
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairwise_sum_follows_numpy_blocks() {
        let a: Vec<f64> = (0..300).map(|i| f64::from(i) * 0.1).collect();
        let exact: f64 = (0..300).map(f64::from).sum::<f64>() * 0.1;
        assert!((pairwise_sum(&a) - exact).abs() < 1e-9);
        assert!(pairwise_sum(&[]).abs() < f64::EPSILON);
        assert!((pairwise_sum(&[1.0, 2.0, 3.0]) - 6.0).abs() < f64::EPSILON);
    }

    #[test]
    fn repr_matches_python() {
        assert_eq!(py_repr(6.0), "6.0");
        assert_eq!(py_repr(0.8), "0.8");
        assert_eq!(py_repr(-0.0), "-0.0");
        assert_eq!(py_repr(1e16), "1e+16");
        assert_eq!(py_repr(1.5e-5), "1.5e-05");
        assert_eq!(py_repr(0.0001), "0.0001");
        assert_eq!(py_repr(123_456.789), "123456.789");
        assert_eq!(py_repr(f64::NAN), "nan");
    }

    #[test]
    fn fixed_matches_python() {
        assert_eq!(fixed(0.125, 2), "0.12");
        assert_eq!(fixed(-0.0, 1), "-0.0");
        assert_eq!(fixed(f64::NAN, 0), "nan");
        assert_eq!(fixed(f64::NEG_INFINITY, 1), "-inf");
    }
}
