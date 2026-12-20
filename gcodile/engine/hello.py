"""The engine family: `engine.hello` (versions and capabilities) and `engine.shutdown`.

`engine.hello` answers with today's handshake object (`package.handshake()`, what `gcodile engine` prints) plus the
v3 keys of protocol-v3.md "engine.hello". The old keys keep their meaning: `reads` stays the list of job versions,
the map of all documents is the new key `documents`. Strict schema: `gcodile/data/schemas/hello.schema.json`.
"""
from __future__ import annotations

from typing import Any

from . import PROTOCOL, BadRequest, Context, method
from .results import engine_version

PROTOCOLS = (PROTOCOL,)
PAIR_VERSIONS = (1,)       # pair.json (`inlay_model.VERSION`)
SETTINGS_VERSIONS = (1,)   # the settings answer (`package.SETTINGS`)


def ops_capabilities() -> dict[str, Any]:
    """`capabilities.ops`: every operation kind this engine runs, with its parameters. Empty until the operation
    registry (phase 2, lab/p2-ops) is wired in here."""
    return {}


def geometry_backend() -> str:
    from ..medial import GEOMETRY_BACKEND
    return GEOMETRY_BACKEND


def hello_object() -> dict:
    """The handshake object with the v3 keys (no negotiation: what this engine has)."""
    from ..dialect import list_dialects
    from ..package import READS, handshake
    return {"protocol": "gcodile", "protocols": list(PROTOCOLS), "engine": engine_version(), **handshake(),
            "documents": {"job": list(READS), "pair": list(PAIR_VERSIONS), "settings": list(SETTINGS_VERSIONS)},
            "capabilities": {"ops": ops_capabilities(), "dialects": list_dialects(), "previews": [],
                             "geometry": geometry_backend(), "session": True, "cancel": True,
                             "transports": ["stdio"]}}


def _ints(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in v)


@method("engine.hello")
def hello(params: dict, ctx: Context) -> dict:
    client = params.get("client", {})
    if not isinstance(client, dict):
        raise BadRequest("engine.hello: client must be an object, e.g. {\"name\": \"...\", \"version\": \"...\"}")
    wanted = params.get("protocols", list(PROTOCOLS))
    if not _ints(wanted):
        raise BadRequest("engine.hello: protocols must be a list of protocol versions (integers), e.g. [3]")
    common = sorted(set(wanted) & set(PROTOCOLS), reverse=True)
    if not common:
        raise BadRequest(f"engine.hello: no common protocol version: the client speaks {sorted(wanted)}, this engine "
                         f"speaks {list(PROTOCOLS)}. Update gcodile or the host's add-on.")
    return {**hello_object(), "protocols": common}


@method("engine.shutdown")
def shutdown(params: dict, ctx: Context) -> dict:
    """Ends a session (`serve.py` stops reading after it). In one-shot it does nothing."""
    return {"ok": True}
