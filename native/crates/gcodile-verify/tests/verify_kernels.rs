#![allow(
    clippy::needless_range_loop,
    clippy::too_many_arguments,
    clippy::cast_possible_truncation,
    clippy::cast_possible_wrap,
    clippy::cast_precision_loss,
    clippy::cast_sign_loss,
    clippy::float_cmp
)]
//! The verifier kernels against hand-worked cases and brute-force references: the heightmap against a stamp-by-stamp
//! loop (the reference `gcodile/heightmap.py` is tested against too, `tests/test_vbit_sim.py`), the sweep against
//! every move at every point.

use std::collections::BTreeMap;

use gcodile_dialect::{Program, Segment};
use gcodile_model::{Stock, Tool, ToolType};
use gcodile_verify::VerifyError;
use gcodile_verify::heightmap::{
    self, DepthResult, Extent, auto_res, blank, carve_into, depth_and_surface, max_depth_of_cut,
    simulate, simulate_files,
};
use gcodile_verify::sweep::{
    self, Cuts, CutsView, LEAF, cuts_from_program, cuts_from_segments, engagement, heights_at,
    surface, tool_shape,
};

fn tool(tool_type: ToolType, diameter: f64, angle: Option<f64>, tip_flat: f64) -> Tool {
    Tool {
        id: "t".to_owned(),
        tool_type,
        diameter,
        flutes: 1,
        flute_length: 20.0,
        presets: BTreeMap::new(),
        owned: false,
        angle,
        tip_flat,
        shank_diameter: None,
        verify: String::new(),
    }
}

fn flat(diameter: f64) -> Tool {
    tool(ToolType::Flat, diameter, None, 0.0)
}

fn vbit(angle: f64, tip: f64, diameter: f64) -> Tool {
    tool(ToolType::Vbit, diameter, Some(angle), tip)
}

fn seg(start: [f64; 3], end: [f64; 3], line: usize) -> Segment {
    Segment {
        start,
        end,
        rapid: false,
        feed: Some(100.0),
        line,
    }
}

fn program(segments: Vec<Segment>) -> Program {
    Program {
        segments,
        ..Program::default()
    }
}

fn stock(size_x: f64, size_y: f64, thickness: f64) -> Stock {
    Stock {
        size_x,
        size_y,
        thickness,
        material: "wood".to_owned(),
        origin: [0.0, 0.0],
    }
}

/// xorshift64: a fixed-seed source of test input.
struct Rng(u64);

impl Rng {
    fn unit(&mut self) -> f64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 >> 11) as f64 / (1_u64 << 53) as f64
    }

    fn uniform(&mut self, lo: f64, hi: f64) -> f64 {
        lo + (hi - lo) * self.unit()
    }
}

fn close(a: f64, b: f64, tol: f64) -> bool {
    (a - b).abs() <= tol
}

// ---------------------------------------------------------------- heightmap

#[test]
fn blank_is_stock_on_a_spoilboard_with_a_margin() {
    let hm = blank(&stock(10.0, 6.0, 3.0), 0.5, 1.0).unwrap();
    assert_eq!((hm.nx, hm.ny), (24, 16));
    assert_eq!(hm.extent, (-1.0, 11.0, -1.0, 7.0));
    assert_eq!(hm.heights.len(), 24 * 16);
    assert_eq!(hm.heights[0], -3.0);
    assert_eq!(hm.heights[2 * 24 + 2], 0.0); // x = 0, y = 0: the stock's corner
    assert_eq!(hm.heights[14 * 24 + 22], 0.0); // x = 10, y = 6: the far corner
    assert_eq!(hm.heights[14 * 24 + 23], -3.0);
    assert!(blank(&stock(10.0, 6.0, 3.0), 0.0, 1.0).is_err());
}

#[test]
fn auto_res_grows_with_big_sheets() {
    assert_eq!(auto_res(&stock(100.0, 100.0, 6.0)), 0.2);
    assert!(close(auto_res(&stock(600.0, 400.0, 6.0)), 0.3, 1e-12));
    assert!(close(auto_res(&stock(1000.0, 1220.0, 6.0)), 0.7, 1e-12));
}

/// Index of the cell at G-code (x, y) of a height map.
fn at(hm: &heightmap::Heightmap, res: f64, x: f64, y: f64) -> f64 {
    let ix = ((x - hm.extent.0) / res).round() as usize;
    let iy = ((y - hm.extent.2) / res).round() as usize;
    hm.heights[iy * hm.nx + ix]
}

