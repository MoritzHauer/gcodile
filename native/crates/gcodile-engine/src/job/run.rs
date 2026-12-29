//! The four job methods and the v3 answer they share (`gcodile/engine/job.py`).
//!
//! `job.package` follows protocol-v3.md "Output on refusal, cancel and crash": it clears the job's files, builds into
//! a hidden staging folder inside `out_dir` (`.gcodile-stage-<name>-*`), and only on success moves the files in,
//! removes the job's files the run no longer makes, and writes the setup sheet and its result (`<name>.result.json`)
//! last. A refusal leaves its result and the failure previews; a cancel or a crash leaves nothing of that job.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use gcodile_model::{Finding, Severity, ToolType};
use gcodile_plan::{Engines, MilledSummary, SetupFile, SetupSheet, checker_names, setup_sheet};
use gcodile_protocol::{
    Artefact, BadRequest, Context, MethodError, Params, ResultBuilder, ResultFinding, input_digest,
};
use serde_json::{Value, json};

use super::build::{Built, Stop, build};
use super::doc::{JobDoc, Problem, clean_name, read};
use super::tojob::{Made, ZERO, to_job};
use crate::data::{Data, DataError};

pub const STAGE: &str = ".gcodile-stage-";
const RESULT: &str = "result.json";
/// Seconds: another job's staging folder this old is left over from a crash.
const STALE: u64 = 3600;
const ENGINE: &str = env!("CARGO_PKG_VERSION");

/// A read document, its spec (`None` when refused) and the refusals.
pub struct Prepared {
    pub doc: JobDoc,
    pub made: Option<Made>,
    pub problems: Vec<Problem>,
}

fn order_key(p: &Problem) -> (u8, usize) {
    p.op.map_or((0, 0), |o| (1, o))
}

/// `_prepare`: read the document and make its job.
///
/// # Errors
/// [`BadRequest`] when the params are no job document.
pub fn prepare(params: &Params, data: &Data) -> Result<Prepared, BadRequest> {
    let value: Value =
        serde_json::from_str(&params.text()).map_err(|e| BadRequest::new(e.to_string()))?;
    let mut doc = read(&value)?;
    doc.digest = input_digest(params);
    let mut problems = doc.problems.clone();
    let mut made = None;
    if !doc.ops.is_empty() || problems.is_empty() {
        match to_job(&doc, data) {
            Err(e) => problems.push(Problem::new(e.to_string(), "", "job.input", None)),
            Ok(Err(found)) => {
                problems.extend(found.into_iter().map(|mut p| {
                    p.op = p.op.map(|k| doc.index[k]);
                    p
                }));
            }
            Ok(Ok(m)) => made = Some(m),
        }
    }
    if let (Some(m), Some(want), 3) = (
        &made,
        doc.dialect.as_deref().filter(|d| !d.is_empty()),
        doc.version,
    ) && let Ok(mill) = m.loaded.library.machine.as_mill()
        && want != mill.dialect
    {
        problems.push(Problem::new(
            format!(
                "The machine '{}' writes the '{}' dialect, not '{want}'.",
                m.loaded.library.machine.id, mill.dialect
            ),
            "",
            "job.dialect",
            None,
        ));
    }
    problems.sort_by_key(order_key);
    if !problems.is_empty() {
        made = None;
    }
    Ok(Prepared {
        doc,
        made,
        problems,
    })
}

// ---------------------------------------------------------------- the answer

/// `Result` of `package.py`: what a run came to, in the v2 shape the answer derives its fields from.
#[derive(Default)]
struct Res {
    ok: bool,
    errors: Vec<Problem>,
    warnings: Vec<Problem>,
    minutes: Option<f64>,
    files: Vec<(String, String)>,
    router: Option<Vec<Value>>,
    checker: String,
    backends: Option<Value>,
    infos: Vec<ResultFinding>,
}

