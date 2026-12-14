//! The harness's kernels: each takes its request as JSON text and answers with JSON text, or with the message of
//! what it refuses. Model records (machine, stock, tool, preset, region, moves) travel as the `gcodile-model` JSON
//! that `schemas.to_dict` writes; dialects, machines and tool libraries as their TOML text, read here.

use std::collections::BTreeMap;

use gcodile_dialect::{Dialect, Program};
use gcodile_model::{
    Finding, Machine, Move, Preset, Region, SpindleControl, Stock, Tool, parse_machine_toml,
    parse_tools_toml,
};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

/// A kernel's answer: the JSON text, or the message of what it refuses.
pub type Answer = Result<String, String>;

/// Raised with the exports' signatures or their requests' fields when either changes incompatibly.
pub const ABI_VERSION: u32 = 1;

pub(crate) fn read<T: DeserializeOwned>(json: &str) -> Result<T, String> {
    serde_json::from_str(json).map_err(|e| format!("invalid request: {e}"))
}

pub(crate) fn answer<T: Serialize>(value: &T) -> Answer {
    serde_json::to_string(value).map_err(|e| format!("serialization error: {e}"))
}

pub(crate) fn dialect(toml_text: &str) -> Result<Dialect, String> {
    Dialect::from_toml(toml_text).map_err(|e| e.to_string())
}

#[derive(Serialize)]
struct Version {
    abi: u32,
    verify: &'static str,
}

/// `{}` -> `{abi, verify}`: the ABI version and the checker's version (`gcodile-verify <verify>`).
///
/// # Errors
/// None in practice; the signature is the kernels'.
pub fn version(_: &str) -> Answer {
    answer(&Version {
        abi: ABI_VERSION,
        verify: gcodile_verify::VERSION,
    })
}

#[derive(Deserialize)]
struct MachineRequest {
    id: String,
    toml: String,
}

/// `{id, toml}` -> the machine profile (`gcodile-model` `Machine`).
///
/// # Errors
/// What the profile reader refuses.
pub fn load_machine(req: &str) -> Answer {
    let r: MachineRequest = read(req)?;
    let (machine, _) = parse_machine_toml(&r.id, &r.toml).map_err(|e| e.to_string())?;
    answer(&machine)
}

#[derive(Deserialize)]
struct ToolsRequest {
    toml: String,
}

/// `{toml}` -> the tool library by id (`gcodile-model` `Tool`s).
///
/// # Errors
/// What the library reader refuses.
pub fn load_tools(req: &str) -> Answer {
    let r: ToolsRequest = read(req)?;
    let (tools, _): (BTreeMap<String, Tool>, _) =
        parse_tools_toml(&r.toml).map_err(|e| e.to_string())?;
    answer(&tools)
}

/// A G-code file to read: its text, the reading (strict for gcodile's own files) and the dialect's TOML text.
#[derive(Deserialize)]
struct Source {
    text: String,
    strict: bool,
    dialect_toml: String,
}

impl Source {
    fn parse(&self) -> Result<(Program, Dialect), String> {
        let d = dialect(&self.dialect_toml)?;
        Ok((gcodile_dialect::parse(&self.text, self.strict, &d), d))
    }
}

#[derive(Serialize)]
struct Bounds {
    min: [f64; 3],
    max: [f64; 3],
}

/// What `scripts/record_goldens.py:summarize_program` records of a program, with the line lengths in full.
#[derive(Serialize)]
struct ParseSummary {
    segment_count: usize,
    rapid_count: usize,
    cut_count: usize,
    bounds: Option<Bounds>,
    seen: Vec<String>,
    spindle: Vec<f64>,
    lengths: Vec<usize>,
    problems: Vec<String>,
    notes: Vec<String>,
}

/// `{text, strict, dialect_toml}` -> the program read (`gcodile-dialect` `parse`), summarized: counts, bounds of
/// its points, modal codes seen (sorted), spindle speeds, line lengths, problems and notes.
///
/// # Errors
/// An invalid request or dialect.
pub fn parse(req: &str) -> Answer {
    let (prog, _) = read::<Source>(req)?.parse()?;
    let points = prog.points();
    let bounds = points.first().map(|&first| {
        let (mut min, mut max) = (first, first);
        for p in &points {
            for k in 0..3 {
                min[k] = min[k].min(p[k]);
                max[k] = max[k].max(p[k]);
            }
        }
        Bounds { min, max }
    });
    let rapid_count = prog.segments.iter().filter(|s| s.rapid).count();
    answer(&ParseSummary {
        segment_count: prog.segments.len(),
        rapid_count,
        cut_count: prog.segments.len() - rapid_count,
        bounds,
        seen: prog.seen.into_iter().collect(),
        spindle: prog.spindle,
        lengths: prog.lengths,
        problems: prog.problems,
        notes: prog.notes,
    })
}

