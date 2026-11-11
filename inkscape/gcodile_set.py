#!/usr/bin/env python3
"""Extensions > G-Codile > 1 Set machining for selection."""
import gcodile_common as gc
import gcodile_window
import inkex

NOT_SET = "Machining not set. Fix this and try again:"


class SetMachining(inkex.EffectExtension):
    def add_arguments(self, pars):
        pars.add_argument("--tab")
        pars.add_argument("--kind", default="cut_out")
        pars.add_argument("--depth", type=float, default=3.0)

    def report(self, headline, reasons, done):
        """Problems in the result window; the plain message when it cannot open. Nothing set: an abort."""
        sections = [("", reasons)]
        if gcodile_window.show(headline, None, sections):
            return
        text = gc.as_text(headline, None, sections)
        if not done:
            raise inkex.AbortExtension(text)
        self.msg(text)

    def effect(self):
        if not self.svg.selection:
            return self.report(NOT_SET, ["Select the shapes first, then choose their machining."], False)
        kind = self.options.kind
        if kind != "none" and gc.KINDS[kind][2] and self.options.depth <= 0:
            return self.report(NOT_SET, ["Enter a depth above 0 mm for Pocket and Engrave."], False)
        shapes, refused = gc.shapes_in(list(self.svg.selection.values()))
        for el in shapes:
            gc.set_machining(el, kind, self.options.depth)
        if not shapes:
            return self.report(NOT_SET, refused or ["Nothing in the selection can be machined."], False)
        if refused:
            self.report("Machining set, except for these. Fix them and set it again:", refused, True)

if __name__ == "__main__":
    SetMachining().run()