/// `_where`: shape_id, op and label of a problem.
fn place(p: &Problem, doc: &JobDoc) -> (Option<String>, Option<usize>, Option<String>) {
    let mut op = p.op;
    if op.is_none() && !p.label.is_empty() {
        op = doc.req_ops.iter().position(|o| {
            o.label.as_deref() == Some(p.label.as_str())
                || o.id.as_deref() == Some(p.label.as_str())
        });
    }
    let shape = op
        .and_then(|i| doc.req_ops.get(i))
        .and_then(|o| o.id.clone())
        .filter(|s| !s.is_empty());
    (shape, op, (!p.label.is_empty()).then(|| p.label.clone()))
}

fn answer(doc: &JobDoc, res: &Res, artefacts: &[Artefact]) -> String {
    let mut findings: Vec<ResultFinding> = Vec::new();
    for (list, level, default) in [
        (&res.errors, "error", "job.input"),
        (&res.warnings, "warning", "build.toolpath"),
    ] {
        for p in list {
            let code = if p.code.is_empty() { default } else { &p.code };
            let (shape, op, label) = place(p, doc);
            findings.push(ResultFinding::new(level, code, p.v3_text()).at(shape, op, label));
        }
    }
    findings.extend(res.infos.iter().cloned());
    let plain = |l: &[Problem]| -> Vec<Value> {
        l.iter()
            .map(|p| json!({"text": p.text, "label": p.label}))
            .collect()
    };
    let files: serde_json::Map<String, Value> = res
        .files
        .iter()
        .map(|(k, v)| (k.clone(), json!(v)))
        .collect();
    let mut b = ResultBuilder::new(res.ok, &findings)
        .artefacts(artefacts)
        .minutes(res.minutes.map(|m| gcodile_model::round_to(m, 1)))
        .zero_point(Some(ZERO))
        .input_digest(&doc.digest)
        .engine(ENGINE)
        .extra("errors", &plain(&res.errors))
        .extra("warnings", &plain(&res.warnings))
        .extra("files", &files)
        .extra("router", &res.router.clone().unwrap_or_default())
        .extra("checker", &res.checker);
    if let Some(back) = &res.backends {
        b = b.extra("backends", back);
    }
    b.build()
}

fn refused_answer(doc: &JobDoc, problems: Vec<Problem>, artefacts: &[Artefact]) -> String {
    answer(
        doc,
        &Res {
            errors: problems,
            ..Res::default()
        },
        artefacts,
    )
}

/// `package._labelled`: a finding as a Problem, with the V-carving it names (its text starts with `<label>: `).
fn labelled(text: &str, labels: &[String], code: &str) -> Problem {
    let mut sorted: Vec<&String> = labels.iter().collect();
    sorted.sort_by_key(|l| std::cmp::Reverse(l.len()));
    for l in sorted {
        if let Some(rest) = text.strip_prefix(&format!("{l}: ")) {
            return Problem::new(rest, l, code, None);
        }
    }
    Problem::new(text, "", code, None)
}

fn held_by_tabs(doc: &JobDoc, built: &Built) -> String {
    let tools: Vec<&gcodile_model::Tool> = built.outputs.iter().map(|o| &o.tool).collect();
    let later: Vec<&str> = tools
        .iter()
        .skip(1)
        .filter(|t| t.tool_type == ToolType::Vbit)
        .map(|t| t.id.as_str())
        .collect();
    let cut = doc.ops.iter().any(|o| o.kind == "cut_out");
    if !(cut && !later.is_empty() && tools.first().is_some_and(|t| t.tool_type != ToolType::Vbit)) {
        return String::new();
    }
    let bits = later.join(", ");
    if doc.tabs {
        format!(
            "The cut-outs are cut in file 1, before the V-bit ({bits}): while the V-bit carves, the part is held \
             only by its holding tabs. Check that it sits firm after file 1, and do not knock it while you change the cutter."
        )
    } else {
        format!(
            "The cut-outs are cut in file 1, before the V-bit ({bits}), and holding tabs are off: the part is loose \
             while the V-bit carves. Hold it down (double-sided tape under the part) before you run the V-bit's file, \
             or switch holding tabs on."
        )
    }
}

fn path_in(base: &str, name: &str) -> String {
    if base.is_empty() {
        String::new()
    } else {
        PathBuf::from(base)
            .join(name)
            .to_string_lossy()
            .into_owned()
    }
}

