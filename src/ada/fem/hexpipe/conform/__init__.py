"""Conformity: the bodies' cells imprinted on each other so a contact is one shared face.

* :mod:`.imprint` -- the fuse and the local imprint of one body with its neighbours (exact, then
  fuzzy; a face imprint and the sketch fill as fallbacks), overlaps given to the better-ranked body;
* :mod:`.slivers` -- micro cells merged into (or removed from) their body, and the sketch fill;
* :mod:`.interfaces` -- the strict face-matching check between bodies.

Every change is recorded with an algorithm id (:data:`ALGORITHMS`) in the partition's
``ALGORITHM_FIELD``; the ids are trace groups of :mod:`ada.comms.rest.partition_trace`.
"""

from __future__ import annotations

from ..partition.split import ALGORITHM_FIELD

#: Stable algorithm ids of the conformity steps (record kind -> id; the partition trace groups).
ALGORITHMS = {
    "imprint": "conform_imprint",  # an exact imprint of a neighbour
    "imprint_fuzzy": "conform_imprint",  # a fuzzy imprint (the record carries the value)
    "face_imprint": "conform_imprint",  # the fallback imprint with the neighbour's faces
    "imprint_failed": "conform_imprint",  # no imprint kept the volume: the pair stays unshared
    "overlap_given": "conform_overlap",  # an overlap piece left to the better-ranked body
    "sliver_cell_merged": "conform_slivers",
    "sliver_cell_removed": "conform_slivers",
    "sketch_fill": "sketch_fill",
}

__all__ = ["ALGORITHMS", "ALGORITHM_FIELD"]
