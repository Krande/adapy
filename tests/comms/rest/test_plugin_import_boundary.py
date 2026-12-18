"""``rest/plugin_registry.py`` is the one place the REST side touches ``ada.plugins``.

Read from the source with ``ast``, importing nothing: a module that reaches around the registry
breaks the slim runtime that has no ``ada.plugins``, and the registry's one failure policy.
"""

from __future__ import annotations

import ast
import pathlib

import ada

REST = pathlib.Path(ada.__file__).parent / "comms" / "rest"
ALLOWED = {"plugin_registry.py"}


def _imports_ada_plugins(path: pathlib.Path) -> list[int]:
    package = ["ada", "comms", "rest", *path.relative_to(REST).parts[:-1]]
    lines = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            if any(a.name == "ada.plugins" or a.name.startswith("ada.plugins.") for a in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - (node.level - 1)] if node.level else []
            module = ".".join(base + ([node.module] if node.module else []))
            if module == "ada.plugins" or module.startswith("ada.plugins."):
                lines.append(node.lineno)
            elif module == "ada" and any(a.name == "plugins" for a in node.names):
                lines.append(node.lineno)
    return lines


def test_only_the_plugin_registry_imports_ada_plugins():
    offenders = []
    for path in sorted(REST.rglob("*.py")):
        if path.name in ALLOWED and path.parent == REST:
            continue
        offenders += [f"{path.relative_to(REST)}:{n}" for n in _imports_ada_plugins(path)]
    assert not offenders, "import ada.plugins through rest/plugin_registry.py instead:\n" + "\n".join(offenders)
