"""Hex partition and mesher for plate and solid assemblies.

The pipeline reconstructs the input bodies, partitions every body into sweepable cells, makes the
cells conformal across bodies, sweeps hex meshes through them and refines where the mesher refuses.
All geometry goes through the :mod:`ada.cad` CadBackend; gmsh is used by the mesher only.

Stages present: typed models (:mod:`.models`), configuration (:mod:`.config`), user journal and
adjustments (:mod:`.adjust`), case store (:mod:`.store`), geometry builders and kernel facade
(:mod:`.geom`), input reconstruction (:mod:`.input`), cell classifiers (:mod:`.classify`),
partition rules and scheduler (:mod:`.partition`), conformity (:mod:`.conform`), hex mesher
(:mod:`.mesh`), end-to-end pipeline (:mod:`.pipeline`), feed/STEP reporting (:mod:`.report`),
CLI (:mod:`.cli`), and plate extraction -- the reverse of the input reconstruction, a solid back
to PlateSpecs (:mod:`.extract`).
"""

from .config import HexPipeConfig
from .models import (
    Adjustment,
    Body,
    Cell,
    Cut,
    CutSource,
    MeshReport,
    PlateSpec,
    RunResult,
    SolidSpec,
)
from .pipeline import PipelineOutput, run

__all__ = [
    "HexPipeConfig",
    "Adjustment",
    "Body",
    "Cell",
    "Cut",
    "CutSource",
    "MeshReport",
    "PipelineOutput",
    "PlateSpec",
    "RunResult",
    "SolidSpec",
    "run",
]
