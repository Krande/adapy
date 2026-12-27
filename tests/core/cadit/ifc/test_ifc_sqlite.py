import ifcopenshell.util.element  # noqa: F401  (Ifc2SqlPatcher uses it without importing it)
import pytest

import ada
from ada.cadit.ifc.ifc2sql import Ifc2SqlPatcher
from ada.cadit.ifc.sql_model import IfcSqlModel
from ada.config import logger


@pytest.mark.ifcgeom
def test_ifc_to_sqlite_roundtrip(tmp_path):
    bm = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300")
    a = ada.Assembly("MyAssembly") / (ada.Part("MyPart") / bm)
    ifc_fp = tmp_path / "model.ifc"
    sql_fp = tmp_path / "model.sqlite"
    a.to_ifc(ifc_fp)

    Ifc2SqlPatcher(ifc_fp, logger, dest_sql_file=sql_fp).patch()
    store = IfcSqlModel(sql_fp)
    try:
        beams = store.by_type("IfcBeam")
        assert len(beams) == 1
        ifc_beam = beams[0]

        # sqlite_entity is not an ifcopenshell.entity_instance subclass (it can't be on
        # ifcopenshell >= 0.9), so schema queries must still go through its shadow instance.
        assert ifc_beam
        assert ifc_beam.is_a("IfcBeam")
        assert ifc_beam.is_a("IfcProduct")
        assert ifc_beam.Name == "bm1"

        # forward reference resolved to another sqlite_entity
        assert ifc_beam.ObjectPlacement.is_a("IfcLocalPlacement")
        # inverse attribute walks back through the id map
        assert any(rel.is_a("IfcRelContainedInSpatialStructure") for rel in ifc_beam.ContainedInStructure)
    finally:
        store.db.close()


@pytest.fixture
def two_beam_store(tmp_path):
    beams = [ada.Beam(name, (0, y, 0), (1, y, 0), "IPE300") for y, name in enumerate(("bm1", "bm2"))]
    a = ada.Assembly("MyAssembly") / (ada.Part("MyPart") / beams)
    ifc_fp = tmp_path / "model.ifc"
    sql_fp = tmp_path / "model.sqlite"
    a.to_ifc(ifc_fp)
    Ifc2SqlPatcher(ifc_fp, logger, dest_sql_file=sql_fp).patch()
    store = IfcSqlModel(sql_fp)
    yield store, beams
    store.db.close()


@pytest.mark.ifcgeom
def test_by_guid_takes_the_guid_as_a_value(two_beam_store):
    store, beams = two_beam_store
    assert len(store.by_type("IfcBeam")) == 2  # by_guid gives an entity that was read before as it is
    for beam in beams:
        assert store.by_guid(beam.guid).GlobalId == beam.guid

    assert store.by_guid("x' OR '1'='1") is None
    assert store.by_guid("it's") is None


@pytest.mark.ifcgeom
@pytest.mark.parametrize(
    "ifc_type, include_subtypes, count",
    [
        ("IfcBeam", True, 2),
        ("IfcBeam", False, 2),
        ("IfcBuiltElement", True, 2),
        ("IfcBuiltElement", False, 0),
    ],
)
def test_by_type_from_the_database_equals_the_class_map(two_beam_store, ifc_type, include_subtypes, count):
    store, _ = two_beam_store
    from_map = {e.id() for e in store.by_type(ifc_type, include_subtypes)}
    assert len(from_map) == count

    store.class_map = {}  # the database is only asked when this is empty
    from_database = [e.id() for e in store.by_type(ifc_type, include_subtypes)]
    assert len(from_database) == count
    assert set(from_database) == from_map
