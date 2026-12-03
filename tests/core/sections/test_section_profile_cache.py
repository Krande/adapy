"""A section's outline follows its own dimensions, whatever other sections were built before it.

The outline builders were cached per section object (its GlobalId). Sections parsed from one string
share that GlobalId, and a unit conversion scales a section's dimensions in place, so a model built
after another model was converted got an outline of the other model's dimensions -- and a converted
section kept the outline of its unconverted self."""

from __future__ import annotations

import numpy as np

import ada


def _depth(section) -> float:
    pts = np.asarray([p[:2] for p in section.get_section_profile(True).outer_curve.points2d], dtype=float)
    return float(pts[:, 1].max() - pts[:, 1].min())


def _beam_model(name: str) -> ada.Assembly:
    a = ada.Assembly(name)
    a.add_part(ada.Part("P")).add_beam(ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300"))
    return a


def test_a_converted_section_gets_an_outline_of_its_converted_dimensions():
    a = _beam_model("A")
    sec = a.get_by_name("bm").section
    assert abs(_depth(sec) - 0.3) < 1e-9
    a.units = "mm"
    assert abs(_depth(sec) - 300.0) < 1e-6


def test_converting_one_model_leaves_another_models_outline_alone():
    a, b = _beam_model("A"), _beam_model("B")
    sec_a, sec_b = a.get_by_name("bm").section, b.get_by_name("bm").section
    assert abs(_depth(sec_a) - 0.3) < 1e-9
    b.units = "mm"
    assert abs(_depth(sec_b) - 300.0) < 1e-6
    assert abs(_depth(sec_a) - 0.3) < 1e-9
    # A model built after the conversion starts from the catalogue's dimensions.
    c = _beam_model("C")
    assert abs(_depth(c.get_by_name("bm").section) - 0.3) < 1e-9


def test_an_outline_is_bound_to_the_section_asking_for_it():
    a, b = _beam_model("A"), _beam_model("B")
    sec_a, sec_b = a.get_by_name("bm").section, b.get_by_name("bm").section
    assert sec_a.get_section_profile(True).sec is sec_a
    assert sec_b.get_section_profile(True).sec is sec_b
