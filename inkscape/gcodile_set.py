#!/usr/bin/env python3
"""Extensions > G-Codile > 1 Set machining for selection: the Machining window, opened on the shapes' own setting."""
import gcodile_common as gc
import gcodile_machining
import gcodile_window
import inkex

NOT_SET = "Machining not set. Fix this and try again:"
HELP = ("Select one or more shapes, pick what the router should do, press Apply. The shape gets a coloured outline "
        "as a hint: red cut out, orange hole, blue pocket, green engrave, purple V-carve, grey not machined. "
        "Texts must be converted first: Path > Object to Path.\n\n"
        "V-carve: a V-bit carves the filled area of a closed shape, deeper where the shape is wider, up to the "
        "depth you set (at most what the V-bit cuts). Where the shape is wider than that, the flat cutter of Make "
        "clears the floor first, unless you switch that off. Make then writes one router file per cutter: the flat "
        "cutter's first, then the V-bit's.")
NO_ENGINE = ("V-carve needs the gcodile program, which was not found: run inkscape/install.sh again, or set the "
             "GCODILE environment variable to the gcodile program.")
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

    def vcarve_choice(self, shapes):
        """(the V-bits to offer, '' or the sentence why V-carve cannot be chosen for this selection)."""
        try:
            page = gc.page_mm(self.svg)
        except gc.Refused:
            page = None
        why = next((w for w in (gc.carvable(el, page) for el in shapes) if w), "")
        info = gc.engine()
        if info is None:
            return [], why or (gc.UPDATE if gc.program() else NO_ENGINE)
        vbits = [{"id": b["id"], "name": gc.cutter_name(b["id"]), "usable_depth": b["usable_depth"]}
                 for b in info.get("vbits", [])]
        return vbits, why

    def effect(self):
        if not self.svg.selection:
            return self.report(NOT_SET, ["Select the shapes first, then choose their machining."], False)
        shapes, refused = gc.shapes_in(list(self.svg.selection.values()))
        if not shapes:
            return self.report(NOT_SET, refused or ["Nothing in the selection can be machined."], False)
        current = [(*gc.machining_of(el), *gc.vcarve_of(el)) for el in shapes]
        rows = [{"label": gc.label(el), "kind": kind, "depth": depth, "bit": bit, "clear": clear,
                 "said": gc.describe(kind, depth, bit, clear)}
                for el, (kind, depth, bit, clear) in zip(shapes, current)]
        vbits, off = self.vcarve_choice(shapes)
        try:
            ans = gcodile_machining.ask(rows, gc.CHOICES, HELP, vbits, off)
        except gcodile_machining.NoWindow:
            raise inkex.AbortExtension(NO_WINDOW) from None
        if ans is None:   # Cancel or closed: the drawing stays as it is, so Inkscape gets nothing back
            return
        for el, target in zip(shapes, gc.targets(current, ans.get("kind"), ans.get("depth"), ans["fallback"],
                                                 ans.get("bit"), ans.get("clear"))):
            if target:
                gc.set_machining(el, *target)
        if refused:
            self.report("Machining set, except for these. Fix them and set it again:", refused, True)


if __name__ == "__main__":
    SetMachining().run()
