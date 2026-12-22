"""Where the bodies of a selection's FEM > Partition run are kept.

The API names the document and a worker writes it (``formats/selection_specs.py``), so this module imports nothing the
API image does not ship.
"""

from __future__ import annotations

__all__ = ["SPECS_PREFIX", "specs_key_for"]

#: Where a selection's specs document is kept, beside (not inside) the run it feeds: a run
#: folder holds only ``partition_feed.RUN_FILES``.
SPECS_PREFIX = "_derived/fem_partition_specs"


def specs_key_for(run_id: str) -> str:
    return f"{SPECS_PREFIX}/{run_id}.specs.json"
