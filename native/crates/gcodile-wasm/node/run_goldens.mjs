// Golden cases of tests/golden/ run in Node through the headless gcodile-wasm build (ADR 0014, roadmap phase 4
// step 4; the "WebAssembly smoke" oracle of target/geometry-and-tolerances.md). No npm packages: node:fs, node:zlib
// and node:crypto only. The module is instantiated with an empty import object, so it must import nothing.
//
//   node native/crates/gcodile-wasm/node/run_goldens.mjs <gcodile_wasm.wasm> [--all]
//
// The comparison rules are those of tests/test_goldens.py and tests/test_native.py (ADR 0015, ADR 0016):
// - post: the recorded toolpaths written (arcs off) to the byte of expected*.nc.gz;
// - parse: the summary of parsed.json (counts, modal codes, line lengths and their SHA-256, problems, notes exactly;
//   bounds and spindle speeds within 1e-6);
// - check: findings with level, code and text exactly and `value` within 1e-6, run time within 1e-6;
// - heightmap (flat and ball end mills) and the V-bit engagement (sweep): the deepest cut per pass within 1e-6, its
//   line where check.cut.too_deep names it, the height map summary (shape exactly, heights within 1e-6);
// - medial_paths: on every shape of medial.json the line and junction counts exactly, the point count within
//   max(2, 1 %), min and max rho within 1e-6, the Hausdorff distance (x, y, rho) to the recorded Python lines within
//   max(1e-4, xy_error), and the refusals' messages;
// - simplify: the recorded toolpaths of star-clear (and with --all both B2 V-carves) simplified again at three
//   tolerances, held to tests/test_native.py:_assert_tie_shift_only: every rapid, both ends and the set of feeds
//   stay, the kept count is within max(2, ref // 100) of the Python reference's (simplify_counts.json, written by
//   record_simplify_counts.py with GCODILE_NATIVE=0), and each left-out move shares its run's feed and lies within the
//   tolerance of its chord in (x / tan, y / tan, z).
//
// The default set covers every kernel in well under a minute: checker-adversarial, heart-profile, pocket-and-trace,
// star-clear and medial-and-geos-edge. --all adds the large cases: sign-vengrave, the two B2 V-carves and the
// precision-5 inlay pair.

import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname, join, resolve } from "node:path";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..", "..", "..");
const GOLDEN = join(ROOT, "tests", "golden");
const DATA = join(ROOT, "gcodile", "data");

const GEOM_TOL = 1e-6;
const SIMPLIFY = 0.0001; // gcodile/vcarve.py SIMPLIFY
const ENGAGE_TOL = 0.02; // gcodile/check.py ENGAGE_TOL
const TAN_30 = 0.5773502691896257;
const SIMPLIFY_TOLS = [SIMPLIFY, 0.001, 0.01]; // record_simplify_counts.py TOLS

const DEFAULT_CASES = ["checker-adversarial", "heart-profile", "pocket-and-trace", "star-clear", "medial-and-geos-edge"];
const LARGE_CASES = ["sign-vengrave", "b2-vcarve-plain", "b2-vcarve-clear", "notch-inlay-nc"];

// ---------------------------------------------------------------- the module

class Harness {
  constructor(instance) {
    this.x = instance.exports;
    this.enc = new TextEncoder();
    this.dec = new TextDecoder("utf-8", { fatal: true });
  }

  call(kernel, request) {
    const fn = this.x[`gcodile_wasm_${kernel}`];
    if (typeof fn !== "function") throw new Error(`no export gcodile_wasm_${kernel}`);
    const bytes = this.enc.encode(JSON.stringify(request));
    const ptr = this.x.gcodile_wasm_alloc(bytes.length);
    if (ptr === 0) throw new Error(`${kernel}: out of memory for a ${bytes.length} byte request`);
    new Uint8Array(this.x.memory.buffer, ptr, bytes.length).set(bytes);
    let status;
    try {
      status = fn(ptr, bytes.length);
    } finally {
      this.x.gcodile_wasm_free(ptr, bytes.length);
    }
    // the memory may have grown during the call: take a fresh view
    const out = new Uint8Array(this.x.memory.buffer, this.x.gcodile_wasm_output_ptr(), this.x.gcodile_wasm_output_len());
    const text = this.dec.decode(out);
    if (status !== 0) {
      const err = new Error(text);
      err.refused = true;
      throw err;
    }
    return JSON.parse(text);
  }
}

// ---------------------------------------------------------------- files

