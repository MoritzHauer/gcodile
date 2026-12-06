"""Optional native extension (`_gcodile_native`) dispatch and pure-Python fallback hook.

Environment controls:
- `GCODILE_NATIVE=auto` (default): use `_gcodile_native` when installed and `ABI_VERSION == EXPECTED_ABI`;
  otherwise fall back to pure Python (with a `RuntimeWarning` on ABI mismatch or missing symbol).
- `GCODILE_NATIVE=0` or `off`: force pure Python even if `_gcodile_native` is installed.
- `GCODILE_NATIVE=1` or `on`: require `_gcodile_native`; raise `RuntimeError` if missing, ABI-mismatched,
  or missing a requested kernel symbol.
- `GCODILE_NATIVE_DISABLE=name1,name2`: comma-separated kernel names forced to pure Python.
"""
from __future__ import annotations

import importlib
import os
import warnings
from typing import Any

EXPECTED_ABI: int = 1

_UNLOADED = object()
_cached_mod: Any = _UNLOADED
_cached_err: str | None = None
_cached_abi_mismatch: bool = False
_warned: set[str] = set()


def _mode() -> str:
    raw = os.environ.get("GCODILE_NATIVE", "auto").strip().lower()
    if raw in ("", "auto"):
        return "auto"
    if raw in ("0", "off"):
        return "off"
    if raw in ("1", "on"):
        return "on"
    raise ValueError(f"invalid GCODILE_NATIVE={raw!r} (expected auto, 0/off, or 1/on)")


def _disabled() -> set[str]:
    raw = os.environ.get("GCODILE_NATIVE_DISABLE", "")
    return {tok.strip() for tok in raw.split(",") if tok.strip()}


def _reset() -> None:
    """Clear the cached import state (for tests)."""
    global _cached_mod, _cached_err, _cached_abi_mismatch
    _cached_mod = _UNLOADED
    _cached_err = None
    _cached_abi_mismatch = False
    _warned.clear()


def load() -> Any | None:
    """Load `_gcodile_native` lazily on first call, honoring `GCODILE_NATIVE` and `EXPECTED_ABI`."""
    global _cached_mod, _cached_err, _cached_abi_mismatch
    mode = _mode()
    if mode == "off":
        return None
    if _cached_mod is _UNLOADED:
        try:
            mod = importlib.import_module("_gcodile_native")
        except ImportError:
            _cached_mod = None
            _cached_err = "native extension '_gcodile_native' is not installed"
            _cached_abi_mismatch = False
        else:
            abi = getattr(mod, "ABI_VERSION", None)
            if abi != EXPECTED_ABI:
                _cached_mod = None
                _cached_err = f"_gcodile_native ABI_VERSION={abi!r} does not match expected {EXPECTED_ABI}"
                _cached_abi_mismatch = True
            else:
                _cached_mod = mod
                _cached_err = None
                _cached_abi_mismatch = False
    if _cached_mod is not None:
        return _cached_mod
    if mode == "on":
        raise RuntimeError(_cached_err or "_gcodile_native is not available")
    if _cached_abi_mismatch and "__abi__" not in _warned:
        _warned.add("__abi__")
        warnings.warn(f"{_cached_err}; falling back to pure Python", RuntimeWarning, stacklevel=2)
    return None


def kernel(name: str) -> Any | None:
    """Return a native kernel symbol by name, or `None` to fall back to pure Python."""
    if name in _disabled():
        return None
    mode = _mode()
    mod = load()
    if mod is None:
        return None
    fn = getattr(mod, name, None)
    if fn is not None:
        return fn
    if mode == "on":
        raise RuntimeError(f"_gcodile_native does not export kernel {name!r}")
    if name not in _warned:
        _warned.add(name)
        warnings.warn(f"_gcodile_native is missing kernel {name!r}; falling back to pure Python",
                      RuntimeWarning, stacklevel=2)
    return None


def available() -> bool:
    """Whether the native extension is enabled, loaded, and ABI-compatible."""
    return load() is not None
