"""Which STEP reader a source loader asks for in the running Python.

The source loader (:func:`ada.cadit.load.load_source`) asks this when its caller names no STEP
reader, so the browser's conversions (:mod:`ada.cadit.wasm_convert`) and core jobs read STEP the
same way. They once disagreed: one read STEP with the pure-Python reader, the other with adacpp's
C++ parser first.

Under Pyodide (``sys.platform == "emscripten"``) the answer is ``"kernel_free"``: adacpp's C++
parser when the wheel carries it, then the pure-Python reader, and never a whole-file OCC read.
The adacpp wasm wheel links OCCT's STEP/XCAF toolkits, so ``"auto"`` would fall back to that
read inside the wasm heap, which is the out-of-memory case the streaming readers exist to
avoid. Everywhere else the answer is ``None``: the caller's ``CadConfig.step_reader`` decides
(``"auto"`` by default).
"""

from __future__ import annotations

import sys

#: The STEP reader Pyodide loaders use (see the module docstring).
BROWSER_STEP_READER = "kernel_free"


def runtime_step_reader() -> str | None:
    """``"kernel_free"`` under Pyodide, else ``None`` (the configured default)."""
    return BROWSER_STEP_READER if sys.platform == "emscripten" else None
