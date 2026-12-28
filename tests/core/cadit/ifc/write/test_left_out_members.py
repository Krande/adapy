"""An object that has no mirror image is left out of the file with a warning, and nothing that refers to it stops the
export: a cut, a weld, a group, a layer, an instance, a routed run, or a later write of the same model."""

from __future__ import annotations

import logging

import ifcopenshell
import pytest

import ada
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.cadit.ifc.write.write_beams import IfcBeamWriter
from ada.cadit.ngeom.export import NativeExportUnsupported
from ada.geom import Geometry
from ada.geom.mirror import MirrorNotSupported
from ada.geom.points import Point


def _mirrored() -> ada.Placement:
    return ada.Placement((10, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1))


@pytest.fixture(autouse=True)
def only_boxes_and_extrusions(monkeypatch):
    """A cone or a mesh stands for what cannot be mirrored"""
    known = {so.Box, so.ExtrudedAreaSolid}
    monkeypatch.setattr("ada.geom.mirror._KINDS", {"_solid": known, "_surface": set(), "_curve": set()})


@pytest.fixture
def warnings():
    seen, handler, logger = [], logging.Handler(), logging.getLogger("ada")
    handler.emit = lambda record: seen.append(record.getMessage())
    logger.addHandler(handler)
    yield seen
    logger.removeHandler(handler)


def _box(name, **kwargs) -> ada.PrimBox:
    return ada.PrimBox(name, (0, 0, 0), (1, 1, 1), **kwargs)


def _cone(name, **kwargs) -> ada.PrimCone:
    return ada.PrimCone(name, (0.5, 0.5, 0), (0.5, 0.5, 1), 0.2, **kwargs)


def _mesh(name, **kwargs) -> ada.Shape:
    corners = [Point(*c) for c in ((0.2, 0.2, 0), (0.8, 0.2, 0), (0.2, 0.8, 0), (0.2, 0.2, 1))]
    faces = su.TriangulatedFaceSet(corners, [], [1, 3, 2, 1, 2, 4, 2, 3, 4, 3, 1, 4])
    return ada.Shape(name, Geometry(name, faces), **kwargs)


def _lost_and_kept() -> tuple[ada.Assembly, ada.Shape, ada.Shape]:
    lost, kept = _cone("lost"), _box("kept")
    mirrored = ada.Part("p", placement=_mirrored()) / lost
    return ada.Assembly("a") / (ada.Part("both") / [mirrored, ada.Part("q") / kept]), lost, kept


def _write(assembly, path, **kwargs):
    assembly.to_ifc(path, **{"writer": "ifcopenshell", **kwargs})
    return ifcopenshell.open(str(path))


def _names(f) -> list[str]:
    return sorted(p.Name for p in f.by_type("IfcBuildingElementProxy"))


def _groups(f) -> dict[str, list[str]]:
    return {g.Name: [o.Name for rel in g.IsGroupedBy for o in rel.RelatedObjects] for g in f.by_type("IfcGroup")}


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("make_cut", [_cone, _mesh])
@pytest.mark.parametrize("kind", ["box", "beam", "plate"])
def test_a_cut_that_is_mirrored_by_its_own_placement(tmp_path, warnings, kind, make_cut, streaming):
    make = {
        "box": _box,
        "beam": lambda name: ada.Beam(name, (0, 0.5, 0.5), (1, 0.5, 0.5), "BOX200x200x5x5"),
        "plate": lambda name: ada.Plate(name, [(0, 0), (1, 0), (1, 1), (0, 1)], 0.1),
    }[kind]
    lost, kept = make("lost"), make("kept")
    lost.add_boolean(make_cut("h", placement=_mirrored()))
    kept.add_boolean(make_cut("h2"))

    f = _write(ada.Assembly("a") / (ada.Part("p") / [lost, kept]), tmp_path / "f.ifc", streaming=streaming)

    assert [p.Name for p in f.by_type("IfcElement") if not p.is_a("IfcOpeningElement")] == ["kept"]
    assert len(f.by_type("IfcOpeningElement")) == 1
    assert any('"lost"' in w for w in warnings)


