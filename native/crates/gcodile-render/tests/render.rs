#![allow(
    clippy::disallowed_methods,
    clippy::disallowed_types,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::float_cmp
)]
//! `gcodile-render`: deterministic small cases (image size, pixel colours at known points, PNG round trip) and
//! smoke runs on B1 (the heart's golden toolpath) and B2-clear (the heightmap of the two golden files), with a
//! time budget. No reference images: pixels are not a contract.

use std::io::Read;
use std::time::Instant;

use gcodile_dialect::{Dialect, parse};
use gcodile_model::{Move, Stock, parse_tools_toml};
use gcodile_render::{
    HeightGrid, RenderError, RenderOptions, View, removal_depths, removal_gray16_png, shaded_png,
    toolpath_png,
};
use gcodile_verify::heightmap::{Heightmap, simulate_files};
use serde_json::Value;

const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");

fn golden(case: &str, file: &str) -> Vec<u8> {
    let p = format!(
        "{}/../../../tests/golden/{case}/{file}",
        env!("CARGO_MANIFEST_DIR")
    );
    std::fs::read(p).expect("golden file")
}

fn gunzip(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    flate2::read::GzDecoder::new(bytes)
        .read_to_end(&mut out)
        .expect("gzip");
    out
}

fn decode(png_bytes: &[u8]) -> (png::OutputInfo, Vec<u8>) {
    let mut r = png::Decoder::new(std::io::Cursor::new(png_bytes))
        .read_info()
        .expect("PNG header");
    let mut buf = vec![0; r.output_buffer_size().expect("size")];
    let info = r.next_frame(&mut buf).expect("PNG data");
    buf.truncate(info.buffer_size());
    (info, buf)
}

fn px(info: &png::OutputInfo, buf: &[u8], x: u32, y: u32) -> [u8; 4] {
    let i = (y as usize * info.width as usize + x as usize) * 4;
    [buf[i], buf[i + 1], buf[i + 2], buf[i + 3]]
}

fn stock(x: f64, y: f64, t: f64) -> Stock {
    Stock {
        size_x: x,
        size_y: y,
        thickness: t,
        material: "wood".to_owned(),
        origin: [0.0, 0.0],
    }
}

fn mv(x: f64, y: f64, z: f64, feed: Option<f64>) -> Move {
    Move { x, y, z, feed }
}

#[test]
fn top_view_size_and_pixels() {
    // 100 x 50 stock, one cut along y = 25 and one rapid along y = 40
    let s = stock(100.0, 50.0, 6.0);
    let moves = [
        mv(10.0, 25.0, 5.0, None),
        mv(10.0, 25.0, -2.0, Some(100.0)),
        mv(90.0, 25.0, -2.0, Some(100.0)),
        mv(90.0, 40.0, 5.0, None),
    ];
    let opts = RenderOptions {
        max_px: 420,
        background: [255, 255, 255],
    };
    let png_bytes = toolpath_png(&s, &moves, &opts).unwrap();
    assert_eq!(&png_bytes[..8], b"\x89PNG\r\n\x1a\n");
    let view = View::fit(&s, &moves, 420).unwrap();
    let (info, buf) = decode(&png_bytes);
    assert_eq!((info.width, info.height), (view.width, view.height));
    // 100 mm + 2 * 4 mm margin on the longer side: 420 px
    assert_eq!(info.width, 420);
    assert_eq!(info.height, (58.0 * view.scale).ceil() as u32);
    // background in a corner
    assert_eq!(px(&info, &buf, 1, 1), [255, 255, 255, 255]);
    // a single cutting move: the lowest = the highest Z of cuts, so the colour is the middle of viridis
    let (cx, cy) = view.to_px(50.0, 25.0);
    let c = px(&info, &buf, cx as u32, cy as u32);
    assert_eq!(c[3], 255);
    assert!(c != [255, 255, 255, 255], "toolpath pixel is drawn: {c:?}");
    assert!(
        c[1] > c[0] && c[1] > 100,
        "viridis mid is green-teal: {c:?}"
    );
    // the stock outline is black on the left edge (x = 0, y = 25 mm)
    let (ox, oy) = view.to_px(0.0, 25.0);
    let o = px(&info, &buf, ox as u32, oy as u32);
    assert!(o[0] < 60 && o[1] < 60 && o[2] < 60, "outline {o:?}");
    // the zero cross is red at the front-left corner
    let (zx, zy) = view.to_px(0.0, 0.0);
    let z = px(&info, &buf, zx as u32, (zy - 8.0) as u32);
    assert!(z[0] > 200 && z[1] < 60 && z[2] < 60, "zero cross {z:?}");
}

