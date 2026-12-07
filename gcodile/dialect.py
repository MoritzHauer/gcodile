"""Controller dialects (ADR 0013): what tells one controller's G-code from another's, as data.

A dialect is a TOML file shipped as package data, `gcodile/data/dialects/<id>.toml` (`schema = 1`, a `[provenance]`
table as in ADR 0012). The writer (`post.py`), the reader (`gcode.py`) and the checker (`check.py`) read it from
here; the Rust crate `gcodile-dialect` reads the same file with the same rules (`Dialect::from_toml`).

A dialect file can only narrow what the reader passes or rename the words the writer uses. It cannot loosen a
safety property, so the loader refuses a file that would:

- `schema` other than 1, an unknown or missing key, a value of the wrong type;
- `format.decimals` below 1 or above 8; `format.comment` other than "paren" or "semicolon";
- `format.max_line` above 70 or below the longest move line the writer can form: 64 when `arcs.expressible`
  (G2 with I and J at 3 decimals), 48 otherwise (G1 at 5 decimals);
- a `program.preamble` without G21 and G90 (comments do not count), or with an X, Y or Z word (the first move is
  a vertical G0 Z<safe>), or with G20 or G91 (the file is in mm and absolute);
- a `program.end` that is not one M word of the strict reading;
- `dwell.unit` other than "s" or "ms", a `dwell.word` without "{t}", a `spindle.on` without "{rpm}";
- G2 or G3 in `read.strict.g`, I or J in `read.strict.letters` (the strict reading stays arc-free);
- any of G M X Y Z I J K R F S P in `read.lenient.ignore_letters`;
- a word the writer copies into G-code (preamble, postamble, end, dwell, spindle) that is not one line of printable
  ASCII (no control character: the reader would split the line there);
- a `[provenance]` entry that is not a string or a table of `note` and `flag` ("VERIFY" or "ESTIMATE").

No shipped dialect file at all is `MissingData` (a broken install, as for the profiles in `config.py`).

Standard library only: `import gcodile.check` stays free of heavy dependencies.
"""
from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from types import MappingProxyType
from typing import Any

from .model.errors import InputError, UnknownName
from .model.types import Provenance

__all__ = [
    "MAX_LINE_CAP",
    "SCHEMA",
    "WORD",
    "ArcsSpec",
    "Dialect",
    "DialectError",
    "DwellSpec",
    "FormatSpec",
    "LenientReadSpec",
    "MissingData",
    "ProgramSpec",
    "SpindleSpec",
    "StrictReadSpec",
    "dialect_toml",
    "list_dialects",
    "load_dialect",
    "parse_dialect_toml",
]

# one G-code word: its letter and its number. ASCII digits only, as the Rust reader (`\d` would take any Unicode
# decimal digit, and `float()` would read it)
WORD = re.compile(r"([A-Z])\s*([-+]?[0-9]*\.?[0-9]+)")
COMMENT = re.compile(r"\(.*?\)|;.*")   # a G-code comment, as the reader strips it
SCHEMA = 1
MAX_LINE_CAP = 70        # characters: a dialect may lower the line limit, never raise it (ADR 0013)
FLOOR_ARCS = 64          # the longest G2 line with I and J at 3 decimals
FLOOR_LINES = 48         # the longest G1 line at 5 decimals with four-digit coordinates
MAX_DECIMALS = 8         # more digits than any controller resolves; keeps the line floors meaningful
IGNORE_FORBIDDEN = frozenset("GMXYZIJKRFSP")   # letters the reader must never drop without a trace
COMMENTS = ("paren", "semicolon")
DWELL_UNITS = ("s", "ms")
FLAGS = ("VERIFY", "ESTIMATE")

DIALECTS_DIR = resources.files("gcodile").joinpath("data", "dialects")


class DialectError(InputError):
    """A dialect file that breaks a rule of ADR 0013 (the message says which)."""


class MissingData(RuntimeError):
    """Shipped data (dialects, machine profiles, tool libraries) is not there: a broken install, not a user mistake.
    Defined here, the lowest module that reads package data; `config.MissingData` is the same class."""


@dataclass(frozen=True)
class FormatSpec:
    decimals: int       # default decimals of every number, at least 1
    max_line: int       # characters per line, comments included
    comment: str        # "paren" | "semicolon"