const readText = (path) => {
  const data = readFileSync(path);
  return (path.endsWith(".gz") ? gunzipSync(data) : data).toString("utf-8");
};
const readJson = (path) => JSON.parse(readText(path));

// ---------------------------------------------------------------- comparisons

class Failure extends Error {}

function expect(cond, what) {
  if (!cond) throw new Failure(what);
}

const close = (a, b, tol = GEOM_TOL) => Math.abs(a - b) <= tol;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function expectClose(got, want, what, tol = GEOM_TOL) {
  expect(typeof got === "number" && close(got, want, tol), `${what}: ${got} != ${want} (tol ${tol})`);
}

function expectAllClose(got, want, what) {
  expect(got.length === want.length, `${what}: length ${got.length} != ${want.length}`);
  got.forEach((g, i) => expectClose(g, want[i], `${what}[${i}]`));
}

function assertFindings(got, want, where) {
  expect(got.length === want.length,
    `${where}: ${got.length} findings != ${want.length}\n got ${JSON.stringify(got.map((f) => f.text))}` +
    `\n want ${JSON.stringify(want.map((f) => f.text))}`);
  got.forEach((g, i) => {
    const w = want[i];
    expect(g.level === w.level, `${where} #${i}: level ${g.level} != ${w.level} (${w.text})`);
    expect(g.code === w.code, `${where} #${i}: code ${g.code} != ${w.code}`);
    expect(g.text === w.text, `${where} #${i}: text ${JSON.stringify(g.text)} != ${JSON.stringify(w.text)}`);
    if (w.value === null) expect(g.value === null, `${where} #${i}: value ${g.value}, recorded none`);
    else expectClose(g.value, w.value, `${where} #${i} value`);
  });
}

function summarizeParsed(p, strict) {
  const lengths = p.lengths;
  return {
    ...p,
    strict,
    line_count: lengths.length,
    max_line_length: lengths.reduce((a, b) => Math.max(a, b), 0),
    lengths_sha256: createHash("sha256").update(lengths.join(","), "ascii").digest("hex"),
  };
}

function assertParsed(got, want, where) {
  for (const key of ["strict", "segment_count", "rapid_count", "cut_count", "seen", "line_count", "max_line_length",
    "lengths_sha256", "problems", "notes"]) {
    expect(same(got[key], want[key]), `${where}: parsed ${key} ${JSON.stringify(got[key])} != ${JSON.stringify(want[key])}`);
  }
  expectAllClose(got.spindle, want.spindle, `${where}: spindle`);
  if ("lengths" in want) expect(same(got.lengths, want.lengths), `${where}: lengths`);
  if (want.bounds === null) expect(got.bounds === null, `${where}: bounds`);
  else {
    expectAllClose(got.bounds.min, want.bounds.min, `${where}: bounds.min`);
    expectAllClose(got.bounds.max, want.bounds.max, `${where}: bounds.max`);
  }
}

// ---------------------------------------------------------------- the checker entry of a file

class Context {
  constructor(wasm) {
    this.wasm = wasm;
    this.dialect = readText(join(DATA, "dialects", "grbl.toml"));
    this.machines = new Map();
    this.tools = new Map();
  }

  machine(id) {
    if (!this.machines.has(id)) {
      const toml = readText(join(DATA, "machines", `${id}.toml`));
      this.machines.set(id, this.wasm.call("load_machine", { id, toml }));
    }
    return structuredClone(this.machines.get(id));
  }

  toolsOf(machine) {
    const lib = machine.mill.tools;
    if (!this.tools.has(lib)) {
      this.tools.set(lib, this.wasm.call("load_tools", { toml: readText(join(DATA, "tools", `${lib}.toml`)) }));
    }
    return this.tools.get(lib);
  }

  parse(text, strict) {
    return summarizeParsed(this.wasm.call("parse", { text, strict, dialect_toml: this.dialect }), strict);
  }

