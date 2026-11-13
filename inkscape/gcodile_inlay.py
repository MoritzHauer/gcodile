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
        for field, default in (("base_thickness", 0), ("plug_thickness", 0), ("pocket_depth", 0),
                               ("glue_gap", 0.2), ("backing_gap", 1.0)):
            pars.add_argument("--" + field, type=float, default=default)
        pars.add_argument("--vbit", default="v-30deg-1f")
        pars.add_argument("--clear_tool", default="flat-4mm-2f")
        pars.add_argument("--machine", default="shapeoko-3-xxl")
        for field, default in (("clearing", True), ("cut_carrier", True), ("allow_long_job", False)):
            pars.add_argument("--" + field, type=inkex.Boolean, default=default)
        pars.add_argument("--out_dir", default="")

    def has_changed(self, ret):
        return False

    def report(self, headline, picture, sections, folder=None):
        if not gcodile_window.show(headline, picture, sections, folder):
            message = gc.as_text(headline, picture, sections)
            if headline == ic.NOT_MADE:
                raise inkex.AbortExtension(message)
            self.msg(message)

    def not_made(self, reasons, out=None, cleanup=True):
        if out and cleanup:
            ic.clear(out)
        self.report(ic.NOT_MADE, None, [("Fix these and try again", [gc.reason(p) for p in reasons])], out)

    def effect(self):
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
        prog = gc.program()
        if not prog:
            return self.not_made(["The gcodile program was not found. Run inkscape/install.sh again, or set "
                                  "the GCODILE environment variable to the gcodile program."], out)
        fd, pair = tempfile.mkstemp(prefix="gcodile-inlay-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            args = [prog, "inlay", pair, "--out", out, "--json"]
            if self.options.allow_long_job:
                args.append("--allow-long-job")
            try:
                run = subprocess.run(args, capture_output=True, text=True)
            except OSError as e:
                return self.not_made([f"The gcodile program could not be run: {e}"], out)
        finally:
            os.remove(pair)
        result = gc.parse_result(run.stdout)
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
