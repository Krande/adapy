"""Guard: importing ada.topology loads no CAD kernel.

That its source imports none is checked for all of ada in ``core/cad/test_kernel_import_boundary.py``.
"""

from __future__ import annotations

import pathlib

import ada.topology


def test_importing_topology_pulls_in_no_kernel():
    # In a clean subprocess, importing ada.topology must not drag a CAD kernel
    # into sys.modules (lazy-import discipline for slim/wasm environments).
    import os
    import subprocess
    import sys

    code = (
        "import sys; import ada.topology; "
        "loaded = [m for m in sys.modules if m == 'OCC' or m.startswith('OCC.') or m == 'adacpp' or m.startswith('adacpp.')]; "
        "print('LOADED:' + ','.join(sorted(loaded)))"
    )
    # The subprocess does not inherit pytest's ``pythonpath=["src"]`` injection, so
    # hand it a PYTHONPATH derived from the already-imported ada package. This makes
    # the test pass whether adapy is pip-installed or run from the source tree; it
    # changes only where ``ada`` is found, not which modules get imported.
    src_dir = str(pathlib.Path(ada.topology.__file__).resolve().parent.parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [src_dir, os.environ.get("PYTHONPATH", "")] if p)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert "LOADED:" in out.stdout
    loaded = out.stdout.split("LOADED:")[1].strip()
    assert loaded == "", f"ada.topology import pulled in a CAD kernel: {loaded}"
