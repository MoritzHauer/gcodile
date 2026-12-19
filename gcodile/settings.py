"""Machine settings: view and change the machine profiles, the tool libraries and the material library, as the
app's settings tab and the Inkscape Settings window (through `gcodile settings`) do.

The shipped files (`gcodile/data/machines/<id>.toml`, `gcodile/data/tools/<library>.toml`, `.../materials.toml`)
stay as they are. A change is written to the local settings (`private/settings/`, see `config.settings_dir`), which
hold only the changed keys and are laid over the shipped values whenever a profile, a cutter or a material is loaded.
Every field shows both values, with the note the shipped file gives it (`VERIFY`, `ESTIMATE`, ...), and can be reset
to the shipped value.

A value of the wrong type or out of its range is refused with one plain sentence, and nothing is written.
A tool preset above the shipped library is allowed (the owner set it on purpose) but never silent: the field says
so and every build that uses it gets a warning.
"""
from __future__ import annotations

import re
from collections.abc import Collection
from importlib.resources.abc import Traversable
from pathlib import Path

from .config import (
    MACHINES_DIR,
    TOOLS_DIR,
    load_tools,
    machine_data,
    machine_ids,
    machine_provenance,
    merge,
    settings_dir,
    tools_data,
    tools_provenance,
)
from .dialect import list_dialects
from .formats.svg import CUT, ENGRAVE
from .model.types import Provenance
from .model.vprofile import vbit_usable_depth
from .problems import Finding, InputError

FIXED = {"kind", "docs", "tools"}           # what the profile is, not a setting
PRESET_KEYS = ("rpm", "feed", "plunge", "stepdown")
LIMITS = {"feed", "plunge", "stepdown", "rpm"}   # a local value above the shipped one is a raise
MATERIALS = "materials"   # the material library in gcodile/data/tools/ (the "material" scope)
SCOPES = ("machine", "tool", "material")

# The plain name and unit of a field, by its last key, for sentences and the Inkscape Settings window.
LABELS = {
    "diameter": ("Cutting diameter", "mm"), "flute_length": ("Cutting length", "mm"),
    "shank_diameter": ("Shank diameter", "mm"), "flutes": ("Flutes", ""), "angle": ("V angle", "degrees"),
    "tip_flat": ("Flat tip", "mm"), "rpm": ("Spindle speed", "rpm"), "feed": ("Feed", "mm/min"),
    "plunge": ("Plunge feed", "mm/min"), "stepdown": ("Stepdown", "mm"), "thicknesses": ("Thicknesses", "mm"),
    "sheet": ("Board size", "mm"), "title": ("Name", ""), "preset": ("Speeds preset", ""), "color": ("Colour", ""),
    "verify": ("Still to check", ""), "owned": ("Owned", ""), "type": ("Type", ""),
    "dialect": ("Controller dialect", ""),
}
# The range a cutter's or a material's value must be in, by its last key: (lowest, highest, lowest allowed itself,
# whole numbers only). A value outside is refused; a machine's numbers only need to be 0 or more.
RANGES: dict[str, dict[str, tuple[float, float, bool, bool]]] = {
    "tool": {"diameter": (0, 50, False, False), "flute_length": (0, 100, False, False),
             "shank_diameter": (0, 25, False, False), "flutes": (1, 8, True, True), "angle": (1, 179, True, False),
             "tip_flat": (0, 0.5, True, False), "rpm": (1000, 60000, True, True), "feed": (0, 20000, False, False),
             "plunge": (0, 20000, False, False), "stepdown": (0, 50, False, False)},
    "material": {"thicknesses": (0, 200, False, False), "sheet": (0, 5000, False, False)},
}
SIZES = {"sheet": 2, "clamp_area": 3, "spindle_rpm": 2}   # lists that are a size of this many numbers


class SettingsError(InputError):
    """A change that cannot be made (the message says why)."""


# ---------------------------------------------------------------- reading

def notes(path: Path | Traversable) -> dict[str, str]:
    """The comment after each `key = value` line of a TOML file, by dotted key (`mill.max_feed`). A `#` inside a
    quoted value (a colour) is part of the value, not a comment."""
    out, table = {}, ""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if m := re.fullmatch(r"\[([^\]]+)\]\s*(#.*)?", line):
            table = m.group(1).strip()
        elif m := re.match(r"""([A-Za-z0-9_.-]+)\s*=\s*(?:"[^"]*"|'[^']*'|[^#"'])*?#\s*(.*)$""", line):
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


