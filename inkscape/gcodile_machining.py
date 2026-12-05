"""The Machining window of "1 Set machining for selection" (GTK 3 through gi, as Inkscape ships it).

`ask()` runs the window as its own process and waits until it is closed, so Inkscape waits too: the extension
writes the answer into the drawing afterwards. The window opens on what the selected shapes are set to now; a
mixed selection shows as mixed, and the answer names only what the user changed.

The window process is this file run as a program: `gcodile_machining.py <request.json>`. It reads the request
(the shapes, the choices, the help text, the V-bits the engine knows and why V-carve cannot be chosen, if so)
and prints one line of JSON: {"kind", "depth", "fallback", "bit", "clear"} after Apply,
{"cancel": true} after Cancel or closing the window. It prints nothing when no window can open (no gi, no display).
Its error output is dropped, so GTK warnings never reach Inkscape's error dialog.
"""
import contextlib
import json
import math
import os
import subprocess
import sys
import tempfile

DEFAULT_DEPTH = 3.0   # mm: what the depth field shows when no selected shape has a depth (the old dialog's default)
WAITS = "Inkscape waits while this window is open."
INLAY = ("V-inlay is not a setting of one shape: it makes two boards. "
         "Use Extensions > G-Codile > V-inlay: make pocket and plug files.")


class NoWindow(Exception):
    """The window could not open."""


