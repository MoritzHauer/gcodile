"""The layer rules in pyproject.toml ([tool.importlinter]): the checker stays independent of the generators, the layers
point one way, no import cycles, and the Inkscape extension never imports gcodile."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_import_contracts_are_kept():
    # Its own process, run from the repo root: import-linter puts the working directory on sys.path to find inkscape/.
    code = "import sys; from importlinter.cli import lint_imports; sys.exit(lint_imports(no_cache=True, no_logo=True))"
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