def _provenance_for(prov: dict[str, Provenance], fallback_notes: dict[str, str],
                    *keys: str) -> tuple[str, str | None]:
    """Structured provenance for the first matching key, falling back to inline TOML comments."""
    for k in keys:
        if k in prov:
            return prov[k].note, prov[k].flag
    for k in keys:
        if k in fallback_notes:
            n = fallback_notes[k]
            flag = "VERIFY" if "VERIFY" in n else ("ESTIMATE" if "ESTIMATE" in n else None)
            return n, flag
    return "", None


def _field(key: str, base, local, note: str, scope: str = "machine", flag: str | None = None) -> dict:
    last = key.rsplit(".", 1)[-1]
    label, unit = LABELS.get(last, (last.replace("_", " ").capitalize(), ""))
    f: dict = {"key": key, "type": _kind(base), "base": base, "value": base if local is None else local,
               "local": local is not None, "note": note, "label": label, "unit": unit}
    if (r := RANGES.get(scope, {}).get(last)) is not None:
        f["range"] = [r[0], r[1]]
        f["allowed"] = _allowed(r, unit)
    if f["type"] == "list" and (size := _size(last, base)):
        f["size"] = size
    if flag is not None:
        f["flag"] = flag
    elif any(w in note for w in ("VERIFY", "ESTIMATE")):
        f["flag"] = "VERIFY" if "VERIFY" in note else "ESTIMATE"
    if local is not None and key.rsplit(".", 1)[-1] in LIMITS and isinstance(base, (int, float)) and local > base:
        f["raised"] = True
        f["warning"] = (f"Raised above the shipped {_show(base)}{' ' + unit if unit else ''}. Only use a value you "
                        "have tested on your machine; every Make with this cutter warns about it.")
    return f


def _size(last: str, base) -> int | None:
    """How many numbers a list setting holds: 2 or 3 for a size (600 x 1000), None for a list of values (3, 4, 8)."""
    if last in SIZES:
        return SIZES[last]
    return len(base) if len(base) in (2, 3) and last not in ("thicknesses", "collets") else None


def _allowed(r: tuple[float, float, bool, bool], unit: str) -> str:
    """A range as words: "from 1 to 8", "a whole number from 1 to 8", "more than 0 and at most 50 mm"."""
    lo, hi, lo_in, whole = r
    span = f"from {lo:g} to {hi:g}" if lo_in else f"more than {lo:g} and at most {hi:g}"
    return f"{'a whole number ' if whole else ''}{span}{' ' + unit if unit else ''}"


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
    prov = machine_provenance(mid)
    n = notes(MACHINES_DIR / f"{mid}.toml")
    fields = []
    for k, v in _flat(base).items():
        if k.rsplit(".", 1)[-1] not in FIXED and k not in ("title",):
            note, flag = _provenance_for(prov, n, k)
            fields.append(_field(k, v, over.get(k), note, flag=flag))
    out = {"id": mid, "title": base.get("title", mid), "kind": base["kind"], "docs": base.get("docs", ""),
           "fields": fields, "tools": base.get("mill", {}).get("tools")}
    if base["kind"] == "laser":
        out["handoff"] = laser_layers()
    return out


def laser_layers() -> list[dict]:
    """The colours a laser hand-off file uses and the LightBurn layer each one is. Power and speed stay in LightBurn."""
    return [{"colour": CUT, "layer": "Cut", "mode": "Line", "what": "through cuts: one hairline per outline"},
            {"colour": ENGRAVE, "layer": "Engrave", "mode": "Fill", "what": "filled areas, even-odd"}]


