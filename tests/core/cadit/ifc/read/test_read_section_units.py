"""A beam's section read from an IFC file whose length unit is not the model's.

The section parameters adapy writes (``ADA_SectionParameters``) are plain numbers without a unit of
their own: they are in the file's length unit, each to the power of its dimension, and have to follow
the file when it is converted.
"""

from __future__ import annotations

import pytest

import ada
from ada.api.curves import CurvePoly2d
from ada.base.units import Units
from ada.cad import active_backend
from ada.cad.shape_cache import occ_solid_cache
from ada.sections.concept import GeneralProperties, Section

LENGTHS = ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "wt")
# Metres to the power given, one distinct value per property.
GENERAL = {
    "Ax": (0.012, 2),
    "Ix": (1.1e-6, 4),
    "Iy": (2.2e-5, 4),
    "Iz": (3.3e-5, 4),
    "Iyz": (4.4e-7, 4),
    "Wxmin": (1.5e-4, 3),
    "Wymin": (2.5e-4, 3),
    "Wzmin": (3.5e-4, 3),
    "Shary": (0.004, 2),
    "Sharz": (0.005, 2),
    "Shceny": (0.011, 1),
    "Shcenz": (0.012, 1),
    "Sy": (4.5e-4, 3),
    "Sz": (5.5e-4, 3),
    "Sfy": (0.8, 0),
    "Sfz": (0.9, 0),
    "Cy": (0.013, 1),
    "Cz": (0.014, 1),
    "Cgy": (0.015, 1),
    "Cgz": (0.016, 1),
}
KINDS = ["IPE300", "BG300x200x10x15", "TUB100x10", "HP180x10", "GENERAL", "POLY"]
PER_METRE = {"m": 1.0, "mm": 1000.0}
UNIT_PAIRS = [("mm", "m"), ("m", "mm"), ("m", "m"), ("mm", "mm")]


def _general(unit: str) -> dict:
    return {name: value * PER_METRE[unit] ** power for name, (value, power) in GENERAL.items()}


def _section(kind: str, unit: str):
    k = PER_METRE[unit]
    if kind == "GENERAL":
        return Section("gen", "GENERAL", genprops=GeneralProperties(**_general(unit)), units=unit)
    if kind == "POLY":
        corners = [(0, 0), (0.2 * k, 0), (0.2 * k, 0.1 * k), (0.1 * k, 0.3 * k)]
        outline = CurvePoly2d(corners, origin=(0, 0, 0), xdir=(1, 0, 0), normal=(0, 0, 1))
        return Section("poly", "POLY", outer_poly=outline, t_w=0.01 * k, units=unit)
    sec = Section(kind, from_str=kind, units=Units.M)
    sec.units = unit
    return sec


def _beam(kind: str, unit: str) -> ada.Beam:
    k = PER_METRE[unit]
    return ada.Beam("bm", (1 * k, 2 * k, 3 * k), (2 * k, 2 * k, 3 * k), _section(kind, unit), units=unit)


def _write(kind: str, unit: str, path):
    (ada.Assembly(units=unit) / (ada.Part("P", units=unit) / _beam(kind, unit))).to_ifc(path)
    return path


def _lengths(sec) -> dict:
    return {key: getattr(sec, key) for key in LENGTHS if getattr(sec, key) is not None}


def _general_of(sec) -> dict:
    return {name: getattr(sec.properties, name) for name in GENERAL}


def _measure(beam) -> dict:
    """The section, the body's volume and the bounds of ``beam``. Bodies are cached by GUID, and a
    beam read back has the GUID of the one written: without clearing, its body is the original's."""
    occ_solid_cache.clear()
    out = {"lengths": _lengths(beam.section), "volume": active_backend().volume(beam.solid_occ())}
    if beam.section.type == Section.TYPES.GENERAL:
        out["general"] = _general_of(beam.section)  # numbers only: no outline, hence no bounds
    else:
        box = beam.bbox()
        out["bounds"] = [float(c) for c in (*box.p1, *box.p2)]
    return out


def _assert_same(got: dict, expected: dict):
    assert got.keys() == expected.keys()
    for key, value in expected.items():
        assert got[key] == pytest.approx(value, rel=1e-6, abs=1e-9), key


@pytest.mark.parametrize("file_unit,model_unit", UNIT_PAIRS)
@pytest.mark.parametrize("kind", KINDS)
def test_section_is_read_in_the_models_unit(kind, file_unit, model_unit, tmp_path):
    path = _write(kind, file_unit, tmp_path / "beam.ifc")

    beam = ada.from_ifc(path, units=model_unit, reader="ifcopenshell").get_by_name("bm")

    assert isinstance(beam, ada.Beam)
    assert beam.section.units.value == model_unit
    _assert_same(_measure(beam), _measure(_beam(kind, model_unit)))


@pytest.mark.parametrize("file_unit,model_unit", UNIT_PAIRS)
@pytest.mark.parametrize("kind", KINDS)
def test_native_reader_gives_the_section_in_the_models_unit(kind, file_unit, model_unit, tmp_path):
    from ada.cadit.ifc.read.native_members import native_members_available

    if not native_members_available():
        pytest.skip("the installed adacpp has no member scan")
    path = _write(kind, file_unit, tmp_path / "beam.ifc")

    beam = ada.from_ifc(path, units=model_unit, reader="native").get_by_name("bm")

    _assert_same(_measure(beam), _measure(_beam(kind, model_unit)))


@pytest.mark.parametrize("file_unit,model_unit", [("mm", "m"), ("m", "mm")])
@pytest.mark.parametrize("kind", KINDS)
def test_converted_section_is_scaled_once_through_a_second_write(kind, file_unit, model_unit, tmp_path):
    path = _write(kind, file_unit, tmp_path / "first.ifc")
    ada.from_ifc(path, units=model_unit, reader="ifcopenshell").to_ifc(tmp_path / "second.ifc")

    for unit in (model_unit, file_unit):
        beam = ada.from_ifc(tmp_path / "second.ifc", units=unit, reader="ifcopenshell").get_by_name("bm")
        _assert_same(_measure(beam), _measure(_beam(kind, unit)))


def test_general_properties_follow_a_change_of_units():
    given = GeneralProperties(**_general("m"))
    sec = Section("gen", "GENERAL", genprops=given, units="m")

    sec.units = "mm"

    assert _general_of(sec) == pytest.approx(_general("mm"))
    assert given.Ax == GENERAL["Ax"][0]  # the caller's object is not changed
    sec.units = "m"
    assert _general_of(sec) == pytest.approx(_general("m"))


def test_calculated_properties_follow_a_change_of_units():
    sec = Section("box", from_str="BG300x200x10x15", units=Units.M)
    area, centroid = sec.properties.Ax, sec.properties.Cgz

    sec.units = "mm"

    assert sec.properties.Ax == pytest.approx(area * 1e6)
    assert sec.properties.Cgz == pytest.approx(centroid * 1e3)
    assert not sec.properties.modified


def test_every_general_property_has_a_dimension():
    from dataclasses import fields

    from ada.cadit.ifc.sections_props import GENERAL_PROP_FIELDS
    from ada.sections.concept import GENERAL_PROP_LENGTH_POWERS

    names = {f.name for f in fields(GeneralProperties)} - {"parent"}
    assert set(GENERAL_PROP_LENGTH_POWERS) == names == set(GENERAL_PROP_FIELDS)
    assert GENERAL_PROP_LENGTH_POWERS == {name: power for name, (_, power) in GENERAL.items()}
