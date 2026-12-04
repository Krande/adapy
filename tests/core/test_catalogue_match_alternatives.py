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
