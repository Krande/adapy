"""Hex partition and mesher for plate and solid assemblies.

The pipeline reconstructs the input bodies, partitions every body into sweepable cells, makes the
cells conformal across bodies, sweeps hex meshes through them and refines where the mesher refuses.
All geometry goes through the :mod:`ada.cad` CadBackend; gmsh is used by the mesher only.

This package is being ported in stages. Present: the typed models (:mod:`.models`), the
configuration (:mod:`.config`), the user's journal (:mod:`.adjust.journal`), the case store
(:mod:`.store`), the kernel facade (:mod:`.geom.facade`) and the cell classifiers (:mod:`.classify`).
The stage packages ``input``, ``partition``, ``conform``, ``mesh`` and ``report`` are empty for now.
"""

from .config import HexPipeConfig
from .models import Adjustment, Body, Cell, Cut, CutSource, MeshReport, RunResult

__all__ = ["HexPipeConfig", "Adjustment", "Body", "Cell", "Cut", "CutSource", "MeshReport", "RunResult"]
