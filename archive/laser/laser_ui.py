#!/usr/bin/env python3
"""Local web UI for laser_sim.py, laser_check.py and layered (shadow box) previews.

    .venv/bin/python laser_ui.py        -> http://127.0.0.1:8000
"""
import base64
import contextlib
import io
import json
import os
import tempfile
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote

import laser_check
import laser_sim

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")                   # gitignored: test strip downloads and layers/ live here
STRIP = "burn_test_engrave.svg"
DOWNLOADS = {"burn_test.svg", "burn_test_cut.svg", "burn_test_engrave.svg", "burn_test_engrave.png"}
SIM_FLAGS = ["width-mm", "area", "mode", "beam", "dpi", "max-power", "min-power", "fire", "burn"]
CHECK_FLAGS = ["width-mm", "bed", "spot", "cut-color"]
SUFFIXES = {".svg", ".png", ".jpg", ".jpeg", ".bmp", ".webp"}

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Laser Burn Sim</title>
<style>
:root { --bg:#f6f1ea; --panel:#fff; --ink:#2a2118; --mute:#7a6a58; --line:#e2d6c6; --acc:#8a4b1f; }
@media (prefers-color-scheme: dark) { :root { --bg:#1b1713; --panel:#252019; --ink:#efe6da; --mute:#a8977f; --line:#3a3128; --acc:#e0914f; } }
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.45 system-ui, sans-serif }
main { max-width:1100px; margin:0 auto; padding:16px }
h1 { font-size:20px; margin:4px 0 12px }
.grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(190px, 1fr)); gap:10px 14px }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px; margin-bottom:14px }
label { display:block; font-size:13px; color:var(--mute) }
input { width:100%; margin-top:3px; padding:6px 8px; border:1px solid var(--line); border-radius:6px; background:var(--bg); color:var(--ink); font:inherit }
input[type=file] { padding:5px }
small { color:var(--mute) }
.btns { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px }
button { padding:8px 14px; border-radius:6px; border:1px solid var(--acc); background:var(--acc); color:#fff; font:inherit; cursor:pointer }
button.alt { background:transparent; color:var(--acc) }
button:disabled { opacity:.5; cursor:wait }
pre { white-space:pre-wrap; margin:0; font-size:13px }
#img { max-width:100%; display:block; margin-top:10px; border-radius:6px }
a { color:var(--acc) }
.tabs { display:flex; gap:6px; margin-bottom:12px }
.tabs button { background:transparent; color:var(--acc) }
.tabs button.on { background:var(--acc); color:#fff }
.lay { display:grid; grid-template-columns:260px 1fr; gap:14px }
@media (max-width:760px) { .lay { grid-template-columns:1fr } }
.row { display:flex; align-items:center; gap:8px; padding:5px 0; border-bottom:1px solid var(--line); font-size:13px }
.row svg { width:44px; height:44px; flex:none; background:var(--bg); border-radius:4px }
.row span { flex:1 }
.row input[type=color] { width:34px; height:26px; padding:0; margin:0; border:none; background:none }
.row input[type=checkbox], label.inl input { width:auto; margin:0 }
label.inl { display:flex; gap:6px; align-items:center; margin-top:8px }
.scene { perspective:1600px; height:640px; display:flex; align-items:center; justify-content:center;
  overflow:hidden; cursor:grab; touch-action:none; border-radius:10px; background:linear-gradient(#cfd5d8,#9aa6ab) }
.stack { position:relative; transform-style:preserve-3d; transition:transform .05s }
.stack > svg { position:absolute; left:0; top:0; filter:drop-shadow(1px 2px 3px rgba(0,0,0,.55)) }
</style></head><body><main>
<h1>Laser workshop</h1>
<div class="tabs"><button type="button" class="on" data-tab="t-sim">Simulate / check</button>
<button type="button" data-tab="t-layers">Layered preview</button></div>
<section id="t-sim">
<form id="f" class="card">
  <div class="grid">
    <label>Design (SVG / PNG / JPG)<input type="file" name="file" accept=".svg,.png,.jpg,.jpeg,.bmp,.webp"></label>
    <label>Width mm <small>(images only)</small><input name="width-mm" placeholder="e.g. 80"></label>
    <label>Crop area mm <small>x0,y0,x1,y1</small><input name="area" placeholder="all"></label>
    <label>Modes <small>threshold floyd jarvis stucki gray line</small><input name="mode" value="jarvis,gray"></label>
    <label>Beam mm <small>(list)</small><input name="beam" value="0.1"></label>
    <label>DPI / line interval <small>(list)</small><input name="dpi" value="254"></label>
    <label>Max power 0..1 <small>(list)</small><input name="max-power" value="0.5"></label>
    <label>Min power 0..1<input name="min-power" value="0"></label>
    <label>Fire threshold 0..1<input name="fire" value="0.05"></label>
    <label>Burn factor <small>(list, calibrate)</small><input name="burn" value="2.5"></label>
    <label>Bed WxH mm <small>(check)</small><input name="bed" placeholder="400x300"></label>
    <label>Cut color <small>(check)</small><input name="cut-color" value="#ff0000"></label>
  </div>
  <div class="btns">
    <button type="button" data-act="sim">Simulate</button>
    <button type="button" data-act="check" class="alt">Check file</button>
    <button type="button" data-act="calibrate" class="alt">Calibrate with test strip</button>
  </div>
</form>
<div class="card"><small>
  <b>Calibration:</b> engrave the test strip with your usual settings, note them on it. Enter the same mode, beam, dpi,
  power and fire here, put several values in <i>Burn factor</i> (e.g. <code>1,2,3,4,6</code>) and press
  <i>Calibrate</i>. Pick the row whose grey steps match your real strip; use that burn factor from now on.<br>
  Test strip: <a href="/file/burn_test.svg">burn_test.svg</a> (preview) ·
  <a href="/file/burn_test_engrave.png">engrave PNG</a> / <a href="/file/burn_test_engrave.svg">engrave SVG</a> ·
  <a href="/file/burn_test_cut.svg">cut SVG</a>
</small></div>
<div class="card" id="out" hidden><pre id="log"></pre><a id="full" target="_blank"><img id="img" alt="simulation result"></a></div>
</section>
<section id="t-layers" hidden><div class="lay">
  <div class="card">
    <label>Project <small>(out/layers/…)</small><select id="proj" style="width:100%;margin-top:3px;padding:6px"></select></label>
    <label style="margin-top:8px">…or upload layer SVGs <small>(stacked in file-name order)</small>
      <input type="file" id="lfiles" accept=".svg" multiple></label>
    <label style="margin-top:8px">Material thickness mm<input id="thick" type="number" value="3" step="0.5" min="0.5"></label>
    <label style="margin-top:8px">Explode <input id="spread" type="range" min="0" max="12" step="0.5" value="0"></label>
    <label class="inl"><input type="checkbox" id="grain" checked> wood grain</label>
    <div class="btns"><button type="button" id="front" class="alt">Front view</button>
      <button type="button" id="tilt" class="alt">Tilted view</button></div>
    <div id="rows" style="margin-top:10px"></div>
    <small id="linfo"></small>
  </div>
  <div class="scene" id="scene"><div class="stack" id="stack"></div></div>
</div></section>
</main>
<script>
const f = document.getElementById('f'), out = document.getElementById('out');
f.querySelectorAll('button').forEach(b => b.onclick = async () => {
  const act = b.dataset.act, fd = new FormData(f);
  if (act !== 'calibrate' && !fd.get('file').size) { alert('Choose a design file first.'); return; }
  f.querySelectorAll('button').forEach(x => x.disabled = true);
  out.hidden = false; log.textContent = 'running… (dithering large areas takes a while)'; img.hidden = true;
  try {
    const r = await (await fetch('/api/' + act, { method: 'POST', body: fd })).json();
    log.textContent = r.log;
    if (r.image) { img.src = full.href = 'data:image/png;base64,' + r.image; img.hidden = false; }
  } catch (e) { log.textContent = 'error: ' + e; }
  f.querySelectorAll('button').forEach(x => x.disabled = false);
});

document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('on', x === b));
  document.querySelectorAll('main > section').forEach(s => s.hidden = s.id !== b.dataset.tab);
  if (b.dataset.tab === 't-layers' && !L) loadProjects();
});

// ---- layered preview: CSS 3D stack, drag to rotate
let L = null, rx = 0, ry = 0;
const NS = 'http://www.w3.org/2000/svg', $ = id => document.getElementById(id);
async function loadProjects() {
  const r = await (await fetch('/api/projects')).json();
  $('proj').innerHTML = r.projects.map(p => `<option>${p}</option>`).join('');
  const want = decodeURIComponent((location.hash.match(/^#layers[^=]*=(.+)$/) || [])[1] || '');
  if (r.projects.includes(want)) $('proj').value = want;
  if (r.projects.length) $('proj').onchange();
}
$('proj').onchange = async () => loadLayers(await (await fetch('/api/layers?p=' + encodeURIComponent($('proj').value))).json());
$('lfiles').onchange = async () => {
  const fd = new FormData(); [...$('lfiles').files].forEach(f => fd.append('file', f));
  loadLayers(await (await fetch('/api/layers', { method: 'POST', body: fd })).json());
};
function layerSvg(l, i, w, grain) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', `0 0 ${L.w} ${L.h}`); if (w) { s.setAttribute('width', w); s.setAttribute('height', w * L.h / L.w); }
  s.innerHTML = (grain ? `<filter id="g${i}${w ? '' : 't'}" x="0" y="0" width="1" height="1">
      <feTurbulence type="fractalNoise" baseFrequency="0.0025 0.09" numOctaves="3" seed="${i * 7 + 1}" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0.9 0 0 0 -0.3" result="a"/>
      <feComposite in="a" in2="SourceGraphic" operator="atop"/></filter>` : '') +
    `<path d="${l.cut}" fill="${l.color}" fill-rule="evenodd" ${grain ? `filter="url(#g${i}${w ? '' : 't'})"` : ''}/>` +
    (l.engrave_fill ? `<path d="${l.engrave_fill}" fill="rgba(30,15,8,.75)" fill-rule="evenodd"/>` : '') +
    (l.engrave ? `<path d="${l.engrave}" fill="none" stroke="#2a1a10" stroke-width="${L.w / 400}"/>` : '');
  return s;
}
function loadLayers(r) {
  if (r.error) { $('linfo').textContent = r.error; return; }
  L = r; L.layers.forEach(l => l.show = true);
  $('rows').innerHTML = '';
  L.layers.forEach((l, i) => {
    const row = document.createElement('div'); row.className = 'row';
    row.append(layerSvg(l, i, 0, false));
    row.insertAdjacentHTML('beforeend', `<span>${i}. ${l.name}</span><input type="color" value="${l.color}"><input type="checkbox" checked>`);
    const [c, v] = row.querySelectorAll('input');
    c.oninput = () => { l.color = c.value; row.querySelector('path').setAttribute('fill', c.value); draw(); };
    v.onchange = () => { l.show = v.checked; draw(); };
    $('rows').append(row);
  });
  $('linfo').textContent = `${L.w_mm.toFixed(0)} × ${L.h_mm.toFixed(0)} mm, ${L.layers.length} layers. Drag the picture to rotate.`;
  draw();
}
function draw() {
  if (!L) return;
  const st = $('stack'), box = $('scene'), W = Math.min(box.clientWidth - 60, (box.clientHeight - 60) * L.w / L.h);
  const pxmm = W / L.w_mm, dz = +$('thick').value * pxmm * (1 + +$('spread').value);
  st.innerHTML = ''; st.style.width = W + 'px'; st.style.height = W * L.h / L.w + 'px';
  L.layers.forEach((l, i) => {
    if (!l.show) return;
    const s = layerSvg(l, i, W, $('grain').checked);
    s.style.transform = `translateZ(${i * dz}px)`;
    st.append(s);
  });
  st.style.transform = `rotateX(${rx}deg) rotateY(${ry}deg)`;
}
['thick', 'spread', 'grain'].forEach(id => $(id).oninput = draw);
$('front').onclick = () => { rx = ry = 0; draw(); };
$('tilt').onclick = () => { rx = 12; ry = -28; draw(); };
let drag = null;
$('scene').onpointerdown = e => { drag = [e.clientX, e.clientY, rx, ry]; $('scene').setPointerCapture(e.pointerId); };
$('scene').onpointermove = e => { if (!drag) return;
  ry = drag[3] + (e.clientX - drag[0]) * 0.3; rx = Math.max(-80, Math.min(80, drag[2] - (e.clientY - drag[1]) * 0.3));
  $('stack').style.transform = `rotateX(${rx}deg) rotateY(${ry}deg)`; };
$('scene').onpointerup = () => drag = null;
addEventListener('resize', draw);
if (location.hash.startsWith('#layers')) {        // deep link: #layers, #layers-tilt, #layers=project
  if (location.hash.includes('tilt')) { rx = 12; ry = -28; }
  document.querySelector('[data-tab=t-layers]').click();
}
</script></body></html>"""


def layers_json(paths, cut_color="#ff0000"):
    """Layer SVGs -> {w, h (px), w_mm, h_mm, layers: [{name, color, cut: d, engrave: d}]} for the 3D preview."""
    import re
    import svgelements as se
    palette = ["#ecd9b8", "#e8893a", "#5a3b2c", "#8d5f3e", "#c9a57c", "#3b2417", "#4a2c1d", "#a0714a"]
    out = {"layers": []}
    for i, path in enumerate(sorted(paths, key=os.path.basename)):
        raw = open(path, encoding="utf-8", errors="replace").read()
        try:
            svg = se.SVG.parse(path)
        except Exception as e:
            return {"error": f"{os.path.basename(path)}: invalid SVG ({e})"}
        out.setdefault("w", svg.width); out.setdefault("h", svg.height)
        out.setdefault("w_mm", svg.width * laser_check.MM); out.setdefault("h_mm", svg.height * laser_check.MM)
        cut, eng, fill = [], [], []
        for e in svg.elements():
            if isinstance(e, se.Shape) and len(p := se.Path(e)):
                p.reify()
                is_cut = e.stroke is not None and e.stroke.value is not None and e.stroke.hex.lower()[:7] == cut_color
                has_fill = e.fill is not None and e.fill.value is not None and e.fill.hex.lower()[:7] != "#ffffff"
                (cut if is_cut else fill if has_fill else eng).append(p.d())
        attr = lambda k: (m.group(1) if (m := re.search(rf'data-layer-{k}="([^"]*)"', raw)) else None)
        name = attr("name") or os.path.splitext(os.path.basename(path))[0]
        out["layers"].append({"name": name, "color": attr("color") or palette[i % len(palette)],
                              "cut": " ".join(cut), "engrave": " ".join(eng), "engrave_fill": " ".join(fill)})
    return out if out["layers"] else {"error": "no layers"}


def projects():
    base = os.path.join(OUT, "layers")
    return sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))) if os.path.isdir(base) else []


def run(fn, argv):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            fn(argv)
    except SystemExit:
        pass                      # argparse errors are already in buf
    except Exception as e:        # report, don't crash the server
        buf.write(f"\nerror: {e}")
    return buf.getvalue()


class H(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
        if self.path == "/api/projects":
            return self.reply({"projects": projects()})
        if self.path.startswith("/api/layers?p="):
            p = unquote(self.path.removeprefix("/api/layers?p="))
            if p not in projects():            # only listed folders: no path traversal
                return self.reply({"error": "unknown project"})
            d = os.path.join(OUT, "layers", p)
            return self.reply(layers_json([os.path.join(d, f) for f in os.listdir(d) if f.endswith(".svg")]))
        name = self.path.removeprefix("/file/")
        if name in DOWNLOADS and os.path.exists(os.path.join(OUT, name)):
            ctype = "image/svg+xml" if name.endswith(".svg") else "image/png"
            return self.send(200, open(os.path.join(OUT, name), "rb").read(), ctype)
        self.send(404, b"not found", "text/plain")

    def do_POST(self):
        act = self.path.removeprefix("/api/")
        if act not in ("sim", "check", "calibrate", "layers"):
            return self.send(404, b"not found", "text/plain")
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        msg = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
        form, uploads = {}, []
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                uploads.append((part.get_filename(), part.get_payload(decode=True)))
            else:
                form[name] = part.get_content().strip()
        upload = uploads[0] if uploads else None

        with tempfile.TemporaryDirectory() as tmp:
            if act == "layers":
                paths = []
                for i, (fn, data) in enumerate(uploads):
                    if fn.lower().endswith(".svg") and data:
                        # keep the order by original name, but never use it as a path
                        paths.append(os.path.join(tmp, f"{sorted(u[0] for u in uploads).index(fn):03d}.svg"))
                        open(paths[-1], "wb").write(data)
                return self.reply(layers_json(paths) if paths else {"error": "no SVG files"})
            if act == "calibrate":
                path = os.path.join(OUT, STRIP)
            else:
                suffix = os.path.splitext(upload[0])[1].lower() if upload else ""
                if suffix not in SUFFIXES or not upload[1]:
                    return self.reply({"log": f"unsupported file type {suffix!r}"})
                path = os.path.join(tmp, "design" + suffix)
                open(path, "wb").write(upload[1])

            flags = CHECK_FLAGS if act == "check" else [k for k in SIM_FLAGS if act == "sim" or k != "area"]
            argv = [path] + [x for k in flags if form.get(k) for x in (f"--{k}", form[k])]
            if act == "check":
                return self.reply({"log": run(laser_check.main, argv)})
            out = os.path.join(tmp, "sim.png")
            log = run(laser_sim.main, argv + ["--out", out])
            image = base64.b64encode(open(out, "rb").read()).decode() if os.path.exists(out) else None
            self.reply({"log": log, "image": image})

    def reply(self, obj):
        self.send(200, json.dumps(obj).encode(), "application/json")


if __name__ == "__main__":
    os.chdir(HERE)
    try:
        server = HTTPServer(("127.0.0.1", 8000), H)   # ponytail: single-threaded, local use only
    except OSError:
        raise SystemExit("port 8000 busy: UI already running? open http://127.0.0.1:8000 or `pkill -f laser_ui.py`")
    print("http://127.0.0.1:8000")
    server.serve_forever()
