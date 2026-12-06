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
        {"key": "HP220x10", "type": "HP", "dims_mm": {"h": 220, "w_top": 41, "t_w": 10, "t_ftop": 25.05}},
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
    assert [a["ref"] for a in r["alternatives"]][:2] == ["/LIB/BOX200x12.5", "/LIB/BOX150x8"]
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
    wide = MatchOptions.from_dict({"thk_tol_mm": 3.0, "max_alternatives": 1})
    r = _by(match_references(REFS, SECTIONS, MATERIALS, wide))["section", "BG200x200x10x12"]
    assert r["chosen"]["ref"] == "/LIB/BOX200x12.5"
    assert len(r["alternatives"]) == 1
    with pytest.raises(ValueError):
        MatchOptions.from_dict({"dim_tol_mm": -1})


def test_names_and_types_fold():
    assert canon_type("rhs") == "BOX" and canon_type("i") == "I"
    assert same_name("/A/B/hea200", None, "HEA200") and not same_name("/A/B", None, "")


# --- thickness: a catalogue states one wall ``t``, a model t_w / t_ftop / t_fbtn ----------------------


def _hollow(ref, h, w, t, gtype="RHS"):
    """A hollow section row as a provider maps one: one wall thickness ``t``."""
    return _section(ref, "BOX", {"h": h, "w_top": w, "t": t}, gtype=gtype)


def _box_need(key, h, w, t_w, t_f):
    return {"key": key, "type": "BOX",
            "dims_mm": {"h": h, "w_top": w, "w_btn": w, "t_w": t_w, "t_ftop": t_f, "t_fbtn": t_f}}  # fmt: skip


# Thicker walls first: a matcher that ignores ``t`` picks the wrong one by ref order.
HOLLOW = [
    _hollow("/STD/RHS150x150x10", 150, 150, 10),
    _hollow("/STD/RHS150x150x12.5", 150, 150, 12.5),
    _hollow("/STD/RHS150x150x6.3", 150, 150, 6.3),
    _hollow("/STD/RHS150x150x8", 150, 150, 8),
    _section("/STD/SHS160x8", "BOX", {"h": 160, "t": 8}, gtype="SHS"),  # a square section names one side
    _hollow("/STD/RHS200x200x10", 200, 200, 10),
    _hollow("/STD/RHS200x200x12", 200, 200, 12),
    _hollow("/STD/RHS200x200x12.5", 200, 200, 12.5),
    _hollow("/STD/RHS300x200x6.3", 300, 200, 6.3),
    _hollow("/STD/RHS300x200x10", 300, 200, 10),
    _hollow("/STD/RHS300x200x12", 300, 200, 12),
]


def _one(refs, rows, **kw):
    return match_references(refs, rows, [], **kw)["results"][0]


def test_a_box_matches_the_hollow_section_of_its_wall_thickness():
    r = _one({"sections": [_box_need("BG150x150x8x8", 150, 150, 8, 8)]}, HOLLOW, require_gtype=True)
    assert r["resolved"] and r["chosen"]["ref"] == "/STD/RHS150x150x8" and r["chosen"]["source"] == "match"
    assert [c["ref"] for c in r["candidates"]] == ["/STD/RHS150x150x8"], "only the exact wall is a candidate"
    # The same outer size in another wall is an alternative, the nearest wall first.
    alts = [a["ref"] for a in r["alternatives"] if a["ref"].startswith("/STD/RHS150")]
    assert alts == ["/STD/RHS150x150x6.3", "/STD/RHS150x150x10", "/STD/RHS150x150x12.5"]
    note = next(a["note"] for a in r["alternatives"] if a["ref"] == "/STD/RHS150x150x10")
    assert note == "t_w 10 (needs 8); t_ftop 10 (needs 8); t_fbtn 10 (needs 8)"