  // scripts/record_goldens.py:evaluate_nc_check, through the wasm kernels
  checkEntry({ text, strict, parsed, machine, stock, tool, presetMaterial, strictInlay = false, before = [], faced = 0,
    rpm = null }) {
    const preset = tool.presets[presetMaterial] ?? null;
    const source = { text, strict, dialect_toml: this.dialect };
    const { findings, minutes } = this.wasm.call("check", {
      ...source, machine, stock, tool, preset, strict_inlay: strictInlay, before, faced, rpm,
    });
    let worstBite = null;
    let docLine = null;
    let heightmap = null;
    if (preset && parsed.cut_count > 0) {
      if (tool.type === "vbit" && tool.angle) {
        const r = this.wasm.call("vbit_engagement", { ...source, stock, tool, limit: preset.stepdown + ENGAGE_TOL, before });
        [worstBite, docLine] = [r.depth, r.line];
      } else if (tool.type === "flat" || tool.type === "ball") {
        const r = this.wasm.call("heightmap", { ...source, stock, tool, res: 0.5 });
        [worstBite, docLine] = [r.depth, r.line];
        heightmap = r;
      }
    }
    return { findings, minutes, worst_bite: worstBite, doc_line: docLine, heightmap };
  }
}

function assertCheckEntry(got, want, where) {
  assertFindings(got.findings, want.findings, where);
  expectClose(got.minutes, want.minutes, `${where}: minutes`);
  if (want.worst_bite === null) expect(got.worst_bite === null, `${where}: worst_bite ${got.worst_bite}, recorded none`);
  else expectClose(got.worst_bite, want.worst_bite, `${where}: worst_bite`);
  if (want.doc_line === null) expect(got.doc_line === null, `${where}: doc_line ${got.doc_line}, recorded none`);
  else if (want.doc_line === 0) expect(got.doc_line === 0, `${where}: doc_line ${got.doc_line} != 0`);
  else {
    expect(Number.isInteger(got.doc_line) && got.doc_line > 0, `${where}: doc_line ${got.doc_line}`);
    // the line is part of check.cut.too_deep's finding; otherwise two moves sharing a vertex may tie within 1 ULP
    if (want.findings.some((f) => f.code === "check.cut.too_deep")) {
      expect(got.doc_line === want.doc_line, `${where}: doc_line ${got.doc_line} != ${want.doc_line}`);
    }
  }
  if (want.heightmap === null) expect(got.heightmap === null, `${where}: a height map, recorded none`);
  else {
    const [g, w] = [got.heightmap, want.heightmap];
    expect(g !== null, `${where}: no height map`);
    expectClose(g.res, w.res, `${where}: heightmap res`);
    expect(same(g.shape, w.shape), `${where}: heightmap shape ${g.shape} != ${w.shape}`);
    expectAllClose(g.extent, w.extent, `${where}: heightmap extent`);
    for (const k of ["min_z", "max_z", "mean_z"]) expectClose(g[k], w[k], `${where}: heightmap ${k}`);
    expect(g.below_zero_cells === w.below_zero_cells,
      `${where}: below_zero_cells ${g.below_zero_cells} != ${w.below_zero_cells}`);
  }
}

// ---------------------------------------------------------------- cases

function checkerAdversarial(ctx) {
  const dir = join(GOLDEN, "checker-adversarial");
  const cases = readJson(join(dir, "cases.json")).cases;
  const parsed = readJson(join(dir, "parsed.json")).cases;
  const findings = readJson(join(dir, "findings.json")).cases;
  expect(cases.length >= 25, "checker-adversarial: at least 25 cases");
  for (const c of cases) {
    const machine = ctx.machine(c.machine_id);
    Object.assign(machine.mill, c.machine_overrides);
    const tools = ctx.toolsOf(machine);
    const p = ctx.parse(c.nc, c.strict);
    assertParsed(p, parsed[c.name], c.name);
    const got = ctx.checkEntry({
      text: c.nc, strict: c.strict, parsed: p, machine, stock: c.stock, tool: tools[c.tool_id],
      presetMaterial: c.preset_material, strictInlay: c.strict_inlay, rpm: c.rpm,
      before: c.before.map((b) => ({ text: b.nc, tool: tools[b.tool_id] })),
    });
    assertCheckEntry(got, findings[c.name], c.name);
  }
  return `${cases.length} sub-cases`;
}

