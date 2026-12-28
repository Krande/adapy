"""``__all__`` holds names, not the objects themselves.

An entry that isn't a string makes ``from package import *`` raise ``TypeError``, while every other
import of the package keeps working. The modules are parsed, not imported, so the check doesn't depend on
which optional dependencies are installed.
"""

from __future__ import annotations

import ast
import pathlib

import ada

ADA_ROOT = pathlib.Path(ada.__file__).parent


def _bare_name_entries(source: str) -> list[str]:
    """The bare names among the entries of each list or tuple written out as ``__all__``."""
    found = []
    for stmt in ast.parse(source).body:
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            targets = [stmt.target]
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        if isinstance(stmt.value, (ast.List, ast.Tuple)):
            found += [entry.id for entry in stmt.value.elts if isinstance(entry, ast.Name)]
    return found


def test_a_bare_name_is_found_and_a_starred_entry_is_not():
    assert _bare_name_entries("__all__ = ['a', B, *names]\n__all__ += (C,)\n") == ["B", "C"]


def test_no_module_lists_an_object_in_dunder_all():
    faults = {}
    for path in sorted(ADA_ROOT.rglob("*.py")):
        names = _bare_name_entries(path.read_text(encoding="utf-8"))
        if names:
            faults[path.relative_to(ADA_ROOT).as_posix()] = names
    assert faults == {}


def test_star_import_of_the_fem_exceptions():
    namespace: dict = {}
    exec("from ada.fem.exceptions import *", namespace)
    namespace.pop("__builtins__")
    assert sorted(namespace) == [
        "FEASolverNotInstalled",
        "IncompatibleElements",
        "MeshioNotAvailable",
        "NoBoundaryConditionsApplied",
        "UnsupportedFeature",
    ]
    assert all(issubclass(cls, Exception) for cls in namespace.values())
