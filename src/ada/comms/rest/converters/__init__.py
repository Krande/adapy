"""Converter handler families for the hosted viewer, all registered into
:class:`ConverterRegistry`.

Importing this package registers NOTHING. Registration builds option schemas that probe the
tessellation tracks this process can run, and that probe imports adacpp (and with it gmsh's native
library). A process that imports the REST layer without converting -- a worker serving only a
plugin's pool, a probe that only wants ``queue.capability_token`` -- must not pay for that, nor
die with it when a native library is broken. :func:`populate` runs on first use instead: every
``ConverterRegistry`` read fills the table first (``ConverterRegistry.ensure_populated``), so a
lookup, a job, or advertising the conversion matrix sees every built-in pair.

:func:`populate` registers in the order this package's import used to: the FEA deck pairs, then the
programmatic families (later registrations override earlier ones for the same pair -- the STEP
stream exports deliberately replace the OCC registrations for STEP sources).
"""

from __future__ import annotations

# The family modules themselves are cheap (their heavy imports are function-local); importing them
# keeps ``converters.<family>`` attribute access working as it always has.
from . import (  # noqa: F401
    ada_export,
    ada_pairs,
    fea,
    keys,
    mesh_step,
    pipelines,
    serializers,
    step_stream,
)
from .registry import (
    ConverterFn,
    ConverterRegistry,
    ProgressFn,
    UnsupportedFormat,
    converter,
)


def populate() -> None:
    """Register every built-in handler family. Call it through
    :meth:`ConverterRegistry.ensure_populated`, which holds the lock and the once-only flag."""
    fea._register_fea_deck_pairs()
    ada_pairs._register_passthrough_glb()
    ada_pairs._register_trimesh_to_glb()
    ada_pairs._register_ada_loadable()
    fea._register_fea_result_to_glb()
    mesh_step._register_glb_to_mesh()
    step_stream._register_step_stream_exports()


__all__ = ["ConverterFn", "ConverterRegistry", "ProgressFn", "UnsupportedFormat", "converter", "populate"]
