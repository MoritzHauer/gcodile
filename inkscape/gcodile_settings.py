#!/usr/bin/env python3
"""Extensions > G-Codile > Settings: open the Settings window beside Inkscape.

The window (`gcodile_settings_window.py`) runs as its own process, so this effect returns at once and Inkscape stays
usable; it never changes the drawing. The window reads and changes gcodile's local settings through the engine
(`gcodile settings`), which an engine before handshake key "settings" does not have: then one plain sentence says
to update gcodile.
"""
import contextlib
import os
import select
import signal
import subprocess
import sys

import gcodile_common as gc
import gcodile_settings_window as sw
import inkex

WAIT = 10.0   # s: how long the effect waits for the window to be on screen (it reads the settings first)
NO_ENGINE = ("The gcodile program was not found. Run inkscape/install.sh again, or set the GCODILE environment "
             "variable to the gcodile program.")
TOO_OLD = ("This gcodile is too old for the Settings window: update gcodile (git pull, then pip install -e . in its "
           "folder) and try again.")
NO_WINDOW = ("The Settings window could not open here. The same settings are in the gcodile app: run gcodile app "
             "and open its Machine settings tab.")


def _program() -> str:
    return os.environ.get("GCODILE_SETTINGS_WINDOW") or os.path.abspath(sw.__file__)   # a stand-in for tests


def front(program: str) -> bool:
    """Bring the Settings window that is already open to the front; False when there is none."""
    pid = sw.recorded()
    if pid and pid != os.getpid() and sw.is_window(pid, program):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGUSR1)
            return True
    return False


def open_window(prog: str) -> bool:
    """Start the Settings window in its own process; True once it is on screen."""
    if os.environ.get("GCODILE_PLAIN"):
        return False
    program = _program()
    if front(program):
        return True
    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen([sys.executable, program, prog, str(write_end)], pass_fds=(write_end,),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError:
        os.close(read_end)
        os.close(write_end)
        return False
    os.close(write_end)
    answer = b""
    with os.fdopen(read_end, "rb") as pipe:
        if select.select([pipe], [], [], WAIT)[0]:
            answer = pipe.readline()
    if answer.strip() == b"ok":
        proc.returncode = 0   # left running on purpose: the window stays beside Inkscape
        return True
    with contextlib.suppress(OSError):   # no window, or none in time: it must not appear after the message
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    return False


class Settings(inkex.EffectExtension):
    def has_changed(self, ret):
        return False   # the Settings window changes gcodile's settings, never the drawing

    def effect(self):
        prog = gc.program()
        if not prog:
            raise inkex.AbortExtension(NO_ENGINE)
        info = gc.engine(prog)
        if not info or not info.get("settings"):
            raise inkex.AbortExtension(TOO_OLD)
        if not open_window(prog):
            raise inkex.AbortExtension(NO_WINDOW)


if __name__ == "__main__":
    Settings().run()
