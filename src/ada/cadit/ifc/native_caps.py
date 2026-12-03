"""What the installed adacpp IFC writer and reader can do: the one place its feature probes are read.

- ``ifc_member_records_version()`` (adacpp >= 0.48): a record's sixth element may be a MEMBER
  description (straight beam / flat plate written from its profile).
- ``ifc_writer_records_version()`` (adacpp step 3): a record's sixth element may be a generic
  product description (any class, own GlobalId, material, property sets, openings) and
  ``stream_ngeom_to_ifc`` takes ``model=`` (project, owner history, real spatial structure, groups
  and systems, relations).

``WRITE_TYPED_MIN_WRITER_RECORDS`` is the writer-records version at which the native writer is
complete enough to be the default writer; the native backend declares ``CAP_WRITE_TYPED`` from it.
"""

from __future__ import annotations

#: The writer-records version the native writer needs before it is the default IFC writer. Raised
#: from None (never) to 1 once the two-writer parity tests pass on an adacpp that has the probe.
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