fn plunge(x: f64, y: f64, z: f64) -> Program {
    program(vec![seg([x, y, 5.0], [x, y, z], 3)])
}

#[test]
fn flat_ball_and_vbit_plunges_leave_their_shapes() {
    let st = stock(10.0, 6.0, 3.0);
    let res = 0.5;
    let hm = simulate(&plunge(5.0, 3.0, -1.0), &st, &flat(4.0), res).unwrap();
    assert_eq!((hm.nx, hm.ny), (44, 36));
    assert_eq!(at(&hm, res, 5.0, 3.0), -1.0);
    assert_eq!(at(&hm, res, 7.0, 3.0), -1.0); // the edge, 2 mm out
    assert_eq!(at(&hm, res, 7.5, 3.0), 0.0);
    assert_eq!(at(&hm, res, 6.5, 4.5), 0.0); // 2.12 mm out on the diagonal

    let hm = simulate(
        &plunge(5.0, 3.0, -1.0),
        &st,
        &tool(ToolType::Ball, 4.0, None, 0.0),
        res,
    )
    .unwrap();
    assert_eq!(at(&hm, res, 5.0, 3.0), -1.0);
    assert!(close(
        at(&hm, res, 6.0, 3.0),
        -1.0 + (2.0 - 3.0_f64.sqrt()),
        1e-12
    ));
    assert_eq!(at(&hm, res, 7.0, 3.0), 0.0);

    let hm = simulate(&plunge(5.0, 3.0, -1.0), &st, &vbit(90.0, 0.0, 6.0), res).unwrap();
    assert_eq!(at(&hm, res, 5.0, 3.0), -1.0);
    assert!(close(at(&hm, res, 5.5, 3.0), -0.5, 1e-12));
    assert!(close(at(&hm, res, 6.0, 3.0), 0.0, 1e-12));

    // a V-bit with a flat tip: the tip's flat is level
    let hm = simulate(&plunge(5.0, 3.0, -1.0), &st, &vbit(90.0, 1.0, 6.0), res).unwrap();
    assert_eq!(at(&hm, res, 5.5, 3.0), -1.0);
    assert!(close(at(&hm, res, 6.0, 3.0), -0.5, 1e-12));

    let err = simulate(
        &plunge(5.0, 3.0, -1.0),
        &st,
        &tool(ToolType::Vbit, 6.0, None, 0.0),
        res,
    )
    .unwrap_err();
    assert_eq!(
        err,
        VerifyError::Unsupported("simulation for tool type vbit not implemented yet".to_owned())
    );
    assert_eq!(
        err.to_string(),
        "simulation for tool type vbit not implemented yet"
    );
}

fn grooves(with_deep_plunge: bool) -> Program {
    let mut s = vec![
        seg([2.0, 3.0, 5.0], [2.0, 3.0, -1.0], 1),
        seg([2.0, 3.0, -1.0], [8.0, 3.0, -1.0], 2),
        seg([8.0, 3.0, -1.0], [8.0, 3.0, -2.0], 3),
        seg([8.0, 3.0, -2.0], [2.0, 3.0, -2.0], 4),
    ];
    if with_deep_plunge {
        s.push(seg([2.0, 3.0, -2.0], [2.0, 3.0, -3.5], 5));
    }
    s.push(seg([2.0, 3.0, -2.0], [2.0, 3.0, 5.0], 6));
    program(s)
}

#[test]
fn deepest_pass_is_the_first_deepest_in_file_order() {
    let st = stock(10.0, 6.0, 3.0);
    let t = flat(4.0);
    // two 1 mm passes: the first one that cuts 1 mm is the plunge of line 1
    let (worst, hm) = depth_and_surface(&grooves(false), &st, &t, 0.5).unwrap();
    assert_eq!(
        worst,
        DepthResult {
            depth: 1.0,
            line: 1
        }
    );
    assert_eq!(hm, simulate(&grooves(false), &st, &t, 0.5).unwrap());
    // then a plunge of 1.5 mm at once
    let worst = max_depth_of_cut(&grooves(true), &st, &t, 0.5).unwrap();
    assert_eq!(
        worst,
        DepthResult {
            depth: 1.5,
            line: 5
        }
    );
    // nothing below the top
    let above = program(vec![seg([0.0, 0.0, 5.0], [9.0, 5.0, 1.0], 2)]);
    assert_eq!(
        max_depth_of_cut(&above, &st, &t, 0.5).unwrap(),
        DepthResult {
            depth: 0.0,
            line: 0
        }
    );
}

