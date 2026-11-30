"""Settings and redrawable objects of a code project: what can change without editing job.py.

A job.py declares them where it uses them:

    from gcodile.params import named, param

    WATER_LINE = param("water_line", 58.0, "mm", 45, 75, "top edge of the water band in front")

    def fish():
        body = ...                                        # generated: Béziers, buffers, unions
        return named("fish", body, "the fish, seen from the front")

param() returns the value to use: its default, or the value set in params.json next to job.py (from the app,
`gcodile code set` or Python, see gcodile.code). named() returns the geometry to use: the generated one, or the
one redrawn in Inkscape and loaded back (overrides/<name>.svg). Everything built from them (cut-outs, tracks,
holes, pockets, G-code, checks) is derived again on every build.

Outside a code-project load (a plain import, a test, `python job.py`) both return their default, so a job.py
with a params block still works on its own. Declare module-level constants with param() at the top of job.py
and compute what depends on them inside functions or at module level after them: the module is executed with
the values in place, so both see the set value.
"""
from __future__ import annotations

import contextvars
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from .problems import InputError

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class ParamError(InputError):
    """A value or an object that the project's declarations do not allow (the message says why)."""


@dataclass
class Param:
    """One setting: a number (with unit and range), a whole number, yes/no, a text or a choice."""
    name: str
    default: Any
    unit: str = ""
    min: float | None = None
    max: float | None = None
    help: str = ""
    options: list | None = None         # a choice: the allowed values
    step: float | None = None           # for sliders in the app

    @property
    def kind(self) -> str:
        if self.options:
            return "choice"
        if isinstance(self.default, bool):
            return "bool"
        if isinstance(self.default, int):
            return "int"
        if isinstance(self.default, float):
            return "number"
        return "text"

    def cast(self, v) -> Any:
        """`v` (also a string from the command line) as this setting's type, or ParamError."""
        kind = self.kind
        try:
            if kind == "bool":
                if isinstance(v, str):
                    if v.lower() not in ("1", "0", "true", "false", "yes", "no", "on", "off"):
                        raise ValueError(v)
                    v = v.lower() in ("1", "true", "yes", "on")
                v = bool(v)
            elif kind == "int":
                f = float(v)
                if f != int(f):
                    raise ValueError(v)
                v = int(f)
            elif kind == "number":
                v = float(v)
            elif kind == "choice":
                options = self.options or []
                match = [o for o in options if str(o) == str(v)]
                if not match:
                    raise ParamError(f"{self.name}: {v!r} is not one of {', '.join(map(str, options))}")
                v = match[0]
            else:
                v = str(v)
        except (TypeError, ValueError) as e:
            if isinstance(e, ParamError):
                raise
            raise ParamError(f"{self.name}: {v!r} is not a {kind}") from None
        too_low = self.min is not None and v < self.min
        if kind in ("number", "int") and (too_low or (self.max is not None and v > self.max)):
            raise ParamError(f"{self.name}: {v:g} {self.unit} is outside {self.range_text}")
        return v

    @property
    def range_text(self) -> str:
        lo = "" if self.min is None else f"{self.min:g}"
        hi = "" if self.max is None else f"{self.max:g}"
        return f"{lo}..{hi} {self.unit}".strip()


@dataclass
class Named:
    """A named object: the geometry job.py generates and, if it was redrawn, the geometry that replaces it."""
    name: str
    generated: BaseGeometry
    help: str = ""
    override: BaseGeometry | None = None

    @property
    def kind(self) -> str:
        """`area` (polygons: an outline, a hole, a pocket) or `line` (a path, e.g. a track's centre line)."""
        return "line" if isinstance(self.generated, LineString) else "area"

    @property
    def geometry(self) -> BaseGeometry:
        return self.override if self.override is not None else self.generated


@dataclass
class Session:
    """What one load of job.py declared, and the values and redrawn objects it was given."""
    values: dict[str, Any] = field(default_factory=dict)        # name -> value set (params.json)
    overrides: dict[str, BaseGeometry] = field(default_factory=dict)  # object name -> redrawn geometry
    params: dict[str, Param] = field(default_factory=dict)      # in the order job.py declares them
    objects: dict[str, Named] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)           # set values the declarations refuse


_SESSION: contextvars.ContextVar[Session | None] = contextvars.ContextVar("gcodile_params", default=None)


@contextmanager
def collecting(session: Session):
    """Run job.py inside this: param() and named() take their values from `session` and record themselves."""
    token = _SESSION.set(session)
    try:
        yield session
    finally:
        _SESSION.reset(token)


def param(name: str, default, unit: str = "", min: float | None = None, max: float | None = None, help: str = "",
          options: list | None = None, step: float | None = None):
    """Declare a setting and return its value: `default`, or what params.json sets for `name`."""
    if not NAME.fullmatch(name):
        raise InputError(f"param name {name!r}: letters, digits, '_' and '-' only")
    p = Param(name, default, unit, min, max, help, list(options) if options else None, step)
    p.cast(default)  # the default itself must be allowed
    s = _SESSION.get()
    if s is None:
        return default
    known = s.params.get(name)
    if known is not None and known.default != default:
        raise InputError(f"param '{name}' is declared twice with different defaults ({known.default!r}, {default!r})")
    s.params.setdefault(name, p)
    if name not in s.values:
        return default
    try:
        return p.cast(s.values[name])
    except ParamError as e:
        s.problems.append(f"{e}: the default {default!r} is used")
        return default


def named(name: str, geometry: BaseGeometry, help: str = "") -> BaseGeometry:
    """Declare a named object and return the geometry to use: `geometry`, or its redrawn replacement.

    `geometry` is polygons (an outline, a window, a pocket shape) or a LineString (a path, e.g. a track). It is
    in picture coordinates (mm, Y up), the same as everything else in job.py."""
    if not NAME.fullmatch(name):
        raise TypeError(f"object name {name!r}: letters, digits, '_' and '-' only (it names a file)")
    if not isinstance(geometry, (Polygon, MultiPolygon, LineString)):
        raise InputError(f"object '{name}': a Polygon, MultiPolygon or LineString, not {type(geometry).__name__}")
    s = _SESSION.get()
    if s is None:
        return geometry
    obj = s.objects.get(name)
    if obj is None:
        redrawn = s.overrides.get(name)
        if redrawn is not None and isinstance(redrawn, LineString) != isinstance(geometry, LineString):
            kind = lambda g: "line" if isinstance(g, LineString) else "area"
            s.problems.append(f"object '{name}': the redrawn file is a {kind(redrawn)}"
                              f", job.py now makes it a {kind(geometry)}: "
                              f"the generated one is used (revert it or load a new drawing)")
            redrawn = None
        obj = s.objects[name] = Named(name, geometry, help, redrawn)
    else:  # called again (e.g. once per pose): the last generated geometry counts
        obj.generated, obj.help = geometry, help or obj.help
    return obj.geometry
