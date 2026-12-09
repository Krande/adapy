from __future__ import annotations

import functools
import warnings
from typing import Callable, Type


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
