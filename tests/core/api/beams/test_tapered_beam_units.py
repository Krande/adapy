"""The two sections of a tapered beam are converted together, however the beam is added to a part."""

import pytest

import ada
from ada import Units


def _tapered(name="bm", sec_units=Units.M, beam_units=Units.M) -> ada.BeamTapered:
    f = Units.get_scale_factor(Units.M, sec_units)

    def section(sec_name, h):
        dims = dict(h=h * f, w_top=0.2 * f, w_btn=0.2 * f, t_w=0.01 * f, t_ftop=0.02 * f, t_fbtn=0.02 * f)
        return ada.Section(sec_name, "I", units=sec_units, **dims)

    length = 2.0 * Units.get_scale_factor(Units.M, beam_units)
    return ada.BeamTapered(name, (0, 0, 0), (length, 0, 0), section("S1", 0.4), section("S2", 0.3), units=beam_units)


def _add_one(part, beams):
    for beam in beams:
        part.add_beam(beam)


def _add_batch(part, beams):
    part.add_objects_in_batch(beams)


both_ways = pytest.mark.parametrize("add", [_add_one, _add_batch])


def test_units_of_a_tapered_beam_convert_its_taper():
    beam = _tapered()
    beam.units = Units.MM
    assert (beam.section.h, beam.taper.h) == pytest.approx((400.0, 300.0))
    beam.units = Units.M
    assert (beam.section.h, beam.taper.h) == pytest.approx((0.4, 0.3))


def test_one_section_at_both_ends_is_converted_once():
    sec = ada.Section("S1", "I", h=0.4, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.02, t_fbtn=0.02)
    beam = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), sec, sec)
    beam.units = Units.MM
    assert beam.section.h == beam.taper.h == pytest.approx(400.0)


@both_ways
@pytest.mark.parametrize("beam_units", [Units.M, Units.MM])
@pytest.mark.parametrize("sec_units", [Units.M, Units.MM])
@pytest.mark.parametrize("part_units", [Units.M, Units.MM])
def test_an_added_beam_has_both_sections_in_the_units_of_the_part(add, part_units, sec_units, beam_units):
    part = ada.Part("p", units=part_units)
    beams = [_tapered("a", sec_units, beam_units), _tapered("b", sec_units, beam_units)]
    add(part, beams)

    f = Units.get_scale_factor(Units.M, part_units)
    for beam in beams:
        assert beam.units == beam.section.units == beam.taper.units == part_units
        assert (beam.section.h, beam.taper.h) == pytest.approx((0.4 * f, 0.3 * f))
        assert beam.length == pytest.approx(2.0 * f)
    assert sorted(s.h for s in part.sections) == pytest.approx([0.3 * f, 0.4 * f])
    assert beams[0].section is beams[1].section and beams[0].taper is beams[1].taper


@both_ways
def test_the_taper_follows_a_later_change_of_the_parts_units(add):
    part = ada.Part("p")
    beam = _tapered()
    add(part, [beam])
    part.units = Units.MM
    assert (beam.section.h, beam.taper.h) == pytest.approx((400.0, 300.0))