def test_a_square_hollow_section_naming_one_side_matches():
    r = _one({"sections": [_box_need("SHS160", 160, 160, 8, 8)]}, HOLLOW)
    assert r["chosen"]["ref"] == "/STD/SHS160x8"


@pytest.mark.parametrize(
    "need, near",
    [
        (_box_need("BG200x200x10x12", 200, 200, 10, 12), {"/STD/RHS200x200x10", "/STD/RHS200x200x12"}),
        (_box_need("BG300x200x10x12", 300, 200, 10, 12), {"/STD/RHS300x200x10", "/STD/RHS300x200x12"}),
    ],
)
def test_a_box_whose_web_and_flanges_differ_never_resolves_to_one_wall(need, near):
    r = _one({"sections": [need]}, HOLLOW)
    assert r["chosen"] is None and not r["resolved"] and r["candidates"] == []
    assert {a["ref"] for a in r["alternatives"][:2]} == near, "the same outer size, a wall of either thickness"
    assert all(a["note"] for a in r["alternatives"][:2])


def test_a_box_whose_web_and_flanges_differ_matches_a_row_that_says_so():
    girder = _section("/STD/BG300x200x10x12", "BOX", {"h": 300, "w_top": 200, "t_w": 10, "t_ftop": 12}, gtype="BG")
    r = _one({"sections": [_box_need("B", 300, 200, 10, 12)]}, HOLLOW + [girder])
    assert r["chosen"]["ref"] == "/STD/BG300x200x10x12" and [c["ref"] for c in r["candidates"]] == [girder["ref"]]


def test_a_thickness_half_a_millimetre_off_is_another_section():
    r = _one({"sections": [_box_need("B", 200, 200, 12, 12)]}, HOLLOW)
    assert [c["ref"] for c in r["candidates"]] == ["/STD/RHS200x200x12"], "12.5 is not 12"
    assert _one({"sections": [_box_need("B", 200, 200, 12.04, 12.04)]}, HOLLOW)["chosen"]["ref"] == "/STD/RHS200x200x12"


def test_a_same_name_entry_whose_thickness_contradicts_is_only_an_alternative():
    rows = [_hollow("/STD/BG150x150x8x8", 150, 150, 10)]  # named like the need, but a 10 mm wall
    r = _one({"sections": [_box_need("BG150x150x8x8", 150, 150, 8, 8)]}, rows)
    assert r["chosen"] is None and r["candidates"] == []
    assert r["alternatives"][0]["note"].startswith("same name, but t_w 10 (needs 8)")


HP_NEED = {"key": "HP220x10", "type": "HP",
           "dims_mm": {"h": 220, "w_top": 41, "w_btn": 41, "t_w": 10, "t_ftop": 25.05, "t_fbtn": 25.05}}  # fmt: skip


def test_a_bulb_flat_resolves_by_name_preferring_an_entry_whose_dimensions_agree():
    rows = [
        {"ref": "/A-LIB/HP220x10", "name": None, "use": "section", "gtype": "HP", "section": None},
        _section("/B-LIB/HP220x10", "HP", {"h": 220, "w_top": 31, "t": 10}, gtype="HP"),  # width as the overhang
        _section("/C-LIB/HP220x10", "HP", {"h": 220, "w_top": 41, "t_w": 10, "t_ftop": 9}, gtype="HP"),  # overall
        _section("/D-LIB/HP220x10", "HP", {"h": 220, "w_top": 41, "t": 10}),  # no gtype
        _section("/E-LIB/HP220x12", "HP", {"h": 220, "w_top": 41, "t": 12}, gtype="HP"),
    ]
    r = _one({"sections": [HP_NEED]}, rows, require_gtype=True)
    assert r["resolved"] and r["chosen"]["ref"] == "/B-LIB/HP220x10"
    assert [c["ref"] for c in r["candidates"]] == ["/B-LIB/HP220x10", "/C-LIB/HP220x10", "/D-LIB/HP220x10",
                                                    "/A-LIB/HP220x10"]  # fmt: skip
    assert "4 catalogue entries are named HP220x10" in r["note"] and "ref order" in r["note"]
    assert [a["ref"] for a in r["alternatives"]] == ["/E-LIB/HP220x12"]


