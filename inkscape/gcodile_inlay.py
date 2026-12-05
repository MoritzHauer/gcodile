#!/usr/bin/env python3
"""Extensions > G-Codile > V-inlay: make pocket and plug files…"""
import json
import os
import subprocess
import tempfile

import gcodile_common as gc
import gcodile_inlay_common as ic
import gcodile_window
import inkex


class MakeInlay(inkex.EffectExtension):
    def add_arguments(self, pars):
        pars.add_argument("--tab")
        pars.add_argument("--action", default="make")
        for field, default in (("base_thickness", 0), ("plug_thickness", 0), ("pocket_depth", 0),
                               ("glue_gap", 0.2), ("backing_gap", 1.0), ("plug_face_depth", 0)):
            pars.add_argument("--" + field, type=float, default=default)
        pars.add_argument("--vbit", default="v-30deg-1f")
        pars.add_argument("--clear_tool", default="flat-4mm-2f")
        pars.add_argument("--machine", default="shapeoko-3-xxl")
        pars.add_argument("--around_plug", default="cut_out")
        for field, default in (("clearing", True), ("allow_long_job", False)):
            pars.add_argument("--" + field, type=inkex.Boolean, default=default)
        pars.add_argument("--out_dir", default="")

    changed = False

    def has_changed(self, ret):
        return self.changed   # only an added outline changes the drawing

    def report(self, headline, picture, sections, folder=None):
        if not gcodile_window.show(headline, picture, sections, folder):
            message = gc.as_text(headline, picture, sections)
            if headline in (ic.NOT_MADE, ic.OUTLINE_NOT_MADE):
                raise inkex.AbortExtension(message)
            self.msg(message)

    def not_made(self, reasons, out=None, cleanup=True):
        if out and cleanup:
            ic.clear(out)
        self.report(ic.NOT_MADE, None, [("Fix these and try again", ic.refusal_rows(reasons))], out)

    def run_command(self, data, args):
        """Run gcodile on a temporary pair.json: (process, parsed answer); raises Refused if it cannot run."""
        prog = gc.program()
        if not prog:
            raise gc.Refused("The gcodile program was not found. Run inkscape/install.sh again, or set the "
                             "GCODILE environment variable to the gcodile program.")
        fd, pair = tempfile.mkstemp(prefix="gcodile-inlay-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            try:
                run = subprocess.run([prog, "inlay", pair, *args], capture_output=True, text=True, env=gc.engine_env())
            except OSError as e:
                raise gc.Refused(f"The gcodile program could not be run: {e}") from e
        finally:
            os.remove(pair)
        return run, gc.parse_result(run.stdout)

    def outline(self):
        """Add the outline this V-bit can make above each selected drawing; makes no router files."""
        restore = ic.as_written(self.svg)
        try:
            data, sources = ic.outline_data(self.svg, list(self.svg.selection.values()), vars(self.options))
            run, answer = self.run_command(data, ["--outline", "--json"])
        except gc.Refused as e:
            return self.report(ic.OUTLINE_NOT_MADE, None, [("Fix these and try again", ic.refusal_rows(e.reasons))])
        if not isinstance(answer, dict) or not isinstance(answer.get("shapes"), list):
            return self.report(ic.OUTLINE_NOT_MADE, None, [("Fix these and try again", [
                f"gcodile did not answer. Re-run the G-Codile installer for this version. "
                f"{run.stderr.strip()[-1500:]}"])])
        added = ic.add_outlines(self.svg, answer, sources, answer.get("tip_mm", 0))
        restore()
        self.changed = bool(added)
        self.report(*ic.outline_report(answer, [gc.label(el) for el in added]))

    def effect(self):
        if self.options.action == "outline":
            return self.outline()
        drawing = self.document_path()
        name = os.path.splitext(os.path.basename(drawing))[0] if drawing else "inlay"
        out = os.path.expanduser(self.options.out_dir.strip()) if self.options.out_dir.strip() else (
            os.path.join(os.path.dirname(drawing), name + "-inlay") if drawing else None)
        if out is None:
            return self.not_made(["Save the drawing first, or choose an output folder for the inlay pair."])
        try:
            data = ic.inlay_data(self.svg, list(self.svg.selection.values()), {**vars(self.options), "name": name})
        except gc.Refused as e:
            return self.not_made(e.reasons, out)
        args = ["--out", out, "--json"] + (["--allow-long-job"] if self.options.allow_long_job else [])
        try:
            run, result = self.run_command(data, args)
        except gc.Refused as e:
            return self.not_made(e.reasons, out)
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            return self.not_made([f"gcodile did not answer. {run.stderr.strip()[-1500:]}"], out)
        if not result["ok"]:
            return self.not_made(result["problems"], out, cleanup=False)
        if run.returncode != 0 or not isinstance(result.get("setup"), str):
            return self.not_made(["The inlay result is incomplete. Re-run the G-Codile installer for this version, "
                                  "then try again."], out)
        self.report(*ic.result_report(result, out), out)


if __name__ == "__main__":
    MakeInlay().run()
