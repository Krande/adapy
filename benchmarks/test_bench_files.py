"""Exchange files: IFC, Genie XML, GLB, STEP."""

import models

import ada


def test_ifc_write_4000(measure, tmp_path):
    measure(lambda a: a.to_ifc(tmp_path / "m.ifc"), lambda: models.frame(4000))
    assert (tmp_path / "m.ifc").read_text().count("IFCBEAM(") == 3000


def test_ifc_read_2000(measure, tmp_path):
    models.frame(2000).to_ifc(tmp_path / "m.ifc")
    a = measure(lambda _: ada.from_ifc(tmp_path / "m.ifc"))
    assert len(list(a.get_all_physical_objects())) == 2000


def test_genie_xml_write_2000(measure, tmp_path):
    measure(lambda a: a.to_genie_xml(tmp_path / "m.xml"), lambda: models.frame(2000))
    assert (tmp_path / "m.xml").read_text().count("<straight_beam") == 1500


def test_genie_xml_read_4000(measure, tmp_path):
    models.frame(4000).to_genie_xml(tmp_path / "m.xml")
    a = measure(lambda _: ada.from_genie_xml(tmp_path / "m.xml"))
    assert sum(isinstance(o, ada.Beam) for o in a.get_all_physical_objects()) == 3000


def test_glb_4000(measure, tmp_path):
    measure(lambda a: a.to_gltf(tmp_path / "m.glb"), lambda: models.frame(4000))
    assert (tmp_path / "m.glb").read_bytes()[:4] == b"glTF"


def test_step_stream_2000(measure, tmp_path):
    measure(lambda a: a.to_stp(tmp_path / "m.stp", writer="stream"), lambda: models.frame(2000))
    assert (tmp_path / "m.stp").read_text().count("MANIFOLD_SOLID_BREP(") == 2000
