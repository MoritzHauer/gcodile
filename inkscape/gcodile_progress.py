"""The progress window of "2 Make and check router file" (GTK 3 through gi, as Inkscape ships it), and the run
of the engine behind it.

`run()` starts the engine (`gcodile package ... --progress`) and, when a window can open, this file as a program
next to it: `gcodile_progress.py`. The window shows the current step, its cutter and the elapsed time, and has a
Cancel button. The extension passes each progress line of the engine on to the window's stdin as one line of JSON
({"step", "cutter"}); the window prints "ok" on its stdout once it is on screen and "cancel" when Cancel is
pressed (or the window is closed), and closes when its stdin ends. Its error output is dropped.

Without a window (no gi, no display, GCODILE_PLAIN set, no "ok" within WAIT seconds) the engine runs as before,
without one. Progress lines never change the engine's result: they come on its stderr, the result on its stdout.
"""
import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import time

WAIT = 3.0                 # s: how long the extension waits for the window to be on screen
PREFIX = "gcodile-progress "   # a progress line of the engine on its stderr (gcodile.package.PROGRESS)
STOP = 5.0                 # s: how long a cancelled engine gets to end before it is killed


class Run:
    """How the engine ended: its exit code, stdout and stderr (progress lines left out), and whether it was
    cancelled from the window."""

    def __init__(self, returncode, stdout, stderr, cancelled=False):
        self.returncode, self.stdout, self.stderr, self.cancelled = returncode, stdout, stderr, cancelled


def _program() -> str:
    return os.environ.get("GCODILE_PROGRESS") or os.path.abspath(__file__)   # a stand-in for tests


def open_window(cutter_names):
    """The window process, on screen; None when no window could open. `cutter_names`: id -> plain name."""
    if os.environ.get("GCODILE_PLAIN"):
        return None
    try:
        proc = subprocess.Popen([sys.executable, _program(), json.dumps(cutter_names)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None
    if select.select([proc.stdout], [], [], WAIT)[0] and proc.stdout.readline().strip() == b"ok":
        return proc
    _end(proc, 0)   # no window, or none in time: it must not appear later
    return None


def _end(proc, wait=2.0) -> None:
    """Close the window: the end of its stdin closes it; one that is still there after `wait` s is killed."""
    with contextlib.suppress(OSError):
        proc.stdin.close()
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    _close(proc)


def _close(proc) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()


def run(cmd, cutter_names, progress=True, env=None) -> Run:
    """Run the engine `cmd` in `env`; with `progress` (the engine has `--progress`), show the progress window while
    it runs."""
    win = open_window(cutter_names) if progress else None
    if win is None:
        done = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)
        return Run(done.returncode, done.stdout, _without_progress(done.stderr))
    eng = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           start_new_session=True, env=env)
    out, err, line = b"", b"", b""
    cancelled = False
    streams = {eng.stdout.fileno(): "out", eng.stderr.fileno(): "err", win.stdout.fileno(): "win"}
    while "out" in streams.values() or "err" in streams.values():
        ready, _, _ = select.select(list(streams), [], [], 0.5)
        for fd in ready:
            chunk = os.read(fd, 65536)
            what = streams[fd]
            if not chunk:
                del streams[fd]
                continue
            if what == "out":
                out += chunk
            elif what == "err":
                line += chunk
                *lines, line = line.split(b"\n")
                for ln in lines:
                    if ln.startswith(PREFIX.encode()):
                        _tell(win, ln[len(PREFIX):])
                    else:
                        err += ln + b"\n"
            elif b"cancel" in chunk:
                cancelled = True
                stop(eng)
                streams = {}
                break
    if not cancelled:
        eng.wait()
    _close(eng)
    _end(win)
    err += line
    return Run(eng.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), cancelled)


def stop(eng) -> None:
    """End the engine and every process it started: politely first, then for sure."""
    with contextlib.suppress(OSError):
        os.killpg(eng.pid, signal.SIGTERM)
    try:
        eng.wait(timeout=STOP)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(eng.pid, signal.SIGKILL)
        eng.wait()


def _tell(win, payload: bytes) -> None:
    with contextlib.suppress(OSError, ValueError):
        step = json.loads(payload)
        win.stdin.write((json.dumps({"step": step.get("step", ""), "cutter": step.get("cutter")}) + "\n").encode())
        win.stdin.flush()


def _without_progress(text: str) -> str:
    return "".join(ln for ln in text.splitlines(keepends=True) if not ln.startswith(PREFIX))


def elapsed(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def window(cutter_names) -> bool:
    """Build the window and run it until its stdin ends. False: no window."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
    except (ImportError, ValueError):
        return False
    ok, _ = Gtk.init_check(None)
    if not ok:
        return False
    esc = GLib.markup_escape_text
    started = time.monotonic()
    state = {"cancelled": False}

    win = Gtk.Window(title="G-Codile: Making the router files")
    win.set_default_size(460, -1)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_keep_above(True)
    win.set_deletable(True)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
    head = Gtk.Label(xalign=0)
    head.set_markup("<b>G-Codile is making and checking the router files.</b>")
    box.pack_start(head, False, False, 0)
    step = Gtk.Label(label="Starting gcodile", xalign=0, wrap=True, max_width_chars=60)
    cutter = Gtk.Label(label="Cutter: -", xalign=0)
    clock = Gtk.Label(label="Elapsed: 0:00", xalign=0)
    bar = Gtk.ProgressBar()
    for w in (step, cutter, clock, bar):
        box.pack_start(w, False, False, 0)
    note = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
    note.set_markup("<small>Inkscape waits until this is done. Cancel stops it; then nothing is made.</small>")
    box.pack_start(note, False, False, 0)
    buttons = Gtk.Box(spacing=8)
    cancel = Gtk.Button(label="Cancel")
    buttons.pack_end(cancel, False, False, 0)
    box.pack_start(buttons, False, False, 0)
    win.add(box)

    def do_cancel(*_a):
        if not state["cancelled"]:
            state["cancelled"] = True
            print("cancel", flush=True)
            cancel.set_sensitive(False)
            step.set_text("Stopping")
        return True   # the window stays until the extension closes it

    cancel.connect("clicked", do_cancel)
    win.connect("delete-event", do_cancel)
    win.connect("key-press-event", lambda _w, ev: ev.keyval == 0xff1b and do_cancel())   # Escape

    def tick():
        clock.set_text(f"Elapsed: {elapsed(time.monotonic() - started)}")
        bar.pulse()
        return True

    pending = {"text": b""}

    def heard(fd, _cond):
        chunk = os.read(fd, 65536)
        if not chunk:
            Gtk.main_quit()
            return False
        *lines, pending["text"] = (pending["text"] + chunk).split(b"\n")
        for text in lines:
            with contextlib.suppress(ValueError):
                msg = json.loads(text)
                if not state["cancelled"]:
                    step.set_text(msg.get("step") or "")
                    c = msg.get("cutter")
                    cutter.set_markup(f"Cutter: <b>{esc(cutter_names.get(c, c))}</b>" if c else "Cutter: -")
        return True

    GLib.timeout_add(250, tick)
    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, sys.stdin.fileno(), GLib.IOCondition.IN | GLib.IOCondition.HUP,
                          heard)
    win.show_all()
    win.present()
    GLib.idle_add(lambda: print("ok", flush=True) and False)
    Gtk.main()
    return True


def main(argv) -> int:
    names = json.loads(argv[1]) if len(argv) > 1 else {}
    return 0 if window(names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
