"""Startup cost: matplotlib is loaded by the code that draws, not on import (`gcodile/mpl.py`)."""
import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["gcodile", "gcodile.__main__"])
def test_import_does_not_load_pyplot(module):
    code = f"import sys, {module}; print('matplotlib.pyplot' in sys.modules, 'gcodile.stack' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert out[0] == "False"
    if module == "gcodile":
        assert out[1] == "False"  # the layer-stack names come on first use


def test_lazy_names_still_import():
    import gcodile
    from gcodile import Alignment, Layer, Linear, Piece, PinTrack, Rotary, Stack, build_stack, stack

    assert (Alignment, Layer, Linear, Piece, PinTrack, Rotary, Stack, build_stack) == tuple(
        getattr(stack, n) for n in gcodile._STACK)
    assert set(gcodile._STACK) <= set(gcodile.__all__)
    with pytest.raises(AttributeError):
        _ = gcodile.Nothing  # type: ignore[attr-defined]
