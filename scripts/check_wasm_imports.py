"""Fail when a linked WebAssembly core module imports anything (ADR 0014, "Zero imports on the linked artefacts").

    python scripts/check_wasm_imports.py FILE.wasm [FILE.wasm ...]

Lists each module's imports with `wasm-tools print` and fails on any: a missing `getrandom` hook shows up as an
`env.__getrandom_v03_custom` import, a JS shim as `wbg.*` or `__wbindgen_*`, WASI as `wasi_*`. Only core modules are
checked: the leaf artefacts (`gcodile-wasm`, and the `gcodile-component-smoke` core module before
`wasm-tools component new` wraps it), never a component, whose own imports are its WIT world's.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

# `(import "module" "name" (func ...))` at any indentation; a WAT string is "..." with \" escapes
_IMPORT = re.compile(r'^\s*\(import\s+"((?:[^"\\]|\\.)*)"\s+"((?:[^"\\]|\\.)*)"', re.MULTILINE)
_MODULE = re.compile(r"^\(module\b")


def imports_of(wat: str) -> list[str]:
    """`module.name` of every import in the text form of a core module."""
    return [f"{m}.{n}" for m, n in _IMPORT.findall(wat)]


def is_core_module(wat: str) -> bool:
    return bool(_MODULE.match(wat.lstrip()))


def check(path: Path, wasm_tools: str) -> list[str]:
    """The problems of one file: its imports, or why it could not be read as a core module."""
    run = subprocess.run([wasm_tools, "print", str(path)], capture_output=True, text=True, check=False)
    if run.returncode != 0:
        return [f"wasm-tools print failed: {run.stderr.strip()}"]
    if not is_core_module(run.stdout):
        return ["not a core module (check the core module before `wasm-tools component new`)"]
    return [f"imports {name}" for name in imports_of(run.stdout)]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    wasm_tools = shutil.which("wasm-tools")
    if wasm_tools is None:
        print("wasm-tools not found on PATH", file=sys.stderr)
        return 2
    failed = False
    for arg in argv:
        path = Path(arg)
        if not path.is_file():
            print(f"FAIL {path}: no such file")
            failed = True
            continue
        problems = check(path, wasm_tools)
        if problems:
            failed = True
            for p in problems:
                print(f"FAIL {path}: {p}")
        else:
            print(f"ok   {path}: no imports")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
