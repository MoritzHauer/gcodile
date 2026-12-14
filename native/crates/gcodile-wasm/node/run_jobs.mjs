// Whole jobs of tests/golden/ run in Node through the headless gcodile-wasm build, from the job spec to the posted
// G-code and the checker's findings in one call (phase 5a, ADR 0014 and ADR 0016's time gate B). No npm packages. The
// module is instantiated with an empty import object, so it must import nothing.
//
//   node native/crates/gcodile-wasm/node/run_jobs.mjs <gcodile_wasm.wasm> [--all] [--case name]... [--time-warn]
// --time-warn reports a case over its Q3 budget as WARN without failing the run (CI on every push, where runner speed
// varies); parity failures still fail. The nightly Bench workflow runs without it, so the time gate is hard there.
//
// Every case sends its recorded `input.json` (a `JobSpec`) and the library as TOML text to the `build` kernel, which
// runs the operations (gcodile-ops, gcodile-vcarve), writes one file per tool (gcodile-plan, gcodile-post) and
// checks every file after the earlier ones (gcodile-verify). The answer is held to the recorded golden with the tiers
// of the Rust parity tests (native/crates/gcodile-ops/tests/*_parity.rs, gcodile-vcarve/tests/plan_parity.rs), never
// looser:
// - strict (every toolpath not pinned below): tool, rpm, label, generator findings, and every move within 1e-6 mm,
//   rapid for rapid; a file of strict toolpaths is the recorded expected*.nc byte for byte, with the recorded checker
//   findings (level, code and text exactly, values and the run time within 1e-6);
// - a pinned exception (a golden toolpath where gcodile-geom's offset leaves GEOS's, listed per case below, and
//   failing when the toolpath comes out strict, as the Rust tests do):
//   - "plan" (the floor clearing of a V-carving, plan_parity.rs): the setup-sheet notes word for word, the V-bit's
//     moves strict for at least half of them, the carved result against the recorded file on a 0.05 mm grid (deepest z
//     within 1e-5 mm, removed volume within 1 %, at most 10 % of the cut cells off by more than max(0.02 mm,
//     0.002 x z)), and the checker's findings as recorded (values within 1e-3, the run time within 1 %, no
//     check.cut.too_deep);
//   - "pocket" (pocket_parity.rs, OFFSET_DIFFERS): feeds, rapids (count, height, place), pass levels, laps (count per
//     level, direction, start and place), the move count within 3 % and the toolpath's Hausdorff distance within
//     max(0.02 mm, 0.002 x the cutter radius); the findings as recorded, values within 1e-6. (The cutting shape's
//     area and the stepover gap need gcodile-geom's internals: the Rust test holds them.)
// - time gate B (ADR 0016, 01-introduction-and-goals.md Q3): each whole job within 5 s for profiles and pockets and
//   30 s for V-carved text, wall time of the `build` call including the request's and the answer's JSON, one warm
//   instance, the best of the runs given by --runs (default 1).

import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  DATA, GOLDEN, Failure, GEOM_TOL, Harness, assertFindings, expect, expectClose, readJson, readText, same,
} from "./common.mjs";

const CELL = 0.05; // the golden corpus's metrics grid
const DEEPEST_TOL = 1e-5;
const VOLUME_SHARE = 0.01;
const OFF_CELLS = 0.1;
const CHECK_VALUE = 1e-3;
const RUNTIME_SHARE = 0.01;
const PREFIX_SHARE = 0.5;
const POCKET_MOVES_SHARE = 0.03;

const Q3_FLAT = 5; // s: profiles and pockets
const Q3_VCARVE = 30; // s: V-carved text

const CASES = {
  "heart-profile": { budget: Q3_FLAT, label: "B1" },
  "pocket-and-trace": {
    budget: Q3_FLAT,
    pinned: { "holes pocket with islands": "pocket" },
    pockets: true,
  },
  "star-clear": {
    budget: Q3_VCARVE,
    pinned: { "V carving: floor clearing": "plan", "V carving": "plan" },
  },
  "b2-vcarve-plain": { budget: Q3_VCARVE, label: "B2-plain", large: true },
  "b2-vcarve-clear": {
    budget: Q3_VCARVE,
    label: "B2-clear",
    large: true,
    pinned: { "V carving: floor clearing": "plan", "V carving": "plan" },
  },
};