def test_a_bulb_flat_does_not_match_an_angle_of_the_same_depth_and_web():
    rows = [_section("/STD/L220x100x10", "HP", {"h": 220, "w_top": 100, "t": 10}, gtype="L"),
            _section("/STD/HPX", "HP", {"h": 220, "w_top": 31, "t": 10}, gtype="HP")]  # fmt: skip
    r = _one({"sections": [dict(HP_NEED, key="bulb")]}, rows)
    assert [c["ref"] for c in r["candidates"]] == ["/STD/HPX"]
    angle = {"key": "L", "type": "HP", "dims_mm": {"h": 220, "w_top": 100, "t_w": 10, "t_ftop": 10, "t_fbtn": 10}}
    assert [c["ref"] for c in _one({"sections": [angle]}, rows)["candidates"]] == ["/STD/L220x100x10"]


def test_plates_of_one_name_rank_by_thickness_then_ref_and_say_so():
    rows = [_section(f"/{lib}/PL10", "PLATE", {"t": t}, use="plate") for lib, t in (("Z", 10), ("A", 10), ("M", 12))]
    r = match_references({"plates": [{"key": "PL10", "thickness_mm": 10}]}, rows, [])["results"][0]
    assert [c["ref"] for c in r["candidates"]] == ["/A/PL10", "/Z/PL10"] and r["chosen"]["ref"] == "/A/PL10"
    assert r["alternatives"][0]["note"] == "same name, but t 12 (needs 10)"
    assert r["note"].startswith("2 catalogue entries are named PL10")


def test_a_tube_matches_on_diameter_and_wall():
    rows = [_section("/STD/CHS168.3x8", "TUB", {"d": 168.3, "t": 8}, gtype="CHS"),
            _section("/STD/CHS168.3x10", "TUB", {"d": 168.3, "t": 10}, gtype="CHS")]  # fmt: skip
    need = {"key": "PIPE", "type": "TUB", "dims_mm": {"r": 84.15, "wt": 10}}
    r = _one({"sections": [need]}, rows)
    assert [c["ref"] for c in r["candidates"]] == ["/STD/CHS168.3x10"]
    assert r["alternatives"][0]["note"] == "wt 8 (needs 10)"


def test_a_tee_with_no_equivalent_stays_unresolved():
    rows = HOLLOW + [_section("/STD/T200x200x15x20", "T", {"h": 200, "w_top": 200, "t_w": 15, "t_ftop": 20})]
    need = {"key": "TG300x500x20x32", "type": "T",
            "dims_mm": {"h": 300, "w_top": 500, "w_btn": 20, "t_w": 20, "t_ftop": 32, "t_fbtn": 32}}  # fmt: skip
    r = _one({"sections": [need]}, rows)
    assert r["chosen"] is None and r["candidates"] == [] and r["alternatives"][0]["ref"] == "/STD/T200x200x15x20"


# --- params: what each offered entry is, in the reference's naming ---------------------------------


def test_each_offered_section_carries_its_completed_params_and_what_differs(out):
    r = _by(out)["section", "BG200x200x10x12"]
    first = r["alternatives"][0]
    assert first["ref"] == "/LIB/BOX200x12.5"
    assert first["params"] == {
        "type": "BOX",
        "dims_mm": {"h": 200.0, "w_top": 200.0, "w_btn": 200.0, "t_w": 12.5, "t_ftop": 12.5, "t_fbtn": 12.5},
        "differs": ["t_w", "t_ftop", "t_fbtn"],
    }
    chosen = _by(out)["section", "BG150x150x8x8"]["candidates"][0]
    assert chosen["params"]["differs"] == []