// tests/test_goldens.py:test_golden_milling_case (a) and test_golden_notch_inlay_nc, through the wasm kernels
function milling(ctx, name) {
  const dir = join(GOLDEN, name);
  const inlay = name === "notch-inlay-nc";
  const spec = readJson(join(dir, "input.json"));
  const doc = readJson(join(dir, "toolpaths.json.gz"));
  const parsed = readJson(join(dir, "parsed.json")).files;
  const findings = readJson(join(dir, "findings.json")).files;
  const machine = ctx.machine(spec.machine_id);
  const tools = ctx.toolsOf(machine);
  const beforeBy = new Map();
  let files = 0;
  for (const entry of doc.files) {
    const tool = tools[entry.tool_id];
    const tps = entry.toolpaths;
    const text = readText(join(dir, entry.nc_file));
    const posted = ctx.wasm.call("post", {
      job_name: entry.job_name, machine, stock: entry.stock, tool, rpm: tps[0].rpm,
      air_frame: inlay ? false : spec.air_frame,
      toolpaths: tps.map((tp) => ({ label: tp.label, moves: tp.moves })),
      dialect_toml: ctx.dialect, precision: entry.precision, arcs: false,
    });
    expect(posted === text, `${name}/${entry.nc_file}: the posted G-code differs from the recorded bytes` +
      ` (${posted.length} != ${text.length} characters)`);
    const role = inlay ? entry.board : "";
    const before = beforeBy.get(role) ?? [];
    const names = inlay || entry.nc_arcs_file === null ? [entry.nc_file] : [entry.nc_file, entry.nc_arcs_file];
    for (const nc of names) {
      const ncText = nc === entry.nc_file ? text : readText(join(dir, nc));
      const p = ctx.parse(ncText, inlay);
      assertParsed(p, parsed[nc], `${name}/${nc}`);
      const want = findings[nc];
      const got = ctx.checkEntry({
        text: ncText, strict: inlay, parsed: p, machine, stock: entry.stock, tool,
        presetMaterial: want.preset_material, strictInlay: inlay, before: [...before], faced: want.faced,
        rpm: inlay ? null : tps[0].rpm,
      });
      assertCheckEntry(got, want, `${name}/${nc}`);
      files += 1;
    }
    beforeBy.set(role, [...before, { text, tool }]);
  }
  return `${doc.files.length} posted, ${files} checked`;
}

// ADR 0016's rule for a simplification, as tests/test_native.py:_assert_tie_shift_only holds the kernel to it;
// `ref` is the number of moves the Python reference keeps (simplify_counts.json)
function assertSimplified(moves, kept, ref, tan, tol, where) {
  expect(kept.every((k, i) => Number.isInteger(k) && (i === 0 || k > kept[i - 1])), `${where}: indices not ascending`);
  if (moves.length === 0) return expect(kept.length === 0, `${where}: kept moves of nothing`);
  expect(kept[0] === 0 && kept[kept.length - 1] === moves.length - 1, `${where}: an end left out`);
  const keptSet = new Set(kept);
  moves.forEach((m, i) => expect(m.feed !== null || keptSet.has(i), `${where}: rapid ${i} left out`));
  const feeds = (ms) => [...new Set(ms.map((m) => m.feed))].sort().join(",");
  expect(feeds(kept.map((k) => moves[k])) === feeds(moves), `${where}: the feeds changed`);
  expect(Math.abs(kept.length - ref) <= Math.max(2, Math.floor(ref / 100)),
    `${where}: ${kept.length} moves kept, the Python reference keeps ${ref}`);
  const a = moves.map((m) => [m.x / tan, m.y / tan, m.z]);
  for (let j = 1; j < kept.length; j++) {
    const [lo, hi] = [kept[j - 1], kept[j]];
    if (hi - lo < 2) continue;
    const d = [0, 1, 2].map((k) => a[hi][k] - a[lo][k]);
    const den = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
    for (let k = lo + 1; k < hi; k++) {
      expect(moves[k].feed !== null && moves[k].feed === moves[hi].feed, `${where}: move ${k} left out across a feed change`);
      const p = [0, 1, 2].map((q) => a[k][q] - a[lo][q]);
      const u = den > 0 ? Math.min(1, Math.max(0, (p[0] * d[0] + p[1] * d[1] + p[2] * d[2]) / den)) : 0;
      const err = Math.hypot(p[0] - u * d[0], p[1] - u * d[1], p[2] - u * d[2]);
      expect(err <= tol * (1 + 1e-9) + 1e-15, `${where}: move ${k} is ${err} off its chord (tol ${tol})`);
    }
  }
}

