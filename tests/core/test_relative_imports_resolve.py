"""Every relative import in ``ada`` names a module that exists on disk.

A lazy ``from .x import y`` inside a function is not executed by importing the module, so a
package split that moves ``x`` one level up or down leaves a failure that only fires at runtime.
That is how a worker came to crash at boot after ``worker.py`` became a package:
``from .utility import`` began naming ``ada.comms.rest.worker.utility`` instead of
``ada.comms.rest.utility``. This walks the AST of every module and resolves each relative import
against the source tree, without importing anything, so the mistake fails here rather than in a
running deployment and regardless of which optional dependencies the test environment carries.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

import ada

ADA_ROOT = pathlib.Path(ada.__file__).parent


def _module_exists(parts: list[str]) -> bool:
    base = ADA_ROOT.parent.joinpath(*parts)
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _defined_names(init: pathlib.Path) -> tuple[set[str], bool]:
    """Names a package ``__init__`` binds at module level (parsed, not imported), and whether it can
    provide others dynamically (a module ``__getattr__`` or a star import)."""
    names: set[str] = set()
    dynamic = False

    def visit(stmts):
        nonlocal dynamic
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(st.name)
                dynamic = dynamic or st.name == "__getattr__"
            elif isinstance(st, (ast.Import, ast.ImportFrom)):
                for alias in st.names:
                    if alias.name == "*":
                        dynamic = True
                    else:
                        names.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = st.targets if isinstance(st, ast.Assign) else [st.target]
                for t in targets:
                    for n in ast.walk(t):
                        if isinstance(n, ast.Name):
                            names.add(n.id)
            elif isinstance(st, ast.If):
                visit(st.body)
                visit(st.orelse)
            elif isinstance(st, ast.Try):
                visit(st.body)
                for h in st.handlers:
                    visit(h.body)
                visit(st.orelse)
                visit(st.finalbody)
            elif isinstance(st, (ast.With, ast.For, ast.While)):
                visit(st.body)

    visit(ast.parse(init.read_text(encoding="utf-8")).body)
    return names, dynamic


def _name_available(target: list[str], name: str) -> bool:
    if _module_exists(target + [name]):
        return True
    init = ADA_ROOT.parent.joinpath(*target) / "__init__.py"
    if not init.is_file():
        return False
    names, dynamic = _defined_names(init)
    return dynamic or name in names


def _resolves(package: list[str], node: ast.ImportFrom) -> bool:
    up = node.level - 1
    if up > len(package):
        return False
    base = package[: len(package) - up] if up else package
    target = base + (node.module.split(".") if node.module else [])
    names = [alias.name for alias in node.names if alias.name != "*"]
    if node.module is None:
        # ``from . import x``: the package always exists; what must exist is each ``x``, as a
        # submodule or a name its ``__init__`` binds.
        return all(_name_available(target, n) for n in names)
    if _module_exists(target):
        return True
    # ``from .pkg import name`` may name submodules rather than attributes.
    return bool(names) and all(_module_exists(target + [n]) for n in names)


@pytest.mark.source_check
def test_every_relative_import_resolves():
    unresolved: list[str] = []
    for path in sorted(ADA_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        package = list(path.relative_to(ADA_ROOT.parent).with_suffix("").parts)[:-1]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level and not _resolves(package, node):
                rel = path.relative_to(ADA_ROOT.parent)
                unresolved.append(f"{rel}:{node.lineno}: from {'.' * node.level}{node.module or ''} import ...")
    assert not unresolved, "unresolvable relative imports:\n" + "\n".join(unresolved)