def _entries(library: str, scope: str) -> list[dict]:
    """The entries of a library in gcodile/data/tools/ (cutters or materials), each with its fields."""
    base = tools_data(library, local=False)
    over = _local(settings_dir() / "tools" / f"{library}.toml")
    prov = tools_provenance(library)
    n = notes(TOOLS_DIR / f"{library}.toml")
    out = []
    for tid, t in base.items():
        o = _flat(over.get(tid, {}))
        # a preset written on one line carries one comment/provenance entry for all of its values
        fields = []
        for k, v in _flat(t).items():
            note, flag = _provenance_for(prov, n, f"{tid}.{k}", f"{tid}.{k.rsplit('.', 1)[0]}")
            fields.append(_field(k, v, o.get(k), note, scope, flag=flag))
        out.append({"id": tid, "fields": fields})
    return out


def tools(library: str) -> list[dict]:
    """The tools of a library, each with its fields (presets as `presets.<material>.<key>`), its type, whether the
    owner has it and, for a V-bit, the deepest it cuts with the current values (`usable_depth`, mm)."""
    out = _entries(library, "tool")
    loaded = load_tools(library)
    for t in out:
        for f in t["fields"]:
            if f["key"].startswith("presets.") and not f["note"]:
                f["note"] = "FLKA Shapeoko checklist: the upper limit for now"
        tool = loaded[t["id"]]
        t.update(type=tool.type, owned=tool.owned)
        if tool.type == "vbit" and tool.angle:
            t["usable_depth"] = round(vbit_usable_depth(tool), 3)
    return out


def materials() -> list[dict]:
    """The materials of gcodile/data/tools/materials.toml, each with its fields."""
    return _entries(MATERIALS, "material")


def presets() -> list[str]:
    """Every speeds preset the cutter libraries name (`wood`, ...), in library order: what a material can point at."""
    out: list[str] = []
    for m in machine_ids():
        lib = machine_data(m, local=False).get("mill", {}).get("tools")
        for t in tools_data(lib, local=False).values() if lib else ():
            out += [p for p in t.get("presets", {}) if p not in out]
    return out


def overview() -> dict:
    """Everything the settings tab shows."""
    ms = [machine(m) for m in machine_ids()]
    libraries = sorted({m["tools"] for m in ms if m["tools"]})
    return {"machines": ms, "tools": {lib: tools(lib) for lib in libraries}, "materials": materials(),
            "presets": presets(), "folder": str(settings_dir())}


# ---------------------------------------------------------------- changing

def _target(scope: str, name: str) -> tuple[dict, Path, str]:
    """The shipped data of what is changed, its local settings file and its name in that file ('' for a machine)."""
    if scope == "machine":
        return machine_data(name, local=False), settings_dir() / "machines" / f"{name}.toml", ""
    if scope == "material":
        entry, library = name, MATERIALS
    else:
        entry, _, library = name.partition("@")
        library = library or "mill"
        if library == MATERIALS:
            raise SettingsError(f"{name}: a material is changed in the material scope, not as a tool")
    lib = tools_data(library, local=False)
    if entry not in lib:
        raise SettingsError(f"no {scope} {entry} in gcodile/data/tools/{library}.toml")
    return lib[entry], settings_dir() / "tools" / f"{library}.toml", entry


def _number(v) -> str:
    return f"{v:g}"