function simplifyRecorded(ctx, name) {
  const doc = readJson(join(GOLDEN, name, "toolpaths.json.gz"));
  const refs = readJson(join(HERE, "simplify_counts.json"));
  expect(refs.tan === TAN_30 && same(refs.tols, SIMPLIFY_TOLS), "simplify_counts.json: another tan or tolerances");
  let n = 0;
  let kept = 0;
  for (const entry of doc.files) {
    for (const [t, tp] of entry.toolpaths.entries()) {
      const moves = tp.moves;
      const counts = refs.counts[`${name}/${entry.nc_file}/${t}`];
      expect(counts !== undefined, `${name}/${entry.nc_file} toolpath ${t}: no reference count`);
      n += moves.length;
      for (const [i, tol] of SIMPLIFY_TOLS.entries()) {
        const k = ctx.wasm.call("simplify", { moves: moves.map((m) => [m.x, m.y, m.z, m.feed]), tan: TAN_30, tol });
        assertSimplified(moves, k, counts[i], TAN_30, tol, `${name}/${entry.nc_file} toolpath ${t} tol ${tol}`);
        kept += k.length;
      }
    }
  }
  expect(n > 1000, `${name}: only ${n} recorded moves`);
  let refused = false;
  try {
    ctx.wasm.call("simplify", { moves: [[0, 0, 0, null]], tan: 0, tol: SIMPLIFY });
  } catch (e) {
    refused = e.refused && /tan must be finite/.test(e.message);
  }
  expect(refused, "simplify: tan 0 is not refused");
  return `simplify ${n} moves x 3 tolerances, ${kept} kept`;
}

// medial lines' points (x, y, rho) and their segments
function medialGeometry(lines) {
  const pts = [];
  const segs = [];
  for (const l of lines) {
    const q = l.xy.map(([x, y], i) => [x, y, l.rho[i]]);
    pts.push(...q);
    for (let i = 1; i < q.length; i++) segs.push([q[i - 1], q[i]]);
  }
  return { pts, segs };
}

// the largest distance (3D) from any point to the nearest segment; Infinity when one has no segment within `reach`
// in XY (tests/test_native.py:_farthest), on a grid of `reach` cells
function farthest(pts, segs, reach) {
  const grid = new Map();
  const key = (i, j) => `${i},${j}`;
  segs.forEach((s, n) => {
    const [x0, x1] = [Math.min(s[0][0], s[1][0]), Math.max(s[0][0], s[1][0])];
    const [y0, y1] = [Math.min(s[0][1], s[1][1]), Math.max(s[0][1], s[1][1])];
    for (let i = Math.floor(x0 / reach); i <= Math.floor(x1 / reach); i++) {
      for (let j = Math.floor(y0 / reach); j <= Math.floor(y1 / reach); j++) {
        const k = key(i, j);
        if (!grid.has(k)) grid.set(k, []);
        grid.get(k).push(n);
      }
    }
  });
  let worst = 0;
  for (const p of pts) {
    let best = Infinity;
    const [ci, cj] = [Math.floor(p[0] / reach), Math.floor(p[1] / reach)];
    for (let i = ci - 1; i <= ci + 1; i++) {
      for (let j = cj - 1; j <= cj + 1; j++) {
        for (const n of grid.get(key(i, j)) ?? []) {
          const [a, b] = segs[n];
          const d = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
          const v = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
          const den = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
          const u = Math.min(1, Math.max(0, (v[0] * d[0] + v[1] * d[1] + v[2] * d[2]) / (den > 0 ? den : 1)));
          // within reach in XY, as the STRtree's dwithin on the segment's XY line
          const dxy = d[0] * d[0] + d[1] * d[1];
          const ux = dxy > 0 ? Math.min(1, Math.max(0, (v[0] * d[0] + v[1] * d[1]) / dxy)) : 0;
          if (Math.hypot(v[0] - ux * d[0], v[1] - ux * d[1]) > reach) continue;
          best = Math.min(best, Math.hypot(v[0] - u * d[0], v[1] - u * d[1], v[2] - u * d[2]));
        }
      }
    }
    worst = Math.max(worst, best);
  }
  return worst;
}