/// `package.make` after the build: the findings sorted into errors and warnings, the router list, the files; the
/// setup sheet is written into `dir` when the files passed. `base` is the folder the answer names the files in.
fn finish(
    doc: &JobDoc,
    made: &Made,
    built: &Built,
    dir: &Path,
    base: &str,
) -> Result<Res, MethodError> {
    let mut res = Res {
        ok: true,
        minutes: Some(built.minutes),
        ..Res::default()
    };
    res.checker = checker_names(
        &built
            .outputs
            .iter()
            .map(|o| o.checker.as_str())
            .collect::<Vec<_>>(),
    );
    let carved = &made.carved;
    let has_vcarve = !carved.is_empty();
    if has_vcarve {
        res.backends = Some(json!({"geometry": "gcodile-geom", "voronoi": "boostvoronoi"}));
    }
    for o in &built.outputs {
        for f in &o.findings {
            let code = if f.code.is_empty() {
                "build.toolpath"
            } else {
                &f.code
            };
            match f.level {
                Severity::Error => res.errors.push(labelled(&f.text, carved, code)),
                Severity::Warning => res.warnings.push(labelled(&f.text, carved, code)),
                Severity::Info => res
                    .infos
                    .push(ResultFinding::new("info", code, f.text.clone())),
            }
        }
    }
    if doc.version >= 2 {
        let held = held_by_tabs(doc, built);
        if !held.is_empty() {
            res.warnings
                .push(Problem::new(held, "", "build.hold.tabs", None));
        }
    }
    res.ok = res.errors.is_empty();
    if doc.version >= 2 {
        res.router = Some(
            built
                .outputs
                .iter()
                .map(|o| {
                    json!({"nc": path_in(base, &o.nc()), "cutter": o.tool.id,
                           "minutes": gcodile_model::round_to(o.minutes, 1), "preview": path_in(base, &o.preview())})
                })
                .collect(),
        );
    }
    let name = &doc.name;
    if res.ok {
        ctx_less_setup(doc, made, built, dir)?;
        if let Some(first) = built.outputs.first() {
            res.files
                .push(("nc".to_owned(), path_in(base, &first.nc())));
        }
        res.files
            .push(("setup".to_owned(), path_in(base, "SETUP.md")));
    } else {
        // nothing that failed a check is left to run by mistake; this run's pictures show what went wrong
        for o in &built.outputs {
            let _ = fs::remove_file(dir.join(o.nc()));
        }
        let _ = fs::remove_file(dir.join(format!("{name}.svg")));
        if let Some(r) = res.router.as_mut() {
            for e in r.iter_mut() {
                e["nc"] = json!("");
            }
        }
    }
    if dir.join(format!("{name}_milled.png")).exists() {
        res.files.push((
            "milled".to_owned(),
            path_in(base, &format!("{name}_milled.png")),
        ));
    }
    if dir.join(format!("{name}.png")).exists() {
        res.files
            .push(("preview".to_owned(), path_in(base, &format!("{name}.png"))));
    }
    Ok(res)
}

/// The setup sheet (gcodile-plan's), written into `dir`.
fn ctx_less_setup(doc: &JobDoc, made: &Made, built: &Built, dir: &Path) -> Result<(), MethodError> {
    let spec = &made.spec;
    let name = &doc.name;
    let sheet = SetupSheet {
        name: name.clone(),
        machine: made.loaded.library.machine.clone(),
        stock: spec.stock.clone(),
        air_frame: spec.air_frame,
        arcs: spec.arcs,
        notes: built.notes.clone(),
        engines: (!made.carved.is_empty()).then(|| Engines {
            geometry: "gcodile-geom".to_owned(),
            voronoi: "boostvoronoi".to_owned(),
        }),
        files: built
            .outputs
            .iter()
            .map(|o| SetupFile {
                nc: o.nc(),
                tool: o.tool.clone(),
                rpm: o.rpm,
                minutes: o.minutes,
                preview: o.preview(),
                findings: o.findings.clone(),
                checker: o.checker.clone(),
            })
            .collect(),
        milled: built.milled.then(|| MilledSummary {
            figure: format!("{name}_milled.png"),
            findings: Vec::<Finding>::new(),
            features: Vec::new(),
        }),
    };
    let text = setup_sheet(&sheet).map_err(|e| MethodError::Fault(e.to_string()))?;
    fs::write(dir.join("SETUP.md"), text)
        .map_err(|e| MethodError::Fault(format!("cannot write SETUP.md: {e}")))
}

