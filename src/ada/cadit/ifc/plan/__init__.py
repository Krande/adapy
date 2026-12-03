"""The backend-neutral IFC export plan: one walk of an ada model and the IFC mapping decisions,
shared by every IFC writer (the ifcopenshell writer and adacpp's native ``stream_ngeom_to_ifc``).

- :mod:`.model` walks the assembly once into an :class:`~.model.IfcExportPlan` (spatial levels,
  products, openings, groups and systems, welds, project, units).
- :mod:`.classes` decides which IFC class and predefined type an object or a Part is written as.
- :mod:`.sweeps` states adapy's fixed-reference sweep the way IFC defines it.

Nothing here imports ifcopenshell: the native writer runs where it is not installed.
"""
