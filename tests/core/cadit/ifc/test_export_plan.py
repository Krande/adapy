"""The backend-neutral IFC export plan: one walk of the model that both IFC writers write."""

from __future__ import annotations

import pytest

import ada
from ada.cadit.ifc.plan.classes import (
    PassThroughSchemaInfo,
    product_entity,
    resolve_entity_choice,
)
from ada.cadit.ifc.plan.model import build_export_plan


def _model():
    a = ada.Assembly("PlanProbe")
    p = a.add_part(ada.Part("Deck", metadata={"deck_info": {"level": 1}}))
    b = p.add_beam(ada.Beam("bm1", (0, 0, 0), (5, 0, 0), "IPE300", metadata={"props": {"FUNCTION": "primary"}}))
    pl = p.add_plate(ada.Plate("pl1", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.02, origin=(0, 0, 3)))
    pl.add_boolean(ada.PrimBox("hole", (0.5, 0.5, 2.9), (1, 1, 3.1)))
    p.add_shape(ada.PrimBox("box1", (6, 0, 0), (7, 1, 1), metadata={"Properties": {"FUNCTION": "eq"}}))
    pipe = p.add_pipe(ada.Pipe("pipe1", [(0, 5, 0), (3, 5, 0), (3, 8, 0)], "OD120x6"))
    p.add_group("grp1", [b, pl])
    return a, pipe


def test_every_item_carries_its_own_guid():
    a, pipe = _model()
    plan = build_export_plan(a)
    objs = {o.guid: o for o in a.get_all_physical_objects(pipe_to_segments=True)}
    assert {p.guid for p in plan.products} == set(objs)
    for prod in plan.products:
        assert prod.source is objs[prod.guid]
    plate = next(p for p in plan.products if p.name == "pl1")
    assert [op.guid for op in plate.openings] == [pen.guid for pen in plate.source.booleans]
    assert plan.levels[0].guid == a.guid and plan.levels[0].ifc_class == "IfcSite"
    deck = next(lv for lv in plan.levels if lv.name == "Deck")
    assert deck.guid == a.get_part("Deck").guid
    # Building the plan twice states the same GlobalIds: nothing is derived from walk order.
    assert [p.guid for p in build_export_plan(a).products] == [p.guid for p in plan.products]
    assert build_export_plan(a).project.guid == plan.project.guid


def test_classes_containers_psets_and_groups():
    a, pipe = _model()
    plan = build_export_plan(a)
    by_name = {p.name: p for p in plan.products}
    deck = a.get_part("Deck")
    assert by_name["bm1"].ifc_class == "IfcBeam" and by_name["bm1"].parent == deck.guid
    assert by_name["bm1"].psets == {"props": {"FUNCTION": "primary"}}
    assert by_name["box1"].ifc_class == "IfcBuildingElementProxy"
    assert by_name["box1"].psets == {"Properties": {"FUNCTION": "eq"}}
    assert by_name["box1"].material is not None
    segs = [p for p in plan.products if p.source in pipe.segments]
    assert {p.ifc_class for p in segs} == {"IfcPipeSegment", "IfcPipeFitting"}
    assert all(p.parent == deck.guid for p in segs)  # the nearest spatial level, not the pipe
    fitting = next(p for p in segs if p.ifc_class == "IfcPipeFitting")
    assert fitting.predefined_type == "BEND"
    groups = {g.name: g for g in plan.groups}
    assert groups["grp1"].ifc_class == "IfcGroup"
    assert set(groups["grp1"].members) == {by_name["bm1"].guid, by_name["pl1"].guid}
    assert groups["pipe1"].ifc_class == "IfcDistributionSystem"
    assert set(groups["pipe1"].members) == {s.guid for s in pipe.segments}
    assert groups["pipe1"].services == [deck.guid]


def test_records_take_the_adacpp_object_form():
    from ada.cadit.ifc.write.native_ifc_writer import plan_model_record, product_record

    a, _ = _model()
    plan = build_export_plan(a)
    model = plan_model_record(plan)
    assert model["project"]["ifc_class"] == "IfcProject"
    assert [s["guid"] for s in model["spatial"]] == [lv.guid for lv in plan.levels]
    assert "parent" not in model["spatial"][0]
    assert all({"ifc_class", "guid", "name"} <= set(g) and "members" in g for g in model["groups"])
    pl1 = next(p for p in plan.products if p.name == "pl1")
    plate = product_record(pl1)
    assert plate["ifc_class"] == "IfcPlate" and len(plate["placement"]) == 16
    assert [o["guid"] for o in plate["openings"]] == [pen.guid for pen in pl1.source.booleans]
    assert isinstance(plate["openings"][0]["blob"], bytes)


def test_entity_choice_without_a_schema_table():
    from ada.base.ifc_types import IFC_ENTITY_KEY

    meta = {IFC_ENTITY_KEY: {"entity": "IfcPump", "predefined_type": "circulator"}}
    choice = resolve_entity_choice(meta, PassThroughSchemaInfo())
    assert choice.entity == "IfcPump" and choice.predefined_type == "CIRCULATOR"
    shape = ada.PrimBox("p", (0, 0, 0), (1, 1, 1), metadata=meta)
    assert product_entity(shape, PassThroughSchemaInfo()).entity == "IfcPump"


def test_entity_choice_with_ifcopenshell_schema_is_unchanged():
    pytest.importorskip("ifcopenshell")
    import ifcopenshell

    from ada.base.ifc_types import IFC_ENTITY_KEY
    from ada.cadit.ifc.write.entity_choice import resolve_ifc_entity

    f = ifcopenshell.file(schema="IFC4X3_ADD2")
    choice = resolve_ifc_entity({IFC_ENTITY_KEY: {"entity": "IfcPump", "predefined_type": "circulator"}}, f)
    assert (choice.entity, choice.predefined_type) == ("IfcPump", "CIRCULATOR")
    choice = resolve_ifc_entity({IFC_ENTITY_KEY: {"entity": "IfcPump", "predefined_type": "nosuch"}}, f)
    assert (choice.predefined_type, choice.object_type) == ("USERDEFINED", "NOSUCH")
    assert resolve_ifc_entity({IFC_ENTITY_KEY: {"entity": "IfcSite"}}, f) is None
