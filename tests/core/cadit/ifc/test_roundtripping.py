import ada
from ada.param_models.basic_module import SimpleStru


def test_ifc_roundtrip():
    a = ada.Assembly("my_test_assembly") / SimpleStru("my_simple_stru")
    fp = a.to_ifc(file_obj_only=True)

    b = ada.from_ifc(fp)
    _ = b.to_ifc(file_obj_only=True)

    all_parts = b.get_all_parts_in_assembly()
    assert len(all_parts) == 3