def ask(shapes, choices, help_text, vbits=(), vcarve_off=""):
    """Show the window for `shapes` ([{"label", "kind", "depth", "said", "bit", "clear"}]) and wait until it is
    closed. `vbits` ([{"id", "name", "usable_depth"}]) are the V-bits to pick from; `vcarve_off`, when not empty,
    is the sentence why V-carve cannot be chosen.

    Returns the answer of Apply ({"kind", "depth", "fallback", "bit", "clear"}) or None for Cancel; raises NoWindow
    when no window opened."""
    fd, request = tempfile.mkstemp(prefix="gcodile-machining-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"shapes": shapes, "choices": choices, "help": help_text, "vbits": list(vbits),
                   "vcarve_off": vcarve_off}, f)
    try:
        run = subprocess.run([sys.executable, _program(), request], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    except OSError as e:
        raise NoWindow(str(e)) from e
    finally:
        _remove(request)
    try:
        answer = json.loads(run.stdout.decode("utf-8").strip().splitlines()[-1])
    except (IndexError, ValueError, UnicodeDecodeError):
        raise NoWindow(f"the window program ended with code {run.returncode}") from None
    if not isinstance(answer, dict) or answer.get("cancel"):
        return None
    return answer


def _program() -> str:
    return os.environ.get("GCODILE_MACHINING") or os.path.abspath(__file__)   # a stand-in for tests


def _remove(path):
    with contextlib.suppress(OSError):
        os.remove(path)


def start(shapes):
    """(kind, depth, depths) the window opens on. kind is the selection's common kind, None when the shapes are not
    set or set differently; depth is the common depth, else the first one; depths lists the different depths."""
    kinds = {s["kind"] for s in shapes}
    kind = next(iter(kinds)) if len(kinds) == 1 else None
    depths = []
    for s in shapes:
        if s["depth"] is not None and s["depth"] not in depths:
            depths.append(s["depth"])
    return kind, depths[0] if depths else DEFAULT_DEPTH, depths


def start_vcarve(shapes):
    """(bit, clear) the V-carve fields open on: the selection's common V-bit and floor clearing, None for either
    when the shapes are not all set alike (a shape that is not V-carve has neither, so it makes them mixed)."""
    bits = {s.get("bit") for s in shapes}
    clears = {s.get("clear") for s in shapes}
    return (next(iter(bits)) if len(bits) == 1 else None), (next(iter(clears)) if len(clears) == 1 else None)


def answer(start_kind, start_depth, chosen_kind, value, start_bit=None, bit=None, start_clear=None, clear=None):
    """What Apply hands back: only what differs from what the window opened on, None for unchanged. `bit` is the
    chosen V-bit (None: none chosen), `clear` the floor-clearing box (None: still mixed)."""
    value = round(value, 1)
    return {"kind": chosen_kind if chosen_kind and chosen_kind != start_kind else None,
            "depth": value if value != start_depth else None, "fallback": value,
            "bit": bit if bit and bit != start_bit else None,
            "clear": clear if clear is not None and clear != start_clear else None}


def changed(ans) -> bool:
    return any(ans.get(k) is not None for k in ("kind", "depth", "bit", "clear"))


def needs_bit(shapes, ans) -> bool:
    """Whether Apply would make a shape V-carve that has no V-bit of its own while none is chosen."""
    if ans.get("bit"):
        return False
    return any((ans.get("kind") or s["kind"]) == "vcarve" and not s.get("bit") for s in shapes)


def limit(usable: float) -> float:
    """The largest depth the field allows for a V-bit that cuts `usable` mm deep: rounded down to 0.1 mm."""
    return math.floor(usable * 10 + 1e-9) / 10


def deepest(most: float, picked: bool, depths) -> float:
    """The depth field's upper end for a V-bit that allows `most` mm. `picked`: the user chose V-carve or this V-bit
    in the window, so a deeper number is clamped to `most`. Otherwise the shapes' stored `depths` are never changed
    here (a deeper one is the engine's finding), but nothing deeper than the V-bit, or than they are, can be entered."""
    return most if picked else max([most, *depths])


def bit_wording(b) -> str:
    return f"{b['name']} ({b['id']})"


def heading(shapes, kind) -> str:
    n = len(shapes)
    text = f"Selected: {n} shape{'s' if n != 1 else ''}"
    if n > 1 and kind is None and any(s["kind"] is not None for s in shapes):
        text += " with different settings"
    return text


def window(request, done) -> bool:
    """Build the window and run it until it is closed; `done(answer or None)` is called once. False: no window."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk, Pango
    except (ImportError, ValueError):
        return False
    ok, _ = Gtk.init_check(None)
    if not ok:
        return False
    esc = GLib.markup_escape_text
    shapes, choices = request["shapes"], request["choices"]
    vbits, vcarve_off = request.get("vbits") or [], request.get("vcarve_off") or ""
    kind0, depth0, depths = start(shapes)
    bit0, clear0 = start_vcarve(shapes)
    needs_depth = {c[0]: c[3] for c in choices}

    win = Gtk.Window(title="G-Codile: Machining")
    win.set_default_size(560, -1)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_keep_above(True)
    result = {"answer": None}

    def finish(ans):
        result["answer"] = ans
        win.destroy()

    win.connect("destroy", lambda *_a: (done(result["answer"]), Gtk.main_quit()))

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=14)
    head = Gtk.Label(xalign=0)
    head.set_markup(f"<b>{esc(heading(shapes, kind0))}</b>")
    box.pack_start(head, False, False, 0)

    grid = Gtk.Grid(column_spacing=24, row_spacing=4, margin_start=6)
    for col, text in enumerate(("Shape", "Set to now")):
        lab = Gtk.Label(xalign=0)
        lab.set_markup(f"<small><b>{text}</b></small>")
        grid.attach(lab, col, 0, 1, 1)
    colour = {c[0]: c[2] for c in choices}
    for row, s in enumerate(shapes, start=1):
        mark = f"<span foreground='{colour[s['kind']]}'>■</span> " if s["kind"] in colour else "□ "
        lab = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=40)
        lab.set_markup(mark + esc(s["label"]))
        grid.attach(lab, 0, row, 1, 1)
        grid.attach(Gtk.Label(label=s["said"], xalign=0), 1, row, 1, 1)
    rows = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=170)
    rows.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    rows.add(grid)
    box.pack_start(rows, False, False, 0)

    what = Gtk.Label(xalign=0)
    what.set_markup("<b>What should the router do with the selected shapes?</b>")
    box.pack_start(what, False, False, 0)
    hidden = Gtk.RadioButton()   # active while no choice is made: a shape that is not set shows no kind
    radios = {}
    for value, wording, hint, _depth in choices:
        radio = Gtk.RadioButton.new_from_widget(hidden)
        lab = Gtk.Label()
        lab.set_markup(f"<span foreground='{hint}'>■</span> {esc(wording)}")
        radio.add(lab)
        radio.set_active(value == kind0)
        radios[value] = radio
        box.pack_start(radio, False, False, 0)
        if value == "vcarve" and vcarve_off:
            radio.set_sensitive(kind0 == "vcarve")
            off = Gtk.Label(xalign=0, wrap=True, max_width_chars=70, margin_start=26)
            off.set_markup(f"<small>{esc(vcarve_off)}</small>")
            box.pack_start(off, False, False, 0)
    if kind0 is None:
        hidden.set_active(True)
    if kind0 is None and len(shapes) > 1 and any(s["kind"] is not None for s in shapes):
        mixed = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
        mixed.set_markup("<small>Pick one to set it on all of them; leave it empty and each shape keeps its "
                         "own.</small>")
        box.pack_start(mixed, False, False, 0)

    depth_row = Gtk.Box(spacing=8)
    depth_row.pack_start(Gtk.Label(label="Depth in mm (Pocket, Engrave; V-carve: the deepest):", xalign=0),
                         False, False, 0)
    spin = Gtk.SpinButton.new_with_range(0.1, 100, 0.1)
    spin.set_digits(1)
    spin.set_value(depth0)
    usable = Gtk.Label(xalign=1)
    depth_row.pack_end(spin, False, False, 0)
    depth_row.pack_end(usable, False, False, 0)
    box.pack_start(depth_row, False, False, 0)

    # V-carve: the V-bit and the floor clearing, used only for V-carve shapes
    bit_row = Gtk.Box(spacing=8)
    bit_row.pack_start(Gtk.Label(label="V-bit (V-carve):", xalign=0), False, False, 0)
    combo = Gtk.ComboBoxText()
    for b in vbits:
        combo.append(b["id"], bit_wording(b))
    known = {b["id"]: b for b in vbits}
    if bit0 in known:
        combo.set_active_id(bit0)    # else no entry is active: not set, or mixed
    bit_row.pack_end(combo, False, False, 0)
    box.pack_start(bit_row, False, False, 0)
    bit_note = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
    box.pack_start(bit_note, False, False, 0)
    floor = Gtk.CheckButton(label="Clear the wide floor with the flat cutter of Make (recommended)")
    floor.set_active(clear0 is not False)
    floor.set_inconsistent(clear0 is None and any(s.get("clear") is not None for s in shapes))
    box.pack_start(floor, False, False, 0)
    # the box opens on the shapes' own clearing; on for shapes that are not V-carve yet (what they would get)
    clear_start = clear0 if clear0 is not None else (None if floor.get_inconsistent() else True)
    floor_state = {"value": clear_start}

    def toggled_floor(_b):
        floor.set_inconsistent(False)
        floor_state["value"] = floor.get_active()
        update()
    if len(depths) > 1:
        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
        listed = ", ".join(f"{d:g}" for d in depths)
        note.set_markup(f"<small>Different depths now ({esc(listed)} mm). Each shape keeps its own depth unless "
                        "you change the number.</small>")
        box.pack_start(note, False, False, 0)

    inlay = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
    inlay.set_markup(f"<small>{esc(INLAY)}</small>")
    box.pack_start(inlay, False, False, 0)

    help_label = Gtk.Label(label=request["help"], xalign=0, yalign=0, wrap=True, max_width_chars=70, margin=14)
    tabs = Gtk.Notebook()
    tabs.append_page(box, Gtk.Label(label="Machining"))
    tabs.append_page(help_label, Gtk.Label(label="Help"))

    bar = Gtk.Box(spacing=8, margin=12)
    bar.pack_start(Gtk.Label(label=WAITS, xalign=0), False, False, 0)
    apply = Gtk.Button(label="Apply")
    cancel = Gtk.Button(label="Cancel")
    bar.pack_end(apply, False, False, 0)
    bar.pack_end(cancel, False, False, 0)

    def chosen():
        return next((k for k, r in radios.items() if r.get_active()), None)

    def current():
        return answer(kind0, depth0, chosen(), spin.get_value(), bit0, combo.get_active_id(), clear_start,
                      floor_state["value"])

    def update(*_a):
        kind = chosen()
        carving = kind == "vcarve" or (kind is None and any(s["kind"] == "vcarve" for s in shapes))
        bit = known.get(combo.get_active_id() or "")
        for w in (combo, floor):
            w.set_sensitive(carving)
        if carving and bit:
            most = limit(bit["usable_depth"])
            usable.set_markup(f"<small>this V-bit: at most {most:g}</small>")
            spin.set_range(0.1, deepest(most, kind == "vcarve" and (kind != kind0 or bit["id"] != bit0), depths))
        else:
            usable.set_markup("")
            spin.set_range(0.1, 100)
        ans = current()
        if not vbits and carving:
            bit_note.set_markup(f"<small>{esc(vcarve_off or 'No V-bit is known.')}</small>")
        elif needs_bit(shapes, ans):
            bit_note.set_markup("<small>Pick a V-bit for the shapes that have none.</small>")
        elif carving and combo.get_active_id() is None and len({s.get('bit') for s in shapes}) > 1:
            bit_note.set_markup("<small>Different V-bits now. Each shape keeps its own unless you pick one.</small>")
        else:
            bit_note.set_markup("")
        apply.set_sensitive(changed(ans) and not needs_bit(shapes, ans))
        spin.set_sensitive(needs_depth[kind] if kind else any(needs_depth.get(s["kind"], False) for s in shapes))

    for radio in radios.values():
        radio.connect("toggled", update)
    spin.connect("value-changed", update)
    combo.connect("changed", update)
    floor.connect("toggled", toggled_floor)
    apply.connect("clicked", lambda _b: finish(current()))
    cancel.connect("clicked", lambda _b: finish(None))
    win.connect("key-press-event", lambda _w, ev: ev.keyval == 0xff1b and finish(None) is None)   # Escape
    update()

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    outer.pack_start(tabs, True, True, 0)
    outer.pack_start(Gtk.Separator(), False, False, 0)
    outer.pack_start(bar, False, False, 0)
    win.add(outer)
    win.show_all()
    win.present()
    Gtk.main()
    return True


def main(request_file: str) -> int:
    with open(request_file, encoding="utf-8") as f:
        request = json.load(f)

    def done(ans):
        print(json.dumps(ans if ans is not None else {"cancel": True}), flush=True)

    return 0 if window(request, done) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