/// A file run earlier on the same stock, and its cutter.
#[derive(Deserialize)]
struct Before {
    text: String,
    tool: Tool,
}

fn parse_before(before: &[Before], strict: bool, d: &Dialect) -> Vec<(Program, Tool)> {
    before
        .iter()
        .map(|b| (gcodile_dialect::parse(&b.text, strict, d), b.tool.clone()))
        .collect()
}

pub(crate) fn verify_err(e: gcodile_verify::VerifyError) -> String {
    e.to_string()
}

#[derive(Deserialize)]
struct CheckRequest {
    #[serde(flatten)]
    source: Source,
    machine: Machine,
    stock: Stock,
    #[serde(default)]
    tool: Option<Tool>,
    #[serde(default)]
    preset: Option<Preset>,
    #[serde(default)]
    strict_inlay: bool,
    #[serde(default)]
    before: Vec<Before>,
    #[serde(default)]
    faced: f64,
    #[serde(default)]
    rpm: Option<i64>,
}

#[derive(Serialize)]
struct CheckAnswer {
    findings: Vec<Finding>,
    minutes: f64,
}

/// `{text, strict, dialect_toml, machine, stock, tool?, preset?, strict_inlay?, before?: [{text, tool}], faced?,
/// rpm?}` -> `{findings, minutes}`: the findings of the independent checker (`gcodile-verify` `check`) and the run
/// time (`estimate_minutes`, 0 for a file without moves). The `before` files are read like the file itself.
///
/// # Errors
/// An invalid request or dialect, a machine that is not a mill, and what the checker refuses.
pub fn check(req: &str) -> Answer {
    let r: CheckRequest = read(req)?;
    let (prog, d) = r.source.parse()?;
    let earlier = parse_before(&r.before, r.source.strict, &d);
    let before: Vec<(&Program, &Tool)> = earlier.iter().map(|(p, t)| (p, t)).collect();
    let opts = gcodile_verify::CheckOptions {
        tool: r.tool.as_ref(),
        preset: r.preset.as_ref(),
        strict_inlay: r.strict_inlay,
        before: &before,
        faced: r.faced,
        rpm: r.rpm,
    };
    let findings =
        gcodile_verify::check(&prog, &r.machine, &r.stock, &d, &opts).map_err(verify_err)?;
    let minutes = if prog.segments.is_empty() {
        0.0
    } else {
        gcodile_verify::estimate_minutes(&prog, &r.machine).map_err(verify_err)?
    };
    answer(&CheckAnswer { findings, minutes })
}

fn default_res() -> f64 {
    gcodile_verify::DEPTH_RES
}

#[derive(Deserialize)]
struct HeightmapRequest {
    #[serde(flatten)]
    source: Source,
    stock: Stock,
    tool: Tool,
    #[serde(default = "default_res")]
    res: f64,
}

/// What `scripts/record_goldens.py:summarize_heightmap` records of a height map, and the deepest cut per pass.
#[derive(Serialize)]
struct HeightmapAnswer {
    depth: f64,
    line: usize,
    res: f64,
    shape: [usize; 2],
    extent: [f64; 4],
    min_z: f64,
    max_z: f64,
    mean_z: f64,
    below_zero_cells: usize,
}

/// `{text, strict, dialect_toml, stock, tool, res?}` -> the deepest cut per pass, its line and a summary of the
/// surface the file leaves (`gcodile-verify` `heightmap::depth_and_surface`, `res` 0.5 mm by default).
///
/// # Errors
/// An invalid request or dialect, a cutter without a kernel, a bad `res`.
#[allow(clippy::cast_precision_loss)]
pub fn heightmap(req: &str) -> Answer {
    let r: HeightmapRequest = read(req)?;
    let (prog, _) = r.source.parse()?;
    let (worst, hm) = gcodile_verify::heightmap::depth_and_surface(&prog, &r.stock, &r.tool, r.res)
        .map_err(verify_err)?;
    let h = &hm.heights;
    let (x0, x1, y0, y1) = hm.extent;
    answer(&HeightmapAnswer {
        depth: worst.depth,
        line: worst.line,
        res: r.res,
        shape: [hm.ny, hm.nx],
        extent: [x0, x1, y0, y1],
        min_z: h.iter().copied().fold(f64::INFINITY, f64::min),
        max_z: h.iter().copied().fold(f64::NEG_INFINITY, f64::max),
        mean_z: h.iter().sum::<f64>() / h.len() as f64,
        below_zero_cells: h.iter().filter(|&&z| z < -1e-9).count(),
    })
}