/// The files of the run with their roles (`_artefacts`); `folder` is where they are now.
fn artefacts(
    res: &Res,
    built: Option<&Built>,
    name: &str,
    folder: Option<&Path>,
    written: bool,
) -> Vec<Artefact> {
    let there = |f: &str| folder.is_some_and(|d| d.join(f).is_file());
    let mut arts = Vec::new();
    if let (Some(b), true) = (built, res.ok) {
        for (n, o) in b.outputs.iter().enumerate() {
            let mut a = Artefact::new("router", o.nc());
            a.cutter = Some(o.tool.id.clone());
            a.order = Some(n + 1);
            a.minutes = Some(gcodile_model::round_to(o.minutes, 1));
            arts.push(a);
        }
    }
    if let Some(b) = built {
        for (n, o) in b.outputs.iter().enumerate() {
            if there(&o.preview()) {
                let mut a = Artefact::new("preview", o.preview());
                a.cutter = Some(o.tool.id.clone());
                a.order = Some(n + 1);
                arts.push(a);
            }
        }
    }
    if there(&format!("{name}_milled.png")) {
        arts.push(Artefact::new("milled", format!("{name}_milled.png")));
    }
    if res.ok && there(&format!("{name}.svg")) {
        arts.push(Artefact::new("parts", format!("{name}.svg")));
    }
    if res.ok && there("SETUP.md") {
        arts.push(Artefact::new("setup", "SETUP.md"));
    }
    if written {
        arts.push(Artefact::new("result", format!("{name}.{RESULT}")));
    }
    arts
}

// ---------------------------------------------------------------- the methods

fn stop(s: Stop, made: &Made) -> Result<Res, MethodError> {
    match s {
        Stop::Cancelled => Err(MethodError::Cancelled),
        Stop::Fault(m) => Err(MethodError::Fault(m)),
        Stop::Refused(text) => Ok(Res {
            errors: vec![labelled(&text, &made.carved, "build.toolpath")],
            ..Res::default()
        }),
    }
}

fn to_text(a: String) -> Result<String, MethodError> {
    Ok(a)
}

/// `job.validate`: the findings of reading the job, no files, no minutes.
///
/// # Errors
/// A bad request for a document this engine does not read.
pub fn validate(params: &Params, ctx: &Context, data: &Data) -> Result<String, MethodError> {
    ctx.tell("Reading the drawing", None);
    let p = prepare(params, data)?;
    ctx.cancel.check()?;
    let res = Res {
        ok: p.made.is_some(),
        errors: p.problems,
        ..Res::default()
    };
    to_text(answer(&p.doc, &res, &[]))
}

