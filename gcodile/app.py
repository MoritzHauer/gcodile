"""Local web app for the workflow: `gcodile app` serves app.html and a JSON API on 127.0.0.1.

The API is a thin layer over gcodile.workflow: every request opens the project folder, runs one workflow
function and returns its result together with `workflow.view()`. The page only shows that view and sends the
user's decisions back, so everything it can do, an agent can do with the same functions or the CLI.

  GET  /                                  the app
  GET  /api/projects                      workflow projects under projects/ and private/
  GET  /api/view?project=projects/<name>  everything the app shows for a project
  POST /api/new      {"folder": "projects/<name>", "width": 200}
  POST /api/image?project=...&name=photo.jpg   (body: the image file) - step 1
  POST /api/run      {"project": "...", "op": "<operation>", "args": {...}}
  GET  /files/<projects|private>/<name>/<path>  a file of the project (image, previews, machine files)

Local use only: it binds to 127.0.0.1, serves nothing outside the project folders, and runs one operation
at a time.
"""
from __future__ import annotations

import json
import mimetypes
import re
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import workflow as wf
from .config import ROOT

PAGE = Path(__file__).with_name("app.html")
MAX_UPLOAD = 50 * 1024 * 1024
FOLDER = re.compile(r"(projects|private)/[A-Za-z0-9][A-Za-z0-9._-]*")
OPS = {  # operation -> workflow function; each takes the project first
    "trace": wf.trace, "suggest": wf.suggest, "layer": wf.set_layer, "add_layer": wf.add_layer,
    "remove_layer": wf.remove_layer, "move_layer": wf.move_layer, "assign": wf.assign, "reset_shapes": wf.reset_shapes,
    "settings": wf.set_settings, "simulate": wf.simulate, "export": wf.export,
}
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

    def _view(self, ref: str) -> dict:
        p = wf.load(self.folder(ref))
        v = wf.view(p)
        v["folder"] = ref
        return v

    def run(self, ref: str, op: str, args: dict) -> dict:
        if op not in OPS:
            raise wf.WorkflowError(f"unknown operation '{op}' ({', '.join(OPS)})")
        with self.lock:
            p = wf.load(self.folder(ref))
            result = OPS[op](p, **{**args, "by": "app"})
            return {"result": result, "view": self._view(ref)}

    def new(self, ref: str, width: float | None = None) -> dict:
        with self.lock:
            wf.create(self.folder(ref), width=width, by="app")
            return {"result": {"step": "new", "message": f"new project {ref}"}, "view": self._view(ref)}

    def image(self, ref: str, name: str, data: bytes) -> dict:
        suffix = Path(name).suffix.lower()
        if suffix not in wf.IMAGE_TYPES:
            raise wf.WorkflowError(f"not an image file: {name!r} (png, jpg, gif, bmp, webp, tiff)")
        with self.lock, tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"upload{suffix}"
            src.write_bytes(data)
            p = wf.load(self.folder(ref))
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
            except (wf.WorkflowError, ValueError, KeyError, TypeError, FileNotFoundError, OSError) as e:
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
            if url.path == "/api/projects":
                return self.guard(lambda: {"projects": wf.projects(app.root)})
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
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self.reply({"error": "the request is not JSON"}, 400)
            if url.path == "/api/run":
                return self.guard(lambda: app.run(data.get("project"), data.get("op"), data.get("args") or {}))
            if url.path == "/api/new":
                return self.guard(lambda: app.new(data.get("folder"), data.get("width")))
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
