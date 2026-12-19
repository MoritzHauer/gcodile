# 3. Context

gcodile is a local tool. It has no server of its own on the network and no database. It reads projects from
the repository checkout, machine profiles and libraries from its own package data, and writes files into the
project's `out/` folder (or the folder it is given). The machines are never driven by gcodile: their files go to the machine's own sender or vendor software.

```mermaid
flowchart LR
  owner(["Owner, at the shell"])
  agent(["AI agent, skills in .claude/skills"])
  browser(["Owner in a browser"])
  ink(["Inkscape user"])
  other(["Other CAM software"])
  subgraph host["The user's computer"]
    gc["gcodile engine: CLI and Python library"]
    app["gcodile app: local web server on 127.0.0.1"]
    ext["Inkscape extension, in Inkscape's own Python"]
    repo[("Repository checkout: projects; package data: machines, tools")]
  end
  sender(["G-code sender for the mill"])
  lb(["LightBurn or vendor laser software"])
  owner --> gc
  agent --> gc
  browser -- "HTTP, local only" --> app
  app --> gc
  ink --> ext
  ext -- "job.json or pair.json, subprocess" --> gc
  other -- ".nc file" --> gc
  gc <--> repo
  gc -- ".nc files, setup sheets" --> sender
  gc -- "SVG with layers" --> lb
```

| Neighbour | Interface | Where |
|---|---|---|
| Owner and AI agents | `gcodile` CLI (`build`, `check`, `machines`, `package`, `engine`, `settings`, `inlay`, `app`, `workflow`, `code`, `plate`, `laser`) and the Python API used by `job.py` | `gcodile/__main__.py`, `gcodile/laser/cli.py`, `gcodile/__init__.py` |
| Browser | `gcodile app`: `app.html` and a JSON API, bound to 127.0.0.1. It runs a code project's `job.py`, so it opens only folders under `projects/` and `private/` | `gcodile/app.py` |
| Inkscape | The extension writes a versioned JSON file (`job.json` versions 1 and 2, `gcodile/data/job.schema.json`) and runs `gcodile package` or `gcodile inlay` as a separate process; the result comes back as JSON on stdout plus files. Before a version 2 file it asks `gcodile engine` which versions the engine reads; `package --progress` reports its steps on stderr. The Settings window reads and changes the local settings with `gcodile settings` ([ADR 0002](adr/0002-inkscape-runs-the-engine-as-a-process.md), [ADR 0006](adr/0006-job-json-v2-handshake-and-progress.md), [ADR 0008](adr/0008-settings-command-for-the-inkscape-settings-window.md)) | `inkscape/gcodile_make.py`, `inkscape/gcodile_progress.py`, `inkscape/gcodile_inlay.py`, `inkscape/gcodile_settings_window.py`, `gcodile/package.py`, `gcodile/inlay_model.py`, `gcodile/settings.py` |
| Other CAM software | `gcodile check file.nc`: the same parser and rules as for gcodile's own files ([ADR 0001](adr/0001-checker-independent-of-generators.md)) | `gcodile/gcode.py`, `gcodile/check.py` |
| Mill | G-code files, one per tool, run by the machine's sender; the setup sheet tells the human how to clamp and zero | `gcodile/post.py`, `gcodile/report.py` |
| Laser | An SVG with one LightBurn layer per colour | `gcodile/formats/svg.py` |

Trust boundary: everything runs as the local user. The app executes `job.py` from the project folders it serves
and has no authentication; it is safe only because it binds to 127.0.0.1 (R5).
