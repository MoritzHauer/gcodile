"""The result window of the G-Codile Inkscape extension (GTK 3 through gi, as Inkscape ships it).

`show()` starts the window as its own process and returns at once, so Inkscape stays usable while the window is
open. It returns False when no window opened (no gi, no display, no answer within WAIT seconds); the caller then
gives the plain message. The window process is this file run as a program: `gcodile_window.py <report.json> <fd>`.
It reads and removes the report, writes "ok" on the file descriptor once the window is on screen and closes it.

Only one result window is open at a time: the window process notes its process id in a per-user record (RECORD),
and `show()` closes the window in that record first, so no earlier result stays on screen next to a newer one. It
signals only a process whose command line is this window program; a stale or unreadable record is ignored. The
window removes its record when it is closed.
"""
import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import tempfile

WAIT = 3.0   # s: how long the extension waits for the window process to say the window is open


def title(headline: str) -> str:
    """The window title: the headline's first sentence, without a closing colon ("Not made")."""
    return headline.split(". ")[0].rstrip(":.")


def show(headline, picture, sections, folder=None) -> bool:
    """Open the result window in its own process; True when it is on screen, False for the plain message."""
    if os.environ.get("GCODILE_PLAIN"):
        return False
    fd, report = tempfile.mkstemp(prefix="gcodile-report-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"headline": headline, "picture": picture, "sections": sections, "folder": folder}, f)
    program = _program()
    close_earlier(program)
    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen([sys.executable, program, report, str(write_end)], pass_fds=(write_end,),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError:
        os.close(read_end)
        os.close(write_end)
        _remove(report)
        return False
    os.close(write_end)
    answer = b""
    with os.fdopen(read_end, "rb") as pipe:
        if select.select([pipe], [], [], WAIT)[0]:
            answer = pipe.readline()
    if answer.strip() == b"ok":
        proc.returncode = 0   # left running on purpose: no "still running" warning when this process ends
        return True
    with contextlib.suppress(OSError):   # no window, or none in time: it must not appear after the plain message
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    _remove(report)
    return False


def _program() -> str:
    return os.environ.get("GCODILE_WINDOW") or os.path.abspath(__file__)   # GCODILE_WINDOW: a stand-in for tests


def record() -> str:
    """The per-user file naming the open result window's process."""
    folder = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(folder, f"gcodile-window-{os.getuid()}.pid")


def _recorded():
    with contextlib.suppress(OSError, ValueError), open(record(), encoding="ascii") as f:
        return int(f.read().strip())
    return None


def _is_window(pid: int, program: str) -> bool:
    """Whether process `pid` is the window program (`python <program> ...`); False when that cannot be read."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            argv = f.read().split(b"\0")
    except OSError:
        return False
    return len(argv) >= 2 and os.fsdecode(argv[1]) == program


def close_earlier(program: str) -> None:
    """Close the result window still open from an earlier run; never signal anything else."""
    pid = _recorded()
    if pid and pid != os.getpid() and _is_window(pid, program):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    _remove(record())


def remember() -> None:
    with contextlib.suppress(OSError), open(record(), "w", encoding="ascii") as f:
        f.write(f"{os.getpid()}\n")


def forget() -> None:
    """Remove the record if it still names this process."""
    if _recorded() == os.getpid():
        _remove(record())


def _remove(path):
    with contextlib.suppress(OSError):
        os.remove(path)


def window(headline, picture, sections, folder, ready) -> bool:
    """Build the window and run it until it is closed. `ready()` is called once it is on screen."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf, Gio, GLib, Gtk
    except (ImportError, ValueError):
        return False
    ok, _ = Gtk.init_check(None)
    if not ok:
        return False

    win = Gtk.Window(title=f"G-Codile: {title(headline)}")
    win.set_default_size(720, -1)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_keep_above(True)
    win.connect("destroy", Gtk.main_quit)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, lambda: win.destroy() or False)   # a newer window
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)

    head = Gtk.Label(xalign=0)
    head.set_markup(f"<span size='x-large' weight='bold'>{GLib.markup_escape_text(headline)}</span>")
    box.pack_start(head, False, False, 0)

    if picture and os.path.isfile(picture):
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(picture, 680, 380, True)
            box.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
        except GLib.Error:
            pass

    for heading, rows in sections:
        text = "\n".join(f"• {GLib.markup_escape_text(r)}" for r in rows)
        if heading:
            text = f"<b>{GLib.markup_escape_text(heading)}</b>\n{text}"
        lab = Gtk.Label(xalign=0, wrap=True, max_width_chars=90)
        lab.set_markup(text)
        box.pack_start(lab, False, False, 0)

    buttons = Gtk.Box(spacing=8)
    if folder and os.path.isdir(folder):
        def open_folder(_button):
            with contextlib.suppress(GLib.Error):
                Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(folder).get_uri(), None)
        btn = Gtk.Button(label="Open the folder")
        btn.connect("clicked", open_folder)
        buttons.pack_start(btn, False, False, 0)
    close = Gtk.Button(label="Close")
    close.connect("clicked", lambda _b: win.destroy())
    buttons.pack_end(close, False, False, 0)
    box.pack_start(buttons, False, False, 0)

    scroll = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=900)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.add(box)
    win.add(scroll)
    win.connect("map-event", lambda *_a: ready())
    win.show_all()
    close.grab_focus()
    # Keep the preview visible when a long report's footer receives keyboard focus.
    GLib.idle_add(lambda: scroll.get_vadjustment().set_value(0))
    Gtk.main()
    return True


def main(report: str, fd: int) -> int:
    with open(report, encoding="utf-8") as f:
        data = json.load(f)
    _remove(report)
    answer = os.fdopen(fd, "wb")

    def ready():
        if not answer.closed:
            remember()
            answer.write(b"ok\n")
            answer.close()

    signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))   # closed by a newer window: still clean up the record
    try:
        shown = window(data["headline"], data["picture"], data["sections"], data["folder"], ready)
    finally:
        forget()
        if not answer.closed:
            answer.close()
    return 0 if shown else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2])))
