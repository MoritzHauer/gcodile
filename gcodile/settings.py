"""Machine settings: view and change the machine profiles and the tool libraries, as the app's settings tab does.

The shipped files (`gcodile/data/machines/<id>.toml`, `gcodile/data/tools/<library>.toml`) stay as they are. A
change is written to the local settings (`private/settings/`, see `config.settings_dir`), which hold only the changed
keys and are laid over the shipped values whenever a profile is loaded. Every field shows both values, with the
note the shipped file gives it (`VERIFY`, `ESTIMATE`, ...), and can be reset to the shipped value.

A tool preset above the shipped library is allowed (the owner set it on purpose) but never silent: the field says
so and every build that uses it gets a warning.
"""
from __future__ import annotations

import re
from collections.abc import Collection
from importlib.resources.abc import Traversable
from pathlib import Path

from .check import Finding
from .config import MACHINES_DIR, TOOLS_DIR, machine_data, machine_ids, settings_dir, tools_data
from .laser.svg import CUT, ENGRAVE
from .problems import InputError

FIXED = {"kind", "docs", "tools"}           # what the profile is, not a setting
PRESET_KEYS = ("rpm", "feed", "plunge", "stepdown")
LIMITS = {"feed", "plunge", "stepdown", "rpm"}   # a local value above the shipped one is a raise


class SettingsError(InputError):
    """A change that cannot be made (the message says why)."""


# ---------------------------------------------------------------- reading

def notes(path: Path | Traversable) -> dict[str, str]:
    """The comment after each `key = value` line of a TOML file, by dotted key (`mill.max_feed`)."""
    out, table = {}, ""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if m := re.fullmatch(r"\[([^\]]+)\]\s*(#.*)?", line):
            table = m.group(1).strip()
        elif m := re.match(r"([A-Za-z0-9_.-]+)\s*=\s*[^#]*?#\s*(.*)$", line):
            out[f"{table}.{m.group(1)}" if table else m.group(1)] = m.group(2).strip()
    return out


def _kind(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, list):
        return "list"
    return "text"


def _field(key: str, base, local, note: str) -> dict:
    f = {"key": key, "type": _kind(base), "base": base, "value": base if local is None else local,
         "local": local is not None, "note": note}
    if any(w in note for w in ("VERIFY", "ESTIMATE")):
        f["flag"] = "VERIFY" if "VERIFY" in note else "ESTIMATE"
    if local is not None and key.rsplit(".", 1)[-1] in LIMITS and isinstance(base, (int, float)) and local > base:
        f["raised"] = True
    return f


def _flat(data: dict, prefix: str = "") -> dict[str, object]:
    out = {}
    for k, v in data.items():
        if isinstance(v, dict):
            out.update(_flat(v, f"{prefix}{k}."))
        else:
            out[prefix + k] = v
    return out


def _local(path: Path) -> dict:
    import tomllib
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def machine(mid: str) -> dict:
    """One machine: its fields (shipped and local value, note) and, for a laser, what the toolchain hands over."""
    base, over = machine_data(mid, local=False), _flat(_local(settings_dir() / "machines" / f"{mid}.toml"))
    n = notes(MACHINES_DIR / f"{mid}.toml")
    fields = [_field(k, v, over.get(k), n.get(k, "")) for k, v in _flat(base).items()
              if k.rsplit(".", 1)[-1] not in FIXED and k not in ("title",)]
    out = {"id": mid, "title": base.get("title", mid), "kind": base["kind"], "docs": base.get("docs", ""),
           "fields": fields, "tools": base.get("mill", {}).get("tools")}
    if base["kind"] == "laser":
        out["handoff"] = laser_layers()
    return out


def laser_layers() -> list[dict]:
    """The colours a laser hand-off file uses and the LightBurn layer each one is. Power and speed stay in LightBurn."""
    return [{"colour": CUT, "layer": "Cut", "mode": "Line", "what": "through cuts: one hairline per outline"},
            {"colour": ENGRAVE, "layer": "Engrave", "mode": "Fill", "what": "filled areas, even-odd"}]


def tools(library: str) -> list[dict]:
    """The tools of a library, each with its fields (presets as `presets.<material>.<key>`)."""
    base = tools_data(library, local=False)
    over = _local(settings_dir() / "tools" / f"{library}.toml")
    n = notes(TOOLS_DIR / f"{library}.toml")
    out = []
    for tid, t in base.items():
        o = _flat(over.get(tid, {}))
        # a preset written on one line carries one comment for all of its values
        fields = [_field(k, v, o.get(k), n.get(f"{tid}.{k}") or n.get(f"{tid}.{k.rsplit('.', 1)[0]}", ""))
                  for k, v in _flat(t).items()]
        for f in fields:
            if f["key"].startswith("presets.") and not f["note"]:
                f["note"] = "FLKA Shapeoko checklist: the upper limit for now"
        out.append({"id": tid, "fields": fields})
    return out


def overview() -> dict:
    """Everything the settings tab shows."""
    ms = [machine(m) for m in machine_ids()]
    libraries = sorted({m["tools"] for m in ms if m["tools"]})
    return {"machines": ms, "tools": {lib: tools(lib) for lib in libraries}, "folder": str(settings_dir())}


