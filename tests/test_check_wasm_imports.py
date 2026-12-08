"""`scripts/check_wasm_imports.py` on the text form of small core modules (and on real ones when wasm-tools is there)."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_wasm_imports", ROOT / "scripts" / "check_wasm_imports.py")
assert _spec is not None and _spec.loader is not None
wasm_imports = importlib.util.module_from_spec(_spec)
sys.modules["check_wasm_imports"] = wasm_imports
_spec.loader.exec_module(wasm_imports)

CLEAN = """(module
  (type (;0;) (func (param i32 i32) (result i32)))
  (memory (;0;) 17)
  (export "memory" (memory 0))
  (export "gcodile_wasm_check" (func 0))
  (func (;0;) (type 0) (param i32 i32) (result i32) i32.const 0)
)
"""

WITH_IMPORTS = """(module
  (type (;0;) (func (param i32 i32) (result i32)))
  (import "env" "__getrandom_v03_custom" (func (;0;) (type 0)))
  (import "wasi_snapshot_preview1" "fd_write" (func (;1;) (type 0)))
    (import "wbg" "__wbindgen_\\"quoted" (func (;2;) (type 0)))
  (memory (;0;) 17)
)
"""


def test_a_clean_module_has_no_imports():
    assert wasm_imports.is_core_module(CLEAN)
    assert wasm_imports.imports_of(CLEAN) == []


def test_every_import_is_listed():
    assert wasm_imports.imports_of(WITH_IMPORTS) == [
        "env.__getrandom_v03_custom",
        "wasi_snapshot_preview1.fd_write",
        'wbg.__wbindgen_\\"quoted',
    ]


def test_a_component_is_not_a_core_module():
    assert not wasm_imports.is_core_module("(component\n  (core module (;0;)\n")


@pytest.mark.skipif(shutil.which("wasm-tools") is None, reason="wasm-tools not installed")
def test_the_script_fails_on_an_import(tmp_path):
    for name, wat, code in (("clean", CLEAN, 0), ("dirty", WITH_IMPORTS, 1)):
        src, out = tmp_path / f"{name}.wat", tmp_path / f"{name}.wasm"
        src.write_text(wat, encoding="utf-8")
        subprocess.run(["wasm-tools", "parse", str(src), "-o", str(out)], check=True)
        assert wasm_imports.main([str(out)]) == code
    assert wasm_imports.main([str(tmp_path / "missing.wasm")]) == 1