#[test]
fn cut_colour_follows_depth() {
    let s = stock(40.0, 40.0, 6.0);
    // a deep cut along y = 10, a shallow one (a holding tab) along y = 30
    let moves = [
        mv(5.0, 10.0, 0.0, None),
        mv(5.0, 10.0, -6.0, Some(100.0)),
        mv(35.0, 10.0, -6.0, Some(100.0)),
        mv(35.0, 30.0, 0.0, None),
        mv(35.0, 30.0, -4.0, Some(100.0)),
        mv(5.0, 30.0, -4.0, Some(100.0)),
    ];
    let png_bytes = toolpath_png(&s, &moves, &RenderOptions::default()).unwrap();
    let view = View::fit(&s, &moves, 900).unwrap();
    let (info, buf) = decode(&png_bytes);
    let at = |x: f64, y: f64| {
        let (px_, py) = view.to_px(x, y);
        px(&info, &buf, px_ as u32, py as u32)
    };
    let deep = at(20.0, 10.0);
    let shallow = at(20.0, 30.0);
    // deepest is bright yellow (253, 231, 37), the highest cut purple (68, 1, 84)
    assert!(deep[0] > 200 && deep[1] > 200 && deep[2] < 80, "{deep:?}");
    assert!(
        shallow[0] < 100 && shallow[1] < 40 && shallow[2] > 60,
        "{shallow:?}"
    );
}

#[test]
fn rapid_is_grey_and_dashed() {
    let s = stock(100.0, 20.0, 6.0);
    let moves = [mv(0.0, 10.0, 5.0, None), mv(100.0, 10.0, 5.0, None)];
    let png_bytes = toolpath_png(&s, &moves, &RenderOptions::default()).unwrap();
    let view = View::fit(&s, &moves, 900).unwrap();
    let (info, buf) = decode(&png_bytes);
    let (_, py) = view.to_px(0.0, 10.0);
    let row: Vec<[u8; 4]> = (30..info.width - 30)
        .map(|x| px(&info, &buf, x, py as u32))
        .collect();
    let grey = row
        .iter()
        .filter(|p| p[0] == p[1] && p[1] == p[2] && p[0] < 230 && p[0] > 100)
        .count();
    let white = row.iter().filter(|p| **p == [255, 255, 255, 255]).count();
    assert!(grey > 50, "grey pixels {grey}");
    assert!(white > 50, "gaps of the dashes {white}");
}

#[test]
fn bad_input_is_refused() {
    let s = stock(10.0, 10.0, 3.0);
    let nan = [mv(0.0, 0.0, 0.0, None), mv(f64::NAN, 0.0, 0.0, None)];
    assert!(matches!(
        toolpath_png(&s, &nan, &RenderOptions::default()),
        Err(RenderError::InvalidInput(_))
    ));
    let opts = RenderOptions {
        max_px: 4,
        ..RenderOptions::default()
    };
    assert!(toolpath_png(&s, &[], &opts).is_err());
    let g = HeightGrid {
        heights: &[0.0; 5],
        nx: 2,
        ny: 2,
        extent: (0.0, 2.0, 0.0, 2.0),
    };
    assert!(shaded_png(&g, 3.0, 900).is_err());
    assert!(removal_depths(&g).is_err());
    let ok = HeightGrid {
        heights: &[0.0; 4],
        nx: 2,
        ny: 2,
        extent: (0.0, 2.0, 0.0, 2.0),
    };
    assert!(removal_gray16_png(&ok, 0.0).is_err());
}

#[test]
fn removal_export_round_trips() {
    // 3 x 2 cells: row 0 (front) uncut, 1 mm cut, through; row 1 (back) half-way, a cell below the spoilboard, 0
    let h = [0.0, -1.0, -4.0, -2.0, -9.0, 0.0];
    let g = HeightGrid {
        heights: &h,
        nx: 3,
        ny: 2,
        extent: (0.0, 3.0, 0.0, 2.0),
    };
    assert_eq!(
        removal_depths(&g).unwrap(),
        vec![0.0, 1.0, 4.0, 2.0, 9.0, 0.0]
    );
    let bytes = removal_gray16_png(&g, 4.0).unwrap();
    let mut r = png::Decoder::new(std::io::Cursor::new(bytes.as_slice()))
        .read_info()
        .unwrap();
    let mut buf = vec![0; r.output_buffer_size().unwrap()];
    let info = r.next_frame(&mut buf).unwrap();
    assert_eq!((info.width, info.height), (3, 2));
    assert_eq!(info.color_type, png::ColorType::Grayscale);
    assert_eq!(info.bit_depth, png::BitDepth::Sixteen);
    let v = |i: usize| u16::from_be_bytes([buf[2 * i], buf[2 * i + 1]]);
    // north up: the first image row is the back row (grid row 1)
    assert_eq!([v(0), v(1), v(2)], [32768, 0, 65535]);
    // then the front row: 0 (top) -> 65535, -1 -> 49151 (rounded), -4 -> 0
    assert_eq!([v(3), v(4), v(5)], [65535, 49151, 0]);
}