/// `heightmap._kernel`, written out again.
fn ref_kernel(t: &Tool, res: f64, shrink: f64) -> (usize, Vec<f64>) {
    let radius = t.diameter / 2.0;
    let n = (radius / res).ceil() as usize;
    let size = 2 * n + 1;
    let mut k = vec![0.0; size * size];
    for a in 0..size {
        for b in 0..size {
            let d = ((b as f64 - n as f64) * res).hypot((a as f64 - n as f64) * res);
            k[a * size + b] = if d > radius - shrink {
                f64::INFINITY
            } else {
                match t.tool_type {
                    ToolType::Flat => 0.0,
                    ToolType::Ball => radius - (radius * radius - d * d).max(0.0).sqrt(),
                    ToolType::Vbit => {
                        (d - t.tip_flat / 2.0).max(0.0)
                            / (t.angle.unwrap() / 2.0).to_radians().tan()
                    }
                }
            };
        }
    }
    (n, k)
}

/// The height map cut one stamp after the other, in file order, and the deepest cut per pass measured before each
/// stamp (`carve_loop` of `tests/test_vbit_sim.py`): what the chunked kernel must give exactly.
fn reference_carve(
    h: &mut [f64],
    ny: usize,
    nx: usize,
    extent: Extent,
    segs: &[Segment],
    t: &Tool,
    res: f64,
) -> DepthResult {
    let (n, k) = ref_kernel(t, res, 0.0);
    let (_, kin) = ref_kernel(t, res, res);
    let size = 2 * n + 1;
    let (ni, nxi, nyi) = (n as i64, nx as i64, ny as i64);
    let mut worst = DepthResult {
        depth: 0.0,
        line: 0,
    };
    for s in segs {
        if s.start[2].min(s.end[2]) >= 0.0 {
            continue;
        }
        let a = s.start;
        let d = [s.end[0] - a[0], s.end[1] - a[1], s.end[2] - a[2]];
        let count = (((d[0] * d[0] + d[1] * d[1]).sqrt() / (res / 2.0)).ceil() as i64).max(1);
        for step in 0..=count {
            let tt = if step == count {
                1.0
            } else {
                step as f64 * (1.0 / count as f64)
            };
            let p = [a[0] + d[0] * tt, a[1] + d[1] * tt, a[2] + d[2] * tt];
            let ix = ((p[0] - extent.0) / res).round_ties_even() as i64;
            let iy = ((p[1] - extent.2) / res).round_ties_even() as i64;
            if ix < ni || iy < ni || ix + ni >= nxi || iy + ni >= nyi {
                continue;
            }
            let (ix, iy) = (ix as usize, iy as usize);
            let mut doc = f64::NEG_INFINITY;
            for ka in 0..size {
                for kb in 0..size {
                    let idx = (iy - n + ka) * nx + ix - n + kb;
                    let v = kin[ka * size + kb];
                    if v.is_finite() {
                        doc = doc.max(h[idx] - (p[2] + v));
                    }
                }
            }
            if doc > worst.depth {
                worst = DepthResult {
                    depth: doc,
                    line: s.line,
                };
            }
            for ka in 0..size {
                for kb in 0..size {
                    let idx = (iy - n + ka) * nx + ix - n + kb;
                    let v = k[ka * size + kb];
                    if v.is_finite() {
                        h[idx] = h[idx].min(p[2] + v);
                    }
                }
            }
        }
    }
    worst
}

/// A wandering toolpath over a 30 x 20 stock, partly above the top, partly beside the stock.
fn random_program(seed: u64, moves: usize) -> Program {
    let mut rng = Rng(seed);
    let mut p = [rng.uniform(0.0, 30.0), rng.uniform(0.0, 20.0), 1.0];
    let mut segs = Vec::new();
    for line in 0..moves {
        let q = [
            (p[0] + rng.uniform(-8.0, 8.0)).clamp(-3.0, 33.0),
            (p[1] + rng.uniform(-6.0, 6.0)).clamp(-3.0, 23.0),
            rng.uniform(-2.5, 0.8),
        ];
        segs.push(seg(p, q, line + 2));
        p = q;
    }
    program(segs)
}

