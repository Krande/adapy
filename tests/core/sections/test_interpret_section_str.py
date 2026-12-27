import pytest

from ada import Section, Units
from ada.sections.categories import BaseTypes
from ada.sections.string_to_section import (
    UnableToConvertSectionError,
    interpret_section_str,
)


def test_box_section_dimensions_scaled_to_metres():
    sec, tap = interpret_section_str("BG800x400x20x40")
    assert tap is None
    assert sec.type == BaseTypes.BOX
    assert (sec.h, sec.w_top, sec.t_w, sec.t_ftop) == pytest.approx((0.8, 0.4, 0.02, 0.04))


def test_scale_and_units_are_applied():
    sec, _ = interpret_section_str("BG800x400x20x40", s=1.0, units=Units.MM)
    assert sec.h == pytest.approx(800.0)
    assert sec.units == Units.MM


def test_tapered_section_returns_two_sections():
    sec, tap = interpret_section_str("BG800/600x400x20x40")
    assert sec.h == pytest.approx(0.8)
    assert tap is not None and tap.h == pytest.approx(0.6)


def test_catalogue_i_profile_from_profile_db():
    sec, _ = interpret_section_str("IPE300")
    assert sec.type == BaseTypes.IPROFILE
    assert sec.h == pytest.approx(0.3)
    assert sec.w_top == pytest.approx(0.15)


def test_welded_i_and_t_profiles():
    ig, _ = interpret_section_str("IG500x200x10x20")
    tg, _ = interpret_section_str("TG500x200x10x20")
    assert ig.type == BaseTypes.IPROFILE and tg.type == BaseTypes.TPROFILE
    assert (ig.h, ig.w_top, ig.t_w, ig.t_ftop) == pytest.approx((0.5, 0.2, 0.01, 0.02))


def test_hollow_sections_map_to_box():
    shs, _ = interpret_section_str("SHS100x5")
    rhs, _ = interpret_section_str("RHS200x100x8")
    assert shs.type == rhs.type == BaseTypes.BOX
    assert (shs.h, shs.w_top, shs.t_w) == pytest.approx((0.1, 0.1, 0.005))
    assert (rhs.h, rhs.w_top, rhs.t_w) == pytest.approx((0.2, 0.1, 0.008))


def test_angular_tubular_and_circular():
    ang, _ = interpret_section_str("L100x50x8")
    tub, _ = interpret_section_str("TUB200x10")
    pipe, _ = interpret_section_str("PIPE200x10")
    circ, _ = interpret_section_str("CIRC100")
    assert ang.type == BaseTypes.ANGULAR and ang.h == pytest.approx(0.1)
    assert tub.type == pipe.type == BaseTypes.TUBULAR
    assert tub.wt == pytest.approx(0.01)
    assert circ.type == BaseTypes.CIRCULAR and circ.r == pytest.approx(0.1)


def test_unparseable_string_raises():
    with pytest.raises(UnableToConvertSectionError):
        interpret_section_str("garbage")


def test_returned_sections_are_independent_copies_of_the_cache():
    a, _ = interpret_section_str("BG800x400x20x40")
    b, _ = interpret_section_str("BG800x400x20x40")
    assert a is not b


_DIMENSIONS = ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "wt")


def _catalogue_names() -> list[str]:
    import json
    import pathlib

    import ada.sections

    path = pathlib.Path(ada.sections.__file__).parent / "resources" / "ProfileDB.json"
    names = [name for profiles in json.loads(path.read_text())["ProfileDB"].values() for name in profiles]
    # profile_db_collect reads whole numbers only: HP160x11.5 and its like raise ValueError in every unit.
    return [name for name in names if "." not in name]


def _assert_same_in_mm(name: str):
    made_in_mm = Section(name, from_str=name, units=Units.MM)
    converted = Section(name, from_str=name)
    converted.units = Units.MM

    assert made_in_mm.units == converted.units == Units.MM
    assert made_in_mm.type == converted.type
    for dim in _DIMENSIONS:
        expected = getattr(converted, dim)
        actual = getattr(made_in_mm, dim)
        assert actual == (None if expected is None else pytest.approx(expected)), f"{name}.{dim}"


def test_every_catalogue_profile_made_in_mm_is_the_metre_one_converted():
    """The catalogue holds metres; its values were divided by 1000 for a section in millimetres"""
    names = _catalogue_names()
    assert {"HEA100", "HEB100", "HEM100", "IPE300", "HP180x10", "UNP100"} <= set(names)
    for name in names:
        _assert_same_in_mm(name)

    assert Section("s", from_str="IPE300", units=Units.MM).h == pytest.approx(300.0)


@pytest.mark.parametrize("name", [n for names in BaseTypes.get_valid_example_map_lists().values() for n in names])
def test_every_section_type_made_in_mm_is_the_metre_one_converted(name):
    _assert_same_in_mm(name)