fn unique_dir(base: &Path, prefix: &str) -> std::io::Result<PathBuf> {
    use std::hash::{BuildHasher, Hasher};
    const CHARS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    for attempt in 0..100u64 {
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u64(attempt);
        h.write_u32(std::process::id());
        let mut x = h.finish();
        let suffix: String = (0..8)
            .map(|_| {
                let c = CHARS[(x % CHARS.len() as u64) as usize] as char;
                x /= 37;
                x ^= x.rotate_left(13) | 1;
                c
            })
            .collect();
        let dir = base.join(format!("{prefix}{suffix}"));
        match fs::create_dir(&dir) {
            Ok(()) => return Ok(dir),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
    }
    Err(std::io::Error::other("no free folder name"))
}

/// `job.plan`: the job's files in order, with cutters and minutes, and the findings of building it; writes no file
/// into `out_dir` (it builds in a private temporary folder and discards it).
///
/// # Errors
/// A bad request, a cancel, a fault.
pub fn plan(params: &Params, ctx: &Context, data: &Data) -> Result<String, MethodError> {
    ctx.tell("Reading the drawing", None);
    ctx.cancel.check()?;
    let p = prepare(params, data)?;
    let Some(made) = &p.made else {
        return to_text(refused_answer(&p.doc, p.problems, &[]));
    };
    let tmp = TempDir(
        unique_dir(&std::env::temp_dir(), "gcodile-plan-")
            .map_err(|e| MethodError::Fault(format!("no temporary folder: {e}")))?,
    );
    let tmp = tmp.0.as_path();
    (|| match build(made, &made.loaded.dialect, tmp, ctx) {
        Ok(built) => {
            let res = finish(&p.doc, made, &built, tmp, "")?;
            let arts = artefacts(&res, Some(&built), &p.doc.name, Some(tmp), false);
            Ok(answer(
                &p.doc,
                &Res {
                    files: Vec::new(),
                    ..res
                },
                &arts,
            ))
        }
        Err(s) => {
            let res = stop(s, made)?;
            Ok(answer(&p.doc, &res, &[]))
        }
    })()
}

/// What `package.clear` matches for job `name`: the files, and `<name>_<n>_<cutter>.nc|png`.
fn is_own_file(file: &str, name: &str) -> bool {
    let fixed = [
        format!("{name}.nc"),
        format!("{name}.png"),
        format!("{name}.svg"),
        format!("{name}_milled.png"),
        format!("{name}_milled.jpg"),
        "SETUP.md".to_owned(),
    ];
    if fixed.iter().any(|f| f == file) {
        return true;
    }
    let Some(rest) = file.strip_prefix(&format!("{name}_")) else {
        return false;
    };
    let Some(stem) = rest
        .strip_suffix(".nc")
        .or_else(|| rest.strip_suffix(".png"))
    else {
        return false;
    };
    let Some((n, cutter)) = stem.split_once('_') else {
        return false;
    };
    !n.is_empty()
        && n.bytes().all(|b| b.is_ascii_digit())
        && !cutter.is_empty()
        && cutter
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

/// `package.clear`: the files this tool writes for `name` in `out` (except `keep`).
fn clear_files(out: &Path, name: &str, keep: &[String]) {
    let Ok(rd) = fs::read_dir(out) else { return };
    for e in rd.flatten() {
        let f = e.file_name().to_string_lossy().into_owned();
        if is_own_file(&f, name) && !keep.contains(&f) && e.path().is_file() {
            let _ = fs::remove_file(e.path());
        }
    }
}

fn is_own_stage(dir: &str, name: &str) -> bool {
    let Some(rest) = dir.strip_prefix(&format!("{STAGE}{name}-")) else {
        return false;
    };
    rest.len() == 8
        && rest
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// Remove exactly the files of job `name` in `out`: what `package.clear` matches, its result, its staging folders.
pub fn clear_job(out: &Path, name: &str) {
    if !out.is_dir() {
        return;
    }
    clear_files(out, name, &[]);
    let _ = fs::remove_file(out.join(format!("{name}.{RESULT}")));
    if let Ok(rd) = fs::read_dir(out) {
        for e in rd.flatten() {
            let f = e.file_name().to_string_lossy().into_owned();
            if f.starts_with(STAGE) && is_own_stage(&f, name) && e.path().is_dir() {
                let _ = fs::remove_dir_all(e.path());
            }
        }
    }
}

/// Staging folders left by a crash: this job's always, another job's once it is older than an hour.
fn remove_stale_stages(out: &Path, name: &str) {
    let Ok(rd) = fs::read_dir(out) else { return };
    for e in rd.flatten() {
        let f = e.file_name().to_string_lossy().into_owned();
        if !f.starts_with(STAGE) || !e.path().is_dir() {
            continue;
        }
        let old = e
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| SystemTime::now().duration_since(t).ok())
            .is_some_and(|d| d > Duration::from_secs(STALE));
        if old || is_own_stage(&f, name) {
            let _ = fs::remove_dir_all(e.path());
        }
    }
}

/// Move the staged files into `out`: everything but the setup sheet first, then remove the job's files this run did
/// not make, then the setup sheet.
fn publish(stage: &Path, out: &Path, name: &str) -> Result<(), MethodError> {
    let mut made: Vec<String> = fs::read_dir(stage)
        .map_err(|e| MethodError::Fault(format!("cannot read the staging folder: {e}")))?
        .flatten()
        .filter(|e| e.path().is_file())
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    made.sort();
    let mv = |f: &str| {
        fs::rename(stage.join(f), out.join(f))
            .map_err(|e| MethodError::Fault(format!("cannot move {f}: {e}")))
    };
    for f in made.iter().filter(|f| *f != "SETUP.md") {
        mv(f)?;
    }
    clear_files(out, name, &made);
    if made.iter().any(|f| f == "SETUP.md") {
        mv("SETUP.md")?;
    }
    Ok(())
}

/// The result file, as Python writes it: indent 1, ASCII, a newline at the end.
fn write_result(out: &Path, name: &str, answer: &str) -> Result<(), MethodError> {
    let value: Value =
        serde_json::from_str(answer).map_err(|e| MethodError::Fault(e.to_string()))?;
    let mut buf = Vec::new();
    let fmt = serde_json::ser::PrettyFormatter::with_indent(b" ");
    let mut ser = serde_json::Serializer::with_formatter(&mut buf, fmt);
    serde::Serialize::serialize(&value, &mut ser).map_err(|e| MethodError::Fault(e.to_string()))?;
    let text = gcodile_protocol::ascii_json(&String::from_utf8_lossy(&buf));
    let path = out.join(format!("{name}.{RESULT}"));
    let tmp = out.join(format!("{name}.{RESULT}.tmp"));
    fs::write(&tmp, format!("{text}\n"))
        .map_err(|e| MethodError::Fault(format!("cannot write the result: {e}")))?;
    fs::rename(&tmp, &path).map_err(|e| MethodError::Fault(format!("cannot write the result: {e}")))
}

/// Removes a job's staging folder when dropped, and, while armed, every file of the job in `out` too: a cancel, an
/// error or a panic that unwinds through `package` leaves nothing of the job to be run by mistake.
struct Cleanup<'a> {
    stage: &'a Path,
    out: &'a Path,
    name: &'a str,
    armed: bool,
}

impl Drop for Cleanup<'_> {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(self.stage);
        if self.armed {
            clear_job(self.out, self.name);
        }
    }
}

