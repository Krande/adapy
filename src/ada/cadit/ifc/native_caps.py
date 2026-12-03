"""What the installed adacpp IFC writer and reader can do: the one place its feature probes are read.

- ``ifc_member_records_version()`` (adacpp >= 0.48): a record's sixth element may be a MEMBER
  description (straight beam / flat plate written from its profile).
- ``ifc_writer_records_version()`` (adacpp >= 0.51): level 1, a record's sixth element may be a
  generic product description (any class, own GlobalId, material, property sets, openings, an
  exact ``sweep`` body, a tapered ``extrusion.end_profile``) and ``stream_ngeom_to_ifc`` takes
  ``model=`` (project, owner history, real spatial structure, groups and systems, relations);
  level 2, ``material_profile`` (IfcMaterialProfileSetUsage) and parametric / shared profiles.

``WRITE_TYPED_MIN_WRITER_RECORDS`` is the writer-records version at which the native writer is
complete enough to be the default writer; the native backend declares ``CAP_WRITE_TYPED`` from it.
"""

from __future__ import annotations

#: The writer-records version the native writer needs before it is the default IFC writer, or None
#: while it is not the default at any level. At level 2 (ada-cpp 0.52) the two-writer parity test
#: (``tests/core/cadit/ifc/parity/test_native_writer_parity.py``) is clean on the procedural models,
#: beams included. The options only the ifcopenshell writer has (an in-memory file, streaming, FEM,
#: a representation override, IFC2X3) select it through ``backend.write_requirements`` whatever the
#: default. Run with the native writer as the default, the IFC suite still finds what adacpp's level-2
#: records cannot state: CSG primitives (IfcRightCircularCylinder / Cone / IfcBlock), mapped
#: instances, tessellated bodies, spline plates (IfcAdvancedBrep), a revolved beam's trimmed-circle
#: axis, an elliptical revolve profile, IfcGrid axes and alignment sweeps. Set it to the level that
#: covers those (adacpp level 3) once the whole suite passes with it; until then ifcopenshell stays the
#: default writer wherever it is installed and the native writer serves where it is not (the
#: browser) or when asked for.
WRITE_TYPED_MIN_WRITER_RECORDS: int | None = None


def _probe(name: str) -> int:
    try:
        import adacpp

        fn = getattr(adacpp.cad, name, None)
        return int(fn()) if fn is not None else 0
    except Exception:
        return 0


def member_records_version() -> int:
    """The member-description version the installed adacpp writer reads (0: it writes every
    object from its solid, as an IfcBuildingElementProxy)."""
    return _probe("ifc_member_records_version")


def writer_records_version() -> int:
    """The generic product / ``model=`` version the installed adacpp writer reads (0: none)."""
    return _probe("ifc_writer_records_version")


def native_writes_typed() -> bool:
    """Whether the native writer is complete enough to be the default IFC writer."""
    need = WRITE_TYPED_MIN_WRITER_RECORDS
    return need is not None and writer_records_version() >= need