#[test]
fn chunked_carving_matches_the_stamp_by_stamp_loop() {
    let st = stock(30.0, 20.0, 5.0);
    let tools = [
        flat(3.175),
        tool(ToolType::Ball, 6.0, None, 0.0),
        vbit(60.0, 0.0, 8.0),
        vbit(90.0, 0.3, 8.0),
    ];
    for (seed, t) in tools.iter().enumerate() {
        for res in [0.25, 0.4] {
            let prog = random_program(17 + seed as u64, 30);
            let (worst, hm) = depth_and_surface(&prog, &st, t, res).unwrap();
            let mut want = blank(&st, res, t.diameter + 2.0).unwrap();
            let expected = reference_carve(
                &mut want.heights,
                want.ny,
                want.nx,
                want.extent,
                &prog.segments,
                t,
                res,
            );
            assert!(expected.depth > 0.2, "the case must cut: {expected:?}");
            assert_eq!(worst, expected, "{:?} at res {res}", t.tool_type);
            assert_eq!(hm.heights, want.heights, "{:?} at res {res}", t.tool_type);
            assert_eq!(simulate(&prog, &st, t, res).unwrap().heights, want.heights);
        }
    }
}

#[test]
fn many_steps_cross_chunks_and_still_match() {
    // one long zig-zag: thousands of steps, so the deepest pass is found across many chunks of 256
    let st = stock(30.0, 20.0, 5.0);
    let t = flat(3.175);
    let mut segs = Vec::new();
    let mut z = -0.3;
    for k in 0..12 {
        let y = 2.0 + k as f64 * 1.5;
        segs.push(seg([1.0, y, z], [29.0, y, z], 10 + 2 * k));
        z -= 0.21;
        segs.push(seg([29.0, y, z], [1.0, y + 1.5, z], 11 + 2 * k));
    }
    let prog = program(segs);
    let (worst, hm) = depth_and_surface(&prog, &st, &t, 0.2).unwrap();
    let mut want = blank(&st, 0.2, t.diameter + 2.0).unwrap();
    let expected = reference_carve(
        &mut want.heights,
        want.ny,
        want.nx,
        want.extent,
        &prog.segments,
        &t,
        0.2,
    );
    assert_eq!(worst, expected);
    assert_eq!(hm.heights, want.heights);
}

#[test]
fn several_files_are_cut_one_after_the_other() {
    let st = stock(30.0, 20.0, 5.0);
    let (p1, t1) = (random_program(3, 20), flat(3.175));
    let (p2, t2) = (random_program(4, 20), vbit(60.0, 0.2, 8.0));
    let (steps, extent, res) = simulate_files(&[(&p1, &t1), (&p2, &t2)], &st, Some(0.3)).unwrap();
    assert_eq!(res, 0.3);
    let mut want = blank(&st, 0.3, 10.0).unwrap();
    assert_eq!(extent, want.extent);
    reference_carve(
        &mut want.heights,
        want.ny,
        want.nx,
        want.extent,
        &p1.segments,
        &t1,
        0.3,
    );
    assert_eq!(steps[0].heights, want.heights);
    reference_carve(
        &mut want.heights,
        want.ny,
        want.nx,
        want.extent,
        &p2.segments,
        &t2,
        0.3,
    );
    assert_eq!(steps[1].heights, want.heights);
    // no res: the stock's own
    let (_, _, res) = simulate_files(&[(&p1, &t1)], &st, None).unwrap();
    assert_eq!(res, auto_res(&st));
    assert!(simulate_files(&[], &st, None).is_err());
}

#[test]
fn carve_into_checks_its_grid() {
    let t = flat(2.0);
    let mut h = vec![0.0; 10];
    let err = carve_into(&mut h, 3, 4, (0.0, 4.0, 0.0, 3.0), &[], &t, 1.0, false).unwrap_err();
    assert!(matches!(err, VerifyError::InvalidInput(_)));
    let mut h = vec![0.0; 12];
    assert!(carve_into(&mut h, 3, 4, (0.0, 4.0, 0.0, 3.0), &[], &t, -1.0, true).is_err());
    // a grid smaller than the kernel: every step is outside, nothing changes
    let segs = [seg([1.0, 1.0, 1.0], [2.0, 1.0, -1.0], 7)];
    let got = carve_into(
        &mut h,
        3,
        4,
        (0.0, 4.0, 0.0, 3.0),
        &segs,
        &flat(6.0),
        1.0,
        true,
    )
    .unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 0.0,
            line: 0
        }
    );
    assert!(h.iter().all(|&v| v == 0.0));
}

fn invalid<T: std::fmt::Debug>(r: Result<T, VerifyError>) -> String {
    match r {
        Err(VerifyError::InvalidInput(msg)) => msg,
        other => panic!("expected InvalidInput, got {other:?}"),
    }
}

