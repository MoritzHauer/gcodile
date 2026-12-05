"""The Settings window of the G-Codile Inkscape extension (GTK 3 through gi, as Inkscape ships it).

Extensions > G-Codile > Settings (`gcodile_settings.py`) starts this file as its own program and returns at once, so
Inkscape stays usable beside it: `gcodile_settings_window.py <gcodile program> <fd>`. The window writes "ok" on the
file descriptor once it is on screen and closes it.

It never imports gcodile: it reads the settings with `gcodile settings` and changes one value at a time with
`gcodile settings set|reset ...`, the same local settings the app's Machine settings tab writes. The engine checks
every value; a refused value comes back as one plain sentence, shown under its field, and nothing is written.

Only one Settings window is open at a time: it notes its process id in a per-user record (`record()`); a second
Settings run sends that window SIGUSR1, and it comes to the front instead of a second window opening.

The functions above `window()` need no display, so tests can call them.
"""
import contextlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile

TABS = (("machine", "Machine"), ("tool", "Cutters and speeds"), ("material", "Materials"))
MEASURES = ("diameter", "flute_length", "shank_diameter", "flutes", "angle", "tip_flat")
SAVED = ("Saved in your local settings. The next Make, V-inlay or Machining window run uses it; a dialog that is "
         "open now picks the change up when you run it again.")
FLAGS = {"VERIFY": "an assumption: measure it and enter what you measured",
         "ESTIMATE": "a rough number: replace it once you know better"}


def engine_env():
    """This environment without Inkscape's PYTHONPATH (as gcodile_common.engine_env)."""
    return {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}


def ask(prog, *args, timeout=60) -> dict:
    """Run `gcodile settings <args>`: {"ok": True, "settings": ...} or {"ok": False, "error": one sentence}."""
    try:
        run = subprocess.run([prog, "settings", *args], capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL, env=engine_env())
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": f"gcodile could not be run: {e}"}
    with contextlib.suppress(ValueError, IndexError):
        answer = json.loads(run.stdout.strip().splitlines()[-1])
        if isinstance(answer, dict) and "ok" in answer:
            return answer
    last = (run.stderr.strip().splitlines() or ["no answer"])[-1]
    return {"ok": False, "error": f"gcodile did not answer as expected: {last}"}


def shown(value, size=None) -> str:
    """A value as the text of its field: 3.175, yes, a size (`size` numbers) as 600 x 1000, a list as 3, 4, 8."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{value:g}"
    if isinstance(value, list):
        return (" x " if size else ", ").join(shown(v) for v in value)
    return str(value)


def entries(overview, tab, all_cutters=False):
    """The entries of a tab: [(name for `gcodile settings set`, title, entry)]. Machine: the mills; cutters: the
    owned cutters of the mills' libraries (all with `all_cutters`); materials: all."""
    if tab == "machine":
        return [(m["id"], m["title"], m) for m in overview["machines"] if m["kind"] == "mill"]
    if tab == "material":
        return [(m["id"], field(m, "title")["value"] if field(m, "title") else m["id"], m)
                for m in overview["materials"]]
    out = []
    for lib in dict.fromkeys(m["tools"] for m in overview["machines"] if m.get("tools")):
        for t in overview["tools"].get(lib) or []:
            if t.get("owned") or all_cutters:
                out.append((f"{t['id']}@{lib}", cutter_title(t), t))
    return out


def field(entry, key):
    return next((f for f in entry["fields"] if f["key"] == key), None)


def cutter_title(t) -> str:
    """V-bit 60 degrees, 3.175 mm (owned) / Flat 4 mm, 2 flutes."""
    v = {f["key"]: f["value"] for f in t["fields"]}
    flutes = v.get("flutes")
    fl = f", {shown(flutes)} flute{'s' if flutes != 1 else ''}" if flutes is not None else ""
    if t.get("type") == "vbit":
        return f"V-bit {shown(v.get('angle'))} degrees{fl}"
    return f"{str(t.get('type', '')).capitalize()} {shown(v.get('diameter'))} mm{fl}"


