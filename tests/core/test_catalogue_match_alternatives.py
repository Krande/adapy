"""The order plate and material alternatives are offered in when nothing matched."""

from ada.assets import catalogue_match as cm


def _plate(ref, t=None):
    return {
        "ref": ref,
        "use": "plate",
        "section": {"type": "PLATE", "dims": {} if t is None else {"t": t}, "units": "mm"},
    }


def _mat(ref, E=None, fy=None, rho=None, grade=None):
    return {"ref": ref, "material": {"effective": {"E": E, "sig_y": fy, "rho": rho, "grade": grade}}}


def test_plate_alternatives_with_a_thickness_come_first_nearest_first_and_placeholders_last():
    rows = [
        _plate("/SCRATCH/FIX-----vvvv------"),
        _plate("/CHK/10mm", 10.0),
        _plate("/CHK/6mm", 6.0),
        _plate("/CHK/8mm", 8.0),
        _plate("/A-NO-THICKNESS"),
    ]
    out = cm.match_references({"plates": [{"key": "PL07", "thickness_mm": 7.7}]}, rows, [])["results"][0]
    assert out["candidates"] == []
    assert [a["ref"] for a in out["alternatives"]] == [
        "/CHK/8mm",
        "/CHK/6mm",
        "/CHK/10mm",
        "/A-NO-THICKNESS",
        "/SCRATCH/FIX-----vvvv------",
    ]


def test_material_alternatives_with_properties_come_first_steel_grades_before_other_names():
    mats = [
        _mat("/(HDG)"),
        _mat("/ALU6082", E=70e9, fy=260e6, rho=2700),
        _mat("/GR.355-I", E=210e9, fy=355e6, rho=7850),
        _mat("/ZZ-ANY-STEEL", E=210e9, fy=355e6, rho=7850),
        _mat("/S275", E=210e9, fy=275e6, rho=7850),
    ]
    # An equivalent "soft" material no catalogue entry agrees with: nothing is a candidate.
    need = {"key": "eq_mat_soft", "E": 2.1e9, "sig_y": 355e6}
    out = cm.match_references({"materials": [need]}, [], mats)["results"][0]
    refs = [a["ref"] for a in out["alternatives"]]
    assert refs[-1] == "/(HDG)", refs  # no properties at all: last
    assert refs.index("/GR.355-I") < refs.index("/ZZ-ANY-STEEL"), refs  # a grade before another name
    # Steels miss E by x99 alike; the aluminium misses E by x32 and is nearer: distance first.
    assert refs[0] == "/ALU6082", refs


def test_a_reference_with_a_grade_name_is_a_grade_and_placeholders_are_recognised():
    assert cm.looks_grade({"ref": "/MAT/S355J2", "name": None})
    assert cm.looks_grade({"ref": "/NV-A36", "name": None})
    assert not cm.looks_grade({"ref": "/(HDG)", "name": None})
    assert cm.looks_placeholder("/X/FIX-----vvvv------") and cm.looks_placeholder("/X/(()")
    assert not cm.looks_placeholder("/CAT/PLATES/NV-A36/PL12")


def _spec_plate(ref, t, spec, description=""):
    return {**_plate(ref, t), "attrs": {"spec": spec, "spec_description": description}}


ALU = _spec_plate("/PLATES-A/ALLOYPL020", 20.0, "/PLATES-A/ALLOY-1050A-PLATE", "ALLOY H32 plates")
STEEL = _spec_plate("/PLATES-S/NV-A36/PL20", 20.0, "/PLATES-S/NV-A36", "NV A36 plates")


def test_a_steel_plate_is_never_matched_to_an_aluminium_one_and_gets_it_only_after_the_steel():
    # 19 mm: no plate agrees; the steel one comes first, the aluminium one last, saying why
    out = cm.match_references({"plates": [{"key": "PL19", "thickness_mm": 19, "material_family": "steel"}]},
                              [ALU, STEEL], [])["results"][0]  # fmt: skip
    assert out["candidates"] == []
    assert [a["ref"] for a in out["alternatives"]] == [STEEL["ref"], ALU["ref"]]
    alu = out["alternatives"][1]
    assert "material" in alu["params"]["differs"] and "aluminium" in alu["note"]
    # 20 mm: both agree on thickness, only the steel one is a match
    out = cm.match_references({"plates": [{"key": "PL20", "thickness_mm": 20, "material_family": "steel"}]},
                              [ALU, STEEL], [])["results"][0]  # fmt: skip
    assert [c["ref"] for c in out["candidates"]] == [STEEL["ref"]]


def test_a_plate_whose_material_is_not_known_is_matched_on_thickness_as_before():
    out = cm.match_references({"plates": [{"key": "PL20", "thickness_mm": 20}]}, [ALU, STEEL], [])["results"][0]
    assert {c["ref"] for c in out["candidates"]} == {ALU["ref"], STEEL["ref"]}


def test_a_plate_s_material_family_is_read_from_its_spec_and_a_model_plate_s_from_its_modulus():
    assert cm.section_row(ALU)["family"] == "aluminium"
    assert cm.section_row(STEEL)["family"] == "steel"
    assert cm.family_of_props(210e9) == "steel" and cm.family_of_props(70e9) == "aluminium"


def test_a_flat_bar_matches_a_row_that_names_its_depth_and_width_the_other_way_round():
    from ada.assets.catalogue_match import MatchOptions, compare_dims

    need = {"h": 90.0, "w_top": 3.0, "w_btn": 3.0}
    turned = {"h": 3.0, "w_top": 90.0, "w_btn": 90.0}
    assert compare_dims("FB", need, turned, MatchOptions()).exact
    assert not compare_dims("FB", need, {"h": 3.0, "w_top": 100.0, "w_btn": 100.0}, MatchOptions()).exact


def test_aluminium_is_not_read_from_a_word_that_only_contains_alu():
    from ada.assets.catalogue_match import plate_family

    assert plate_family({"ref": "/SPEC-A/VALUE-PLATES/PL10"}) != "aluminium"
    assert plate_family({"ref": "/SPEC-B/ALU-PLATES/PL10"}) == "aluminium"