#[derive(Deserialize)]
struct EngagementRequest {
    #[serde(flatten)]
    source: Source,
    stock: Stock,
    tool: Tool,
    limit: f64,
    #[serde(default)]
    before: Vec<Before>,
}

#[derive(Serialize)]
struct DepthAnswer {
    depth: f64,
    line: usize,
}

/// `{text, strict, dialect_toml, stock, tool, limit, before?: [{text, tool}]}` -> `{depth, line}`: the V-bit's
/// deepest bite and its line, by the exact sweep (`gcodile-verify` `vbit_engagement`, which runs
/// `sweep::surface` on the earlier files and `sweep::engagement` on this one).
///
/// # Errors
/// An invalid request or dialect, a cutter without an exact sweep, and what the sweep refuses.
pub fn vbit_engagement(req: &str) -> Answer {
    let r: EngagementRequest = read(req)?;
    let (prog, d) = r.source.parse()?;
    let earlier = parse_before(&r.before, r.source.strict, &d);
    let before: Vec<(&Program, &Tool)> = earlier.iter().map(|(p, t)| (p, t)).collect();
    let (depth, line) = gcodile_verify::vbit_engagement(&prog, &r.stock, &r.tool, r.limit, &before)
        .map_err(verify_err)?;
    answer(&DepthAnswer { depth, line })
}

#[derive(Deserialize)]
struct PostToolpath {
    label: String,
    moves: Vec<Move>,
}

#[derive(Deserialize)]
struct PostRequest {
    job_name: String,
    machine: Machine,
    stock: Stock,
    tool: Tool,
    rpm: i64,
    #[serde(default)]
    air_frame: bool,
    toolpaths: Vec<PostToolpath>,
    dialect_toml: String,
    #[serde(default)]
    precision: Option<i64>,
    #[serde(default)]
    arcs: bool,
}

/// `{job_name, machine, stock, tool, rpm, air_frame?, toolpaths: [{label, moves}], dialect_toml, precision?,
/// arcs?}` -> the G-code text of one tool's file (`gcodile-post` `write_gcode`), as `gcodile/post.py:to_gcode`
/// hands it the job: `rpm` is the first toolpath's.
///
/// # Errors
/// An invalid request or dialect, a machine that is not a mill, and what the writer refuses.
pub fn post(req: &str) -> Answer {
    let r: PostRequest = read(req)?;
    let d = dialect(&r.dialect_toml)?;
    let paths: Vec<gcodile_post::PostPath<'_>> = r
        .toolpaths
        .iter()
        .map(|tp| gcodile_post::PostPath {
            label: &tp.label,
            moves: &tp.moves,
        })
        .collect();
    let text = write_file(
        &PostFile {
            job_name: &r.job_name,
            machine: &r.machine,
            stock: &r.stock,
            tool: &r.tool,
            rpm: r.rpm,
            air_frame: r.air_frame,
        },
        &paths,
        &d,
        r.precision,
        r.arcs,
    )?;
    answer(&text)
}

/// What `gcodile/post.py:to_gcode` takes from the job for one tool's file.
pub(crate) struct PostFile<'a> {
    pub job_name: &'a str,
    pub machine: &'a Machine,
    pub stock: &'a Stock,
    pub tool: &'a Tool,
    pub rpm: i64,
    pub air_frame: bool,
}

