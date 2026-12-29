"""The package as installed: machine and tool data ship inside the wheel, and a missing data folder is a loud error."""
from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from gcodile import config
from gcodile.__main__ import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("wheel")
    r = subprocess.run([sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "-q", "-w", str(out)],
                       capture_output=True, text=True, timeout=600)
    if r.returncode:   # pip fetches setuptools into its build environment; CI also installs the wheel for real
        pytest.skip(f"could not build the wheel here: {r.stderr.strip().splitlines()[-1:]}")
    [whl] = out.glob("gcodile-*.whl")
    return whl


def test_wheel_holds_the_machine_and_tool_data(wheel):
    names = set(zipfile.ZipFile(wheel).namelist())
    shipped = {p.relative_to(ROOT).as_posix() for p in (ROOT / "gcodile" / "data").rglob("*") if p.is_file()}
    assert shipped and shipped <= names, sorted(shipped - names)
    assert {"gcodile/data/machines/shapeoko-3-xxl.toml", "gcodile/data/tools/mill.toml",
            "gcodile/data/tools/materials.toml", "gcodile/guide.html", "gcodile/app.html",
            "gcodile/data/guide/milling.toml", "gcodile/data/tools/fonts/futural.jhf"} <= names


def test_installed_wheel_finds_its_data(wheel, tmp_path):
    site = tmp_path / "site"
    zipfile.ZipFile(wheel).extractall(site)
    work = tmp_path / "work"   # outside the checkout, so nothing can come from the source folders
    work.mkdir()
    env = {**os.environ, "PYTHONPATH": str(site)}
    probe = ("import gcodile, gcodile.config as c, gcodile.motifs as m;"
             "print(gcodile.__file__); print(c.machine_ids()); print(sorted(c.load_tools('mill')));"
             "print(sorted(c.load_materials())); print(m.font_path('stroke')); print(len(m.listing()))")
    r = subprocess.run([sys.executable, "-c", probe], cwd=work, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    file, ids, tools, materials, font, motifs = r.stdout.splitlines()
    assert Path(file).is_relative_to(site)
    assert "shapeoko-3-xxl" in ids and "flat-4mm-2f" in tools and "multiplex" in materials
    assert Path(font).is_relative_to(site) and Path(font).is_file()
    assert int(motifs) > 0
    r = subprocess.run([sys.executable, "-m", "gcodile", "machines"], cwd=work, env=env, capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0 and "shapeoko-3-xxl" in r.stdout, r.stderr


@pytest.fixture
def no_data(tmp_path, monkeypatch):
    """An install whose data folder is empty."""
    empty = tmp_path / "data"
    (empty / "machines").mkdir(parents=True)
    (empty / "tools").mkdir()
    monkeypatch.setattr(config, "MACHINES_DIR", empty / "machines")
    monkeypatch.setattr(config, "TOOLS_DIR", empty / "tools")
    config._materials.cache_clear()
    yield
    config._materials.cache_clear()


def test_no_machines_is_a_loud_failure(no_data, capsys):
    assert main(["machines"]) == 2
    err = capsys.readouterr().err
    assert "no machine profiles found" in err and "has no data" in err


@pytest.mark.parametrize("lookup", [lambda: config.machine_ids(), lambda: config.load_machine("shapeoko-3-xxl"),
                                    lambda: config.load_tools("mill"), lambda: config.load_materials()])
def test_every_lookup_fails_loudly_without_data(no_data, lookup):
    with pytest.raises(config.MissingData, match="has no data"):
        lookup()


def test_no_data_fails_a_build_and_a_check(no_data, capsys, tmp_path):
    assert main(["build", str(ROOT / "projects" / "heart")]) == 2
    assert "no machine profiles found" in capsys.readouterr().err
    nc = tmp_path / "a.nc"
    nc.write_text("G21\nG90\nG0 Z5\n", encoding="ascii")
    assert main(["check", str(nc), "--machine", "shapeoko-3-xxl", "--stock", "100x95x6", "--tool", "flat-4mm-2f"]) == 2
    assert "no machine profiles found" in capsys.readouterr().err