// ---------------------------------------------------------------- toolpath comparisons

const xyz = (m) => [m.x, m.y, m.z];

// the largest feed or coordinate difference of two toolpaths with the same moves, rapid for rapid; null otherwise
function sameMovesWithin(a, b) {
  if (a.length !== b.length) return null;
  let worst = 0;
  for (let i = 0; i < a.length; i++) {
    const [m, n] = [a[i], b[i]];
    if ((m.feed === null) !== (n.feed === null)) return null;
    if (m.feed !== null) worst = Math.max(worst, Math.abs(m.feed - n.feed));
    worst = Math.max(worst, Math.abs(m.x - n.x), Math.abs(m.y - n.y), Math.abs(m.z - n.z));
  }
  return worst;
}

function strictPrefix(got, want) {
  let n = 0;
  while (n < Math.min(got.length, want.length)) {
    const [m, w] = [got[n], want[n]];
    if ((m.feed === null) !== (w.feed === null)) break;
    if (Math.max(Math.abs(m.x - w.x), Math.abs(m.y - w.y), Math.abs(m.z - w.z)) > GEOM_TOL) break;
    n += 1;
  }
  return n;
}

// the largest distance (3D) from a point of `pts` to the polyline `line`
function toPolyline(pts, line) {
  let worst = 0;
  for (const p of pts) {
    let best = Infinity;
    for (let i = 1; i < line.length; i++) {
      const [a, b] = [line[i - 1], line[i]];
      const ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
      const ap = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
      const den = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
      const t = den > 0 ? Math.min(1, Math.max(0, (ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / den)) : 0;
      best = Math.min(best, Math.hypot(ap[0] - t * ab[0], ap[1] - t * ab[1], ap[2] - t * ab[2]));
    }
    if (line.length === 1) best = Math.hypot(p[0] - line[0][0], p[1] - line[0][1], p[2] - line[0][2]);
    worst = Math.max(worst, best);
  }
  return worst;
}

const toolpathHausdorff = (a, b) => {
  const [pa, pb] = [a.map(xyz), b.map(xyz)];
  return Math.max(toPolyline(pa, pb), toPolyline(pb, pa));
};

const feedHeights = (moves) => [...new Set(moves.filter((m) => m.feed !== null).map((m) => Math.round(m.z * 1e9)))]
  .sort((a, b) => a - b);
const feedSet = (moves) => [...new Set(moves.filter((m) => m.feed !== null).map((m) => Math.round(m.feed * 1e6)))]
  .sort((a, b) => a - b);

// pocket_parity.rs:laps
function laps(moves) {
  const runs = [];
  let run = [];
  let prev = null;
  for (const m of moves) {
    const lift = prev !== null && m.feed !== null && m.z > prev.z + 1e-9;
    if ((m.feed === null || lift) && run.length) {
      runs.push(run);
      run = [];
    }
    if (m.feed !== null) run.push(m);
    prev = m;
  }
  if (run.length) runs.push(run);
  return runs.map((r) => {
    const n = r.length;
    let area = 0;
    for (let i = 0; i < n; i++) {
      const [a, b] = [r[i], r[(i + 1) % n]];
      area += a.x * b.y - b.x * a.y;
    }
    const xs = r.map((m) => m.x);
    const ys = r.map((m) => m.y);
    return {
      level: Math.round(Math.min(...r.map((m) => m.z)) * 1e9),
      area,
      first: [r[0].x, r[0].y],
      centre: [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2],
    };
  });
}

// pocket_parity.rs:measure, the parts that read the toolpath alone
function assertPocketTier(got, want, depth, stepdown, radius, where) {
  const bound = Math.max(0.02, 0.002 * radius);
  expect(same(feedSet(got), feedSet(want)), `${where}: feeds`);
  const [rg, rw] = [got.filter((m) => m.feed === null), want.filter((m) => m.feed === null)];
  expect(rg.length === rw.length, `${where}: rapid count ${rg.length} != ${rw.length}`);
  rg.forEach((a, i) => {
    expect(a.z === rw[i].z, `${where}: rapid height`);
    expect(Math.hypot(a.x - rw[i].x, a.y - rw[i].y) <= bound, `${where}: rapid ${i} is ${a.x}, ${a.y}`);
  });
  const [hg, hw] = [feedHeights(got), feedHeights(want)];
  expect(hg[0] === hw[0] && hg[0] === Math.round(-depth * 1e9), `${where}: final depth`);
  const n = Math.ceil(depth / stepdown - 1e-9);
  expect(n >= 1, `${where}: no passes`);
  for (let i = 1; i <= n; i++) {
    const key = Math.round(((-depth * i) / n) * 1e9);
    expect(hw.includes(key) && hg.includes(key), `${where}: pass ${i}/${n} missing`);
  }
  const [lg, lw] = [laps(got), laps(want)];
  const perLevel = (l) => {
    const m = new Map();
    for (const lap of l) m.set(lap.level, (m.get(lap.level) ?? 0) + 1);
    return JSON.stringify([...m].sort((a, b) => a[0] - b[0]));
  };
  expect(perLevel(lg) === perLevel(lw), `${where}: laps per depth level`);
  lg.forEach((g, i) => {
    const w = lw[i];
    expect(g.level === w.level, `${where}: lap ${i} level`);
    if (Math.abs(w.area) > 1e-3) expect(g.area > 0 === w.area > 0, `${where}: lap ${i} direction`);
    expect(Math.hypot(g.first[0] - w.first[0], g.first[1] - w.first[1]) <= bound, `${where}: lap ${i} start`);
    expect(Math.hypot(g.centre[0] - w.centre[0], g.centre[1] - w.centre[1]) <= bound, `${where}: lap ${i} place`);
  });
  expect(Math.abs(got.length - want.length) <= POCKET_MOVES_SHARE * want.length,
    `${where}: ${got.length} moves, recorded ${want.length}`);
  const h = toolpathHausdorff(got, want);
  expect(h <= bound, `${where}: Hausdorff ${h} to the recorded toolpath > ${bound}`);
  return h;
}

// plan_parity.rs: findings of an exception, the run time within a share, values within CHECK_VALUE
function assertPlanFindings(got, want, where) {
  expect(got.length === want.length, `${where}: ${got.length} findings != ${want.length}`);
  expect(got.every((f) => f.code !== "check.cut.too_deep"), `${where}: check.cut.too_deep`);
  got.forEach((g, i) => {
    const w = want[i];
    if (w.code === "check.info.runtime") {
      const minutes = (f) => Number(/^Estimated run time (\S+)/.exec(f.text)[1]);
      expect(g.level === w.level && g.code === w.code, `${where} #${i}: ${g.code}`);
      expect(Math.abs(minutes(g) - minutes(w)) <= RUNTIME_SHARE * minutes(w), `${where}: run time ${g.text}, recorded ${w.text}`);
      return;
    }
    expect(g.level === w.level && g.code === w.code && g.text === w.text,
      `${where} #${i}: ${JSON.stringify(g.text)} != ${JSON.stringify(w.text)}`);
    if (w.value === null) expect(g.value === null, `${where} #${i}: value`);
    else expectClose(g.value, w.value, `${where} #${i} value`, CHECK_VALUE);
  });
}

// ---------------------------------------------------------------- a case

class Context {
  constructor(wasm) {
    this.wasm = wasm;
    this.library = {
      machine_toml: readText(join(DATA, "machines", "shapeoko-3-xxl.toml")),
      tools_toml: readText(join(DATA, "tools", "mill.toml")),
      materials_toml: readText(join(DATA, "tools", "materials.toml")),
      dialect_toml: readText(join(DATA, "dialects", "grbl.toml")),
    };
    this.tools = wasm.call("load_tools", { toml: this.library.tools_toml });
  }

  build(job, extra = {}) {
    return this.wasm.call("build", { ...this.library, job, ...extra });
  }
}

function jobOf(name, spec) {
  const job = structuredClone(spec);
  if (CASES[name].pockets) {
    // `prepare_pockets` (shapely) is Python's: the recorded relief comes in as part of the pocket specs
    for (const p of readJson(join(GOLDEN, name, "prepared.json")).pockets) {
      expect(job.operations[p.index].kind === "pocket" && job.operations[p.index].label === p.label, `${name}: prepared ${p.label}`);
      job.operations[p.index].clearance = p.clearance;
    }
  }
  return job;
}

function runCase(ctx, name, runs) {
  const dir = join(GOLDEN, name);
  const conf = CASES[name];
  const spec = readJson(join(dir, "input.json"));
  const doc = readJson(join(dir, "toolpaths.json.gz"));
  const recorded = readJson(join(dir, "findings.json")).files;
  const job = jobOf(name, spec);

  let seconds = Infinity;
  let built;
  for (let i = 0; i < runs; i++) {
    const t0 = performance.now();
    built = ctx.build(job);
    seconds = Math.min(seconds, (performance.now() - t0) / 1000);
  }
  const bare = performance.now();
  ctx.build(job, { check: false });
  const generated = (performance.now() - bare) / 1000;

  expect(built.files.length === doc.files.length, `${name}: ${built.files.length} files, recorded ${doc.files.length}`);
  const pinned = conf.pinned ?? {};
  const seen = new Set();
  const summary = [];
  built.files.forEach((file, f) => {
    const entry = doc.files[f];
    const want = recorded[entry.nc_file];
    const tool = ctx.tools[entry.tool_id];
    const where = `${name}/${entry.nc_file}`;
    expect(file.tool_id === entry.tool_id && file.rpm === entry.toolpaths[0].rpm, `${where}: tool or rpm`);
    expect(file.toolpaths.length === entry.toolpaths.length, `${where}: ${file.toolpaths.length} toolpaths`);
    let strictFile = true;
    file.toolpaths.forEach((index, t) => {
      const got = built.toolpaths[index];
      const w = entry.toolpaths[t];
      const at = `${where} "${w.label}"`;
      expect(got.tool_id === w.tool_id && got.rpm === w.rpm && got.label === w.label, `${at}: tool, rpm or label`);
      assertFindings(got.findings, w.findings, `${at} generator findings`);
      const d = sameMovesWithin(got.moves, w.moves);
      const strict = d !== null && d <= GEOM_TOL;
      const tier = pinned[w.label];
      expect(strict === (tier === undefined), `${at}: strict ${strict} (moves ${got.moves.length}/${w.moves.length}, ` +
        `${d}); ${tier === undefined ? "not pinned" : "pinned, fix CASES"}`);
      if (tier === undefined) return;
      seen.add(w.label);
      strictFile = false;
      if (tier === "pocket") {
        const preset = tool.presets[want.preset_material];
        const op = job.operations.find((o) => o.label === w.label);
        const h = assertPocketTier(got.moves, w.moves, op.depth, op.stepdown || preset.stepdown, tool.diameter / 2, at);
        summary.push(`${w.label}: Hausdorff ${h.toExponential(1)}`);
      } else {
        if (w.label === "V carving") {
          const prefix = strictPrefix(got.moves, w.moves);
          expect(prefix >= PREFIX_SHARE * w.moves.length, `${at}: only ${prefix} of ${w.moves.length} moves match`);
        }
      }
    });
    // the file
    const text = readText(join(dir, entry.nc_file));
    if (strictFile) {
      expect(file.gcode === text, `${where}: the posted G-code differs from the recorded bytes ` +
        `(${file.gcode.length} != ${text.length} characters)`);
      assertFindings(file.findings, want.findings, where);
      expectClose(file.minutes, want.minutes, `${where}: minutes`);
    } else if (entry.toolpaths.every((w) => pinned[w.label] === "plan")) {
      const c = ctx.wasm.call("carved_diff", { a: file.gcode, b: text, dialect_toml: ctx.library.dialect_toml, stock: entry.stock, tool, cell: CELL });
      const volume = Math.abs(c.removed[0] - c.removed[1]) / c.removed[1];
      expect(Math.abs(c.deepest[0] - c.deepest[1]) <= DEEPEST_TOL, `${where}: deepest z ${c.deepest}`);
      expect(volume <= VOLUME_SHARE, `${where}: removed volume ${c.removed}`);
      expect(c.off <= OFF_CELLS * c.cut, `${where}: ${c.off} of ${c.cut} cells off`);
      assertPlanFindings(file.findings, want.findings, where);
      summary.push(`${entry.toolpaths[0].label}: volume ${(100 * volume).toFixed(4)} %, ${c.off} of ${c.cut} cells off`);
    } else {
      // a pocket exception inside a file of strict toolpaths: the checker's verdict as recorded, values within 1e-6
      assertFindings(file.findings, want.findings, where);
      expectClose(file.minutes, want.minutes, `${where}: minutes`, CHECK_VALUE);
    }
  });
  for (const label of Object.keys(pinned)) expect(seen.has(label), `${name}: pinned toolpath "${label}" not run`);
  // plan() notes of a pinned toolpath word for word (plan_parity.rs); the job's own notes come first
  expect(same(built.notes, [...job.notes, ...doc.notes]), `${name}: notes ${JSON.stringify(built.notes)} != ${JSON.stringify(doc.notes)}`);
  return { seconds, generated, budget: conf.budget, label: conf.label, files: built.files.length, summary,
    moves: built.toolpaths.reduce((s, t) => s + t.moves.length, 0) };
}

// ---------------------------------------------------------------- main

async function main() {
  const args = process.argv.slice(2);
  const wasmPath = args[0];
  if (!wasmPath || wasmPath.startsWith("--")) {
    console.error("usage: node run_jobs.mjs <gcodile_wasm.wasm> [--all] [--case name]... [--runs n] [--time-warn]");
    process.exit(2);
  }
  const option = (flag) => args.flatMap((a, i) => (a === flag ? [args[i + 1]] : []));
  const runs = Number(option("--runs")[0] ?? 1);
  const only = option("--case");
  const timeWarn = args.includes("--time-warn");
  const names = only.length ? only : Object.keys(CASES).filter((n) => args.includes("--all") || !CASES[n].large);
  const { instance, module } = await WebAssembly.instantiate(readFileSync(wasmPath), {});
  const imports = WebAssembly.Module.imports(module);
  if (imports.length) {
    console.error(`FAIL the module imports ${imports.map((i) => `${i.module}.${i.name}`).join(", ")}`);
    process.exit(1);
  }
  const wasm = new Harness(instance);
  const v = wasm.call("version", {});
  console.log(`gcodile-wasm ABI ${v.abi}, gcodile-verify ${v.verify}, no imports`);
  const ctx = new Context(wasm);
  let failed = 0;
  for (const name of names) {
    try {
      const r = runCase(ctx, name, runs);
      const over = r.seconds > r.budget;
      if (over && !timeWarn) failed += 1;
      console.log(`${over ? (timeWarn ? "WARN" : "FAIL") : "ok  "} ${name}${r.label ? ` (${r.label})` : ""}: ${r.files} files, ${r.moves} moves, ` +
        `whole job ${r.seconds.toFixed(2)} s of ${r.budget} s (without the checker ${r.generated.toFixed(2)} s)` +
        `${over ? " OVER THE TIME GATE" : ""}`);
      for (const s of r.summary) console.log(`       ${s}`);
    } catch (e) {
      failed += 1;
      console.log(`FAIL ${name}: ${e instanceof Failure ? e.message : e.stack}`);
    }
  }
  const pages = wasm.x.memory.buffer.byteLength / 65536;
  console.log(`${names.length - failed}/${names.length} whole-job cases passed; linear memory ${pages} pages ` +
    `(${(pages / 16).toFixed(1)} MiB)`);
  process.exit(failed ? 1 : 0);
}

await main();
