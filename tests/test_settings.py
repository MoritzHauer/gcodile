"""`gcodile settings` (the engine side of the Inkscape Settings window) and the window's extension side (ADR 0008).

Every test here writes local settings only into its own folder (GCODILE_SETTINGS); the shipped files never change.
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest
from test_package import ENV, EXT, FIX, ROOT, SIGN, _python, run

from gcodile import config, settings
from gcodile.__main__ import main
from gcodile.model import load_schema
from gcodile.package import handshake

DATA = ROOT / "gcodile" / "data"
GCODILE = Path(sys.executable).with_name("gcodile")


@pytest.fixture
def local(tmp_path, monkeypatch):
    folder = tmp_path / "settings"
    monkeypatch.setenv("GCODILE_SETTINGS", str(folder))
    config._materials.cache_clear()
    yield folder
    config._materials.cache_clear()


def shipped() -> str:
    h = hashlib.sha256()
    for p in sorted(DATA.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(DATA)).encode() + p.read_bytes())
    return h.hexdigest()


def cli(capsys, *args):
    code = main(["settings", *args])
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1   # one JSON line, as the window reads it
    answer = json.loads(out)   # every answer holds to gcodile/data/schemas/settings.schema.json
    jsonschema.Draft202012Validator(load_schema("settings")).validate(answer)
    return code, answer


def fields(entries, entry_id):
    return {f["key"]: f for e in entries if e["id"] == entry_id for f in e["fields"]}


def vbit_depth(bit):
    return next(b["usable_depth"] for b in handshake()["vbits"] if b["id"] == bit)


# --- the engine: gcodile settings show | set | reset ---------------------------------------------------------------

def test_show_lists_machines_cutters_and_materials(local, capsys):
    code, r = cli(capsys)
    assert code == 0 and r["ok"]
    o = r["settings"]
    assert o["folder"] == str(local) and "wood" in o["presets"]
    assert any(m["id"] == "shapeoko-3-xxl" and m["kind"] == "mill" for m in o["machines"])
    v60 = fields(o["tools"]["mill"], "v-60deg-1f")
    assert v60["flute_length"]["flag"] == "VERIFY" and v60["flute_length"]["unit"] == "mm"
    mdf = fields(o["materials"], "mdf")
    assert mdf["thicknesses"]["type"] == "list" and "size" not in mdf["thicknesses"]   # a list of values
    assert mdf["sheet"]["size"] == 2 and mdf["thicknesses"]["flag"] == "VERIFY"
    assert not local.exists() or not list(local.rglob("*.toml"))   # showing writes nothing


def test_set_and_reset_a_cutter_reach_the_handshake_and_leave_shipped_files_alone(local, capsys):
    before, depth = shipped(), vbit_depth("v-60deg-1f")
    code, r = cli(capsys, "set", "tool", "v-60deg-1f@mill", "flute_length", "2")
    assert code == 0 and r["ok"]
    f = fields(r["settings"]["tools"]["mill"], "v-60deg-1f")["flute_length"]
    assert f["value"] == 2 and f["local"] and f["base"] == 3
    assert (local / "tools" / "mill.toml").read_text().count("flute_length = 2") == 1
    assert vbit_depth("v-60deg-1f") == pytest.approx(2.0)   # the next Machining window sees the measured length
    assert next(t for t in r["settings"]["tools"]["mill"] if t["id"] == "v-60deg-1f")["usable_depth"] == 2.0

    code, r = cli(capsys, "reset", "tool", "v-60deg-1f@mill", "flute_length")
    assert code == 0 and not fields(r["settings"]["tools"]["mill"], "v-60deg-1f")["flute_length"]["local"]
    assert vbit_depth("v-60deg-1f") == pytest.approx(depth) and not list(local.rglob("*.toml"))
    assert shipped() == before


def test_material_scope_reaches_the_material_library(local, capsys):
    before = shipped()
    code, r = cli(capsys, "set", "material", "mdf", "thicknesses", "3, 5.5, 8")
    assert code == 0 and fields(r["settings"]["materials"], "mdf")["thicknesses"]["value"] == [3, 5.5, 8]
    assert config.load_materials()["mdf"].thicknesses == (3.0, 5.5, 8.0)
    code, r = cli(capsys, "set", "material", "mdf", "sheet", "500 x 800")
    assert code == 0 and config.load_materials()["mdf"].sheet == (500.0, 800.0)
    assert config.load_materials()["multiplex"].thicknesses == (3.0, 4.0, 8.0)   # only what was changed
    for key in ("thicknesses", "sheet"):
        code, r = cli(capsys, "reset", "material", "mdf", key)
        assert code == 0
    assert config.load_materials()["mdf"].thicknesses == (3.0, 4.0, 8.0) and not list(local.rglob("*.toml"))
    assert shipped() == before


@pytest.mark.parametrize("args, sentence", [
    (("machine", "shapeoko-3-xxl", "work_area", "two"), "Work area must be 3 numbers, like 820 x 820 x 70."),
    (("material", "mdf", "thicknesses", "3 abc"),
     "Thicknesses must be one or more numbers in mm, like 3, 4, 8; not '3 abc'."),
    (("material", "mdf", "sheet", "600"), "Board size must be 2 numbers in mm, like 600 x 1000."),
    (("material", "mdf", "thicknesses", "0"), "Thicknesses must be more than 0 and at most 200 mm, not 0."),
    (("material", "mdf", "preset", "steel"), "Speeds preset must be one the cutters have"),
    (("tool", "v-60deg-1f@mill", "flute_length", "two"), "Cutting length must be a number, like 3 mm; not 'two'."),
    (("tool", "v-60deg-1f@mill", "tip_flat", "0.4"), None),   # allowed: below the cutting diameter
    (("tool", "v-60deg-1f@mill", "flutes", "1.5"), "Flutes must be a whole number from 1 to 8, not 1.5."),
    (("tool", "flat-4mm-2f@mill", "type", "vbit"), "flat-4mm-2f@mill has no setting 'type'"),
    (("tool", "no-such-bit@mill", "diameter", "3"), "no tool no-such-bit in gcodile/data/tools/mill.toml"),
])
def test_a_refused_value_is_one_sentence_and_writes_nothing(local, capsys, args, sentence):
    before = shipped()
    code, r = cli(capsys, "set", *args)
    if sentence is None:
        assert code == 0 and r["ok"]
        return
    assert code == 2 and not r["ok"] and r["error"].startswith(sentence)
    assert "\n" not in r["error"] and "Traceback" not in r["error"]
    assert (r["scope"], r["name"], r["key"]) == args[:3]
    assert not local.exists() or not list(local.rglob("*.toml"))
    assert shipped() == before


def test_the_command_line_answers_as_the_window_reads_it(tmp_path):
    """The real program, as the window runs it: one JSON line on stdout, exit code 2 for a refusal."""
    env = {**os.environ, "GCODILE_SETTINGS": str(tmp_path)}
    ok = subprocess.run([sys.executable, "-m", "gcodile", "settings", "set", "tool", "flat-4mm-2f@mill", "flutes",
                         "3"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert ok.returncode == 0 and json.loads(ok.stdout)["ok"]
    bad = subprocess.run([sys.executable, "-m", "gcodile", "settings", "set", "tool", "flat-4mm-2f@mill", "flutes",
                          "many"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert bad.returncode == 2 and json.loads(bad.stdout)["error"].startswith("Flutes must be a number")
    assert "flutes = 3" in (tmp_path / "tools" / "mill.toml").read_text()


def test_handshake_names_the_settings_command():
    assert handshake()["settings"] == 1


def test_make_warns_about_a_raised_preset(local, tmp_path):
    base = config.load_tools("mill")["flat-4mm-2f"].presets["wood"].feed
    settings.change("tool", "flat-4mm-2f@mill", "presets.wood.feed", base + 100)
    res = run(tmp_path / "job", SIGN)
    assert res.ok
    assert any("presets.wood.feed" in w.text and "above the shipped library" in w.text for w in res.warnings)
    settings.change("tool", "flat-4mm-2f@mill", "presets.wood.feed", reset=True)
    res = run(tmp_path / "again", SIGN)
    assert not any("above the shipped library" in w.text for w in res.warnings)


# --- the window's helpers (no display needed) ----------------------------------------------------------------------

def _window_module():
    spec = importlib.util.spec_from_file_location("gcodile_settings_window", EXT / "gcodile_settings_window.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_window_helpers_show_what_the_engine_says(local):
    w = _window_module()
    o = settings.overview()
    assert w.shown([600, 1000], 2) == "600 x 1000" and w.shown([3.0, 4, 8]) == "3, 4, 8"
    assert w.shown(True) == "yes" and w.shown(3.175) == "3.175"
    assert [n for n, _, _ in w.entries(o, "machine")] == ["shapeoko-3-xxl"]   # the mills only
    cutters = w.entries(o, "tool")
    assert all(t["owned"] for _, _, t in cutters) and len(w.entries(o, "tool", True)) > len(cutters)
    names = {n: title for n, title, _ in cutters}
    assert names["v-60deg-1f@mill"] == "V-bit 60 degrees, 1 flute" and names["flat-4mm-2f@mill"] == \
        "Flat 4 mm, 2 flutes"
    assert {n for n, _, _ in w.entries(o, "material")} >= {"mdf", "multiplex"}

    v60 = next(t for n, _, t in cutters if n == "v-60deg-1f@mill")
    heads = [h for h, _ in w.groups(v60, "tool")]
    assert heads[0] == "Measurements" and "Speeds for wood" in heads
    assert all(f["key"] != "type" for _, fs in w.groups(v60, "tool") for f in fs)
    line = w.info(w.field(v60, "flute_length"))
    assert line.startswith("Shipped value.") and "VERIFY: an assumption" in line and "Allowed:" in line

    geo = w.vbit(v60)
    assert geo["usable"] == pytest.approx(v60["usable_depth"]) and geo["limit"] == "the cutting diameter"
    settings.change("tool", "v-60deg-1f@mill", "flute_length", 2)
    v60 = next(t for t in settings.tools("mill") if t["id"] == "v-60deg-1f")
    geo = w.vbit(v60)
    assert geo["usable"] == 2 and geo["limit"] == "the cutting length"
    assert "ends at 2 mm" in w.legend(geo)[-1][1]
    assert w.info(w.field(v60, "flute_length")).startswith("Yours (shipped: 3 mm).")
    sheet = w.field({n: e for n, _, e in w.entries(o, "material")}["mdf"], "sheet")
    assert w.info(sheet).startswith("Shipped value.") and w.shown(sheet["value"], sheet["size"]) == "600 x 1000"


def test_window_asks_the_engine_and_hears_refusals(tmp_path):
    if not GCODILE.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    w = _window_module()
    env = {**os.environ, "GCODILE_SETTINGS": str(tmp_path)}
    old = os.environ.copy()
    os.environ.update(env)
    try:
        ok = w.ask(str(GCODILE), "set", "material", "mdf", "thicknesses", "3 6 8")
        bad = w.ask(str(GCODILE), "set", "material", "mdf", "thicknesses", "three")
        missing = w.ask(str(tmp_path / "nothing"), "show")
    finally:
        os.environ.clear()
        os.environ.update(old)
    assert ok["ok"] and fields(ok["settings"]["materials"], "mdf")["thicknesses"]["value"] == [3, 6, 8]
    assert not bad["ok"] and bad["error"].startswith("Thicknesses must be")
    assert not missing["ok"] and missing["error"].startswith("gcodile could not be run")


# --- the Inkscape effect: Extensions > G-Codile > Settings ---------------------------------------------------------

def _settings_effect(tmp_path, env):
    out = tmp_path / "drawing.svg"
    return subprocess.run([_python(), str(EXT / "gcodile_settings.py"), f"--output={out}", str(FIX / "sign.svg")],
                          env=env, capture_output=True, text=True, timeout=60), out


def _engine(tmp_path, handshake_line):
    fake = tmp_path / "fake-gcodile"
    fake.write_text(f"#!/bin/sh\n[ \"$1\" = engine ] && {handshake_line}\nexit 2\n")
    fake.chmod(0o755)
    return str(fake)


@pytest.mark.parametrize("answer", ["exit 2", "echo '{\"format\": \"gcodile-job\", \"reads\": [1, 2], "
                                              "\"progress\": true, \"vbits\": []}' && exit 0"])
def test_settings_for_an_engine_too_old_is_one_update_sentence(tmp_path, answer):
    """An engine without `gcodile settings` (no handshake at all, or one without the "settings" key)."""
    run_, out = _settings_effect(tmp_path, {**ENV, "GCODILE": _engine(tmp_path, answer)})
    assert run_.returncode != 0 and "Traceback" not in run_.stderr
    assert run_.stderr.strip() == ("This gcodile is too old for the Settings window: update gcodile (git pull, then "
                                   "pip install -e . in its folder) and try again.")
    assert not out.exists()   # the drawing is never touched


def test_settings_without_a_display_points_to_the_app(tmp_path):
    if not GCODILE.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    run_, out = _settings_effect(tmp_path, {**ENV, "GCODILE": str(GCODILE), "GCODILE_SETTINGS": str(tmp_path)})
    assert run_.returncode != 0 and "Traceback" not in run_.stderr
    assert "run gcodile app" in run_.stderr and not out.exists()


def test_settings_window_does_not_block_inkscape_and_opens_once(tmp_path):
    """With a stand-in window that needs no display: the effect returns once the window is up and leaves it running;
    a second run brings that window to the front (SIGUSR1) instead of opening another; the drawing is never written."""
    if not GCODILE.exists():
        pytest.skip("the gcodile program is not installed in this environment")
    stand_in = tmp_path / "window.py"
    log = tmp_path / "log"
    stand_in.write_text(f"""import os, signal, sys, time
