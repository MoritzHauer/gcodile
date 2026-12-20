"""The settings family: `settings.get`, `settings.set`, `settings.reset` (ADR 0008).

The answers are exactly those of `gcodile settings show | set | reset` (`gcodile/data/schemas/settings.schema.json`):
`{"ok": true, "settings": {...}}`, or `{"ok": false, "error": sentence, "scope", "name", "key"}` for a value that is
refused (nothing written). `answer` is the one code path; the CLI command calls it too. In v3 a refused value is a
refusal (a result with `"ok": false`, `engine call` exit 1), not a bad request.
"""
from __future__ import annotations

from typing import Any

from ..model.errors import InputError
from . import BadRequest, Context, method


def answer(action: str = "show", scope: str | None = None, name: str | None = None, key: str | None = None,
           value: Any = None) -> dict:
    """The settings answer for `show`, `set` or `reset` (refused: `ok` false and one plain sentence)."""
    from .. import settings
    try:
        if action in ("set", "reset"):
            data = settings.change(scope or "", name or "", key or "", value, reset=action == "reset")
        else:
            data = settings.overview()
    except InputError as e:   # SettingsError, an unknown machine or library: one plain sentence
        return {"ok": False, "error": str(e), "scope": scope, "name": name, "key": key}
    return {"ok": True, "settings": data}


def _texts(params: dict, verb: str, *names: str) -> list[str]:
    out = []
    for n in names:
        v = params.get(n)
        if not isinstance(v, str) or not v:
            raise BadRequest(f"settings.{verb}: {n} must be given as text (scope, name, key"
                             f"{', value' if verb == 'set' else ''})")
        out.append(v)
    return out


@method("settings.get")
def get(params: dict, ctx: Context) -> dict:
    return answer()


@method("settings.set")
def set_(params: dict, ctx: Context) -> dict:
    scope, name, key = _texts(params, "set", "scope", "name", "key")
    if "value" not in params or params["value"] is None:
        raise BadRequest("settings.set: value must be given (text as on the command line, a number, true/false "
                         "or a list of numbers)")
    return answer("set", scope, name, key, params["value"])


@method("settings.reset")
def reset(params: dict, ctx: Context) -> dict:
    scope, name, key = _texts(params, "reset", "scope", "name", "key")
    return answer("reset", scope, name, key)
