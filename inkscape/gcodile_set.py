#!/usr/bin/env python3
"""Extensions > G-Codile > 1 Set machining for selection: the Machining window, opened on the shapes' own setting."""
import gcodile_common as gc
import gcodile_machining
import gcodile_window
import inkex

NOT_SET = "Machining not set. Fix this and try again:"
HELP = ("Select one or more shapes, pick what the router should do, press Apply. The shape gets a coloured outline "
        "as a hint: red cut out, orange hole, blue pocket, green engrave, grey not machined. Texts must be "
        "converted first: Path > Object to Path.")
NO_WINDOW = ("The Machining window could not open, so nothing was changed. It needs a display and GTK 3 for "
             "Python (gi), which Inkscape ships on Linux.")


class SetMachining(inkex.EffectExtension):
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
        shapes, refused = gc.shapes_in(list(self.svg.selection.values()))
        if not shapes:
            return self.report(NOT_SET, refused or ["Nothing in the selection can be machined."], False)
        current = [gc.machining_of(el) for el in shapes]
        rows = [{"label": gc.label(el), "kind": kind, "depth": depth, "said": gc.describe(kind, depth)}
                for el, (kind, depth) in zip(shapes, current)]
        try:
            ans = gcodile_machining.ask(rows, gc.CHOICES, HELP)
        except gcodile_machining.NoWindow:
            raise inkex.AbortExtension(NO_WINDOW) from None
        if ans is None:   # Cancel or closed: the drawing stays as it is, so Inkscape gets nothing back
            return
        for el, target in zip(shapes, gc.targets(current, ans.get("kind"), ans.get("depth"), ans["fallback"])):
            if target:
                gc.set_machining(el, *target)
        if refused:
            self.report("Machining set, except for these. Fix them and set it again:", refused, True)


if __name__ == "__main__":
    SetMachining().run()