#[test]
fn carve_into_rejects_what_it_cannot_step_through() {
    let t = flat(2.0);
    let (ny, nx) = (20, 30);
    let ext = (0.0, 30.0, 0.0, 20.0);
    let carve = |h: &mut [f64], extent: Extent, segs: &[Segment], t: &Tool, track: bool| {
        carve_into(h, ny, nx, extent, segs, t, 1.0, track)
    };
    let mut h = vec![0.0; ny * nx];
    // an extent that is not finite
    for bad in [f64::NAN, f64::INFINITY] {
        let msg = invalid(carve(&mut h, (bad, 30.0, 0.0, 20.0), &[], &t, false));
        assert!(msg.contains("extent"), "{msg}");
        invalid(carve(&mut h, (0.0, 30.0, 0.0, bad), &[], &t, true));
    }
    // a move below the top with a coordinate that is not finite, in X, Y or Z
    for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let moves = [
            ([bad, 5.0, -1.0], [10.0, 10.0, -1.0]),
            ([5.0, 5.0, -1.0], [10.0, bad, -1.0]),
            ([5.0, 5.0, -1.0], [10.0, 10.0, f64::NEG_INFINITY]),
        ];
        for (start, end) in moves {
            let msg = invalid(carve(&mut h, ext, &[seg(start, end, 9)], &t, true));
            assert!(msg.contains("line 9") && msg.contains("finite"), "{msg}");
        }
    }
    // a NaN depth never counts as below the top: the move is left out
    let nan_z = [seg([5.0, 5.0, -1.0], [10.0, 10.0, f64::NAN], 9)];
    assert!(carve(&mut h, ext, &nan_z, &t, true).is_ok());
    assert!(h.iter().all(|&v| v == 0.0));
    // a move from 1e308 to -1e308 (its length overflows): the same
    let huge = [seg([-1e308, 0.0, -1.0], [1e308, 0.0, -1.0], 3)];
    assert!(invalid(carve(&mut h, ext, &huge, &t, true)).contains("finite"));
    // 1e20 mm, or 1e300 mm (its squared length overflows): far too many steps, refused instead of looping
    let long = [seg([0.0, 0.0, -1.0], [1e20, 0.0, -1.0], 4)];
    assert!(invalid(carve(&mut h, ext, &long, &t, false)).contains("steps"));
    let longer = [seg([0.0, 0.0, -1.0], [1e300, 1e300, -1.0], 4)];
    assert!(invalid(carve(&mut h, ext, &longer, &t, true)).contains("steps"));
    // a short move far off the grid: its steps are left out, nothing wraps around
    let far = [
        seg([1e20, 1e20, -1.0], [1e20, 1e20, -2.0], 5),
        seg([-1e20, 5.0, -1.0], [-1e20, 5.0, -2.0], 6),
        seg([5.0, -1e300, -1.0], [5.0, -1e300, -2.0], 7),
    ];
    let got = carve(&mut h, ext, &far, &t, true).unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 0.0,
            line: 0
        }
    );
    assert!(h.iter().all(|&v| v == 0.0));
    // a kernel or a grid too large for memory
    for d in [1e20, f64::INFINITY, f64::NAN] {
        let msg = invalid(carve(&mut h, ext, &[], &flat(d), false));
        assert!(msg.contains("kernel"), "{msg}");
    }
    assert!(invalid(carve(&mut h, ext, &[], &flat(1e5), false)).contains("too large"));
    assert!(invalid(blank(&stock(100.0, 100.0, 3.0), 1e-6, 1.0)).contains("too large"));
    assert!(blank(&stock(f64::NAN, 100.0, 3.0), 0.5, 1.0).is_err());
}

// ---------------------------------------------------------------- sweep

fn one(a: [f64; 3], b: [f64; 3], t: &Tool) -> Cuts {
    let (r, inv_t) = tool_shape(t).unwrap();
    Cuts {
        a: vec![a],
        b: vec![b],
        r: vec![r],
        inv_t: vec![inv_t],
        line: vec![1],
    }
}

#[test]
fn tool_shapes() {
    assert_eq!(tool_shape(&flat(4.0)).unwrap(), (2.0, 0.0));
    let (r, inv_t) = tool_shape(&vbit(60.0, 0.2, 12.0)).unwrap();
    assert_eq!(r, 0.1);
    assert!(close(inv_t, 3.0_f64.sqrt(), 1e-12));
    let err = tool_shape(&tool(ToolType::Ball, 4.0, None, 0.0)).unwrap_err();
    assert_eq!(
        err.to_string(),
        "exact sweep for tool type ball is not implemented"
    );
    assert!(tool_shape(&tool(ToolType::Vbit, 4.0, Some(0.0), 0.0)).is_err());
}