@dataclass(frozen=True)
class ProgramSpec:
    preamble: tuple[str, ...]   # after the header comments, before the first G0 Z<safe>
    postamble: tuple[str, ...]  # before the spindle stop and the end word
    end: str                    # the end word, e.g. "M2"

    @property
    def end_word(self) -> tuple[str, float]:
        """The end word as (letter, number), e.g. ("M", 2.0)."""
        letter, val = WORD.findall(self.end.upper())[0]
        return letter, float(val)


@dataclass(frozen=True)
class DwellSpec:
    word: str   # with "{t}" for the dwell in `unit`
    unit: str   # "s" | "ms"

    def seconds(self, t: float) -> float:
        """A dwell of `t` seconds in this dialect's unit."""
        return t * 1000 if self.unit == "ms" else t


@dataclass(frozen=True)
class SpindleSpec:
    on: str             # with "{rpm}"
    off: str
    spin_up_s: float    # seconds to wait after `on`


@dataclass(frozen=True)
class ArcsSpec:
    expressible: bool   # G2/G3 in G17 with I J centres; R is never written


@dataclass(frozen=True)
class StrictReadSpec:
    g: tuple[float, ...]
    m: tuple[float, ...]
    letters: str        # the word letters allowed; P only with G4


@dataclass(frozen=True)
class LenientReadSpec:
    pass_g: tuple[float, ...]   # G-words passed without a problem
    ignore_letters: str         # letters dropped without a trace


@dataclass(frozen=True)
class Dialect:
    id: str
    title: str
    format: FormatSpec
    program: ProgramSpec
    dwell: DwellSpec
    spindle: SpindleSpec
    arcs: ArcsSpec
    strict: StrictReadSpec
    lenient: LenientReadSpec
    # read-only: a loaded dialect is cached and shared
    provenance: Mapping[str, Provenance] = field(default_factory=lambda: MappingProxyType({}), hash=False)
    source: str = field(default="", compare=False, hash=False, repr=False)   # the TOML text it was read from


# ---------------------------------------------------------------- reading