def groups(entry, tab):
    """The fields of an entry in the sections the window shows them in: [(heading, [field, ...])]."""
    fields = [f for f in entry["fields"] if f["key"] != "type"]
    if tab != "tool":
        return [("", fields)]
    measures = [f for k in MEASURES for f in fields if f["key"] == k]
    out = [("Measurements", measures)]
    for preset in dict.fromkeys(f["key"].split(".")[1] for f in fields if f["key"].startswith("presets.")):
        out.append((f"Speeds for {preset}", [f for f in fields if f["key"].startswith(f"presets.{preset}.")]))
    rest = [f for f in fields if f not in measures and not f["key"].startswith("presets.")]
    return out + ([("Other", rest)] if rest else [])


def info(f) -> str:
    """The plain line under a field: where its value comes from and its note."""
    unit = f" {f['unit']}" if f.get("unit") else ""
    parts = [f"Yours (shipped: {shown(f['base'], f.get('size'))}{unit})." if f["local"] else "Shipped value."]
    if f.get("note") and f["note"] != f.get("flag"):
        parts.append(f["note"].rstrip(".") + ".")
    if f.get("flag"):
        parts.append(f"{f['flag']}: {FLAGS[f['flag']]}.")
    if f.get("allowed"):
        parts.append(f"Allowed: {f['allowed']}.")
    return " ".join(parts)


