# The host kit: running gcodile from an add-on

`hostkit/gcodile_host.py` is one Python file for authors of host add-ons (Inkscape, FreeCAD, Blender, …). It finds
the gcodile engine, asks it `engine.hello`, runs requests one-shot (`gcodile engine call`) or in a session
(`gcodile engine serve`), reports progress, cancels, and turns the answers into results or typed errors. The
contract behind it: [protocol-v3.md](architecture/target/protocol-v3.md) and
[adapters.md](architecture/target/adapters.md#the-shared-adapter-contract).

- **Copy it** into your add-on next to your own modules. Do not install it: Inkscape's and FreeCAD's Pythons cannot
  install a private wheel. It is not part of the `gcodile` wheel.
- **Python 3.8 or later, standard library only.** Hosts ship their own, sometimes old, Pythons (Inkscape 1.0's
  Windows and macOS bundles: Python 3.8, VERIFY per release). A test parses it with the 3.8 grammar and checks its
  imports.
- **It never imports gcodile**; the import-linter contract `hostkit` enforces that. The engine always runs as its
  own process, so a crash there cannot take the host down.

## Finding the engine

```python
import gcodile_host as gh

engine = gh.find_engine()                 # or find_engine(path=setting, python=sys.executable)
```

In this order: the `path` your add-on passes (its own setting), the environment variable `GCODILE`, the first
line of `gcodile.conf` next to the kit (an install script writes it; `#` lines are skipped), `gcodile` on the PATH,
and last `python -m gcodile` with the interpreter you pass as `python`. Nothing found: `EngineNotFound`. On
Windows, point at `gcodile.exe`, not a `.bat` or `.cmd` wrapper: the kit never uses a shell.

The engine gets the host's environment without `PYTHONPATH` (Inkscape's names its extensions folder, which can
shadow the engine's own packages), with UTF-8 for its pipes. Pass `env=` for a whole environment of your own.

## Hello first

```python
info = engine.hello({"name": "my-addon", "version": "1.2"})
if not gh.supports(info, "job", 3):
    ...  # write job version 2, or hide what needs v3
ops = info["capabilities"]["ops"]          # build your forms from this, never hard-code them
```

`hello` sends the protocol versions the kit speaks (3). An engine from before protocol v3, or one without a common
version, raises `Incompatible` with a message that says to update gcodile or the add-on. Show it as it is.

## One request: `engine.call`

```python
cancel = gh.Cancel()                       # cancel.cancel() from your Cancel button, any thread
try:
    res = engine.call("job.package", job, out_dir=folder, on_progress=show_step, cancel=cancel)
except gh.Refused as e:
    for shape_id, found in gh.findings_by_shape(e.result).items():
        mark(shape_id, found)              # None: findings about the whole job
except gh.Cancelled:
    say("Not made.")
except gh.Ended as e:                      # ended by force, or crashed; the kit already ran job.clear
    say("Not made.", e.stderr)
except gh.EngineFault as e:
    say(f"This is a gcodile bug. Please report it with {e.log}")
except gh.BadRequest as e:
    say(f"{e} Update gcodile or the add-on.")
for a in res["artefacts"]:                 # read file names from here, never compute them
    open_file(folder, a["name"], a["role"])
```

| Outcome | What the kit does |
|---|---|
| ok | returns the result (`ok`, `findings` with warnings, `artefacts`, `minutes`, …) |
| refused (exit 1) | raises `Refused`; `.result` is the whole answer, `.findings` the reasons |
| bad request (exit 2) | raises `BadRequest` with `.code` and `.findings` |
| engine fault (exit 3) | raises `EngineFault` with `.trace_id` and `.log`, the file with the traceback |
| cancelled (exit 4) | raises `Cancelled` (`.timed_out` when the call's `timeout` did it) |
| no answer | raises `Ended` with `.returncode`, `.stderr` (its tail) and `.forced` |

The params go to the engine in a temporary file (`--params`), so its stdin stays free for the cancel. Progress
lines (`gcodile-progress {...}` on stderr) reach `on_progress(dict)` with `step`, `cutter`, `seconds` and, when
the method knows it, `fraction`. **Callbacks run on a reader thread**: hand them to your GUI thread the way your
toolkit does (`GLib.idle_add`, a Qt signal). An exception in a callback is swallowed so the pipe keeps draining.

## Cancel and forced end

1. `cancel.cancel()` (or the `timeout` running out) closes the engine's stdin. The engine sees EOF and stops at its
   next check; a cancelled `job.package` leaves nothing of the job.
2. An engine still running `grace` seconds later (default 5, `Engine(..., grace=)` or per call) is ended by force,
   with every process it started: its process group on Linux and macOS (it runs in a new session), its Windows Job
   Object on Windows. `cancel.kill()` skips the wait.
3. After a forced end or a crash (`Ended`), and after an `EngineFault`, during `job.package` or `pair.package`, the
   kit calls `job.clear` (`pair.clear`) with the same `out_dir`. The engine, not the add-on, decides which files were
   that job's, so no router file or setup sheet of it remains. `.cleared` holds that answer (`removed` names the
   files), `.clear_error` why it failed.

A refusal, a cancel and a killed engine each leave no router file or setup sheet of that job name.

## Many requests: a session

```python
with engine.session() as s:                # `gcodile engine serve`
    s.hello({"name": "my-addon", "version": "1.2"})
    req = s.request("job.plan", job, on_progress=show_step)   # returns at once
    ...
    req.cancel()                           # `$/cancel`; req.result() raises Cancelled
    res = s.call("library.list")           # request + wait, with cancel= and timeout= as in engine.call
```

Requests run in parallel and are answered in any order; `$/progress` reaches the callback of its request. A request
may carry its own `out_dir`, or the session's (`engine.session(out_dir=...)`). In `s.call`, a cancel the engine does
not honour within the grace period ends the whole session by force (`s.kill()` does that at once). Leaving the `with` block (`close()`) closes the engine's
stdin: the engine cancels what still runs and ends; after the grace period it is ended by force. `shutdown()`
instead lets running requests finish. Requests that are still waiting when the session ends raise `Ended`, and a
`job.package` among them is cleared as above.

## Process handling

What the kit settles once, so no add-on has to:
- no shell, no console window on Windows (`CREATE_NO_WINDOW`), a new process group (`CREATE_NEW_PROCESS_GROUP`,
  POSIX `start_new_session`);
- on Windows the engine runs in a Job Object with kill-on-close: ending the job ends the engine's worker processes,
  and so does the host dying. Where the Job Object cannot be made, only the engine itself is ended;
- its output is read on threads, never with `select` on pipes (which Windows does not have);
- a child the engine left behind after a crash cannot keep the kit waiting: after a few seconds it is ended too.

Not in the kit yet: the single-instance lock for windows adapters.md mentions (one window per kind).

## Tests

`tests/test_hostkit.py` runs the kit against the real engine (with the test-only methods of
`gcodile/engine/testing.py`), and checks the Windows paths with stand-ins for `kernel32` and `Popen`. Running it on
Windows and macOS needs a CI matrix; it runs on Linux today.