function medial(ctx) {
  const dir = join(GOLDEN, "medial-and-geos-edge");
  const doc = readJson(join(dir, "medial.json"));
  const recorded = readJson(join(dir, "medial_paths.json.gz")).cases;
  expect(doc.valid.length >= 9 && doc.invalid.length >= 4, "medial.json: shapes");
  for (const e of doc.valid) {
    const got = ctx.wasm.call("medial_paths", { region: e.region, xy_error: e.xy_error, max_rho: e.max_rho });
    expect(got.length === e.path_count, `${e.name}: ${got.length} lines != ${e.path_count}`);
    const junctions = new Set(got.flatMap((p) => [p.a, p.b]));
    expect(junctions.size === e.junction_count, `${e.name}: ${junctions.size} junctions != ${e.junction_count}`);
    const points = got.reduce((s, p) => s + p.xy.length, 0);
    expect(Math.abs(points - e.total_points) <= Math.max(2, 0.01 * e.total_points),
      `${e.name}: ${points} points, recorded ${e.total_points}`);
    expect(got.every((p) => p.xy.length === p.rho.length && Number.isInteger(p.a) && Number.isInteger(p.b)),
      `${e.name}: line shape`);
    const rho = got.flatMap((p) => p.rho);
    expectClose(Math.min(...rho), e.min_rho, `${e.name}: min rho`);
    expectClose(Math.max(...rho), e.max_rho_observed, `${e.name}: max rho`);
    const [g, w] = [medialGeometry(got), medialGeometry(recorded[e.name])];
    const h = Math.max(farthest(g.pts, w.segs, 1.0), farthest(w.pts, g.segs, 1.0));
    const tol = Math.max(1e-4, e.xy_error);
    expect(h <= tol, `${e.name}: Hausdorff ${h} to the recorded Python lines > ${tol}`);
  }
  for (const e of doc.invalid) {
    let message = null;
    try {
      ctx.wasm.call("medial_paths", { region: e.region, xy_error: 0.0001 });
    } catch (err) {
      if (!err.refused) throw err;
      message = err.message;
    }
    expect(message !== null && message.includes(e.expected_error_substring),
      `${e.name}: refused with ${JSON.stringify(message)}, want ${JSON.stringify(e.expected_error_substring)}`);
  }
  return `${doc.valid.length} shapes, ${doc.invalid.length} refusals`;
}

const RUNS = {
  "checker-adversarial": (ctx) => checkerAdversarial(ctx),
  "heart-profile": (ctx) => milling(ctx, "heart-profile"),
  "pocket-and-trace": (ctx) => milling(ctx, "pocket-and-trace"),
  "star-clear": (ctx) => `${milling(ctx, "star-clear")}; ${simplifyRecorded(ctx, "star-clear")}`,
  "medial-and-geos-edge": (ctx) => medial(ctx),
  "sign-vengrave": (ctx) => milling(ctx, "sign-vengrave"),
  "b2-vcarve-plain": (ctx) => `${milling(ctx, "b2-vcarve-plain")}; ${simplifyRecorded(ctx, "b2-vcarve-plain")}`,
  "b2-vcarve-clear": (ctx) => `${milling(ctx, "b2-vcarve-clear")}; ${simplifyRecorded(ctx, "b2-vcarve-clear")}`,
  "notch-inlay-nc": (ctx) => milling(ctx, "notch-inlay-nc"),
};

// ---------------------------------------------------------------- main

async function main() {
  const args = process.argv.slice(2);
  const wasmPath = args.find((a) => !a.startsWith("--"));
  if (!wasmPath) {
    console.error("usage: node run_goldens.mjs <gcodile_wasm.wasm> [--all]");
    process.exit(2);
  }
  const { instance, module } = await WebAssembly.instantiate(readFileSync(wasmPath), {});
  const imports = WebAssembly.Module.imports(module);
  if (imports.length) {
    console.error(`FAIL the module imports ${imports.map((i) => `${i.module}.${i.name}`).join(", ")}`);
    process.exit(1);
  }
  const wasm = new Harness(instance);
  const v = wasm.call("version", {});
  if (v.abi !== wasm.x.gcodile_wasm_abi_version()) throw new Error("ABI version mismatch");
  console.log(`gcodile-wasm ABI ${v.abi}, gcodile-verify ${v.verify}, no imports`);
  const ctx = new Context(wasm);
  const cases = args.includes("--all") ? [...DEFAULT_CASES, ...LARGE_CASES] : DEFAULT_CASES;
  let failed = 0;
  for (const name of cases) {
    const t0 = performance.now();
    try {
      const what = RUNS[name](ctx);
      console.log(`ok   ${name} (${what}) ${((performance.now() - t0) / 1000).toFixed(1)} s`);
    } catch (e) {
      failed += 1;
      console.log(`FAIL ${name}: ${e instanceof Failure ? e.message : e.stack}`);
    }
  }
  const pages = wasm.x.memory.buffer.byteLength / 65536;
  console.log(`${cases.length - failed}/${cases.length} golden cases passed; linear memory ${pages} pages ` +
    `(${(pages / 16).toFixed(1)} MiB)`);
  process.exit(failed ? 1 : 0);
}

await main();