def test_a_cut_that_a_transform_of_the_geometry_mirrors(tmp_path, warnings):
    mirror = [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    same = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    lost = ada.Shape("lost", Geometry("g", _box("b").solid_geom().geometry, transforms=[same, mirror]))
    lost.add_boolean(_cone("h"))

    f = _write(ada.Assembly("a") / (ada.Part("p") / [lost, _box("kept")]), tmp_path / "f.ifc")

    assert _names(f) == ["kept"]
    assert not f.by_type("IfcOpeningElement")
    assert any('"lost"' in w and "a Cone" in w for w in warnings)


@pytest.mark.adacpp
def test_the_native_writer_refuses_it(tmp_path):
    lost = _box("lost")
    lost.add_boolean(_cone("h", placement=_mirrored()))
    with pytest.raises(NativeExportUnsupported, match="lost"):
        (ada.Assembly("a") / (ada.Part("p") / lost)).to_ifc(tmp_path / "f.ifc", writer="native")


def _weld(name, members, **kwargs) -> ada.Weld:
    profile = [(0, 0), (0.1, 0), (0, 0.1)]
    return ada.Weld(name, (0, 0, 0), (1, 0, 0), "FILLET", members, profile=profile, xdir=(0, 1, 0), **kwargs)


def test_a_weld_that_cannot_be_mirrored(tmp_path, warnings):
    assembly, lost, kept = _lost_and_kept()
    part = lost.parent
    bead = ada.PrimRevolve("bead", [(0.1, 0), (0.2, 0), (0.2, 0.1)], 90, (0, 0, 0), (1, 0, 0), (0, 0, 1)).solid_geom()
    part.add_weld(_weld("lost_weld", [kept], bead=bead.geometry))
    part.add_weld(_weld("weld", [kept]))

    f = _write(assembly, tmp_path / "f.ifc")

    assert [w.Name for w in f.by_type("IfcFastener")] == ["weld"]
    assert any('"lost_weld"' in w for w in warnings)


def test_the_groove_of_a_weld_on_a_member_that_is_left_out(tmp_path, warnings):
    assembly, lost, kept = _lost_and_kept()
    groove = [(0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1)]
    assembly.get_part("both").add_weld(_weld("weld", [lost, kept], groove=groove))

    f = _write(assembly, tmp_path / "f.ifc")

    assert [w.Name for w in f.by_type("IfcFastener")] == ["weld"]
    assert [r.RelatingBuildingElement.Name for r in f.by_type("IfcRelVoidsElement")] == ["kept"]
    assert any('"weld"' in w and '"lost"' in w for w in warnings)


def test_a_group_that_is_changed_after_it_was_written(tmp_path):
    first, second = _box("first"), _box("second")
    assembly = ada.Assembly("a") / (ada.Part("p") / [first, second])
    group = assembly.get_part("p").add_group("group", [first])
    assert _groups(_write(assembly, tmp_path / "f.ifc")) == {"group": ["first"]}

    assembly.get_part("p").add_group("group", [second])
    group.description = "both"
    f = _write(assembly, tmp_path / "f2.ifc")

    assert _groups(f) == {"group": ["first", "second"]}
    assert f.by_type("IfcGroup")[0].Description == "both"
    assert len(f.by_type("IfcRelAssignsToGroup")) == 1


def test_a_changed_group_that_had_no_members_in_the_file(tmp_path, warnings):
    """A relation without members is not valid and was not written: there is none to change"""
    assembly, lost, kept = _lost_and_kept()
    assembly.get_part("both").add_group("group", [lost])
    assert _groups(_write(assembly, tmp_path / "f.ifc")) == {"group": []}

    assembly.get_part("both").add_group("group", [kept])

    assert _groups(_write(assembly, tmp_path / "f2.ifc")) == {"group": ["kept"]}
    assert any('"group"' in w and '"lost"' in w for w in warnings)


def test_what_refers_to_a_member_that_an_earlier_write_left_out(tmp_path, warnings):
    assembly, lost, kept = _lost_and_kept()
    _write(assembly, tmp_path / "f.ifc")

    part = assembly.get_part("both")
    part.add_group("group", [lost, kept])
    part.add_instance(lost, ada.Placement((3, 0, 0)))
    for member in (lost, kept):
        assembly.presentation_layers.add_object(member, "layer")
    lost.add_boolean(_box("h"))
    f = _write(assembly, tmp_path / "f2.ifc")

    assert _names(f) == ["kept"]
    assert _groups(f) == {"group": ["kept"]}
    assert len(f.by_type("IfcPresentationLayerAssignment")[0].AssignedItems) == 1
    assert not f.by_type("IfcMappedItem")
    assert sum('"lost"' in w for w in warnings) >= 4


def test_a_cut_that_cannot_be_written_is_added_to_a_written_object(tmp_path, warnings):
    box = _box("s")
    assembly = ada.Assembly("a") / (ada.Part("p") / box)
    _write(assembly, tmp_path / "f.ifc")

    box.add_boolean(_cone("h", placement=_mirrored()))
    f = _write(assembly, tmp_path / "f2.ifc")

    assert _names(f) == ["s"]
    assert not f.by_type("IfcOpeningElement")
    assert any('"s"' in w and "a Cone" in w for w in warnings)


def test_a_shape_in_two_places_is_in_a_group_with_both(tmp_path):
    shift = [[1, 0, 0, 5], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    same = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    shape = ada.Shape("s", Geometry("g", _box("b").solid_geom().geometry, transforms=[same, shift]))
    shape.add_boolean(_cone("h"))
    part = ada.Part("p") / shape
    part.add_group("group", [shape])

    assert _groups(_write(ada.Assembly("a") / part, tmp_path / "f.ifc")) == {"group": ["s", "s_1"]}


@pytest.mark.parametrize("n_lost", [1, 2])
def test_a_segment_of_a_routed_run(tmp_path, monkeypatch, warnings, n_lost):
    def create(self, beam, entity_class):
        if beam.name in lost:
            raise MirrorNotSupported("a sweep")
        return create_ifc_beam(self, beam, entity_class)

    create_ifc_beam, lost = IfcBeamWriter.create_ifc_beam, ["b0", "b1"][:n_lost]
    monkeypatch.setattr(IfcBeamWriter, "create_ifc_beam", create)
    beams = [ada.Beam(f"b{i}", (i, 0, 0), (i + 1, 0, 0), "BOX200x200x5x5") for i in range(2)]
    for beam in beams:
        beam.metadata["segment_ifc_class"] = "IfcDuctSegment"
    system = ada.PipingSystem("run")
    system.route_geometry.extend(beams)
    assembly = ada.Assembly("a") / (ada.Part("p") / beams)
    assembly.systems.append(system)

    f = _write(assembly, tmp_path / "f.ifc")

    assert [s.Name for s in f.by_type("IfcDuctSegment")] == ["b0", "b1"][n_lost:]
    assert len(f.by_type("IfcDistributionSystem")) == 2 - n_lost
    assert any('"b0"' in w and "a sweep" in w for w in warnings)
