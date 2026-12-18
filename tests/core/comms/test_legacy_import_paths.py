"""Import paths downstream code uses that outlived the websocket server's removal."""

import importlib
import sys

import pytest

OBJECT_METADATA_NAMES = [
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


@pytest.mark.parametrize("name", OBJECT_METADATA_NAMES)
def test_the_old_object_metadata_path_exports_the_same_functions(name):
    from ada.api import object_metadata as new
    from ada.comms.msg_handling import object_metadata as old

    assert getattr(old, name) is getattr(new, name)


def test_the_old_paths_import_no_websocket_code():
    for mod in ("ada.comms.msg_handling.object_metadata", "ada.comms.msg_handling.member_dict"):
        importlib.import_module(mod)
    assert not [m for m in sys.modules if m.startswith("ada.comms.wsock")]


def test_member_dict_is_the_model_layers_module():
    from ada.api import member_dict as new
    from ada.comms.msg_handling import member_dict as old

    assert old is new
