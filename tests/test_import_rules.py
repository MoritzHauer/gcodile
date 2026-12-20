"""The layer rules in pyproject.toml ([tool.importlinter]): the checker stays independent of the generators, the layers
point one way and name every module, no import cycles, and the Inkscape extension never imports gcodile."""
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_import_contracts_are_kept():
    # Its own process, run from the repo root: import-linter puts the working directory on sys.path to find inkscape/.
    code = "import sys; from importlinter.cli import lint_imports; sys.exit(lint_imports(no_cache=True, no_logo=True))"
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def _layer_entries() -> list[str]:
    contracts = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["importlinter"]["contracts"]
    layers = next(c for c in contracts if c["id"] == "layers")
    assert layers.get("exhaustive") is True, "the layers contract must stay exhaustive (D17)"
    return [name.strip() for layer in layers["layers"] for name in re.split(r"[:|]", layer)]


def test_every_module_is_in_a_layer():
    # Fast and with a plain message; the contract's `exhaustive = true` makes lint-imports fail the same way (D17).
    entries = _layer_entries()
    assert len(entries) == len(set(entries)), "a module is named in two layers"
    package = ROOT / "gcodile"
    modules = sorted(".".join(path.relative_to(package).with_suffix("").parts).removesuffix(".__init__")
                     for path in package.rglob("*.py") if path != package / "__init__.py")
    missing = [m for m in modules if not any(m == e or m.startswith(e + ".") for e in entries)]
    assert not missing, f"modules in no layer of the `layers` contract in pyproject.toml: {missing}"
