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

#: The writer-records version from which the native writer is the default IFC writer (``to_ifc()``
#: with no ``writer``), or None for never. Level 3 (ada-cpp 0.53: CSG primitives, mapped instances,
#: face sets) is where the two-writer parity test
#: (``tests/core/cadit/ifc/parity/test_native_writer_parity.py``) is clean and adapy's IFC suite
#: passes with native as the default, given two guards:
#:
#: - the options only the ifcopenshell writer has (an in-memory file, streaming, FEM, a
#:   representation override, IFC2X3) select it through ``backend.write_requirements``;
#: - a model holding what the records cannot state yet (``plan.model.native_writer_gaps``: a revolved
#:   beam's trimmed-circle axis, an elliptical profile, an IfcGrid level, an alignment sweep, a
#:   half-space cut on a shape, a wire shape, a material no object uses, a model read from IFC by
#:   ifcopenshell) is written by the ifcopenshell writer where it is installed.
#:
#: ``ADAPY_IFC_BACKEND`` and ``to_ifc(writer=...)`` still pin either writer.
WRITE_TYPED_MIN_WRITER_RECORDS: int | None = 3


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
