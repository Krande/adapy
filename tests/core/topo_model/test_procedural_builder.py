"""ProceduralBuilder: the root object that owns a procedural cell-model compile.

Exercises the documented usage patterns — object-first construction, the
from_dict/from_json/from_excel/to_excel round-trips, phase-by-phase driving, the
``.procedural`` root back-reference reachable from the blueprint and any
GraphFace, LOD on the root, and equivalence with the ``compile_procedural_doc``
wrapper.
"""

from __future__ import annotations

import json

import pytest

from ada.topo_model import ProceduralBuilder
from ada.topo_model.compile import compile_procedural_doc
from ada.topology.entities import TopoEquipment, TopoSpace, TopoSystem

DOC = {
    "spaces": [
        {"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3},
        {"NAME": "Cell2", "X": 5, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3},
    ],
    "equipments": [
        {
            "NAME": "Pump2",
            "DESCRIPTION": "pump",
            "SPACE_NAME": "Cell1",
            "SPACE_LOC": "FLOOR",
            "X": 2.0,
            "Y": 2.0,
            "Z": 0.0,
            "LX": 1.0,
            "LY": 1.0,
            "LZ": 1.0,
            "COGx": 0,
            "COGy": 0,
            "COGz": 0.5,
            "massDry": 1000,
            "massCont": 0,
        },
        {
            # Authored in GLOBAL coords (X=6.5 is a world position inside Cell2's
            # 5..10 span, not a cell-local offset) — so GLOBAL_COORDS opts out of
            # the default cell-relative placement.
            "NAME": "Tank2",
            "DESCRIPTION": "tank",
            "SPACE_NAME": "Cell2",
            "SPACE_LOC": "FLOOR",
            "GLOBAL_COORDS": True,
            "X": 6.5,
            "Y": 1.5,
            "Z": 0.0,
            "LX": 2.0,
            "LY": 2.0,
            "LZ": 2.0,
            "COGx": 0,
            "COGy": 0,
            "COGz": 1.0,
            "massDry": 1000,
            "massCont": 0,
        },
    ],
    "systems": [
        {
            "NAME": "ServiceWater",
            "TYPE": "piping",
            "CONNECTIONS": [
                {"EQUIPMENT": "Pump2", "PORT": "discharge"},
                {"EQUIPMENT": "Tank2", "PORT": "inlet"},
            ],
        }
    ],
}


def _is_glb(data: bytes) -> bool:
    return data[:4] == b"glTF"


# --- construction: object-first + from_dict -------------------------------- #
def test_object_first_construction_compiles():
    """The primary API is explicit entity objects, not a dict."""
    pb = ProceduralBuilder(
        spaces=[TopoSpace(**s) for s in DOC["spaces"]],
        equipments=[TopoEquipment(**e) for e in DOC["equipments"]],
        systems=[TopoSystem(**s) for s in DOC["systems"]],
    )
    glb = pb.compile()
    assert _is_glb(glb) and len(glb) > 500


def test_from_dict_compiles():
    glb = ProceduralBuilder.from_dict(DOC).compile()
    assert _is_glb(glb) and len(glb) > 500


def test_wrapper_matches_builder():
    """``compile_procedural_doc`` is a thin wrapper over from_dict + compile — for
    the same document both must yield the same model. (Object GUIDs are freshly
    generated per build, so the GLB is compared by size, not byte-for-byte.)"""
    from_wrapper = compile_procedural_doc(DOC)
    from_builder = ProceduralBuilder.from_dict(DOC).compile()
    assert _is_glb(from_wrapper) and _is_glb(from_builder)
    assert len(from_wrapper) == len(from_builder)


def test_no_spaces_raises():
    with pytest.raises(ValueError, match="no spaces"):
        ProceduralBuilder(spaces=[])
    with pytest.raises(ValueError, match="no spaces"):
        ProceduralBuilder.from_dict({"spaces": []})


# --- phase-by-phase driving + owned state ---------------------------------- #
def test_phases_populate_owned_state():
    pb = ProceduralBuilder.from_dict(DOC)
    assert pb.blueprint is None and pb.assembly is None and pb.cell_graph is None

    pb.build_structure()
    assert pb.blueprint is not None and pb.assembly is not None and pb.cell_graph is not None

    pb.build_equipment()
    assert set(pb.equipment_map) == {"Pump2", "Tank2"}

    pb.build_systems()
    assert any(p.name == "Systems" for p in pb.systems_parts)

    assert _is_glb(pb.to_glb())


# --- the .procedural root back-reference ----------------------------------- #
def test_blueprint_reaches_root():
    pb = ProceduralBuilder.from_dict(DOC)
    pb.build_structure()
    assert pb.blueprint.procedural is pb


def test_graphface_reaches_root():
    """Any GraphFace reaches the root through
    ``face.parent_cell.cell_graph.procedural`` — chaining up cell -> graph -> root."""
    pb = ProceduralBuilder.from_dict(DOC)
    pb.build_structure()
    faces = pb.cell_graph.get_external_floors()
    assert faces
    for face in faces:
        assert face.parent_cell.cell_graph.procedural is pb


# --- LOD lives on the root ------------------------------------------------- #
def test_detail_flag_lives_on_root():
    sim = ProceduralBuilder.from_dict(DOC, lod="sim")
    detail = ProceduralBuilder.from_dict(DOC, lod="detail")
    assert sim.detail is False and detail.detail is True

    sim.build_structure()
    detail.build_structure()
    assert sim.blueprint.detail is False
    assert detail.blueprint.detail is True


def test_detail_compile_differs_from_sim():
    sim = ProceduralBuilder.from_dict(DOC, lod="sim").compile()
    detail = ProceduralBuilder.from_dict(DOC, lod="detail").compile()
    assert _is_glb(sim) and _is_glb(detail)
    assert sim != detail


# --- blueprint_name="none" ------------------------------------------------- #
def test_none_blueprint_skips_topology():
    pb = ProceduralBuilder.from_dict(DOC, blueprint_name="none")
    pb.build_structure()
    assert pb.cell_graph is None and pb.assembly is not None
    assert _is_glb(ProceduralBuilder.from_dict(DOC, blueprint_name="none").compile())


# --- serialization round-trips --------------------------------------------- #
def test_to_doc_roundtrips():
    """to_doc() -> from_dict() preserves the entities and the whitelisted options."""
    doc = dict(DOC, blueprint={"reinforce_internal_walls": True}, design_rules="route_only")
    pb = ProceduralBuilder.from_dict(doc)
    back = ProceduralBuilder.from_dict(pb.to_doc())
    assert [s.NAME for s in back.spaces] == ["Cell1", "Cell2"]
    assert [e.NAME for e in back.equipments] == ["Pump2", "Tank2"]
    assert [s.NAME for s in back.systems] == ["ServiceWater"]
    assert back.blueprint_options == {"reinforce_internal_walls": True}
    assert back.design_rules_slug == "route_only"


def test_equipment_seated_relative_to_cell():
    """Cell-associated equipment (SPACE_NAME, not GLOBAL_COORDS) places its local
    X/Y/Z relative to the cell origin, +cell height for a ROOF unit — matching the
    entity's get_origin() and the simulation view. GLOBAL_COORDS opts out."""
    import pytest

    from ada.topo_model.compile import equipment_space_offset
    from ada.topology.entities import TopoEquipment, TopoSpace

    space = TopoSpace(NAME="C", X=1.0, Y=2.0, Z=8.15, DX=23.4, DY=39.0, DZ=16.9)
    mass = dict(COGx=0, COGy=0, COGz=0.5, massDry=100, massCont=0, LX=1, LY=1, LZ=1)
    roof = TopoEquipment(NAME="v", SPACE_NAME="C", SPACE_LOC="ROOF", X=4.55, Y=24.3, Z=0.0, **mass)
    ox, oy, oz = equipment_space_offset(roof, space)
    assert (ox, oy) == (1.0, 2.0)
    assert oz == pytest.approx(8.15 + 16.9)  # cell origin Z + cell height (ROOF)

    floor = TopoEquipment(NAME="f", SPACE_NAME="C", SPACE_LOC="FLOOR", X=1, Y=1, Z=0, **mass)
    assert equipment_space_offset(floor, space) == (1.0, 2.0, 8.15)  # no roof term

    glob = TopoEquipment(NAME="g", SPACE_NAME="C", SPACE_LOC="ROOF", GLOBAL_COORDS=True, X=1, Y=1, Z=1, **mass)
    assert equipment_space_offset(glob, space) == (0.0, 0.0, 0.0)  # global opts out
    assert equipment_space_offset(floor, None) == (0.0, 0.0, 0.0)  # unresolved cell falls back to global


def test_equipment_hung_below_a_floor_builds_and_is_not_dropped():
    """E2: equipment inserted on a floor's "bottom" side (hanging under it) is a
    GLOBAL_COORDS unit whose absolute Z sits BELOW the cell's own floor -- the
    viewer's builder (``placeInCell``/``toDoc``) always writes this kind of
    equipment as GLOBAL_COORDS=True with its already-correct absolute Z,
    exactly like ``Tank2`` above but with Z chosen below the space's floor
    instead of inside it.

    ``equipment_space_offset`` opts a GLOBAL_COORDS unit out of any cell-relative
    offset (confirmed above), so nothing in adapy's own placement math treats a
    Z below the floor specially -- it is placed exactly where it is told, and
    nothing in ``build_equipment``'s include/exclude gate (``_without_excluded``)
    or the full build filters equipment by geometry. This pins that the
    BUILT-IN engine does not reproduce "missing from the compiled model" for
    this case: if the bug is seen live, it is not here."""
    doc = {
        "spaces": [{"NAME": "Deck", "X": 0, "Y": 0, "Z": 10.0, "DX": 5, "DY": 5, "DZ": 3}],
        "equipments": [
            {
                "NAME": "HungPump",
                "DESCRIPTION": "pump",
                "SPACE_NAME": "Deck",
                "SPACE_LOC": "FLOOR",
                "GLOBAL_COORDS": True,
                # The floor is at Z=10 (the space's own Z); hung 1m below it.
                "X": 1.0,
                "Y": 1.0,
                "Z": 9.0,
                "LX": 1.0,
                "LY": 1.0,
                "LZ": 1.0,
                "COGx": 0,
                "COGy": 0,
                "COGz": 0.5,
                "massDry": 500,
                "massCont": 0,
            }
        ],
    }
    pb = ProceduralBuilder.from_dict(doc)
    pb.build_structure()
    pb.build_equipment()

    assert "HungPump" in pb.equipment_map, "not dropped by the include/exclude gate"
    eq = pb.equipment_map["HungPump"]
    # The archetype's body box: p1 = (X, Y, Z), p2 = p1 + (LX, LY, LZ) -- GLOBAL_COORDS means no
    # offset is added (see `_equipment_to_object`), so it sits exactly where authored: Z 9..10,
    # one metre below the floor at 10.0, never snapped onto or above it.
    [body] = eq.shapes
    assert tuple(float(v) for v in body.p1) == (1.0, 1.0, 9.0)
    assert tuple(float(v) for v in body.p2) == (2.0, 2.0, 10.0)
    assert body.p2[2] == pytest.approx(10.0), "the body's TOP reaches the floor, its base one metre below"


def test_engine_binding_roundtrips_through_doc_and_excel(tmp_path):
    """The engine/schema_version routing header is stamped into to_doc(), read
    back by from_dict, and survives the Model-sheet excel round-trip."""
    from ada.topo_model.engines import DEFAULT_ENGINE_SLUG, PROCEDURAL_SCHEMA_VERSION

    # Default builder stamps the built-in engine + current schema version.
    default_doc = ProceduralBuilder.from_dict(DOC).to_doc()
    assert default_doc["engine"] == DEFAULT_ENGINE_SLUG
    assert default_doc["schema_version"] == PROCEDURAL_SCHEMA_VERSION

    # An explicit engine round-trips: object -> doc -> object, and via excel.
    pb = ProceduralBuilder(spaces=list(ProceduralBuilder.from_dict(DOC).spaces), engine="ext-engine")
    assert pb.to_doc()["engine"] == "ext-engine"
    assert ProceduralBuilder.from_dict(pb.to_doc()).engine == "ext-engine"
    xlsx = tmp_path / "engine.xlsx"
    pb.to_excel(xlsx)
    assert ProceduralBuilder.from_excel(xlsx).engine == "ext-engine"


def test_from_json_string_and_file(tmp_path):
    pb_str = ProceduralBuilder.from_json(json.dumps(DOC))
    assert [s.NAME for s in pb_str.spaces] == ["Cell1", "Cell2"]

    p = tmp_path / "model.json"
    p.write_text(json.dumps(DOC))
    pb_file = ProceduralBuilder.from_json(p)
    assert [e.NAME for e in pb_file.equipments] == ["Pump2", "Tank2"]


def test_excel_roundtrip_compiles(tmp_path):
    """to_excel -> from_excel round-trips the WHOLE model (spaces + equipment +
    systems + doc-level scalars) and the reloaded model still compiles."""
    doc = dict(
        DOC, blueprint={"reinforce_internal_walls": True, "enclosed_cells": ["Cell1"]}, design_rules="route_only"
    )
    pb = ProceduralBuilder.from_dict(doc)

    xlsx = tmp_path / "model.xlsx"
    pb.to_excel(xlsx)
    back = ProceduralBuilder.from_excel(xlsx)

    assert [s.NAME for s in back.spaces] == ["Cell1", "Cell2"]
    assert [e.NAME for e in back.equipments] == ["Pump2", "Tank2"]
    assert [s.NAME for s in back.systems] == ["ServiceWater"]
    assert back.systems[0].CONNECTIONS[0].EQUIPMENT == "Pump2"
    assert back.blueprint_options == {"reinforce_internal_walls": True, "enclosed_cells": ["Cell1"]}
    assert back.design_rules_slug == "route_only"
    assert _is_glb(back.compile())


def test_from_dict_tolerates_null_laden_doc():
    """Defence-in-depth: a doc stored BEFORE the validate_doc exclude_none fix
    carries explicit nulls (Topo* optional floats default None but reject an
    explicit None to the constructor). from_dict must strip them so entities
    reconstruct instead of raising and dropping the whole compile's geometry."""
    from ada.topology.entities import TopoOpening

    space = TopoSpace(NAME="Cell1", X=0, Y=0, Z=0, DX=5, DY=5, DZ=3, INCLUDE=True)
    op = TopoOpening(NAME="op1", SPACE_NAME="Cell1", POS_X=1.0, POS_Y=1.0, SIZE_X=1.0, SIZE_Y=1.0, DEPTH=0.5)
    # Null-laden dumps (the pre-fix stored-doc shape — NO exclude_none): the
    # opening's optional coord fields (X/Y/Z/...) serialise as explicit null.
    doc = {
        "spaces": [space.model_dump(mode="json")],
        "openings": [op.model_dump(mode="json")],
    }
    assert any(v is None for v in doc["openings"][0].values())  # precondition
    b = ProceduralBuilder.from_dict(doc, blueprint_name="none")
    assert len(b.spaces) == 1
    assert len(b.openings) == 1  # would raise (crash) before the strip