#[test]
fn shaded_result_shows_the_cut() {
    // 40 x 40 cells, a 10 x 10 pocket 3 mm deep in 6 mm stock; a bigger grid is reduced by block minima
    let n = 40;
    let mut h = vec![0.0; n * n];
    for j in 15..25 {
        for i in 15..25 {
            h[j * n + i] = -3.0;
        }
    }
    let g = HeightGrid {
        heights: &h,
        nx: n,
        ny: n,
        extent: (0.0, 40.0, 0.0, 40.0),
    };
    let (info, buf) = decode(&shaded_png(&g, 6.0, 900).unwrap());
    assert_eq!((info.width, info.height), (40, 40));
    let lum = |p: [u8; 4]| u32::from(p[0]) + u32::from(p[1]) + u32::from(p[2]);
    // the floor of the pocket is darker than the stock top
    assert!(lum(px(&info, &buf, 20, 20)) < lum(px(&info, &buf, 3, 3)));
    let (info2, _) = decode(&shaded_png(&g, 6.0, 10).unwrap());
    assert_eq!((info2.width, info2.height), (10, 10)); // k = 4
}

fn b2_heights() -> (Heightmap, f64) {
    let input: Value = serde_json::from_slice(&golden("b2-vcarve-clear", "input.json")).unwrap();
    let stock: Stock = serde_json::from_value(input["stock"].clone()).unwrap();
    let (tools, _) = parse_tools_toml(MILL_TOOLS).unwrap();
    let d = Dialect::from_toml(GRBL).unwrap();
    let progs: Vec<_> = [
        "expected_01_flat-4mm-2f.nc.gz",
        "expected_02_v-60deg-1f.nc.gz",
    ]
    .iter()
    .map(|f| {
        parse(
            &String::from_utf8(gunzip(&golden("b2-vcarve-clear", f))).unwrap(),
            false,
            &d,
        )
    })
    .collect();
    let files = [
        (&progs[0], &tools["flat-4mm-2f"]),
        (&progs[1], &tools["v-60deg-1f"]),
    ];
    let (maps, _, _) = simulate_files(&files, &stock, None).unwrap();
    let hm = maps.last().unwrap();
    (hm.clone(), stock.thickness)
}

#[test]
fn smoke_b1_and_b2_clear_within_budget() {
    // B1: the heart's golden toolpath
    let doc: Value =
        serde_json::from_slice(&gunzip(&golden("heart-profile", "toolpaths.json.gz"))).unwrap();
    let file = &doc["files"][0];
    let stock: Stock = serde_json::from_value(file["stock"].clone()).unwrap();
    let moves: Vec<Move> = file["toolpaths"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|t| serde_json::from_value::<Vec<Move>>(t["moves"].clone()).unwrap())
        .collect();
    assert!(moves.len() > 2000);
    let t0 = Instant::now();
    let b1 = toolpath_png(&stock, &moves, &RenderOptions::default()).unwrap();
    let b1_time = t0.elapsed();
    let (info, buf) = decode(&b1);
    assert_eq!(info.width.max(info.height), 900);
    // the picture holds cut colour: some pixel is not grey, white or black
    let coloured = buf
        .chunks(4)
        .filter(|p| {
            i16::from(p[1]) > i16::from(p[0]) + 40 || i16::from(p[2]) > i16::from(p[1]) + 40
        })
        .count();
    assert!(coloured > 500, "{coloured} coloured pixels");

    // B2-clear: the heightmap after both golden files
    let (hm, thickness) = b2_heights();
    let (heights, nx, ny, extent) = (&hm.heights, hm.nx, hm.ny, hm.extent);
    let g = HeightGrid {
        heights,
        nx,
        ny,
        extent,
    };
    let t1 = Instant::now();
    let shaded = shaded_png(&g, thickness, 900).unwrap();
    let shaded_time = t1.elapsed();
    let t2 = Instant::now();
    let gray = removal_gray16_png(&g, thickness).unwrap();
    let gray_time = t2.elapsed();
    let (si, _) = decode(&shaded);
    let k = nx.max(ny).div_ceil(900);
    assert_eq!((si.width as usize, si.height as usize), (nx / k, ny / k));
    let (gi, gbuf) = decode(&gray);
    assert_eq!((gi.width as usize, gi.height as usize), (nx, ny));
    assert!(
        gbuf.chunks(2).any(|p| p != [0xff, 0xff]),
        "some cell is cut"
    );
    if let Ok(dir) = std::env::var("GCODILE_RENDER_DUMP") {
        std::fs::write(format!("{dir}/b1.png"), &b1).unwrap();
        std::fs::write(format!("{dir}/b2_shaded.png"), &shaded).unwrap();
        std::fs::write(format!("{dir}/b2_gray16.png"), &gray).unwrap();
    }
    eprintln!(
        "B1 top view {b1_time:?} ({} moves); B2-clear {nx}x{ny} cells: shaded {shaded_time:?}, gray16 {gray_time:?}",
        moves.len()
    );
    // budgets: about ten times what a debug build measured here, so a slow CI host passes and a quadratic loop fails
    assert!(b1_time.as_secs_f64() < 5.0, "B1 {b1_time:?}");
    assert!(shaded_time.as_secs_f64() < 5.0, "shaded {shaded_time:?}");
    assert!(gray_time.as_secs_f64() < 5.0, "gray {gray_time:?}");
}
