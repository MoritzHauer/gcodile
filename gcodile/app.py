"""Local web app: `gcodile app` serves app.html and a JSON API on 127.0.0.1.

Three kinds of projects, each over its one operation layer: image projects (project.json) over gcodile.workflow,
code projects (job.py) over gcodile.code, plate projects (project.json with "kind": "plate") over
gcodile.plate_service, gcodile.plate and gcodile.plate_layers.
Every request opens the project folder, runs one function and returns its result together with the project's view.
The page only shows that view and sends the user's decisions back, so everything it can do, an agent can do with the
same functions or the CLI.

  GET  /                                  the app
  GET  /guide                             the milling guide (guide.html), no project needed
  GET  /api/guide                         its facts and the cutters' numbers (gcodile.guide)
  GET  /api/projects                      image, code and plate projects under projects/ and private/
  GET  /api/view?project=projects/<name>  everything the app shows for a project
  POST /api/new      {"folder": "projects/<name>", "width": 200}             a new image project
                     {"folder": ..., "kind": "plate", "width": 300, "length": 200, "material": ..., "thickness": 8}
                                                                            a new plate project
  POST /api/image?project=...&name=photo.jpg   (body: the image file)       image project, step 1
  POST /api/run      {"project": "...", "op": "<operation>", "args": {...}}  one operation (OPS, CODE_OPS, PLATE_OPS)
  GET  /api/settings                                                        the machine settings (gcodile.settings)
  POST /api/settings {"scope": "machine"|"tool"|"material", "name": ..., "key": ..., "value": ..., "reset": false}
                                                                            change one setting locally, or reset it
  GET  /api/object?project=...&name=<object>                                an object (code project) or a layer
                                                                            (image project: index or name) as SVG
  POST /api/object?project=...&name=<object>&file=edited.svg  (body: SVG)   load it redrawn
  POST /api/motif?project=...&library=shared|private&name=cloud  (body: SVG)  add a motif to a library
  GET  /files/<projects|private>/<name>/<path>  a file of the project (image, previews, machine files)

Local use only: it binds to 127.0.0.1, serves nothing outside the project folders, and runs one operation
at a time. It runs a code project's job.py, so it only opens folders under projects/ and private/.
"""
from __future__ import annotations

import json
import mimetypes
import re
import tempfile
import threading
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlparse

from . import code, guide, plate, plate_layers, plate_service, settings
from . import workflow as wf
from .config import ROOT
from .problems import InputError

PAGE = Path(__file__).with_name("app.html")
GUIDE_PAGE = Path(__file__).with_name("guide.html")
MAX_UPLOAD = 50 * 1024 * 1024
FOLDER = re.compile(r"(projects|private)/[A-Za-z0-9][A-Za-z0-9._-]*")
OPS: dict[str, Callable[..., dict]] = {  # operation -> workflow function; each takes the project first
    "trace": wf.trace, "suggest": wf.suggest, "layer": wf.set_layer, "add_layer": wf.add_layer,
    "remove_layer": wf.remove_layer, "move_layer": wf.move_layer, "assign": wf.assign, "reset_shapes": wf.reset_shapes,
    "settings": wf.set_settings, "simulate": wf.simulate, "export": wf.export, "revert_layer": wf.revert_layer,
    "add_object": wf.add_object, "set_object": wf.set_object, "remove_object": wf.remove_object,
    "detach_shape": wf.detach_shape,
}
CODE_OPS: dict[str, Callable[..., dict]] = {  # operation -> gcodile.code function, for code projects
    "set_machining": code.set_machining, "set": code.set_params, "reset": code.reset_params, "revert": code.revert_object,
    "simulate": code.simulate, "export": code.export,
}
PLATE_OPS: dict[str, Callable[..., dict]] = {  # operation -> plate_service/plate/plate_layers function
    "plate": plate_service.set_plate, "colour": plate.set_colour, "add_colour": plate.add_colour,
    "remove_colour": plate.remove_colour, "add_object": plate.add_object, "set_object": plate.set_object,
    "remove_object": plate.remove_object, "add_layer": plate_layers.add_layer, "set_layer": plate_layers.set_layer,
    "remove_layer": plate_layers.remove_layer, "import_svg": plate.import_svg, "simulate": plate_service.simulate,
    "export": plate_service.export,
}
KINDS: dict[str, tuple[Any, dict[str, Callable[..., dict]]]] = {
    "image": (wf, OPS), "code": (code, CODE_OPS), "plate": (plate_service, PLATE_OPS)}
