"""The curve offset of a Genie beam that bends is written back as the file stated it.

The offsets at the two ends do not say how it runs between them along a curve: that takes the axes it is stated in and
its wrapper too."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
from ada.cadit.gxml.stated_offset import StatedOffset
from ada.cadit.gxml.write.write_beams import add_curve_offset

O1, O2 = (0.3, 0.05, -0.2), (-0.1, -0.1, 0.35)
END = np.radians(60)
#: a straight leg of 3 m, an arc of radius 2 m through 60 degrees and a straight leg of 2 m
P = [(0, 0, 0), (3, 0, 0), (3 + 2 * np.sin(END), 2 - 2 * np.cos(END), 0)]
P.append((P[2][0] + 2 * np.cos(END), P[2][1] + 2 * np.sin(END), 0))
MID = (3 + 2 * np.sin(END / 2), 2 - 2 * np.cos(END / 2), 0)
JOINTS = np.cumsum([0, 3, 2 * END, 2]) / (5 + 2 * END)


def _file(tmp_path, offset: str, bent: bool):
    """A Genie XML with one curved beam: the arc alone or between its two straight legs."""
    arc = ada.BeamRevolve("bm", ada.CurveRevolve(P[1], P[2], point_on=MID), "IPE300")
    legs = [ada.Beam("l1", P[0], P[1], "IPE300"), ada.Beam("l2", P[2], P[3], "IPE300")] if bent else []
    path = tmp_path / "in.xml"
    (ada.Assembly("a") / (ada.Part("p") / [arc, *legs])).to_genie_xml(path, embed_sat=True)
    tree = ET.parse(path)
    named = {e.get("name"): e for e in tree.iter() if e.tag in ("curved_beam", "straight_beam")}
    beam = named["bm"]
    if bent:
        segments = beam.find("segments")
        first, last = (named[n].find(".//straight_segment") for n in ("l1", "l2"))
        segments.insert(0, first)
        segments.append(last)
        for i, seg in enumerate(segments, start=1):
            seg.tag = "curved_segment"
            seg.set("index", str(i))
        for parent in list(tree.iter()):
            for child in list(parent):
                if child.tag == "structure" and (child.find("straight_beam") is not None):
                    parent.remove(child)
    beam.remove(beam.find("curve_offset"))
    beam.append(ET.fromstring(offset))
    tree.write(path)
    return path


def _offset(local: bool, wrapper: str | None, o1=O1, o2=O2) -> str:
    v = [" ".join(f'{k}="{c}"' for k, c in zip("xyz", o)) for o in (o1, o2)]
    inner = (
        f'<linear_varying_curve_offset use_local_system="{str(local).lower()}"><offset_end1 {v[0]}/>'
        f"<offset_end2 {v[1]}/></linear_varying_curve_offset>"
    )
    if wrapper is None:
        return f"<curve_offset>{inner}</curve_offset>"
    tag = wrapper.split()[0]
    return f"<curve_offset><{wrapper}><curve_offset>{inner}</curve_offset></{tag}></curve_offset>"


KEEP = 'curve_end_offset keep_axial_eccentricity_at_end1="{}" keep_axial_eccentricity_at_end2="{}"'
WRAPPERS = {
    "bare": None,
    "reparameterized": "reparameterized_beam_curve_offset",
    "end, kept": KEEP.format("true", "true"),
    "end, not kept": KEEP.format("false", "false"),
}


def _beams(path) -> list:
    beams = ada.from_genie_xml(path).get_all_physical_objects(by_type=(ada.Beam, ada.BeamRevolve))
    return sorted(beams, key=lambda b: float(b.n1.p[0]))


def _written(bm) -> ET.Element:
    el = ET.Element("beam")
    add_curve_offset(bm, el, curved=isinstance(bm, ada.BeamRevolve))
    return el.find("curve_offset")


def _numbers(el, tag: str) -> list[float]:
    found = next(el.iter(tag))
    return [float(found.get(k)) for k in "xyz"]


@pytest.mark.parametrize("wrapper", WRAPPERS.values(), ids=WRAPPERS)
@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
def test_the_offset_of_an_arc_is_written_as_it_was_read(local, wrapper, tmp_path):
    path = _file(tmp_path, _offset(local, wrapper), bent=False)
    (arc,) = _beams(path)
    arc.parent.get_assembly().to_genie_xml(tmp_path / "out.xml", embed_sat=True)
    (back,) = [e for e in ET.parse(tmp_path / "out.xml").iter() if e.tag == "curved_beam"]
    got, want = back.find("curve_offset"), ET.fromstring(_offset(local, wrapper))
    assert [e.tag for e in got.iter()] == [e.tag for e in want.iter()]
    for a, b in zip(got.iter(), want.iter()):
        flags = {k: v for k, v in b.attrib.items() if k not in "xyz"}
        assert {k: v for k, v in a.attrib.items() if k not in "xyz"} == flags
    np.testing.assert_allclose(_numbers(got, "offset_end1"), O1, atol=1e-9)
    np.testing.assert_allclose(_numbers(got, "offset_end2"), O2, atol=1e-9)


@pytest.mark.parametrize("wrapper", ["bare", "end, kept", "end, not kept"])
@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
def test_every_segment_of_a_bent_beam_has_its_stretch_of_the_offset_curve(local, wrapper, tmp_path):
    beams = _beams(_file(tmp_path, _offset(local, WRAPPERS[wrapper]), bent=True))
    assert len(beams) == 3
    for i, bm in enumerate(beams):
        el = _written(bm)
        for tag, s in (("offset_end1", JOINTS[i]), ("offset_end2", JOINTS[i + 1])):
            np.testing.assert_allclose(_numbers(el, tag), (1 - s) * np.array(O1) + s * np.array(O2), atol=1e-6)
        kept = (
            [el.find("curve_end_offset").get(f"keep_axial_eccentricity_at_end{k}") for k in (1, 2)]
            if (wrapper != "bare")
            else None
        )
        if wrapper == "end, kept":  # only at the ends of the whole beam
            assert kept == [str(i == 0).lower(), str(i == 2).lower()]
        elif wrapper == "end, not kept":
            assert kept == ["false", "false"]


def test_a_reparameterized_offset_runs_between_the_offsets_at_the_joints(tmp_path):
    first = _beams(_file(tmp_path, _offset(False, WRAPPERS["reparameterized"]), bent=True))[0]
    el = _written(first)
    np.testing.assert_allclose(_numbers(el, "offset_end1"), O1, atol=1e-9)
    at_joint = first.offset_helper.curve_offset_global()[1]
    np.testing.assert_allclose(_numbers(el, "offset_end2"), at_joint, atol=1e-9)
    assert at_joint[0] == pytest.approx(0.0, abs=1e-9)  # no part along the beam at a joint


def test_a_beam_given_another_offset_is_written_with_that(tmp_path):
    (arc,) = _beams(_file(tmp_path, _offset(False, WRAPPERS["reparameterized"]), bent=False))
    assert StatedOffset.of(arc) is not None
    arc.e1 = arc.e2 = ada.Direction(0, 0, 0.1)
    assert StatedOffset.of(arc) is None
    el = _written(arc)
    np.testing.assert_allclose(_numbers(el, "constant_offset"), (0, 0, -0.1), atol=1e-9)


def test_a_global_offset_turns_with_the_part(tmp_path):
    (arc,) = _beams(_file(tmp_path, _offset(False, None), bent=False))
    arc.placement = ada.Placement(xdir=(0, 1, 0), zdir=(0, 0, 1))
    np.testing.assert_allclose(_numbers(_written(arc), "offset_end1"), (-0.05, 0.3, -0.2), atol=1e-9)


def test_a_straight_beam_keeps_no_statement():
    from ada.cadit.gxml.read.read_beams import el_to_beam

    part = ada.Part("p")
    part.add_section(ada.Section.from_str("IPE300"))
    part.add_material(ada.Material("S355"))
    ends = "".join(f'<position end="{i}" x="{x}" y="0" z="0"/>' for i, x in ((1, 0), (2, 4)))
    axes = "".join(
        f'<vector dir="{d}" x="{v[0]}" y="{v[1]}" z="{v[2]}"/>'
        for d, v in zip("xyz", ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
    )
    (bm,) = el_to_beam(
        ET.fromstring(
            f'<straight_beam name="b"><local_system>{axes}</local_system><segments><straight_segment index="1" '
            f'section_ref="IPE300" material_ref="S355"><geometry><wire><guide>{ends}</guide></wire></geometry>'
            f"</straight_segment></segments>{_offset(False, None)}</straight_beam>"
        ),
        part,
    )
    assert StatedOffset.of(bm) is None and bm.e1 is not None