/// Removes a temporary folder when dropped, a panic included.
struct TempDir(PathBuf);

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// `job.package`: build the job and write its files into `ctx.out_dir`, through a staging folder.
///
/// # Errors
/// A bad request (no `out_dir`, no job document), a cancel, a fault.
pub fn package(params: &Params, ctx: &Context, data: &Data) -> Result<String, MethodError> {
    let Some(out_dir) = ctx.out_dir.as_deref() else {
        return Err(
            BadRequest::new("job.package writes files: it needs an out_dir (--out)").into(),
        );
    };
    let out = Path::new(out_dir);
    // a cancel during the reading is told after the job's old files are cleared: nothing of the job may stay
    ctx.tell("Reading the drawing", None);
    let p = prepare(params, data)?;
    let name = p.doc.name.clone();
    fs::create_dir_all(out)
        .map_err(|e| MethodError::Fault(format!("cannot create {out_dir}: {e}")))?;
    remove_stale_stages(out, &name);
    clear_job(out, &name);
    // a cancel during the reading wins over a refusal: no result file for a cancelled request
    ctx.cancel.check()?;
    let Some(made) = &p.made else {
        let a = refused_answer(
            &p.doc,
            p.problems,
            &artefacts(&Res::default(), None, &name, None, true),
        );
        write_result(out, &name, &a)?;
        return Ok(a);
    };
    let stage = unique_dir(out, &format!("{STAGE}{name}-"))
        .map_err(|e| MethodError::Fault(format!("no staging folder: {e}")))?;
    let mut cleanup = Cleanup {
        stage: &stage,
        out,
        name: &name,
        armed: true,
    };
    let attempt = (|| -> Result<(Res, Option<Built>), MethodError> {
        match build(made, &made.loaded.dialect, &stage, ctx) {
            Ok(built) => {
                let res = finish(&p.doc, made, &built, &stage, out_dir)?;
                ctx.cancel.check()?;
                publish(&stage, out, &name)?;
                Ok((res, Some(built)))
            }
            Err(s) => {
                // a refusal of the writer or an operation leaves no file of the job
                let res = stop(s, made)?;
                Ok((res, None))
            }
        }
    })();
    match attempt {
        // a cancel or an error: `cleanup` clears the job when it is dropped
        Err(e) => Err(e),
        Ok((res, built)) => {
            cleanup.armed = false;
            drop(cleanup);
            let arts = artefacts(&res, built.as_ref(), &name, Some(out), true);
            let a = answer(&p.doc, &res, &arts);
            write_result(out, &name, &a)?;
            Ok(a)
        }
    }
}

