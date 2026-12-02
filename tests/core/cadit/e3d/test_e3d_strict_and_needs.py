"""Strict E3D macro writing and the catalogue needs of a part.

A strict writer must never put a guessed SPREF / MATREF / GTYPE (the ada name) in a macro: it raises
with every unresolved reference instead, which is what a client shows a user to pick alternatives
for. ``e3d_needs`` lists exactly the keys the writer looks those up by.
"""

from __future__ import annotations

from io import StringIO

import pytest

import ada
from ada.cadit.e3d.needs import e3d_needs
from ada.cadit.e3d.write_mac import E3DUnmappedError, E3DWriter

MAPS = dict(
    beam_spec_map={"HEA300": "/SPEC/HEA300", "IPE200": "/SPEC/IPE200"},
    beam_gtype_map={"HEA300": "HEA", "IPE200": "IPE"},
    panel_spec_map={"PL10": "/SPEC/PL010", "PL20": "/SPEC/PL020"},
    beam_material_map={"S355": "/MAT/S355"},
    panel_material_map={"S420": "/MAT/S420"},
)


@pytest.fixture
def model() -> ada.Assembly:
    asm = ada.Assembly("ADA")
    zone = ada.Part("Zone_A")
    asm / zone
    zone / (
        ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "HEA300", "S355"),
        ada.Beam("bm2", (0, 1, 0), (1, 1, 0), "HEA300", "S355"),
        ada.Beam("bm3", (0, 2, 0), (1, 2, 0), "IPE200", "S355"),
        ada.Plate("pl1", points=((0, 0), (1, 0), (1, 1), (0, 1)), t=0.01, mat="S420"),
        ada.Plate("pl2", points=((0, 0), (1, 0), (1, 1), (0, 1)), t=0.02, mat="S420"),
    )
    return asm


def test_strict_with_every_reference_mapped_writes_only_mapped_refs(model):
    mac = E3DWriter(strict=True, **MAPS).write_macro(model)
    for ref in ("/SPEC/HEA300", "/SPEC/IPE200", "/SPEC/PL010", "/SPEC/PL020", "/MAT/S355", "/MAT/S420"):
        assert ref in mac
    assert "GTYPE HEA" in mac and "GTYPE IPE" in mac
    assert "<unmapped" not in mac


def test_strict_raises_with_every_unmapped_reference_once(model):
    maps = {k: dict(v) for k, v in MAPS.items()}
    del maps["beam_spec_map"]["IPE200"]
    del maps["beam_gtype_map"]["IPE200"]
    del maps["panel_spec_map"]["PL20"]
    maps["panel_material_map"] = {}
    with pytest.raises(E3DUnmappedError) as exc:
        E3DWriter(strict=True, **maps).write_macro(model)
    got = {(u.kind, u.key) for u in exc.value.unmapped}
    assert got == {
        ("beam_section", "IPE200"),
        ("beam_gtype", "IPE200"),
        ("panel_section", "PL20"),
        ("panel_material", "S420"),
    }
    # once per (kind, key), however many objects use it
    assert len(exc.value.unmapped) == len(got)
    assert {u.example for u in exc.value.unmapped} <= {"bm3", "pl1", "pl2"}


def test_the_catalogue_ref_an_object_carries_satisfies_strict(model):
    beam = next(b for b in model.get_all_physical_objects(by_type=ada.Beam) if b.section.name == "IPE200")
    beam.section.metadata["catalogue"] = {"ref": "/CAT/IPE200", "gtype": "IPE"}
    maps = {k: dict(v) for k, v in MAPS.items()}
    del maps["beam_spec_map"]["IPE200"]
    del maps["beam_gtype_map"]["IPE200"]
    mac = E3DWriter(strict=True, **maps).write_macro(model)
    assert "SPREF /CAT/IPE200" in mac


def test_not_strict_still_falls_back_to_names(model):
    mac = E3DWriter().write_macro(model)
    assert "SPREF HEA300" in mac and "MATREF S355" in mac and "SPREF PL10" in mac


def test_to_aveva_mac_strict_writes_nothing_when_unmapped(model, tmp_path):
    dest = tmp_path / "out.mac"
    with pytest.raises(E3DUnmappedError):
        model.to_aveva_mac(dest, strict=True)
    assert not dest.exists()
    buf = StringIO()
    model.to_aveva_mac(buf, strict=True, **MAPS)
    assert "/SPEC/HEA300" in buf.getvalue()


def test_needs_list_each_writer_key_once_with_what_a_matcher_compares(model):
    needs = e3d_needs(model)
    assert [(s.key, s.count) for s in needs.sections] == [("HEA300", 2), ("IPE200", 1)]
    hea = needs.sections[0]
    assert hea.type and hea.dims_mm["h"] == pytest.approx(290.0)
    assert [(p.key, p.thickness_mm, p.count) for p in needs.panels] == [("PL10", 10.0, 1), ("PL20", 20.0, 1)]
    mats = {m.key: m for m in needs.materials}
    assert mats["S355"].used_by == ["beam"] and mats["S355"].count == 3
    assert mats["S420"].used_by == ["panel"] and mats["S420"].sig_y_Pa == pytest.approx(420e6, rel=0.05)
    assert mats["S355"].E_Pa == pytest.approx(2.1e11, rel=0.05)


def test_needs_keys_are_exactly_what_a_full_map_needs(model):
    """Building the maps from the needs' keys must satisfy a strict writer: the two agree on keys."""
    needs = e3d_needs(model)
    maps = dict(
        beam_spec_map={s.key: f"/X/{s.key}" for s in needs.sections},
        beam_gtype_map={s.key: "HEA" for s in needs.sections},
        panel_spec_map={p.key: f"/X/{p.key}" for p in needs.panels},
        beam_material_map={m.key: f"/M/{m.key}" for m in needs.materials if "beam" in m.used_by},
        panel_material_map={m.key: f"/M/{m.key}" for m in needs.materials if "panel" in m.used_by},
    )
    E3DWriter(strict=True, **maps).write_macro(model)
    assert e3d_needs(model).to_dict()["sections"][0]["key"] == "HEA300"
