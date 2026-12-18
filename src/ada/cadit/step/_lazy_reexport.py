"""Lazy re-export for the back-compat shims under ``ada.cadit.step``.

Those shims exist so historical import paths keep working after the OCC implementations moved to
``ada.occ.step``. Their docstrings promised to do that "without itself importing OCC" -- but they
re-exported with a plain module-level ``from ada.occ.step... import ...``, which imports OCC the
moment the shim is imported. With no pythonocc installed, ``import ada.cadit.step.store`` then
failed before anything had asked for an OCC object at all.

That coupling was import-time only. At RUN time STEP already goes through the adacpp Part-21 path
by default (``from_step`` dispatches lazily and defaults to it); OCC is the fallback for files the
native reader does not cover yet. So the fix is to defer the import to first attribute access
(PEP 562 module ``__getattr__``), not to port anything:

* with OCC installed, ``from ada.cadit.step.store import StepStore`` behaves exactly as before;
* without it, importing the shim succeeds and only touching an OCC-backed name fails -- with the
  real ImportError naming the missing module, at the line that actually needed it.

The shims are deprecated: the first access of each name emits a ``DeprecationWarning`` naming the
new import path (:func:`ada.deprecation.lazy_reexport`, where the implementation lives).
"""

from __future__ import annotations

from ada.deprecation import lazy_reexport

__all__ = ["lazy_reexport"]