#[test]
fn cuts_keep_the_moves_below_the_top() {
    let prog = program(vec![
        seg([0.0, 0.0, 5.0], [0.0, 0.0, -1.0], 2),
        seg([0.0, 0.0, -1.0], [5.0, 0.0, -1.0], 3),
        seg([5.0, 0.0, -1.0], [5.0, 0.0, 5.0], 4),
        seg([5.0, 0.0, 5.0], [9.0, 0.0, 5.0], 5),
    ]);
    let c = cuts_from_program(&prog, &flat(4.0)).unwrap();
    assert_eq!(c.line, vec![2, 3, 4]);
    assert_eq!(c.r, vec![2.0; 3]);
    let m = cuts_from_segments(&prog.segments, &flat(4.0), Some(10.0), 0.0).unwrap();
    assert_eq!(m.a[1], [10.0, 0.0, -1.0]);
    assert_eq!(m.b[1], [5.0, 0.0, -1.0]);
    let joined = Cuts::join(&[c.clone(), m]);
    assert_eq!(joined.len(), 6);
    assert_eq!(joined.line, vec![2, 3, 4, 2, 3, 4]);
    assert!(cuts_from_program(&prog, &tool(ToolType::Ball, 4.0, None, 0.0)).is_err());
}

#[test]
fn a_plunge_leaves_a_cone_with_a_flat() {
    for angle in [30.0, 60.0, 90.0] {
        let t = vbit(angle, 0.2, 30.0);
        let (_, inv_t) = tool_shape(&t).unwrap();
        let c = one([10.0, 10.0, 5.0], [10.0, 10.0, -2.0], &t);
        let ds = [0.0, 0.1, 0.4, 1.1, 50.0];
        let pts: Vec<[f64; 2]> = ds.iter().map(|d| [10.0 + d, 10.0]).collect();
        let z = heights_at(c.view().unwrap(), &pts, 0.0);
        for (d, z) in ds.iter().zip(z) {
            let want = (-2.0 + (d - 0.1_f64).max(0.0) * inv_t).min(0.0);
            assert!(close(z, want, 1e-12), "angle {angle}, d {d}: {z} != {want}");
        }
    }
}

#[test]
fn a_level_v_groove() {
    let t = vbit(60.0, 0.2, 30.0);
    let (_, inv_t) = tool_shape(&t).unwrap();
    let c = one([10.0, 10.0, -1.0], [20.0, 10.0, -1.0], &t);
    let pts = [[15.0, 10.05], [15.0, 10.3], [21.0, 10.0], [9.0, 9.0]];
    let dist = [0.05, 0.3, 1.0, 2.0_f64.sqrt()];
    let z = heights_at(c.view().unwrap(), &pts, 0.0);
    for (d, z) in dist.iter().zip(z) {
        assert!(close(
            z,
            (-1.0 + (d - 0.1).max(0.0) * inv_t).min(0.0),
            1e-12
        ));
    }
}

#[test]
fn flat_end_mill_footprint_edges() {
    let c = one([10.0, 10.0, -1.0], [20.0, 10.0, -3.0], &flat(4.0));
    let v = c.view().unwrap();
    let inside = heights_at(
        v,
        &[[15.0, 11.999], [21.999, 10.0], [10.0, 10.0], [20.0, 10.0]],
        f64::INFINITY,
    );
    assert!(close(
        inside[0],
        -1.0 - 2.0 * (5.0 + (4.0 - 1.999_f64 * 1.999).sqrt()) / 10.0,
        1e-9
    ));
    assert_eq!(inside[1], -3.0);
    assert_eq!(inside[3], -3.0);
    let outside = heights_at(
        v,
        &[[15.0, 12.001], [7.999, 10.0], [22.001, 10.0], [21.5, 11.5]],
        f64::INFINITY,
    );
    assert!(outside.iter().all(|z| z.is_infinite()), "{outside:?}");
    assert!(heights_at(v, &[[15.0, 12.001]], 0.0) == vec![0.0]);
}

