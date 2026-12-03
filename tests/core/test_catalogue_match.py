"""``ada.catalogue.match``: references (sections, plate thicknesses, materials) matched against
catalogue rows in the catalogue endpoints' shape."""

from __future__ import annotations

import pytest

from ada.catalogue.match import MatchOptions, canon_type, match_references, same_name


def _section(ref, typ, dims, *, name=None, gtype=None, units="mm", use="section"):
    return {"ref": ref, "name": name, "use": use, "gtype": gtype,
            "section": {"type": typ, "dims": dims, "units": units} if typ else None}  # fmt: skip


def _material(ref, *, name=None, **effective):
    return {"ref": ref, "name": name, "material": {"effective": effective}}


SECTIONS = [
    _section(
        "/LIB/BOX150x8", "BOX", {"h": 150, "w_top": 150, "w_btn": 150, "t_w": 8, "t_ftop": 8, "t_fbtn": 8}, gtype="RECT"
    ),
    _section(
        "/LIB/BOX200x12.5",
        "BOX",
        {"h": 200, "w_top": 200, "w_btn": 200, "t_w": 12.5, "t_ftop": 12.5, "t_fbtn": 12.5},
        gtype="RECT",
    ),
    _section("/LIB/HP220x10", "HP", {"h": 0.22, "t_w": 0.01}, units="m", gtype="BULB"),
    {"ref": "/LIB/TEE300", "name": "TG300x500x20x32", "use": "section", "gtype": "TEE", "section": None},
    _section("/LIB/PL10", "PLATE", {"t": 10}, use="plate"),
    _section("/LIB/PL12", "PLATE", {"t": 12}, use="plate"),
]
MATERIALS = [
    _material("/MAT/S355NH-A", grade="S355NH", E=2.1e11, sig_y=3.55e8, rho=7850),
    _material("/MAT/S355-SOFT", grade="S355", sig_y=2.35e8),
    _material("/MAT/S460NH-A", grade="S460NH", sig_y=4.6e8),
]
REFS = {
    "sections": [
        {"key": "BG150x150x8x8", "type": "BG", "dims_mm": {"h": 150, "w_top": 150, "w_btn": 150, "t_w": 8, "t_ftop": 8, "t_fbtn": 8}, "count": 38},
        {"key": "BG200x200x10x12", "type": "BOX", "dims_mm": {"h": 200, "w_top": 200, "w_btn": 200, "t_w": 10, "t_ftop": 12, "t_fbtn": 12}},
        {"key": "HP220x10", "type": "HP", "dims_mm": {"h": 220, "w_top": 41, "t_w": 10}},
        {"key": "TG300x500x20x32", "type": "T", "dims_mm": {"h": 300}},
    ],
    "plates": [{"key": "PL10", "thickness_mm": 10.0}],
    "materials": [{"key": "S355", "E": 2.1e11, "sig_y": 3.55e8, "rho_kg_m3": 7850, "used_by": ["beam", "plate"]}],
}  # fmt: skip


@pytest.fixture
def out():
    return match_references(REFS, SECTIONS, MATERIALS)


def _by(out):
    return {(r["kind"], r["key"]): r for r in out["results"]}


def test_a_section_matches_by_type_alias_and_every_shared_dimension(out):
    r = _by(out)["section", "BG150x150x8x8"]
    assert r["chosen"] == {"ref": "/LIB/BOX150x8", "name": None, "gtype": "RECT", "source": "match"}
    assert r["resolved"] and r["describe"].startswith("BG h=150")


def test_a_dimension_out_of_tolerance_is_not_a_match_and_same_type_entries_come_first(out):
    r = _by(out)["section", "BG200x200x10x12"]
    assert r["chosen"] is None and not r["resolved"] and r["candidates"] == []
    assert [a["ref"] for a in r["alternatives"]][:2] == ["/LIB/BOX150x8", "/LIB/BOX200x12.5"]
    assert all(a["ref"] not in ("/LIB/PL10", "/LIB/PL12") for a in r["alternatives"]), "plates are not profiles"


def test_dimensions_in_metres_are_converted(out):
    assert _by(out)["section", "HP220x10"]["chosen"]["ref"] == "/LIB/HP220x10"


def test_an_entry_of_the_same_name_wins_without_dimensions(out):
    c = _by(out)["section", "TG300x500x20x32"]["chosen"]
    assert (c["ref"], c["source"], c["gtype"]) == ("/LIB/TEE300", "name", "TEE")


def test_a_plate_matches_by_thickness(out):
    r = _by(out)["plate", "PL10"]
    assert [c["ref"] for c in r["candidates"]] == ["/LIB/PL10"] and r["describe"] == "PLATE t=10"
    assert [a["ref"] for a in r["alternatives"]] == ["/LIB/PL12"]


def test_a_material_needs_properties_that_agree(out):
    r = _by(out)["material", "S355"]
    # /MAT/S355-SOFT has the grade but a 235 MPa yield: it contradicts the reference and is not offered.
    assert [c["ref"] for c in r["candidates"]] == ["/MAT/S355NH-A"]
    assert "used by beam+plate" in r["describe"]
    assert out["resolved"] == 5 and out["total"] == 6


def test_the_own_catalogue_ref_comes_first():
    refs = {"sections": [{"key": "X", "type": "BOX", "dims_mm": {}, "catalogue_ref": "/LIB/BOX200x12.5"}]}
    c = match_references(refs, SECTIONS, [])["results"][0]["chosen"]
    assert (c["ref"], c["source"]) == ("/LIB/BOX200x12.5", "catalogue")


def test_require_gtype_leaves_an_entry_without_one_unresolved():
    rows = [_section("/LIB/BOX150", "BOX", {"h": 150, "t_w": 8})]
    refs = {"sections": [{"key": "B", "type": "BOX", "dims_mm": {"h": 150, "t_w": 8}}]}
    assert match_references(refs, rows, [])["resolved"] == 1
    assert match_references(refs, rows, [], require_gtype=True)["resolved"] == 0


def test_options_widen_or_cap():
    wide = MatchOptions.from_dict({"dim_tol_mm": 3.0, "max_alternatives": 1})
    r = _by(match_references(REFS, SECTIONS, MATERIALS, wide))["section", "BG200x200x10x12"]
    assert r["chosen"]["ref"] == "/LIB/BOX200x12.5"
    assert len(r["alternatives"]) == 1
    with pytest.raises(ValueError):
        MatchOptions.from_dict({"dim_tol_mm": -1})


def test_names_and_types_fold():
    assert canon_type("rhs") == "BOX" and canon_type("i") == "I"
    assert same_name("/A/B/hea200", None, "HEA200") and not same_name("/A/B", None, "")