/// One tool's file written by `gcodile-post`; shared by the `post` kernel and the job kernels.
pub(crate) fn write_file(
    file: &PostFile<'_>,
    paths: &[gcodile_post::PostPath<'_>],
    d: &Dialect,
    precision: Option<i64>,
    arcs: bool,
) -> Result<String, String> {
    let mill = file.machine.as_mill().map_err(|e| e.to_string())?;
    let zero = file.stock.zero();
    let job = gcodile_post::PostJob {
        job_name: file.job_name,
        machine_id: &file.machine.id,
        material: &file.stock.material,
        size_x: file.stock.size_x,
        size_y: file.stock.size_y,
        thickness: file.stock.thickness,
        zero: &zero,
        tool_id: &file.tool.id,
        tool_diameter: file.tool.diameter,
        rpm: file.rpm,
        safe_z: mill.safe_z,
        spindle_by_gcode: mill.spindle_control == SpindleControl::Gcode,
        machine_arcs: mill.arcs,
        air_frame: file.air_frame,
    };
    gcodile_post::write_gcode(&job, paths, d, precision, arcs).map_err(|e| e.to_string())
}

#[derive(Deserialize)]
struct SimplifyRequest {
    /// `[x, y, z, feed]` per move, `feed` null for a rapid.
    moves: Vec<(f64, f64, f64, Option<f64>)>,
    tan: f64,
    tol: f64,
}

/// `{moves: [[x, y, z, feed|null]], tan, tol}` -> the ascending indices of the moves that stay
/// (`gcodile-vcarve` `simplify_indices`).
///
/// # Errors
/// An invalid request, a `tan` that is not finite and above 0.
pub fn simplify(req: &str) -> Answer {
    let r: SimplifyRequest = read(req)?;
    let moves: Vec<Move> = r
        .moves
        .into_iter()
        .map(|(x, y, z, feed)| Move { x, y, z, feed })
        .collect();
    let kept = gcodile_vcarve::simplify_indices(&moves, r.tan, r.tol).map_err(|e| e.to_string())?;
    answer(&kept)
}

#[derive(Deserialize)]
struct MedialRequest {
    region: Region,
    xy_error: f64,
    #[serde(default)]
    max_rho: Option<f64>,
}

#[derive(Serialize)]
struct MedialLine {
    xy: Vec<[f64; 2]>,
    rho: Vec<f64>,
    a: usize,
    b: usize,
}

/// `{region, xy_error, max_rho?}` -> `[{xy, rho, a, b}]`: the medial axis lines of the region
/// (`gcodile-vcarve` `medial_paths`).
///
/// # Errors
/// An invalid request, and a region the diagram cannot hold (the Python code's messages).
pub fn medial_paths(req: &str) -> Answer {
    let r: MedialRequest = read(req)?;
    let paths = gcodile_vcarve::medial_paths(&r.region, r.xy_error, r.max_rho)
        .map_err(|e| e.to_string())?;
    let lines: Vec<MedialLine> = paths
        .into_iter()
        .map(|p| MedialLine {
            xy: p.xy,
            rho: p.rho,
            a: p.a,
            b: p.b,
        })
        .collect();
    answer(&lines)
}

#[cfg(test)]
mod tests {
    use super::*;

    const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");
    const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
    const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");

    fn request(fields: &[(&str, serde_json::Value)]) -> String {
        let map: serde_json::Map<String, serde_json::Value> = fields
            .iter()
            .map(|(k, v)| ((*k).to_owned(), v.clone()))
            .collect();
        serde_json::Value::Object(map).to_string()
    }

    fn value(answer: &str) -> serde_json::Value {
        serde_json::from_str(answer).expect("JSON answer")
    }

    fn machine() -> serde_json::Value {
        let req = request(&[("id", "shapeoko-3-xxl".into()), ("toml", SHAPEOKO.into())]);
        value(&load_machine(&req).expect("machine"))
    }

    fn tool(id: &str) -> serde_json::Value {
        let tools = value(&load_tools(&request(&[("toml", MILL_TOOLS.into())])).expect("tools"));
        tools[id].clone()
    }

    const SLOT: &str = "G21 G90\nG0 Z5\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n";

    fn stock() -> serde_json::Value {
        serde_json::json!({"size_x": 100.0, "size_y": 100.0, "thickness": 6.0, "material": "wood",
                           "origin": [0.0, 0.0]})
    }

    #[test]
    fn version_names_the_abi_and_the_checker() {
        let v = value(&version("{}").expect("version"));
        assert_eq!(v["abi"], ABI_VERSION);
        assert_eq!(v["verify"], gcodile_verify::VERSION);
    }

    #[test]
    fn parse_summarizes_the_program() {
        let req = request(&[
            ("text", SLOT.into()),
            ("strict", false.into()),
            ("dialect_toml", GRBL.into()),
        ]);
        let v = value(&parse(&req).expect("parsed"));
        assert_eq!(v["segment_count"], 5);
        assert_eq!(v["rapid_count"], 3);
        assert_eq!(v["bounds"]["min"], serde_json::json!([0.0, 0.0, -1.0]));
        assert_eq!(v["bounds"]["max"], serde_json::json!([20.0, 10.0, 5.0]));
        assert_eq!(v["lengths"].as_array().map(Vec::len), Some(6));
    }

    #[test]
    fn check_heightmap_and_engagement_answer() {
        let flat = tool("flat-4mm-2f");
        let req = request(&[
            ("text", SLOT.into()),
            ("strict", false.into()),
            ("dialect_toml", GRBL.into()),
            ("machine", machine()),
            ("stock", stock()),
            ("tool", flat.clone()),
            ("preset", flat["presets"]["wood"].clone()),
        ]);
        let v = value(&check(&req).expect("checked"));
        let codes: Vec<&str> = v["findings"]
            .as_array()
            .expect("findings")
            .iter()
            .filter_map(|f| f["code"].as_str())
            .collect();
        assert!(codes.contains(&"check.info.cut_depth"), "{codes:?}");
        assert!(v["minutes"].as_f64().expect("minutes") > 0.0);

        let v = value(&heightmap(&req).expect("carved"));
        assert!(
            (v["depth"].as_f64().expect("depth") - 1.0).abs() < 1e-9,
            "{v}"
        );
        assert_eq!(v["line"], 4); // the plunge: the slot after it cuts no deeper
        assert!(v["below_zero_cells"].as_u64().expect("cells") > 0);

        let vbit = tool("v-60deg-1f");
        let req = request(&[
            ("text", SLOT.into()),
            ("strict", false.into()),
            ("dialect_toml", GRBL.into()),
            ("stock", stock()),
            ("tool", vbit),
            ("limit", 10.0.into()),
        ]);
        let v = value(&vbit_engagement(&req).expect("swept"));
        assert!(v["depth"].as_f64().expect("depth") > 0.0, "{v}");
    }

    #[test]
    fn post_writes_and_refuses_with_a_message() {
        let flat = tool("flat-4mm-2f");
        let moves = serde_json::json!([
            {"x": 10.0, "y": 10.0, "z": 5.0, "feed": null},
            {"x": 10.0, "y": 10.0, "z": -1.0, "feed": 100.0},
            {"x": 20.0, "y": 10.0, "z": -1.0, "feed": 300.0},
            {"x": 20.0, "y": 10.0, "z": 5.0, "feed": null},
        ]);
        let fields = |rpm: serde_json::Value| {
            request(&[
                ("job_name", "t".into()),
                ("machine", machine()),
                ("stock", stock()),
                ("tool", flat.clone()),
                ("rpm", rpm),
                (
                    "toolpaths",
                    serde_json::json!([{"label": "cut", "moves": moves}]),
                ),
                ("dialect_toml", GRBL.into()),
            ])
        };
        let text: String =
            serde_json::from_str(&post(&fields(18000.into())).expect("posted")).expect("a string");
        assert!(text.starts_with("(Job: t)\n"), "{text}");
        assert!(text.contains("G1 X20 F300\n"), "{text}");
        assert!(post(&fields("fast".into())).is_err());
    }

    #[test]
    fn simplify_and_medial_paths_answer() {
        let moves = serde_json::json!([
            [0.0, 0.0, 5.0, null],
            [0.0, 0.0, -1.0, 300.0],
            [1.0, 0.0, -1.0, 300.0],
            [2.0, 0.0, -1.0, 300.0],
            [2.0, 0.0, 5.0, null],
        ]);
        let req = request(&[("moves", moves), ("tan", 1.0.into()), ("tol", 1e-4.into())]);
        assert_eq!(
            value(&simplify(&req).expect("simplified")),
            serde_json::json!([0, 1, 3, 4])
        );
        let bad = request(&[
            ("moves", serde_json::json!([])),
            ("tan", 0.0.into()),
            ("tol", 1e-4.into()),
        ]);
        assert!(
            simplify(&bad)
                .expect_err("tan 0")
                .contains("tan must be finite")
        );

        let region = serde_json::json!({"polygons": [{"outer": {"points":
            [[10.0, 0.0], [10.0, 6.0], [0.0, 6.0], [0.0, 0.0]]}, "holes": []}]});
        let req = request(&[("region", region), ("xy_error", 1e-4.into())]);
        let v = value(&medial_paths(&req).expect("walked"));
        assert_eq!(v.as_array().map(Vec::len), Some(5), "{v}");
    }

    #[test]
    fn a_bad_request_is_a_message() {
        assert!(
            check("{")
                .expect_err("bad JSON")
                .starts_with("invalid request")
        );
        assert!(load_machine(r#"{"id": "x", "toml": "["}"#).is_err());
    }
}