MAX_SVG = 20 * 1024 * 1024
TEXT = {".md", ".nc", ".json", ".txt", ".svg", ".html"}


class App:
    """The project folders the app may touch (`root`/projects, `root`/private) and one lock for all work."""

    def __init__(self, root: Path = ROOT):
        self.root = Path(root).resolve()
        self.lock = threading.Lock()

    def folder(self, ref: str | None) -> Path:
        if not ref or not FOLDER.fullmatch(ref):
            raise wf.WorkflowError(f"not a project folder: {ref!r} (projects/<name> or private/<name>)")
        return self.root / ref

    def view(self, ref: str) -> dict:
        with self.lock:
            return self._view(ref)

    @staticmethod
    def kind(folder: Path) -> str:
        return "code" if code.is_code(folder) else "plate" if plate.is_plate(folder) else "image"

    def _view(self, ref: str) -> dict:
        folder = self.folder(ref)
        layer = KINDS[self.kind(folder)][0]
        v = layer.view(layer.load(folder))
        v["folder"] = ref
        return v

    def run(self, ref: str, op: str, args: dict) -> dict:
        folder = self.folder(ref)
        layer, ops = KINDS[self.kind(folder)]
        if op not in ops:
            raise wf.WorkflowError(f"unknown operation '{op}' ({', '.join(ops)})")
        with self.lock:
            result = ops[op](layer.load(folder), **{**args, "by": "app"})
            return {"result": result, "view": self._view(ref)}

    def settings(self, change: dict | None = None) -> dict:
        """The machine settings, after one change if one is given."""
        with self.lock:
            if change is None:
                return settings.overview()
            unknown = set(change) - {"scope", "name", "key", "value", "reset"}
            if unknown:
                raise wf.WorkflowError(f"unknown settings fields: {', '.join(sorted(unknown))}")
            # missing fields arrive as None: settings.change refuses them
            scope, name, key = (cast(str, change.get(k)) for k in ("scope", "name", "key"))
            return settings.change(scope, name, key, change.get("value"), bool(change.get("reset")))

    def object_svg(self, ref: str, name: str) -> tuple[bytes, str]:
        """The SVG and a file name: a code project's object, or an image project's layer."""
        with self.lock:
            folder = self.folder(ref)
            if plate.is_plate(folder):
                raise wf.WorkflowError("a plate project has no layers or redrawable objects")
            if not code.is_code(folder):
                p = wf.load(folder)
                return wf.layer_svg(p, name).encode(), wf.slug(p.layer(name).name)
            cp = code.load(folder)
            code.override_path(cp, name)  # a valid name
            return code.object_svg(code.run_job(cp), name).encode(), name

    def add_motif(self, ref: str, library: str, name: str, data: bytes) -> dict:
        self.folder(ref)  # a project folder, before anything is written
        with self.lock:
            result = wf.add_motif(library, name or "", data, by="app")
            return {"result": result, "view": self._view(ref)}

    def load_object(self, ref: str, name: str, data: bytes, source: str | None) -> dict:
        with self.lock:
            folder = self.folder(ref)
            source = Path(source).name if source else None
            if plate.is_plate(folder):
                raise wf.WorkflowError("a plate project has no layers or redrawable objects")
            if code.is_code(folder):
                result = code.import_object(code.load(folder), name, data, by="app", source=source)
            else:
                result = wf.import_layer(wf.load(folder), name, data, by="app", source=source)
            return {"result": result, "view": self._view(ref)}

    def new(self, ref: str, width: float | None = None, kind: str = "image", **stock) -> dict:
        with self.lock:
            if kind == "plate":
                unknown = set(stock) - {"length", "material", "thickness", "machine"}
                if unknown:
                    raise wf.WorkflowError(f"unknown plate fields: {', '.join(sorted(unknown))}")
                plate.create(self.folder(ref), width=width, by="app", **stock)
            elif kind == "image":
                wf.create(self.folder(ref), width=width, by="app")
            else:
                raise wf.WorkflowError(f"no project kind {kind!r} (image or plate)")
            return {"result": {"step": "new", "message": f"new {kind} project {ref}"}, "view": self._view(ref)}

    def image(self, ref: str, name: str, data: bytes) -> dict:
        suffix = Path(name).suffix.lower()
        if suffix not in wf.IMAGE_TYPES:
            raise wf.WorkflowError(f"not an image file: {name!r} (png, jpg, gif, bmp, webp, tiff)")
        with self.lock, tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"upload{suffix}"
            src.write_bytes(data)
            folder = self.folder(ref)
            if plate.is_plate(folder):
                raise wf.WorkflowError("a plate project takes motifs, text and shapes, not an image")
            p = wf.load(folder)
            result = wf.set_image(p, src, by="app", name=Path(name).name)
            return {"result": result, "view": self._view(ref)}

    def file(self, rel: str) -> Path | None:
        """A file inside a project folder, or None."""
        parts = rel.split("/", 2)
        if len(parts) < 3:
            return None
        try:
            folder = self.folder("/".join(parts[:2])).resolve()
        except wf.WorkflowError:
            return None
        path = (folder / parts[2]).resolve()
        if folder not in path.parents or not path.is_file():
            return None
        return path


def handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet: only errors are printed
            pass

        def send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def reply(self, obj, code: int = 200) -> None:
            self.send(code, json.dumps(obj).encode(), "application/json")

        def guard(self, fn):
            try:
                self.reply(fn())
            except InputError as e:   # input that cannot be made: the finding line, no traceback
                self.reply({"error": str(e)}, 400)
            except (ValueError, KeyError, TypeError, FileNotFoundError, OSError) as e:
                # a request the app cannot read; logged with its traceback, as it may also be a bug
                traceback.print_exc()
                msg = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
                self.reply({"error": str(msg)}, 400)
            except Exception as e:  # report, don't crash the server
                traceback.print_exc()
                self.reply({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_GET(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/":
                return self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/guide":
                return self.send(200, GUIDE_PAGE.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/api/guide":
                return self.guard(guide.view)
            if url.path == "/api/projects":
                return self.guard(lambda: {"projects": sorted(wf.projects(app.root) + code.projects(app.root)
                                                              + plate.projects(app.root),
                                                              key=lambda p: (p["private"], p["folder"]))})
            if url.path == "/api/object":
                try:
                    body, fname = app.object_svg(q.get("project"), q.get("name"))
                except (wf.WorkflowError, ValueError, OSError) as e:
                    return self.reply({"error": str(e)}, 400)
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}.svg"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if url.path == "/api/settings":
                return self.guard(app.settings)
            if url.path == "/api/view":
                return self.guard(lambda: app.view(q.get("project")))
            if url.path.startswith("/files/"):
                path = app.file(unquote(url.path.removeprefix("/files/")))
                if path is None:
                    return self.send(404, b"not found", "text/plain")
                ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if path.suffix in TEXT and not ctype.startswith(("image/", "text/html")):
                    ctype = "text/plain"
                if ctype.startswith("text/") or ctype == "image/svg+xml":
                    ctype += "; charset=utf-8"
                return self.send(200, path.read_bytes(), ctype)
            self.send(404, b"not found", "text/plain")

        def do_POST(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                return self.reply({"error": f"too large: {n / 1e6:.0f} MB (at most {MAX_UPLOAD // 2**20} MB)"}, 413)
            body = self.rfile.read(n)
            if url.path == "/api/image":
                return self.guard(lambda: app.image(q.get("project"), q.get("name", "image.png"), body))
            if url.path == "/api/motif":
                if n > MAX_SVG:
                    return self.reply({"error": f"too large for an SVG: {n / 1e6:.0f} MB"}, 413)
                return self.guard(lambda: app.add_motif(q.get("project"), q.get("library"), q.get("name"), body))
            if url.path == "/api/object":
                if n > MAX_SVG:
                    return self.reply({"error": f"too large for an SVG: {n / 1e6:.0f} MB"}, 413)
                return self.guard(lambda: app.load_object(q.get("project"), q.get("name"), body, q.get("file")))
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self.reply({"error": "the request is not JSON"}, 400)
            if url.path == "/api/run":
                return self.guard(lambda: app.run(data.get("project"), data.get("op"), data.get("args") or {}))
            if url.path == "/api/new":
                return self.guard(lambda: app.new(data.pop("folder", None), data.pop("width", None),
                                                  data.pop("kind", "image"), **data))
            if url.path == "/api/settings":
                return self.guard(lambda: app.settings(data))
            self.reply({"error": "not found"}, 404)

    return Handler


def serve(port: int = 8765, root: Path = ROOT, tries: int = 20) -> ThreadingHTTPServer:
    """A server on 127.0.0.1, on `port` or the next free one. Call serve_forever() on it."""
    app = App(root)
    for k in range(tries):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port + k), handler(app))
            server.daemon_threads = True
            return server
        except OSError:
            continue
    raise OSError(f"no free port in {port}..{port + tries - 1}")