def test_a_single_wall_thickness_is_shown_as_the_three_the_reference_names():
    rows = [_section("/LIB/SHS200x10", "BOX", {"h": 200, "t": 10})]
    refs = {"sections": [{"key": "B", "type": "BOX", "dims_mm": {"h": 200, "w_top": 200, "t_w": 10, "t_ftop": 10}}]}
    r = match_references(refs, rows, [])["results"][0]
    assert r["candidates"][0]["params"]["dims_mm"] == {
        "h": 200.0, "w_top": 200.0, "t_w": 10.0, "t_ftop": 10.0, "w_btn": 200.0, "t_fbtn": 10.0,
    }  # fmt: skip


def test_another_type_differs_by_type_and_an_untyped_row_does_not(out):
    hp = _by(out)["section", "HP220x10"]
    box = next(a for a in hp["alternatives"] if a["params"]["type"] == "BOX")
    assert box["params"]["differs"] == ["type"]
    tee = _by(out)["section", "TG300x500x20x32"]
    assert all(
        e["params"]["differs"] == [] for e in tee["candidates"] + tee["alternatives"] if e["params"]["type"] is None
    )


def test_plates_and_materials_carry_their_params(out):
    pl = _by(out)["plate", "PL10"]
    assert pl["candidates"][0]["params"] == {"type": "PLATE", "dims_mm": {"t": 10.0}, "differs": []}
    assert {"type": "PLATE", "dims_mm": {"t": 12.0}, "differs": ["t"]} in [a["params"] for a in pl["alternatives"]]
    m = _by(out)["material", "S355"]
    soft = next(e for e in m["candidates"] + m["alternatives"] if e["ref"] == "/MAT/S355-SOFT")
    assert soft["params"] == {"sig_y_Pa": 2.35e8, "differs": ["sig_y_Pa"]}


# --- an entry that draws no solid ----------------------------------------------------------------


def _drawn(row, draws_solid):
    return {**row, "geometry": {"loops": [[[0, 0], [10, 0], [10, 10]]] if draws_solid else [], "points": {},
                                "draws_solid": draws_solid}}  # fmt: skip


def test_an_entry_that_draws_nothing_is_never_chosen_but_is_offered_saying_so():
    dims = {"h": 300, "w_top": 500, "t_w": 20, "t_ftop": 32}
    blank = _drawn(_section("/LIB/T300", "T", dims, name="TG300x500x20x32", gtype="TEE"), False)
    drawn = _drawn(_section("/LIB/T300B", "T", dims, gtype="TEE"), True)
    ref = {"key": "TG300x500x20x32", "type": "T", "dims_mm": dims, "catalogue_ref": "/LIB/T300"}
    r = _by(match_references({"sections": [ref]}, [blank, drawn], []))["section", "TG300x500x20x32"]
    # not by its own ref, not by name, not by its dimensions: the one that draws is chosen
    assert r["chosen"]["ref"] == "/LIB/T300B"
    assert [c["ref"] for c in r["candidates"]] == ["/LIB/T300B"]
    alt = next(a for a in r["alternatives"] if a["ref"] == "/LIB/T300")
    assert alt["note"].startswith("draws no geometry")
    # what each entry draws travels with it, for the client to pass on
    assert r["candidates"][0]["geometry"]["draws_solid"] is True and alt["geometry"]["draws_solid"] is False


def test_only_entries_that_draw_nothing_leave_the_reference_unresolved():
    dims = {"h": 300, "w_top": 500, "t_w": 20, "t_ftop": 32}
    blank = _drawn(_section("/LIB/T300", "T", dims, gtype="TEE"), False)
    ref = {"key": "TG300x500x20x32", "type": "T", "dims_mm": dims}
    r = _by(match_references({"sections": [ref]}, [blank], []))["section", "TG300x500x20x32"]
    assert r["chosen"] is None and not r["resolved"]
    assert r["alternatives"][0]["note"].startswith("draws no geometry")