/// `job.clear`: remove the job's files from `ctx.out_dir`. `params` is the job document, or just `{"name": ...}`.
///
/// # Errors
/// A bad request for no `out_dir` or a `name` that is not text.
pub fn clear(params: &Params, ctx: &Context) -> Result<String, MethodError> {
    let Some(out_dir) = ctx.out_dir.as_deref() else {
        return Err(BadRequest::new("job.clear needs an out_dir (--out)").into());
    };
    let value: Value =
        serde_json::from_str(&params.text()).map_err(|e| BadRequest::new(e.to_string()))?;
    let name = match value.get("name") {
        None => "router",
        Some(Value::String(s)) => s,
        Some(_) => {
            return Err(
                BadRequest::new("job.clear takes the job document or {\"name\": ...}").into(),
            );
        }
    };
    let name = clean_name(name);
    let out = Path::new(out_dir);
    let list = |d: &Path| -> Vec<String> {
        fs::read_dir(d)
            .map(|rd| {
                rd.flatten()
                    .map(|e| e.file_name().to_string_lossy().into_owned())
                    .collect()
            })
            .unwrap_or_default()
    };
    let before = list(out);
    clear_job(out, &name);
    let after = list(out);
    let mut removed: Vec<String> = before.into_iter().filter(|f| !after.contains(f)).collect();
    removed.sort();
    Ok(ResultBuilder::new(true, &[])
        .zero_point(None)
        .input_digest(&input_digest(params))
        .engine(ENGINE)
        .extra("removed", &removed)
        .build())
}