def vbit(t):
    """The drawing of a V-bit from its current values (mm, y up from the tip): its outline, where the cone reaches
    the cutting diameter, the cutting length and the deepest V-carve. None for an incomplete V-bit."""
    v = {f["key"]: f["value"] for f in t["fields"]}
    try:
        angle, tip, d = float(v["angle"]), float(v.get("tip_flat") or 0), float(v["diameter"])
        length = float(v.get("flute_length") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 < angle < 180 or d <= tip:
        return None
    cone = (d - tip) / (2 * math.tan(math.radians(angle) / 2))
    usable = t.get("usable_depth")
    if usable is None:
        usable = min(length, cone) if length > 0 else cone
    cutting_top = max(cone, length)
    shank = float(v.get("shank_diameter") or d)
    top = cutting_top + max(cutting_top * 0.5, 2.0)
    outline = [(-tip / 2, 0.0), (tip / 2, 0.0), (d / 2, cone), (d / 2, cutting_top), (shank / 2, cutting_top),
               (shank / 2, top), (-shank / 2, top), (-shank / 2, cutting_top), (-d / 2, cutting_top),
               (-d / 2, cone)]
    limit = "the cutting length" if length > 0 and length < cone else "the cutting diameter"
    return {"outline": outline, "cone": cone, "length": length, "usable": float(usable), "diameter": d,
            "tip": tip, "angle": angle, "top": top, "width": max(d, shank), "limit": limit}


def legend(geo):
    """The lines above the V-bit drawing: [(colour, text)]."""
    if geo["limit"] == "the cutting length":
        why = (f"The cutting length ends at {geo['length']:g} mm, before the V reaches its full width "
               f"({round(geo['cone'], 3):g} mm): that limits the depth.")
    else:
        why = (f"The V reaches the cutting diameter at {round(geo['cone'], 3):g} mm deep; it cuts no wider below the "
               "surface, so that limits the depth.")
    return [((0.75, 0.11, 0.16), f"Deepest V-carve: {geo['usable']:g} mm (dashed line)"),
            ((0.2, 0.22, 0.26), f"Cutting diameter {geo['diameter']:g} mm (solid line), V angle {geo['angle']:g} "
                                f"degrees, flat tip {geo['tip']:g} mm"),
            ((0.15, 0.4, 0.75), f"Cutting length {geo['length']:g} mm (bracket)"),
            ((0.37, 0.36, 0.39), why)]


def wrap(text: str, width: int):
    """`text` in lines of at most about `width` characters."""
    out, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > width:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return out + ([line] if line else [])


def record() -> str:
    """The per-user file naming the open Settings window's process."""
    folder = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(folder, f"gcodile-settings-{os.getuid()}.pid")


def recorded():
    with contextlib.suppress(OSError, ValueError), open(record(), encoding="ascii") as f:
        return int(f.read().strip())
    return None


def is_window(pid: int, program: str) -> bool:
    """Whether process `pid` is this window program (`python <program> ...`); False when that cannot be read."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            argv = f.read().split(b"\0")
    except OSError:
        return False
    return len(argv) >= 2 and os.fsdecode(argv[1]) == program


def _remove(path):
    with contextlib.suppress(OSError):
        os.remove(path)


CSS = b"""
.gc-chip-verify { background: #fde7b0; color: #6b4a00; border-radius: 6px; padding: 0 6px; }
.gc-chip-estimate { background: #e3e8f0; color: #2c3e5a; border-radius: 6px; padding: 0 6px; }
.gc-chip-yours { background: #d8efd9; color: #1d5a22; border-radius: 6px; padding: 0 6px; }
.gc-bad { border-color: #c01c28; box-shadow: inset 0 0 0 1px #c01c28; }
.gc-error { color: #c01c28; }
.gc-warning { color: #9c5d00; }
.gc-info { color: #5e5c64; }
"""


def window(prog, ready) -> bool:
    """Build the Settings window and run it until it is closed. False: no window (no gi, no display)."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk
    except (ImportError, ValueError):
        return False
    ok, _ = Gtk.init_check(None)
    if not ok:
        return False
    first = ask(prog)
    if not first["ok"]:
        return False
    esc = GLib.markup_escape_text
    css = Gtk.CssProvider()
    css.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    state = {"overview": first["settings"], "selected": {}, "said": False, "busy": False, "all": False,
             "errors": {}, "last": 0.0}

    win = Gtk.Window(title="G-Codile: Settings")
    screen = Gdk.Screen.get_default()   # wide enough for the cutters page, but never wider than the screen
    win.set_default_size(min(1360, screen.get_width() - 40), min(760, screen.get_height() - 80))
    win.set_position(Gtk.WindowPosition.CENTER)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    head = Gtk.Label(xalign=0, wrap=True, margin=12, max_width_chars=80)
    outer.pack_start(head, False, False, 0)
    bar = Gtk.InfoBar(message_type=Gtk.MessageType.INFO, show_close_button=True)
    bar_text = Gtk.Label(label=SAVED, xalign=0, wrap=True, max_width_chars=80)
    bar.get_content_area().add(bar_text)
    bar.connect("response", lambda b, _r: b.hide())
    bar.set_no_show_all(True)
    outer.pack_start(bar, False, False, 0)
    book = Gtk.Notebook()
    outer.pack_start(book, True, True, 0)
    win.add(outer)

    def set_head():
        folder = state["overview"].get("folder", "")
        head.set_markup("Every value starts as gcodile's shipped value. What you change here is kept in your local "
                        f"settings (<tt>{esc(folder)}</tt>), never in gcodile's own files, and the gcodile app's "
                        "Machine settings tab shows the same values. A change is saved when you press Enter or "
                        "leave the field.")

    pages = {}

    def build_page(tab, label):
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        scroll_list = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll_list.add(listbox)
        left.pack_start(scroll_list, True, True, 0)
        if tab == "tool":
            every = Gtk.CheckButton(label="Also show the cutters you do not have")
            every.connect("toggled", lambda b: (state.update(all=b.get_active()), refill(tab)))
            left.pack_start(every, False, False, 0)
        left.set_size_request(250, -1)
        paned.pack1(left, False, False)
        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        scroll = Gtk.ScrolledWindow()   # scrolls sideways too: the window can be narrowed and never grows by itself
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
        scroll.add(body)
        right.pack_start(scroll, True, True, 0)
        area = Gtk.DrawingArea()
        area.set_size_request(260, -1)
        area.set_no_show_all(True)
        right.pack_start(area, False, False, 8)
        paned.pack2(right, True, False)
        book.append_page(paned, Gtk.Label(label=label))
        pages[tab] = {"list": listbox, "body": body, "area": area, "names": [], "entry": None}
        listbox.connect("row-selected", lambda _lb, row: row is not None and select(tab, row.get_index()))
        area.connect("draw", lambda w, cr: draw(tab, w, cr))

    def refill(tab):
        page = pages[tab]
        lb = page["list"]
        for row in lb.get_children():
            lb.remove(row)
        items = entries(state["overview"], tab, state["all"])
        page["names"] = [n for n, _t, _e in items]
        for name, title, e in items:
            changed = sum(1 for f in e["fields"] if f["local"])
            flags = sum(1 for f in e["fields"] if f.get("flag") == "VERIFY")
            lab = Gtk.Label(xalign=0, margin=6, wrap=True)
            extra = []
            if changed:
                extra.append(f"{changed} yours")
            if flags:
                extra.append(f"{flags} to verify")
            lab.set_markup(f"<b>{esc(title)}</b>\n<small>{esc(name.split('@')[0])}"
                           f"{esc('  ·  ' + ', '.join(extra)) if extra else ''}</small>")
            lb.add(lab)
        lb.show_all()
        names = page["names"]
        if not names:
            show_entry(tab, None)
            return
        want = state["selected"].get(tab)
        index = names.index(want) if want in names else 0
        lb.select_row(lb.get_row_at_index(index))
        select(tab, index)

    def select(tab, index):
        page = pages[tab]
        if index >= len(page["names"]):
            return
        name = page["names"][index]
        state["selected"][tab] = name
        e = next(e for n, _t, e in entries(state["overview"], tab, state["all"]) if n == name)
        show_entry(tab, (name, e))

    def show_entry(tab, item):
        page = pages[tab]
        body = page["body"]
        for child in body.get_children():
            body.remove(child)
        page["entry"] = item
        if item is None:
            body.pack_start(Gtk.Label(label="Nothing here.", xalign=0), False, False, 0)
            body.show_all()
            page["area"].hide()
            return
        name, e = item
        title = Gtk.Label(xalign=0)
        if tab == "tool":
            heading = cutter_title(e)
        elif tab == "material":
            heading = (field(e, "title") or {}).get("value", name)
        else:
            heading = e.get("title", name)
        title.set_markup(f"<big><b>{esc(str(heading))}</b></big>  <small>{esc(name)}</small>")
        body.pack_start(title, False, False, 0)
        if tab == "tool" and e.get("type") == "vbit" and e.get("usable_depth") is not None:
            deep = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
            deep.set_markup(f"Deepest V-carve with these values: <b>{e['usable_depth']:g} mm</b>. It follows from the "
                            "angle, the flat tip, the cutting diameter and the cutting length; measure the bit and "
                            "the drawing and this number follow.")
            body.pack_start(deep, False, False, 0)
        if tab == "machine":
            note = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
            note.set_markup("<small>How to operate this machine: " + esc(e.get("docs") or "-") + "</small>")
            body.pack_start(note, False, False, 0)
        grid = Gtk.Grid(column_spacing=10, row_spacing=2)   # one grid: every field's columns line up
        row = 0
        for heading, fields in groups(e, tab):
            if not fields:
                continue
            if heading:
                h = Gtk.Label(xalign=0, margin_top=10)
                h.set_markup(f"<b>{esc(heading)}</b>")
                grid.attach(h, 0, row, 5, 1)
                row += 1
            for f in fields:
                add_field(grid, row, tab, name, f)
                row += 2
        body.pack_start(grid, False, False, 0)
        body.show_all()
        area = page["area"]
        if tab == "tool" and vbit(e) is not None:
            area.show()
            area.queue_draw()
        else:
            area.hide()

    def add_field(grid, row, tab, name, f):
        key = f["key"]
        lab = Gtk.Label(label=f["label"], xalign=0)
        lab.set_size_request(150, -1)
        grid.attach(lab, 0, row, 1, 1)
        err_key = (tab, name, key)
        presets = state["overview"].get("presets") or []
        if f["type"] == "bool":
            w = Gtk.CheckButton()
            w.set_active(bool(f["value"]))
            w.connect("toggled", lambda b: commit(tab, name, key, "true" if b.get_active() else "false"))
        elif tab == "material" and key == "preset" and presets:
            w = Gtk.ComboBoxText()
            for p in presets:
                w.append(p, p)
            w.set_active_id(str(f["value"]))
            w.connect("changed", lambda c: c.get_active_id() and c.get_active_id() != f["value"]
                      and commit(tab, name, key, c.get_active_id()))
        else:
            w = Gtk.Entry()
            w.set_width_chars(28 if f["type"] in ("text", "list") else 12)
            pending = state["errors"].get(err_key)
            w.set_text(pending[0] if pending else shown(f["value"], f.get("size")))
            if pending:
                w.get_style_context().add_class("gc-bad")

            def done(entry, *_a):
                text = entry.get_text()
                refused = state["errors"].get(err_key)
                if text == shown(f["value"], f.get("size")):
                    if refused:   # back to the saved value: nothing to save, the refusal goes
                        state["errors"].pop(err_key, None)
                        GLib.idle_add(lambda: rebuild() and False)
                elif not refused or text != refused[0]:   # a refused text is not sent again unchanged
                    GLib.idle_add(lambda: commit(tab, name, key, text) and False)
                return False

            w.connect("activate", done)
            w.connect("focus-out-event", done)
        grid.attach(w, 1, row, 1, 1)
        grid.attach(Gtk.Label(label=f.get("unit") or "", xalign=0), 2, row, 1, 1)
        chips = Gtk.Box(spacing=4)
        chips.set_size_request(160, -1)   # room for both chips, so a save never widens the window
        for text, cls in ((f.get("flag"), f"gc-chip-{(f.get('flag') or '').lower()}"),
                          ("yours" if f["local"] else None, "gc-chip-yours")):
            if text:
                c = Gtk.Label(label=text)
                c.get_style_context().add_class(cls)
                chips.pack_start(c, False, False, 0)
        grid.attach(chips, 3, row, 1, 1)
        reset = Gtk.Button(label="Reset to shipped")
        reset.set_sensitive(bool(f["local"]))
        reset.set_tooltip_text(f"Back to the shipped value: {shown(f['base'], f.get('size'))}")
        reset.connect("clicked", lambda _b: commit(tab, name, key, None))
        grid.attach(reset, 4, row, 1, 1)
        lines = []
        if err_key in state["errors"]:
            lines.append(f"<span foreground='#c01c28'><b>Not saved:</b> {esc(state['errors'][err_key][1])}</span>")
        if f.get("warning"):
            lines.append(f"<span foreground='#9c5d00'><b>Warning:</b> {esc(f['warning'])}</span>")
        lines.append(f"<small><span foreground='#5e5c64'>{esc(info(f))}</span></small>")
        under = Gtk.Label(xalign=0, wrap=True, max_width_chars=90)
        under.set_markup("\n".join(lines))
        grid.attach(under, 1, row + 1, 4, 1)

    def commit(tab, name, key, text):
        """Save one value (None: reset). A refused value stays in its field with the engine's sentence."""
        if state["busy"]:
            return False
        state["busy"] = True
        win.get_window() and win.get_window().set_cursor(Gdk.Cursor.new_from_name(win.get_display(), "wait"))
        try:
            args = ("reset", tab, name, key) if text is None else ("set", tab, name, key, text)
            answer = ask(prog, *args)
        finally:
            state["busy"] = False
            win.get_window() and win.get_window().set_cursor(None)
        err_key = (tab, name, key)
        if answer["ok"]:
            state["errors"].pop(err_key, None)
            state["overview"] = answer["settings"]
            if not state["said"]:
                state["said"] = True
                bar.show()
                bar_text.show()
        else:
            state["errors"][err_key] = (text if text is not None else "", answer.get("error", "Not saved."))
        rebuild()
        return False

    def rebuild():
        set_head()
        for tab, _label in TABS:
            refill(tab)

    def reload(*_a):
        """Read the settings again: another program (the app) may have changed them."""
        import time
        if state["busy"] or state["errors"] or time.monotonic() - state["last"] < 2:
            return False
        state["last"] = time.monotonic()
        answer = ask(prog)
        if answer["ok"] and answer["settings"] != state["overview"]:
            state["overview"] = answer["settings"]
            rebuild()
        return False

    def draw(tab, w, cr):
        item = pages[tab]["entry"]
        geo = vbit(item[1]) if item else None
        if geo is None:
            return False
        width, height = w.get_allocated_width(), w.get_allocated_height()
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        cr.set_font_size(11)
        dark, blue, red, grey = (0.2, 0.22, 0.26), (0.15, 0.4, 0.75), (0.75, 0.11, 0.16), (0.37, 0.36, 0.39)
        y = 18
        for colour, s in legend(geo):
            for part in wrap(s, 38):
                cr.set_source_rgb(*colour)
                cr.move_to(8, y)
                cr.show_text(part)
                y += 14
            y += 4
        pad_top, pad = y + 14, 24
        scale = min((width - 2 * pad - 50) / geo["width"], (height - pad_top - pad) / geo["top"])
        cx, base_y = pad + (width - 2 * pad - 50) / 2, height - pad

        def at(x, yy):
            return cx + x * scale, base_y - yy * scale

        cr.set_source_rgb(0.82, 0.84, 0.88)   # the bit, to scale
        for i, (x, yy) in enumerate(geo["outline"]):
            (cr.move_to if i == 0 else cr.line_to)(*at(x, yy))
        cr.close_path()
        cr.fill_preserve()
        cr.set_source_rgb(*dark)
        cr.set_line_width(1.2)
        cr.stroke()
        # the cutting diameter: where the V reaches its full width
        ly, lx0, lx1 = at(0, geo["cone"])[1], at(-geo["diameter"] / 2, 0)[0], at(geo["diameter"] / 2, 0)[0]
        cr.set_line_width(1.5)
        cr.move_to(lx0, ly)
        cr.line_to(lx1, ly)
        cr.stroke()
        # the cutting length: a bracket on the right
        rx = at(geo["width"] / 2, 0)[0] + 12
        if geo["length"] > 0:
            y0, y1 = at(0, 0)[1], at(0, geo["length"])[1]
            cr.set_source_rgb(*blue)
            cr.set_line_width(1.2)
            for a, b in (((rx, y0), (rx + 8, y0)), ((rx + 4, y0), (rx + 4, y1)), ((rx, y1), (rx + 8, y1))):
                cr.move_to(*a)
                cr.line_to(*b)
            cr.stroke()
        # the deepest V-carve: a dashed line across
        uy = at(0, geo["usable"])[1]
        cr.set_source_rgb(*red)
        cr.set_dash([5, 3])
        cr.move_to(8, uy)
        cr.line_to(width - 8, uy)
        cr.stroke()
        cr.set_dash([])
        cr.set_source_rgb(*grey)
        cr.move_to(8, height - 6)
        cr.show_text("drawn to scale from the values on the left")
        return False

    for tab, label in TABS:
        build_page(tab, label)
    rebuild()
    win.connect("destroy", lambda *_a: Gtk.main_quit())
    win.connect("focus-in-event", lambda *_a: GLib.idle_add(reload) and False)

    def present():
        win.present_with_time(Gtk.get_current_event_time() or 0)
        win.deiconify()
        return True

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, present)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: win.destroy() or False)
    win.show_all()
    win.present()
    GLib.idle_add(lambda: ready() and False)
    Gtk.main()
    return True


def main(argv) -> int:
    prog, fd = argv[1], int(argv[2])
    answer = os.fdopen(fd, "wb")

    def ready():
        if not answer.closed:
            with contextlib.suppress(OSError), open(record(), "w", encoding="ascii") as f:
                f.write(f"{os.getpid()}\n")
            answer.write(b"ok\n")
            answer.close()

    try:
        shown_ = window(prog, ready)
    finally:
        if recorded() == os.getpid():
            _remove(record())
        if not answer.closed:
            answer.close()
    return 0 if shown_ else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
