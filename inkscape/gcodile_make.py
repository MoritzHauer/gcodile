#!/usr/bin/env python3
"""Extensions > G-Codile > 2 Make and check router file."""
import json
import os
import tempfile

import gcodile_common as gc
import gcodile_progress
import gcodile_window
import inkex

CANCELLED = "Cancelled. Nothing was made."


class MakeRouterFile(inkex.EffectExtension):
    def add_arguments(self, pars):
        pars.add_argument("--tab")
        pars.add_argument("--thickness", type=float, default=0.0)
        pars.add_argument("--cutter", default="flat-4mm-2f")
        pars.add_argument("--machine", default="shapeoko-3-xxl")
        pars.add_argument("--tabs", type=inkex.Boolean, default=True)
        pars.add_argument("--air_frame", type=inkex.Boolean, default=False)
        pars.add_argument("--out_dir", default="")

    def has_changed(self, ret):
        return False   # making the router file never changes the drawing

    def out_dir(self):
        """The output folder, or None for an unsaved drawing without one."""
        if self.options.out_dir.strip():
            return os.path.expanduser(self.options.out_dir.strip())
        drawing = self.document_path()
        if not drawing:
            return None
        stem = os.path.splitext(os.path.basename(drawing))[0]
        return os.path.join(os.path.dirname(drawing), f"{stem}-router")

    def name(self):
        drawing = self.document_path()
        return os.path.splitext(os.path.basename(drawing))[0] if drawing else "router"

    def report(self, headline, picture, sections, folder=None):
        if not gcodile_window.show(headline, picture, sections, folder):
            text = gc.as_text(headline, picture, sections)
            if headline == gc.NOT_MADE:
                raise inkex.AbortExtension(text)
            self.msg(text)

    def not_made(self, reasons, out=None, picture=None, created=False):
        if out and os.path.isdir(out) and picture is None:
            gc.clear(out, gc.safe_name(self.name()))   # no file of an earlier run may look current
        if created and os.path.isdir(out) and not os.listdir(out):
            os.rmdir(out)   # a folder this run made and left empty goes again
        self.report(*gc.not_made_report(reasons, picture))

    def effect(self):
        out = self.out_dir()
        if self.options.thickness <= 0:
            return self.not_made(["Enter the thickness of your board in mm: measure it, and enter what you "
                                  "measured."], out)
        if out is None:
            return self.not_made(["Save the drawing first: the router file goes into a folder beside it. Or "
                                  "choose an output folder."])
        try:
            data = gc.job_data(self.svg, self.name(), self.options.thickness, self.options.cutter,
                               self.options.machine, self.options.tabs, self.options.air_frame)
        except gc.Refused as e:
            return self.not_made(e.reasons, out)
        prog = gc.program()
        if not prog:
            return self.not_made(["The gcodile program was not found. Run inkscape/install.sh again, or set the "
                                  "GCODILE environment variable to the gcodile program."], out)
        # the handshake: which job.json versions the engine reads, and whether it tells its progress
        info = gc.engine(prog)
        if data["version"] > 1 and not gc.reads(info, data["version"]):
            return self.not_made([gc.UPDATE], out)
        created = not os.path.isdir(out)
        os.makedirs(out, exist_ok=True)
        fd, job_file = tempfile.mkstemp(prefix="gcodile-job-", suffix=".json")   # the engine's input, not an output
        progress = bool(info and info.get("progress"))
        cmd = [prog, "package", job_file, "--out", out, *(["--progress"] if progress else [])]
        names = {c: gc.cutter_name(c) for c in [data["cutter"], *(op.get("bit") for op in data["operations"])] if c}
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            run = gcodile_progress.run(cmd, names, progress, gc.engine_env())
        finally:
            os.remove(job_file)
        if run.cancelled:   # nothing this run wrote may stay or look made
            gc.clear(out, gc.safe_name(self.name()))
            if created and os.path.isdir(out) and not os.listdir(out):
                os.rmdir(out)
            return self.report(CANCELLED, None, [("", ["You stopped gcodile before it was done. No router file was "
                                                        "made, and what it had written so far was removed."])])
        result = gc.parse_result(run.stdout)
        if result is None:
            return self.not_made([f"gcodile did not answer. {run.stderr.strip()[-1500:]}"], out, created=created)
        if not result["ok"]:
            files = result.get("files", {})
            return self.not_made(result["errors"], out, files.get("milled") or files.get("preview") or "",
                                 created=created)
        self.report(*gc.ready_report(result, data, out), folder=out)


if __name__ == "__main__":
    MakeRouterFile().run()