#[allow(dead_code)]
fn data_error(e: &DataError) -> String {
    e.to_string()
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use gcodile_protocol::{CancelFlag, parse_strict};

    use super::*;

    #[test]
    fn a_jobs_own_files_are_exactly_what_package_clear_matches() {
        for f in [
            "t.nc",
            "t.png",
            "t.svg",
            "t_milled.png",
            "t_milled.jpg",
            "SETUP.md",
            "t_1_flat-4mm-2f.nc",
            "t_12_v-60deg-1f.png",
        ] {
            assert!(is_own_file(f, "t"), "{f}");
        }
        for f in [
            "x.nc",
            "t-2.nc",
            "t_a_x.nc",
            "t_1_.nc",
            "t_1_a_b.nc",
            "t.result.json",
            "t.txt",
            "t_1_x.svg",
        ] {
            assert!(!is_own_file(f, "t"), "{f}");
        }
    }

    #[test]
    fn a_stage_folder_is_the_jobs_own_by_its_exact_name() {
        assert!(is_own_stage(".gcodile-stage-t-abcd1234", "t"));
        assert!(!is_own_stage(".gcodile-stage-t-2-abcd1234", "t"));
        assert!(!is_own_stage(".gcodile-stage-t-abcd123", "t"));
    }

    fn sign() -> Params {
        let rect =
            |a: f64, b: f64, c: f64, d: f64| serde_json::json!([[a, b], [c, b], [c, d], [a, d]]);
        let job = serde_json::json!({"format": "gcodile-job", "version": 1, "units": "mm", "name": "sign",
            "stock": {"width": 70, "height": 50, "thickness": 6}, "cutter": "flat-4mm-2f", "machine": "shapeoko-3-xxl",
            "operations": [{"kind": "cut_out", "id": "o", "label": "O", "open": false, "outer": rect(8.0, 8.0, 62.0, 42.0), "holes": []}]});
        parse_strict(&job.to_string()).expect("json")
    }

    fn names(dir: &Path) -> Vec<String> {
        let mut v: Vec<String> = fs::read_dir(dir)
            .expect("dir")
            .flatten()
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .collect();
        v.sort();
        v
    }

    /// A cancel at any step of the build leaves nothing of the job, not a router file, not a sheet, not a stage.
    #[test]
    fn a_cancel_at_every_step_leaves_nothing_of_the_job() {
        let data = Data::locate(None).expect("the repository's data folder");
        let steps = [
            "Reading the drawing",
            "Planning the cutter's path: O",
            "Writing file 1 of 1",
            "Simulating the board",
            "Checking file 1 of 1",
            "Rendering the milled board",
        ];
        for stop_at in steps {
            let out = std::env::temp_dir().join(format!(
                "gcodile-cancel-{}-{}",
                std::process::id(),
                stop_at.len()
            ));
            fs::create_dir_all(&out).expect("out");
            fs::write(out.join("sign.nc"), "stale").expect("an earlier run's file");
            fs::write(out.join("keep.txt"), "mine").expect("another file");
            let flag = CancelFlag::new();
            let mut ctx = Context::silent();
            ctx.out_dir = Some(out.to_string_lossy().into_owned());
            ctx.cancel = flag.clone();
            ctx.progress = Arc::new(move |step, _, _| {
                if step == stop_at {
                    flag.cancel();
                }
            });
            let got = package(&sign(), &ctx, &data);
            assert_eq!(got, Err(MethodError::Cancelled), "{stop_at}");
            assert_eq!(names(&out), ["keep.txt"], "{stop_at}");
            let _ = fs::remove_dir_all(&out);
        }
    }

    fn scratch_out(tag: &str) -> PathBuf {
        let out = std::env::temp_dir().join(format!("gcodile-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&out);
        fs::create_dir_all(&out).expect("out");
        fs::write(out.join("sign.nc"), "stale").expect("an earlier run's file");
        fs::write(out.join("keep.txt"), "mine").expect("another file");
        out
    }

    /// A cancel while a job that would be refused is read: the answer is the cancel, and no result file is written.
    #[test]
    fn a_cancel_during_the_reading_wins_over_a_refusal() {
        let data = Data::locate(None).expect("the repository's data folder");
        let out = scratch_out("cancel-refused");
        let mut refused = serde_json::from_str::<Value>(&sign().text()).expect("json");
        refused["operations"][0]["outer"] = serde_json::json!([[1, 8], [62, 8], [62, 42], [1, 42]]);
        let refused = parse_strict(&refused.to_string()).expect("json");
        let flag = CancelFlag::new();
        let mut ctx = Context::silent();
        ctx.out_dir = Some(out.to_string_lossy().into_owned());
        ctx.cancel = flag.clone();
        ctx.progress = Arc::new(move |step, _, _| {
            if step == "Reading the drawing" {
                flag.cancel();
            }
        });
        assert_eq!(package(&refused, &ctx, &data), Err(MethodError::Cancelled));
        assert_eq!(names(&out), ["keep.txt"]);
        let _ = fs::remove_dir_all(&out);
    }

    /// A panic at any step of the build (the registry turns it into a fault) leaves nothing of the job either.
    #[test]
    fn a_panic_at_every_step_leaves_nothing_of_the_job() {
        let data = Data::locate(None).expect("the repository's data folder");
        for stop_at in [
            "Planning the cutter's path: O",
            "Writing file 1 of 1",
            "Checking file 1 of 1",
            "Rendering the milled board",
        ] {
            let out = scratch_out(&format!("panic-{}", stop_at.len()));
            let mut ctx = Context::silent();
            ctx.out_dir = Some(out.to_string_lossy().into_owned());
            ctx.progress = Arc::new(move |step, _, _| {
                assert!(step != stop_at, "a deliberate panic at {stop_at}");
            });
            let got = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                package(&sign(), &ctx, &data)
            }));
            assert!(got.is_err(), "{stop_at}");
            assert_eq!(names(&out), ["keep.txt"], "{stop_at}");
            let _ = fs::remove_dir_all(&out);
        }
    }
}
