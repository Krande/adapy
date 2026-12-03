"""Entity-class choice for routed flow segments: kept as an import path; the decision lives in the
backend-neutral ``ada.cadit.ifc.plan.classes``, shared with the native writer."""

from __future__ import annotations

from ada.cadit.ifc.plan.classes import fitting_entity_class, segment_entity_class

__all__ = ["segment_entity_class", "fitting_entity_class"]
