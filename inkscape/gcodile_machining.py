"""The Machining window of "1 Set machining for selection" (GTK 3 through gi, as Inkscape ships it).

`ask()` runs the window as its own process and waits until it is closed, so Inkscape waits too: the extension
writes the answer into the drawing afterwards. The window opens on what the selected shapes are set to now; a
mixed selection shows as mixed, and the answer names only what the user changed.

The window process is this file run as a program: `gcodile_machining.py <request.json>`. It reads the request
(the shapes, the choices, the help text) and prints one line of JSON: {"kind", "depth", "fallback"} after Apply,
{"cancel": true} after Cancel or closing the window. It prints nothing when no window can open (no gi, no display).
Its error output is dropped, so GTK warnings never reach Inkscape's error dialog.
"""
import contextlib
import json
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


def ask(shapes, choices, help_text):
    """Show the window for `shapes` ([{"label", "kind", "depth", "said"}]) and wait until it is closed.

    Returns the answer of Apply ({"kind", "depth", "fallback"}) or None for Cancel; raises NoWindow when no window
    opened."""
    fd, request = tempfile.mkstemp(prefix="gcodile-machining-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"shapes": shapes, "choices": choices, "help": help_text}, f)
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


def answer(start_kind, start_depth, chosen_kind, value):
    """What Apply hands back: only what differs from what the window opened on, None for unchanged."""
    value = round(value, 1)
    return {"kind": chosen_kind if chosen_kind and chosen_kind != start_kind else None,
            "depth": value if value != start_depth else None, "fallback": value}


def changed(ans) -> bool:
    return ans["kind"] is not None or ans["depth"] is not None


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
    kind0, depth0, depths = start(shapes)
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
    if kind0 is None:
        hidden.set_active(True)
    if kind0 is None and len(shapes) > 1 and any(s["kind"] is not None for s in shapes):
        mixed = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
        mixed.set_markup("<small>Pick one to set it on all of them; leave it empty and each shape keeps its "
                         "own.</small>")
        box.pack_start(mixed, False, False, 0)

    depth_row = Gtk.Box(spacing=8)
    depth_row.pack_start(Gtk.Label(label="Depth in mm (Pocket and Engrave):", xalign=0), False, False, 0)
    spin = Gtk.SpinButton.new_with_range(0.1, 100, 0.1)
    spin.set_digits(1)
    spin.set_value(depth0)
    depth_row.pack_end(spin, False, False, 0)
    box.pack_start(depth_row, False, False, 0)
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
        return answer(kind0, depth0, chosen(), spin.get_value())

    def update(*_a):
        kind = chosen()
        apply.set_sensitive(changed(current()))
        spin.set_sensitive(needs_depth[kind] if kind else any(needs_depth.get(s["kind"], False) for s in shapes))

    for radio in radios.values():
        radio.connect("toggled", update)
    spin.connect("value-changed", update)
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