/// V grooves at several depths and slopes, flat pockets with level floors, a few plunges (`random_cuts` of
/// `tests/test_vbit_sim.py`).
fn random_cuts(seed: u64, n: usize) -> Cuts {
    let mut rng = Rng(seed);
    let inv15 = 1.0 / 15.0_f64.to_radians().tan();
    let mut c = Cuts::default();
    for k in 0..n {
        let mut a = [
            rng.uniform(2.0, 18.0),
            rng.uniform(2.0, 18.0),
            -rng.uniform(0.1, 3.0),
        ];
        let mut b = [
            a[0] + rng.uniform(-2.0, 2.0),
            a[1] + rng.uniform(-2.0, 2.0),
            (a[2] + rng.uniform(-0.5, 0.5)).min(-0.05),
        ];
        let is_flat = rng.unit() < 0.3;
        if rng.unit() < 0.6 {
            b[2] = a[2];
            if is_flat {
                a[2] = -1.5;
                b[2] = -1.5;
            }
        }
        if rng.unit() < 0.05 {
            b[0] = a[0];
            b[1] = a[1];
        }
        c.a.push(a);
        c.b.push(b);
        c.r.push(if is_flat { 2.0 } else { 0.1 });
        c.inv_t.push(if is_flat { 0.0 } else { inv15 });
        c.line.push(k + 1);
    }
    c
}

#[test]
fn grid_surface_equals_every_move_at_every_point() {
    let c = random_cuts(1, 200);
    let v = c.view().unwrap();
    let (x0, y0, cell, nx, ny) = (0.0, 0.5, 0.1, 210, 190);
    let s = surface(v, x0, y0, cell, nx, ny).unwrap();
    assert_eq!(s.len(), nx * ny);
    let mut level = 0;
    for j in 0..ny {
        for i in 0..nx {
            // the leaf's points, as the quadtree computes them
            let px = (x0 + (i / LEAF * LEAF) as f64 * cell) + ((i % LEAF) as f64 + 0.5) * cell;
            let py = (y0 + (j / LEAF * LEAF) as f64 * cell) + ((j % LEAF) as f64 + 0.5) * cell;
            let brute = heights_at(v, &[[px, py]], 0.0)[0];
            let got = s[j * nx + i];
            assert!(close(got, brute, 1e-9), "cell ({i}, {j}): {got} != {brute}");
            if got == -1.5 {
                level += 1;
            }
        }
    }
    assert!(level > 0, "the flat floors are constant nodes");
    assert!(s.contains(&0.0) && s.iter().any(|&z| z < -1.5));
    // no moves, no grid
    let empty = Cuts::default();
    assert!(
        surface(empty.view().unwrap(), 0.0, 0.0, 0.1, 7, 5)
            .unwrap()
            .iter()
            .all(|&z| z == 0.0)
    );
    assert!(surface(v, 0.0, 0.0, 0.1, 0, 5).unwrap().is_empty());
}

fn flat_cuts(moves: &[([f64; 3], [f64; 3], usize)], r: f64) -> Cuts {
    let mut c = Cuts::default();
    for &(a, b, line) in moves {
        c.a.push(a);
        c.b.push(b);
        c.r.push(r);
        c.inv_t.push(0.0);
        c.line.push(line);
    }
    c
}

#[test]
fn engagement_judges_batches_and_splits_them_above_the_limit() {
    let (nx, ny, cell) = (100, 100, 0.1);
    let c = flat_cuts(
        &[
            ([2.0, 5.0, -1.0], [8.0, 5.0, -1.0], 2),
            ([8.0, 5.0, -2.0], [2.0, 5.0, -2.0], 3),
        ],
        1.0,
    );
    let v = c.view().unwrap();
    // one batch, judged against the untouched top: 2 mm at once by the second move
    let mut h = vec![0.0; nx * ny];
    let got = engagement(v, &mut h, nx, ny, 0.0, 0.0, cell, 5.0, 64).unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 2.0,
            line: 3
        }
    );
    assert_eq!(h[50 * nx + 50], -2.0);
    assert_eq!(h[5 * nx + 5], 0.0);
    // above the limit: split into single moves, 1 mm each, the first one counts
    let mut split = vec![0.0; nx * ny];
    let got = engagement(v, &mut split, nx, ny, 0.0, 0.0, cell, 1.05, 64).unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 1.0,
            line: 2
        }
    );
    assert_eq!(split, h);
    // batches of one move
    let mut single = vec![0.0; nx * ny];
    let got = engagement(v, &mut single, nx, ny, 0.0, 0.0, cell, 5.0, 1).unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 1.0,
            line: 2
        }
    );
    assert_eq!(single, h);
}

