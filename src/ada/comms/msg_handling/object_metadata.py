"""Moved to :mod:`ada.api.object_metadata` (model code, used without the viewer's server package).

Kept so ``ada.comms.msg_handling.object_metadata`` still resolves and exports the same dict builders.
``build_object_meta_from_assembly`` and ``populate_for_file_object`` filled the removed websocket
server's scene and are gone.
"""

from ada.api.object_metadata import (  # noqa: F401 - re-exported
    beam_axis,
    beam_metadata,
    curved_plate_metadata,
    material_to_dict,
    outline_box_dims,
    outline_rectangle,
    plate_metadata,
    section_to_dict,
    shape_metadata,
)

__all__ = [
    "beam_axis",
    "beam_metadata",
    "curved_plate_metadata",
    "material_to_dict",
    "outline_box_dims",
    "outline_rectangle",
    "plate_metadata",
    "section_to_dict",
    "shape_metadata",
]
