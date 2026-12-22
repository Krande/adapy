"""Guard: the model and FEM layers do not depend on the viewer's server/wire package at import.

``ada.comms`` holds the servers, the generated FlatBuffers wire types and the message handlers.
Model code (``ada.api``, ``ada.fem``, ``ada.core``, ``ada.base``, ``ada.geom``) may reach it only
inside the function that talks to a viewer, never at module level, and ``import ada`` must load
none of it.
"""

from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys

import pytest

import ada

# The directory holding the ``ada`` package being tested, wherever it is imported from: the
# checkout, or an installed package whose tests run without the source tree beside them.
SRC = pathlib.Path(ada.__file__).resolve().parent.parent
MODEL_PACKAGES = ("api", "fem", "core", "base", "geom")


def _module_level_comms_imports(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in tree.body:
        # Function and class bodies run later, on the path that needs them; `if TYPE_CHECKING:` never.
        if isinstance(node, (ast.If, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for sub in ast.walk(node):
            names = []
            if isinstance(sub, ast.Import):
                names = [a.name for a in sub.names]
            elif isinstance(sub, ast.ImportFrom) and sub.module and not sub.level:
                names = [sub.module]
            found += [f"{sub.lineno}: {n}" for n in names if n == "ada.comms" or n.startswith("ada.comms.")]
    return found


@pytest.mark.source_check
@pytest.mark.parametrize("package", MODEL_PACKAGES)
def test_no_module_level_import_of_ada_comms(package):
    files = sorted((SRC / "ada" / package).rglob("*.py"))
    assert files, f"no sources found for ada.{package} under {SRC}"
    offenders = []
    for py in files:
        offenders += [f"{py.relative_to(SRC)}:{hit}" for hit in _module_level_comms_imports(py)]
    assert not offenders, "model code imports ada.comms at module level:\n" + "\n".join(offenders)


def test_import_ada_loads_no_comms_module():
    code = "import sys, ada; print(','.join(sorted(m for m in sys.modules if m.startswith('ada.comms'))))"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [str(SRC), os.environ.get("PYTHONPATH", "")] if p)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"`import ada` loaded: {out.stdout.strip()}"