def _coerce(base, value, key: str = "", scope: str = "machine"):
    """`value` as the type of the shipped `base`, checked against the field's range; else one plain sentence."""
    last = key.rsplit(".", 1)[-1]
    label, unit = LABELS.get(last, (last.replace("_", " ").capitalize() or "The value", ""))
    units = f" {unit}" if unit else ""
    kind = _kind(base)
    if kind == "bool":
        if isinstance(value, str) and value.strip().lower() in ("true", "yes", "false", "no"):
            value = value.strip().lower() in ("true", "yes")
        if not isinstance(value, bool):
            raise SettingsError(f"{label} must be yes or no (true or false), not {value!r}.")
        return value
    if kind == "number":
        if isinstance(value, bool):
            raise SettingsError(f"{label} must be a number, like {_number(base)}{units}; not {value!r}.")
        try:
            v = float(str(value).strip().replace(",", ".")) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            raise SettingsError(f"{label} must be a number, like {_number(base)}{units}; "
                                f"not {str(value).strip() or 'empty'!r}.") from None
        if v != v or v in (float("inf"), float("-inf")):
            raise SettingsError(f"{label} must be a number, like {_number(base)}{units}.")
        r = RANGES.get(scope, {}).get(last)
        if r is not None:
            lo, hi, lo_in, whole = r
            if (whole and v != int(v)) or v > hi or v < lo or (v == lo and not lo_in):
                raise SettingsError(f"{label} must be {_allowed(r, unit)}, not {v:g}.")
        elif v < 0:
            raise SettingsError(f"{label} must be 0 or more{units}, not {v:g}.")
        return int(v) if isinstance(base, int) and v == int(v) else v
    if kind == "list":
        if isinstance(value, str):
            value = [p for p in re.split(r"[\s,;x×\[\]]+", value.strip()) if p]
        size = _size(last, base)
        count = (f"{size} numbers" if size else "one or more numbers") + (f" in {unit}" if unit else "")
        example = (" x " if size else ", ").join(_number(b) for b in base) if base else "3, 4"
        if not isinstance(value, list) or not value or (size is not None and len(value) != size):
            raise SettingsError(f"{label} must be {count}, like {example}.")
        try:
            return [_coerce(base[0] if base else 0.0, v, key, scope) for v in value]
        except SettingsError as e:
            if any(isinstance(v, str) and not re.fullmatch(r"[-+]?[0-9]*[.,]?[0-9]+", v.strip()) for v in value):
                raise SettingsError(f"{label} must be {count}, like {example}; "
                                    f"not {' '.join(map(str, value))!r}.") from None
            raise e
    if not isinstance(value, str):
        raise SettingsError(f"{label} must be text, not {value!r}.")
    return value.strip()


def _whole(scope: str, name: str, merged: dict) -> None:
    """Checks between the fields of one cutter or material, on its values after the change."""
    if scope == "tool" and merged.get("type") == "vbit":
        tip, d = float(merged.get("tip_flat", 0) or 0), float(merged.get("diameter", 0) or 0)
        if tip >= d:
            raise SettingsError(f"The flat tip ({tip:g} mm) must be narrower than the cutting diameter ({d:g} mm).")
    if scope == "material":
        if not str(merged.get("title", "")).strip():
            raise SettingsError("Name must not be empty.")
        known = presets()
        if merged.get("preset") not in known:
            raise SettingsError(f"Speeds preset must be one the cutters have: {', '.join(known)}; "
                                f"not {merged.get('preset')!r}.")
        if (c := merged.get("color")) and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(c)):
            raise SettingsError(f"Colour must be written like #e3cba0, not {c!r}.")


def change(scope: str, name: str, key: str, value=None, reset: bool = False) -> dict:
    """Set one field locally (`scope` = "machine" with a machine id, "tool" with `<tool>@<library>`, or "material"
    with a material id), or reset it.

    Returns the fresh overview. Setting the shipped value again resets the field. A value that is refused
    (`SettingsError`, one plain sentence) writes nothing.
    """
    if scope not in SCOPES:
        raise SettingsError(f"no settings scope {scope!r} ({', '.join(SCOPES)})")
    base, path, entry_id = _target(scope, name)
    flat = _flat(base)
    if key not in flat or key.rsplit(".", 1)[-1] in FIXED or (key == "title" and scope != "material") \
            or (scope == "tool" and key == "type"):   # a cutter's type is what it is, not a setting
        raise SettingsError(f"{name} has no setting {key!r}")
    data = _local(path)
    entry = data if scope == "machine" else data.setdefault(entry_id, {})
    parts = key.split(".")
    if not reset:
        v = _coerce(flat[key], value, key, scope)
        # a machine that names no shipped dialect would fail to load on the next run (config.load_machine)
        if scope == "machine" and key == "mill.dialect" and v not in (known := list_dialects()):
            raise SettingsError(f"Controller dialect must be one of {', '.join(known)}; not {v!r}.")
        if scope != "machine":
            _whole(scope, name, _flat_set(merge(base, entry), parts, v))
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
        if scope != "machine" and not entry:
            data.pop(entry_id, None)
    else:
        node[parts[-1]] = v
    write(path, data)
    return overview()


def _flat_set(data: dict, parts: list[str], value) -> dict:
    """A copy of `data` with the dotted key `parts` set to `value`."""
    out = dict(data)
    if len(parts) == 1:
        out[parts[0]] = value
    else:
        out[parts[0]] = _flat_set(dict(out.get(parts[0], {})), parts[1:], value)
    return out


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