def _tables(where: str, raw: dict[str, Any], required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
    unknown = sorted(set(raw) - set(required) - set(optional))
    if unknown:
        raise DialectError(f"{where}: unknown key {unknown[0]!r} (expected {', '.join(required + optional)})")
    missing = [k for k in required if k not in raw]
    if missing:
        raise DialectError(f"{where}: missing key {missing[0]!r}")


def _table(where: str, v: Any) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise DialectError(f"{where} must be a table")
    return v


def _int(where: str, v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise DialectError(f"{where} must be a whole number, not {v!r}")
    return v


def _number(where: str, v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        raise DialectError(f"{where} must be a number, not {v!r}")
    return v


def _text(where: str, v: Any) -> str:
    if not isinstance(v, str):
        raise DialectError(f"{where} must be text, not {v!r}")
    return v


def _gcode_text(where: str, v: Any) -> str:
    """A string the writer copies into G-code: one line of printable ASCII (tab allowed). A control character
    (\\v, \\f, \\x1c-\\x1e, ...) would be a line break to the reader (`str.splitlines`)."""
    s = _text(where, v)
    if not s.isascii() or any((ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F for c in s) or not s.strip():
        raise DialectError(f"{where} must be one non-empty line of ASCII, not {s!r}")
    return s


def _numbers(where: str, v: Any) -> tuple[float, ...]:
    if not isinstance(v, list):
        raise DialectError(f"{where} must be a list of numbers")
    return tuple(_number(f"{where}[{i}]", x) for i, x in enumerate(v))


def _letters(where: str, v: Any) -> str:
    s = _text(where, v)
    if not re.fullmatch(r"[A-Z]*", s):
        raise DialectError(f"{where} must be upper-case letters A-Z only, not {s!r}")
    return s


def _words(line: str) -> list[tuple[str, float]]:
    """The words of a line as the reader sees them: comments gone, upper-cased."""
    return [(letter, float(val)) for letter, val in WORD.findall(COMMENT.sub("", line).upper())]


def _provenance(raw: Any) -> dict[str, Provenance]:
    out: dict[str, Provenance] = {}
    for key, entry in _table("[provenance]", raw).items():
        if isinstance(entry, str):
            out[key] = Provenance(note=entry)
            continue
        if not isinstance(entry, dict):
            raise DialectError(f"provenance.{key} must be a table or a string")
        unknown = sorted(set(entry) - {"note", "flag"})
        if unknown:
            raise DialectError(f"provenance.{key} has unknown key {unknown[0]!r} (expected note, flag)")
        note = entry.get("note", "")
        if not isinstance(note, str):
            raise DialectError(f"provenance.{key}.note must be text")
        flag = entry.get("flag")
        if flag is not None and flag not in FLAGS:
            raise DialectError(f"provenance.{key}.flag must be \"VERIFY\" or \"ESTIMATE\", not {flag!r}")
        out[key] = Provenance(note=note, flag=flag)
    return out


def parse_dialect_toml(text: str, *, expected_id: str | None = None) -> Dialect:
    """A dialect from its TOML text, checked against every rule of ADR 0013 (`DialectError` names the first
    broken one). `expected_id`: the id the file must carry (its file name)."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise DialectError(f"dialect: not valid TOML: {e}") from None
    _tables("dialect", raw, ("schema", "id", "title", "format", "program", "dwell", "spindle", "arcs", "read"),
            ("provenance",))
    if _int("schema", raw["schema"]) != SCHEMA:
        raise DialectError(f"schema must be {SCHEMA}, not {raw['schema']!r}")
    did = _text("id", raw["id"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", did):
        raise DialectError(f"id must be lower-case letters, digits, - and _, not {did!r}")
    if expected_id is not None and did != expected_id:
        raise DialectError(f"id {did!r} does not match the file name {expected_id!r}")
    title = _text("title", raw["title"])
    if not title.strip():
        raise DialectError("title must not be empty")

    arcs_raw = _table("[arcs]", raw["arcs"])
    _tables("[arcs]", arcs_raw, ("expressible",))
    if not isinstance(arcs_raw["expressible"], bool):
        raise DialectError(f"arcs.expressible must be true or false, not {arcs_raw['expressible']!r}")
    arcs = ArcsSpec(expressible=arcs_raw["expressible"])

    fmt_raw = _table("[format]", raw["format"])
    _tables("[format]", fmt_raw, ("decimals", "max_line", "comment"))
    decimals = _int("format.decimals", fmt_raw["decimals"])
    if not 1 <= decimals <= MAX_DECIMALS:
        raise DialectError(f"format.decimals must be from 1 to {MAX_DECIMALS}, not {decimals}")
    max_line = _int("format.max_line", fmt_raw["max_line"])
    floor = FLOOR_ARCS if arcs.expressible else FLOOR_LINES
    if max_line > MAX_LINE_CAP:
        raise DialectError(f"format.max_line must be at most {MAX_LINE_CAP}, not {max_line}")
    if max_line < floor:
        raise DialectError(f"format.max_line must be at least {floor} (the longest move line the writer forms"
                           f"{' with arcs' if arcs.expressible else ''}), not {max_line}")
    comment = _text("format.comment", fmt_raw["comment"])
    if comment not in COMMENTS:
        raise DialectError(f"format.comment must be \"paren\" or \"semicolon\", not {comment!r}")

    read_raw = _table("[read]", raw["read"])
    _tables("[read]", read_raw, ("strict", "lenient"))
    strict_raw = _table("[read.strict]", read_raw["strict"])
    _tables("[read.strict]", strict_raw, ("g", "m", "letters"))
    strict = StrictReadSpec(g=_numbers("read.strict.g", strict_raw["g"]), m=_numbers("read.strict.m", strict_raw["m"]),
                            letters=_letters("read.strict.letters", strict_raw["letters"]))
    if arc_g := [g for g in strict.g if g in (2, 3)]:
        raise DialectError(f"read.strict.g must not hold G{arc_g[0]:g}: the strict reading stays arc-free")
    if arc_l := [c for c in strict.letters if c in "IJ"]:
        raise DialectError(f"read.strict.letters must not hold {arc_l[0]}: the strict reading stays arc-free")
    lenient_raw = _table("[read.lenient]", read_raw["lenient"])
    _tables("[read.lenient]", lenient_raw, ("pass_g", "ignore_letters"))
    lenient = LenientReadSpec(pass_g=_numbers("read.lenient.pass_g", lenient_raw["pass_g"]),
                              ignore_letters=_letters("read.lenient.ignore_letters", lenient_raw["ignore_letters"]))
    if bad := sorted(set(lenient.ignore_letters) & IGNORE_FORBIDDEN):
        raise DialectError(f"read.lenient.ignore_letters must not hold {bad[0]}: the reader never drops "
                           f"{' '.join(sorted(IGNORE_FORBIDDEN))} without a trace")

    prog_raw = _table("[program]", raw["program"])
    _tables("[program]", prog_raw, ("preamble", "postamble", "end"))
    for key in ("preamble", "postamble"):
        if not isinstance(prog_raw[key], list):
            raise DialectError(f"program.{key} must be a list of lines")
    preamble = tuple(_gcode_text(f"program.preamble[{i}]", s) for i, s in enumerate(prog_raw["preamble"]))
    postamble = tuple(_gcode_text(f"program.postamble[{i}]", s) for i, s in enumerate(prog_raw["postamble"]))
    pre_words = [w for line in preamble for w in _words(line)]
    for code in (21.0, 90.0):
        if ("G", code) not in pre_words:
            raise DialectError(f"program.preamble must set G{code:g} (G21 and G90 come before the first move)")
    if any(letter in "XYZ" for letter, _ in pre_words):
        raise DialectError("program.preamble must not move: the first move is a vertical G0 Z<safe>")
    for code, why in ((20.0, "inches"), (91.0, "relative moves")):
        if ("G", code) in pre_words:
            raise DialectError(f"program.preamble must not set G{code:g} ({why}): gcodile writes mm and absolute")
    end = _gcode_text("program.end", prog_raw["end"])
    end_words = _words(end)
    if len(end_words) != 1 or end_words[0][0] != "M" or end_words[0][1] not in strict.m \
            or WORD.sub("", end.upper()).strip():
        raise DialectError(f"program.end must be one M word of read.strict.m, not {end!r}")

    dwell_raw = _table("[dwell]", raw["dwell"])
    _tables("[dwell]", dwell_raw, ("word", "unit"))
    dwell = DwellSpec(word=_gcode_text("dwell.word", dwell_raw["word"]), unit=_text("dwell.unit", dwell_raw["unit"]))
    if dwell.unit not in DWELL_UNITS:
        raise DialectError(f"dwell.unit must be \"s\" or \"ms\", not {dwell.unit!r}")
    if "{t}" not in dwell.word:
        raise DialectError(f"dwell.word must hold {{t}} for the dwell, not {dwell.word!r}")

    sp_raw = _table("[spindle]", raw["spindle"])
    _tables("[spindle]", sp_raw, ("on", "off", "spin_up_s"))
    spindle = SpindleSpec(on=_gcode_text("spindle.on", sp_raw["on"]), off=_gcode_text("spindle.off", sp_raw["off"]),
                          spin_up_s=_number("spindle.spin_up_s", sp_raw["spin_up_s"]))
    if "{rpm}" not in spindle.on:
        raise DialectError(f"spindle.on must hold {{rpm}} for the speed, not {spindle.on!r}")
    if spindle.spin_up_s < 0:
        raise DialectError(f"spindle.spin_up_s must be 0 or more, not {spindle.spin_up_s!r}")

    provenance = _provenance(raw["provenance"]) if "provenance" in raw else {}
    return Dialect(id=did, title=title, format=FormatSpec(decimals, max_line, comment),
                   program=ProgramSpec(preamble, postamble, end), dwell=dwell, spindle=spindle, arcs=arcs,
                   strict=strict, lenient=lenient, provenance=MappingProxyType(provenance), source=text)


# ---------------------------------------------------------------- the shipped dialects

def list_dialects() -> list[str]:
    """The ids of the shipped dialects (`gcodile/data/dialects/*.toml`), sorted; none is `MissingData`, so a broken
    install never lists nothing."""
    found = sorted(p.name.removesuffix(".toml") for p in DIALECTS_DIR.iterdir()
                   if p.name.endswith(".toml") and p.is_file()) if DIALECTS_DIR.is_dir() else []
    if not found:
        raise MissingData(f"no dialects found in {DIALECTS_DIR}: this gcodile install has no data. Install it again "
                          f"from the source folder (pip install .) or from a wheel built there (pip wheel .).")
    return found


def dialect_toml(name: str = "grbl") -> str:
    """The TOML text of a shipped dialect; an unknown name is `UnknownName`, no dialects at all `MissingData`."""
    known = list_dialects()
    if name not in known:
        raise UnknownName(f"unknown dialect {name!r} (known: {', '.join(known)})")
    return DIALECTS_DIR.joinpath(f"{name}.toml").read_text(encoding="utf-8")


def load_dialect(name: str = "grbl") -> Dialect:
    """A shipped dialect, read and checked once per id (`load_dialect()` and `load_dialect("grbl")` are one)."""
    return _load_dialect(name)


@cache
def _load_dialect(name: str) -> Dialect:
    return parse_dialect_toml(dialect_toml(name), expected_id=name)