# ---------------------------------------------------------------- changing

def _target(scope: str, name: str) -> tuple[dict, Path]:
    """The shipped data of what is changed, and its local settings file."""
    if scope == "machine":
        return machine_data(name, local=False), settings_dir() / "machines" / f"{name}.toml"
    tool, _, library = name.partition("@")
    lib = tools_data(library or "mill", local=False)
    if tool not in lib:
        raise SettingsError(f"no tool {tool} in gcodile/data/tools/{library or 'mill'}.toml")
    return lib[tool], settings_dir() / "tools" / f"{library or 'mill'}.toml"


def _coerce(base, value):
    kind = _kind(base)
    if kind == "bool":
        if not isinstance(value, bool):
            raise SettingsError(f"expected true or false, got {value!r}")
        return value
    if kind == "number":
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise SettingsError(f"expected a number, got {value!r}") from None
        if v < 0:
            raise SettingsError(f"expected a number of 0 or more, got {v:g}")
        return int(v) if isinstance(base, int) and v == int(v) else v
    if kind == "list":
        if isinstance(value, str):
            value = [p for p in re.split(r"[\s,;x×]+", value.strip()) if p]
        if not isinstance(value, list) or not value or (len(base) in (2, 3) and len(value) != len(base)):
            raise SettingsError(f"expected {len(base) if len(base) in (2, 3) else 'some'} numbers, got {value!r}")
        return [_coerce(base[0] if base else 0.0, v) for v in value]
    if not isinstance(value, str):
        raise SettingsError(f"expected text, got {value!r}")
    return value.strip()


def change(scope: str, name: str, key: str, value=None, reset: bool = False) -> dict:
    """Set one field locally (`scope` = "machine" with a machine id, or "tool" with `<tool>@<library>`), or reset it.

    Returns the fresh overview. Setting the shipped value again resets the field.
    """
    if scope not in ("machine", "tool"):
        raise SettingsError(f"no settings scope {scope!r} (machine or tool)")
    base, path = _target(scope, name)
    flat = _flat(base)
    if key not in flat or key.rsplit(".", 1)[-1] in FIXED or key == "title":
        raise SettingsError(f"{name} has no setting {key!r}")
    data = _local(path)
    entry = data if scope == "machine" else data.setdefault(name.partition("@")[0], {})
    parts = key.split(".")
    if not reset:
        v = _coerce(flat[key], value)
        if v == flat[key]:
            reset = True
    node, chain = entry, []
    for p in parts[:-1]:
        chain.append((node, p))
        node = node.setdefault(p, {}) if not reset else node.get(p, {})
    if reset:
        node.pop(parts[-1], None)
        for parent, p in reversed(chain):  # drop tables left empty
            if parent.get(p) == {}:
                del parent[p]
        if scope == "tool" and not entry:
            data.pop(name.partition("@")[0], None)
    else:
        node[parts[-1]] = v
    write(path, data)
    return overview()


def write(path: Path, data: dict) -> None:
    """Write local settings as TOML (or remove the file when nothing is changed). The folder gets a .gitignore."""
    if not data:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    guard = settings_dir() / ".gitignore"
    if not guard.exists():
        guard.write_text("*\n", encoding="utf-8")
    lines = ["# Local settings from gcodile's Machine settings tab: only the changed keys, laid over",
             f"# the shipped {path.parent.name}/{path.name}. Delete a line (or the file) to go back to the shipped value."]

    def table(name: str, d: dict):
        plain = {k: v for k, v in d.items() if not isinstance(v, dict)}
        if plain or not name:
            if name:
                lines.extend(["", f"[{name}]"])
            lines.extend(f"{k} = {_toml(v)}" for k, v in plain.items())
        for k, v in d.items():
            if isinstance(v, dict):
                table(f"{name}.{_key(k)}" if name else _key(k), v)
    table("", data)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else '"' + k.replace('"', '\\"') + '"'


def _toml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------- builds

def findings(machine_id: str, tool_ids: Collection[str] = ()) -> list[Finding]:
    """What a build should say about local settings it uses: INFO per changed value, WARNING per raised preset."""
    out = []
    m = machine(machine_id)
    changed = [f for f in m["fields"] if f["local"]]
    if changed:
        out.append(Finding("INFO", f"{m['title']}: local settings in use: " + ", ".join(
            f"{f['key']} {_show(f['base'])} -> {_show(f['value'])}" for f in changed)))
    if m["tools"]:
        for t in tools(m["tools"]):
            if t["id"] not in tool_ids:
                continue
            for f in t["fields"]:
                if not f["local"]:
                    continue
                level = "WARNING" if f.get("raised") else "INFO"
                why = " (above the shipped library, set by hand)" if f.get("raised") else ""
                out.append(Finding(level, f"tool {t['id']}: local setting {f['key']} "
                                          f"{_show(f['base'])} -> {_show(f['value'])}{why}"))
    return out


def _show(v) -> str:
    return "x".join(f"{x:g}" for x in v) if isinstance(v, list) and all(isinstance(x, (int, float)) for x in v) \
        else (f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v))
