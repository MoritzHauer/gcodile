"""Startup cost and light-import boundaries:
- matplotlib is loaded by the code that draws, not on import (`gcodile/mpl.py`).
- `gcodile/__init__.py` is lazy so `import gcodile.check` loads none of shapely, PIL, contourpy, or matplotlib.
- `gcodile/heightmap.py` is pure numpy with zero matplotlib imports.
"""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("module", ["gcodile", "gcodile.__main__"])
def test_import_does_not_load_pyplot(module):
    code = f"import sys, {module}; print('matplotlib.pyplot' in sys.modules, 'gcodile.stack' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert out[0] == "False"
    if module == "gcodile":
        assert out[1] == "False"  # the layer-stack names come on first use


def test_import_check_loads_no_heavy_dependencies():
    code = (
        "import json, sys, gcodile.check; "
        "heavy = ('shapely', 'PIL', 'contourpy', 'matplotlib'); "
        "found = [p for p in heavy if any(m == p or m.startswith(p + '.') for m in sys.modules)]; "
        "print(json.dumps(found))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_heightmap_ast_has_no_matplotlib_import():
    src = (ROOT / "gcodile" / "heightmap.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="gcodile/heightmap.py")
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "matplotlib" or alias.name.startswith("matplotlib."):
                    bad.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "matplotlib" or mod.startswith("matplotlib.") or mod == "mpl":
                bad.append(mod)
    assert not bad, f"gcodile/heightmap.py must not import matplotlib: {bad}"


def test_lazy_names_still_import():
    import gcodile
    from gcodile import (
        Alignment,
        Job,
        Layer,
        Linear,
        Piece,
        PinTrack,
        Rotary,
        Stack,
        Stock,
        build,
        build_stack,
        gcode,
        sim,
        stack,
    )

    assert (Alignment, Layer, Linear, Piece, PinTrack, Rotary, Stack, build_stack) == tuple(
        getattr(stack, n) for n in gcodile._STACK)
    assert set(gcodile._STACK) <= set(gcodile.__all__)
    for name in gcodile.__all__:
        assert getattr(gcodile, name) is not None
    assert isinstance(Stock(10, 10, 5), Stock)
    assert gcode is sys.modules["gcodile.gcode"]
    assert sim is sys.modules["gcodile.sim"]
    assert callable(build) and Job is sys.modules["gcodile.job"].Job
    with pytest.raises(AttributeError):
        _ = gcodile.Nothing  # type: ignore[attr-defined]
