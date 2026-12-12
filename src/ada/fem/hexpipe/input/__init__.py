"""Input reconstruction: spec-level snaps & projections, faceted arc refit, body conditioning,
overlap resolution, one-part assembly, and contact preservation checks."""

from .assemble import single_part
from .build import (
    BuildResult,
    DefeatureOptions,
    OutlineOptions,
    build_bodies,
    build_plate,
    build_solid,
)
from .condition import condition_inputs
from .contacts import contact_check
from .reconstruct import ReconstructResult, reconstruct_input, reconstruct_specs
from .refit import faceted, fit_exact

__all__ = [
    "BuildResult",
    "DefeatureOptions",
    "OutlineOptions",
    "ReconstructResult",
    "build_bodies",
    "build_plate",
    "build_solid",
    "condition_inputs",
    "contact_check",
    "faceted",
    "fit_exact",
    "reconstruct_input",
    "reconstruct_specs",
    "single_part",
]
