from __future__ import annotations

import functools
import importlib
import sys
import warnings
from typing import Callable, Iterable, Type


def deprecated(reason: str):
    """
    A decorator to mark functions or classes as deprecated.
    Emits a warning when the function or class is used, including the module path.

    A deprecated class is the same class, changed in place: its ``__init__`` warns, then runs the
    original. It keeps its name, qualname, module, docstring and identity (``type(x) is Cls``), and
    its instances pickle as before. A subclass also warns when instantiated.

    :param reason: Explanation of why the function/class is deprecated.
    """

    def decorator(obj: Callable | Type):
        full_path = f"{obj.__module__}.{obj.__qualname__}"

        if isinstance(obj, type):
            # Class deprecation. Looked up through the MRO, so a class that only inherits
            # ``__init__`` gets its own wrapper here and the base is not touched.
            original_init = obj.__init__

            @functools.wraps(original_init)
            def __init__(self, *args, **kwargs):
                warnings.warn(f"Class '{full_path}' is deprecated: {reason}", DeprecationWarning, stacklevel=2)
                original_init(self, *args, **kwargs)

            obj.__init__ = __init__
            return obj
        else:
            # Function deprecation
            @functools.wraps(obj)
            def wrapped(*args, **kwargs):
                warnings.warn(f"Function '{full_path}' is deprecated: {reason}", DeprecationWarning, stacklevel=2)
                return obj(*args, **kwargs)

            return wrapped

    return decorator


def lazy_reexport(
    module_name: str, target: str, names: Iterable[str], *, warn: bool = True
) -> tuple[Callable[[str], object], Callable[[], list[str]]]:
    """Build a module-level ``(__getattr__, __dir__)`` pair re-exporting ``names`` from ``target``.

    For a back-compat shim module. The import of ``target`` is deferred to the first access of a name
    (PEP 562), so importing the shim costs nothing, and, with ``warn``, that first access of each name
    emits a ``DeprecationWarning`` naming the new import path, attributed to the importing line. The
    value is cached in the shim's namespace, so each name warns once per process and later reads are
    plain attribute lookups.
    """
    exported = frozenset(names)

    def __getattr__(name: str) -> object:
        if name not in exported:
            raise AttributeError(f"module {module_name!r} has no attribute {name!r}")
        value = getattr(importlib.import_module(target), name)
        if warn:
            warnings.warn(
                f"{module_name}.{name} is deprecated: import it from {target} instead",
                DeprecationWarning,
                stacklevel=2,
            )
        setattr(sys.modules[module_name], name, value)
        return value

    def __dir__() -> list[str]:
        return sorted(set(vars(sys.modules[module_name])) | exported)

    return __getattr__, __dir__
