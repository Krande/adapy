"""Guard: the clash library and the model code it shares with the REST package do not import ada.comms.

``ada.clash`` (group models, member rebuilds) and ``ada.comms.rest`` (selection export, clash jobs)
both read a source and move a selection out of it. That code lives below both -- the loader in
``ada.cadit.load`` (its formats and error in ``ada.core.source_formats``), the selection editing in
``ada.core.model_selection`` -- so the library never reaches up into the server package, not even
lazily, inside a function.

The two ``ada.core`` modules are also copied one by one into the slim API image, which has no CAD
or modelling stack, so they may import only the standard library at module level.
"""

from __future__ import annotations

import ast
import pathlib
import sys

import pytest

import ada

# The package being tested, wherever it is imported from: the checkout, or an installed package
# whose tests run without the source tree beside them.
SRC = pathlib.Path(ada.__file__).resolve().parent
SHARED = [SRC / "core" / "source_formats.py", SRC / "core" / "model_selection.py"]
LOADER = SRC / "cadit" / "load.py"


def _imports(tree: ast.AST) -> list[tuple[int, str]]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.append((node.lineno, node.module))
    return out


@pytest.mark.source_check
@pytest.mark.parametrize(
    "path",
    [*sorted((SRC / "clash").rglob("*.py")), *SHARED, LOADER],
    ids=lambda p: str(p.relative_to(SRC)),
)
def test_no_import_of_ada_comms(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    offenders = [f"{n}: {m}" for n, m in _imports(tree) if m == "ada.comms" or m.startswith("ada.comms.")]
    assert not offenders, f"{path.relative_to(SRC)} imports ada.comms:\n" + "\n".join(offenders)


@pytest.mark.source_check
@pytest.mark.parametrize("path", SHARED, ids=lambda p: p.name)
def test_shared_modules_are_stdlib_only_at_module_level(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            top += _imports(node)
    third_party = [m for _n, m in top if m != "__future__" and m.split(".")[0] not in sys.stdlib_module_names]
    assert not third_party, f"{path.name} imports {third_party} at module level"