#[test]
fn engagement_of_a_v_bit_counts_only_what_is_left() {
    let (nx, ny, cell) = (100, 100, 0.1);
    let pocket = flat_cuts(&[([2.0, 5.0, -3.0], [8.0, 5.0, -3.0], 2)], 2.0);
    let t = vbit(60.0, 0.2, 12.0);
    let groove = program(vec![
        seg([3.0, 5.0, 5.0], [3.0, 5.0, -3.2], 6),
        seg([3.0, 5.0, -3.2], [7.0, 5.0, -3.2], 7),
    ]);
    let c = cuts_from_program(&groove, &t).unwrap();
    let v = c.view().unwrap();
    let mut before = surface(pocket.view().unwrap(), 0.0, 0.0, cell, nx, ny).unwrap();
    assert_eq!(before[50 * nx + 50], -3.0);
    let got = engagement(v, &mut before, nx, ny, 0.0, 0.0, cell, 0.5, 64).unwrap();
    assert!(close(got.depth, 0.2, 1e-9), "{got:?}");
    assert_eq!(got.line, 6);
    // on the untouched stock the plunge takes it all at once
    let mut top = vec![0.0; nx * ny];
    let got = engagement(v, &mut top, nx, ny, 0.0, 0.0, cell, 0.5, 64).unwrap();
    assert!(close(got.depth, 3.2, 1e-9), "{got:?}");
    assert_eq!(got.line, 6);
}

#[test]
fn engagement_leaves_the_exact_surface_and_splits_like_single_moves() {
    let c = random_cuts(7, 150);
    let v = c.view().unwrap();
    let (nx, ny, cell) = (200, 200, 0.1);
    let mut after = vec![0.0; nx * ny];
    let got = engagement(v, &mut after, nx, ny, 0.0, 0.0, cell, f64::INFINITY, 64).unwrap();
    assert!(got.depth > 1.0);
    let want = surface(v, 0.0, 0.0, cell, nx, ny).unwrap();
    for (k, (a, w)) in after.iter().zip(&want).enumerate() {
        assert!(close(*a, *w, 1e-9), "cell {k}: {a} != {w}");
    }
    // a limit below every bite splits each batch down to its moves: the same as batches of one
    let mut split = vec![0.0; nx * ny];
    let mut single = vec![0.0; nx * ny];
    let a = engagement(v, &mut split, nx, ny, 0.0, 0.0, cell, -1.0, 64).unwrap();
    let b = engagement(v, &mut single, nx, ny, 0.0, 0.0, cell, -1.0, 1).unwrap();
    assert_eq!(a, b);
    assert_eq!(split, single);
    assert_eq!(split, after);
    assert!(a.depth <= got.depth);
}

#[test]
fn engagement_and_views_check_their_input() {
    let c = random_cuts(2, 5);
    assert!(CutsView::new(&c.a[..4], &c.b, &c.r, &c.inv_t, &c.line).is_err());
    let v = c.view().unwrap();
    let mut h = vec![0.0; 10];
    assert!(engagement(v, &mut h, 4, 3, 0.0, 0.0, 0.1, 1.0, 64).is_err());
    let mut h = vec![0.0; 12];
    assert!(engagement(v, &mut h, 4, 3, 0.0, 0.0, 0.1, 1.0, 0).is_err());
    let empty = Cuts::default();
    let got = engagement(empty.view().unwrap(), &mut h, 4, 3, 0.0, 0.0, 0.1, 1.0, 64).unwrap();
    assert_eq!(
        got,
        DepthResult {
            depth: 0.0,
            line: 0
        }
    );
    assert_eq!(sweep::BATCH, 64);
}

#[test]
fn surface_and_engagement_need_a_finite_grid_that_fits() {
    let c = random_cuts(3, 5);
    let v = c.view().unwrap();
    let mut h = vec![0.0; 12];
    for (x0, y0, cell) in [
        (0.0, 0.0, 0.0),
        (0.0, 0.0, -0.1),
        (0.0, 0.0, f64::NAN),
        (0.0, 0.0, f64::INFINITY),
        (f64::NAN, 0.0, 0.1),
        (0.0, f64::NEG_INFINITY, 0.1),
    ] {
        invalid(surface(v, x0, y0, cell, 4, 3));
        invalid(engagement(v, &mut h, 4, 3, x0, y0, cell, 1.0, 64));
    }
    // grids whose size overflows or does not fit in memory: refused before anything is allocated
    for (nx, ny) in [
        (usize::MAX, 1),
        (1, usize::MAX),
        (usize::MAX / 2 + 2, 2),
        (isize::MAX as usize / 8 + 1, 1),
    ] {
        assert!(invalid(surface(v, 0.0, 0.0, 0.1, nx, ny)).contains("too large"));
    }
}