import gcodile_settings_window as w

def window(prog, ready):
    signal.signal(signal.SIGUSR1, lambda *a: open({str(log)!r}, "a").write("front\\n"))
    open({str(log)!r}, "a").write(f"open {{prog}}\\n")
    ready()
    while not os.path.exists({str(tmp_path / "close")!r}):
        time.sleep(0.05)
    return True

w.window = window
sys.exit(w.main(sys.argv))
""")
    env = {k: v for k, v in ENV.items() if k != "GCODILE_PLAIN"}
    env.update(GCODILE=str(GCODILE), GCODILE_SETTINGS=str(tmp_path / "settings"),
               GCODILE_SETTINGS_WINDOW=str(stand_in), XDG_RUNTIME_DIR=str(tmp_path))
    record = tmp_path / f"gcodile-settings-{os.getuid()}.pid"
    start = time.monotonic()
    first, out = _settings_effect(tmp_path, env)
    assert first.returncode == 0, first.stderr
    assert time.monotonic() - start < 30 and record.exists()
    pid = int(record.read_text())
    try:
        os.kill(pid, 0)   # the window outlives the effect
        second, _ = _settings_effect(tmp_path, env)
        assert second.returncode == 0, second.stderr
        deadline = time.monotonic() + 10
        while "front" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert log.read_text().splitlines() == [f"open {GCODILE}", "front"]
        assert not out.exists()
    finally:
        (tmp_path / "close").write_text("")
        deadline = time.monotonic() + 10
        while record.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    assert not record.exists()   # the record goes with the window


def test_settings_menu_entry():
    inx = (EXT / "gcodile_settings.inx").read_text()
    assert "<name>Settings</name>" in inx and 'name="G-Codile"' in inx and "gcodile_settings.py" in inx
