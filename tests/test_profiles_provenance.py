"""Profile `schema = 1` and structured `[provenance]` tables on shipped machine, tool, and material TOMLs."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from gcodile import config, settings
from gcodile.model import Provenance

ROOT = Path(__file__).resolve().parent.parent
MACHINES_DIR = ROOT / "gcodile" / "data" / "machines"
TOOLS_DIR = ROOT / "gcodile" / "data" / "tools"
GUIDE_DIR = ROOT / "gcodile" / "data" / "guide"


def _shipped_tomls() -> list[Path]:
    return sorted(MACHINES_DIR.glob("*.toml")) + sorted(TOOLS_DIR.glob("*.toml")) + sorted(GUIDE_DIR.glob("*.toml"))


def test_every_shipped_profile_declares_schema_1_and_provenance():
    files = _shipped_tomls()
    assert len(files) >= 6
    for path in files:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        assert raw.get("schema") == 1, f"{path.name}: missing or wrong schema version"
        prov = raw.get("provenance")
        assert isinstance(prov, dict) and prov, f"{path.name}: missing [provenance] table"
        for key, entry in prov.items():
            assert isinstance(entry, dict), f"{path.name}: provenance[{key!r}] must be a table"
            assert isinstance(entry.get("note"), str) and entry["note"], f"{path.name}: provenance[{key!r}] lacks note"
            flag = entry.get("flag")
            assert flag in (None, "VERIFY", "ESTIMATE"), f"{path.name}: provenance[{key!r}] bad flag {flag!r}"


def test_config_data_loaders_strip_schema_and_provenance():
    for mid in config.machine_ids():
        data = config.machine_data(mid, local=False)
        assert "schema" not in data and "provenance" not in data
        prov = config.machine_provenance(mid)
        assert prov and all(isinstance(v, Provenance) for v in prov.values())
    for lib in config.tool_libraries():
        data = config.tools_data(lib, local=False)
        assert "schema" not in data and "provenance" not in data
        prov = config.tools_provenance(lib)
        assert prov and all(isinstance(v, Provenance) for v in prov.values())


def test_settings_overview_has_no_leaked_meta_and_preserves_ui_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("GCODILE_SETTINGS", str(tmp_path / "settings"))
    config._materials.cache_clear()
    try:
        ov = settings.overview()
    finally:
        config._materials.cache_clear()

    assert {"machines", "tools", "materials", "presets", "folder"} == set(ov)
    for m in ov["machines"]:
        keys = {f["key"] for f in m["fields"]}
        assert not any(k == "schema" or k == "provenance" or k.startswith("provenance.") for k in keys)
    for entries in ov["tools"].values():
        assert all(e["id"] not in ("schema", "provenance") for e in entries)
        for e in entries:
            keys = {f["key"] for f in e["fields"]}
            assert not any(k == "schema" or k == "provenance" or k.startswith("provenance.") for k in keys)
    assert all(e["id"] not in ("schema", "provenance") for e in ov["materials"])
    for e in ov["materials"]:
        keys = {f["key"] for f in e["fields"]}
        assert not any(k == "schema" or k == "provenance" or k.startswith("provenance.") for k in keys)

    # Shapeoko mill.arcs merges the continuation comment and carries flag = VERIFY
    shapeoko = next(m for m in ov["machines"] if m["id"] == "shapeoko-3-xxl")
    arcs = next(f for f in shapeoko["fields"] if f["key"] == "mill.arcs")
    assert arcs["flag"] == "VERIFY"
    assert "$12 arc tolerance" in arcs["note"] and "VERIFY with $$" in arcs["note"]


def test_shipped_inline_comments_agree_with_provenance_entries():
    for mid in config.machine_ids():
        path = MACHINES_DIR / f"{mid}.toml"
        inline = settings.notes(path)
        prov = config.machine_provenance(mid)
        assert set(prov) == set(inline), f"{path.name}: provenance keys != inline comment keys"
        for key, comment in inline.items():
            entry = prov[key]
            # Continuation lines (such as shapeoko-3-xxl.toml mill.arcs) may extend the single-line comment
            assert entry.note.startswith(comment), f"{path.name} {key!r}: {entry.note!r} does not match {comment!r}"
            expected_flag = "VERIFY" if "VERIFY" in entry.note else ("ESTIMATE" if "ESTIMATE" in entry.note else None)
            assert entry.flag == expected_flag, f"{path.name} {key!r}: flag {entry.flag!r} != {expected_flag!r}"

    for lib in config.tool_libraries():
        path = TOOLS_DIR / f"{lib}.toml"
        inline = settings.notes(path)
        prov = config.tools_provenance(lib)
        assert set(prov) == set(inline), f"{path.name}: provenance keys != inline comment keys"
        for key, comment in inline.items():
            entry = prov[key]
            assert entry.note == comment, f"{path.name} {key!r}: {entry.note!r} != {comment!r}"
            expected_flag = "VERIFY" if "VERIFY" in entry.note else ("ESTIMATE" if "ESTIMATE" in entry.note else None)
            assert entry.flag == expected_flag, f"{path.name} {key!r}: flag {entry.flag!r} != {expected_flag!r}"


def test_settings_falls_back_to_inline_comments_when_provenance_absent(monkeypatch):
    monkeypatch.setattr(settings, "machine_provenance", lambda _mid: {})
    m = settings.machine("shapeoko-3-xxl")
    max_feed = next(f for f in m["fields"] if f["key"] == "mill.max_feed")
    assert max_feed["flag"] == "ESTIMATE"
    assert "any feed above this is an error" in max_feed["note"]
    # Without structured provenance, the continuation comment on mill.arcs is not captured by single-line notes()
    arcs = next(f for f in m["fields"] if f["key"] == "mill.arcs")
    assert "flag" not in arcs
    assert "G2/G3" in arcs["note"]


def test_machine_and_tools_provenance_unknown_names_raise():
    with pytest.raises(config.UnknownName):
        config.machine_provenance("no-such-machine")
    with pytest.raises(config.UnknownName):
        config.tools_provenance("no-such-library")
