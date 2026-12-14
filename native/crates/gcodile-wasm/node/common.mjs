// Shared by run_goldens.mjs and run_jobs.mjs: the module's harness, the golden files and the comparison helpers.

import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname, join, resolve } from "node:path";

export const HERE = dirname(fileURLToPath(import.meta.url));
export const ROOT = resolve(HERE, "..", "..", "..", "..");
export const GOLDEN = join(ROOT, "tests", "golden");
export const DATA = join(ROOT, "gcodile", "data");


export const GEOM_TOL = 1e-6;

// ---------------------------------------------------------------- the module

export class Harness {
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

export const readText = (path) => {
  const data = readFileSync(path);
  return (path.endsWith(".gz") ? gunzipSync(data) : data).toString("utf-8");
};
export const readJson = (path) => JSON.parse(readText(path));

// ---------------------------------------------------------------- comparisons

export class Failure extends Error {}

export function expect(cond, what) {
  if (!cond) throw new Failure(what);
}

export const close = (a, b, tol = GEOM_TOL) => Math.abs(a - b) <= tol;
export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export function expectClose(got, want, what, tol = GEOM_TOL) {
  expect(typeof got === "number" && close(got, want, tol), `${what}: ${got} != ${want} (tol ${tol})`);
}

export function expectAllClose(got, want, what) {
  expect(got.length === want.length, `${what}: length ${got.length} != ${want.length}`);
  got.forEach((g, i) => expectClose(g, want[i], `${what}[${i}]`));
}

export function assertFindings(got, want, where) {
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

