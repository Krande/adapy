"""Section dimensions GeniE states and adapy lost: the fillet radius of an I-section, and the size of a cone, which
follows from the pipes before and after it."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import pytest

import ada
from ada.cadit.gxml.read.read_beams import el_to_beam
from ada.cadit.gxml.read.read_sections import interpret_section_props
from ada.cadit.gxml.write.write_sections import get_section_props

COMPUTED = 'fabrication="unknown" sfy="1" sfz="1" general_properties_method="computed"'
SECTIONS = {
    "BIG": f'<pipe_section od="0.6" th="0.03" {COMPUTED}/>',
    "SMALL": f'<pipe_section od="0.4" th="0.02" {COMPUTED}/>',
    "THICK": f'<pipe_section od="0.4" th="0.05" {COMPUTED}/>',
    "I": f'<i_section h="0.3" b="0.15" tw="0.0071" tf="0.0107" {COMPUTED}/>',
    # named for nothing: what makes it a cone is its element
    "TRANSITION": f'<cone_section th_parameter="1" th_override="true" {COMPUTED}/>',
    "HALFWAY": f'<cone_section th_parameter="0.5" th_override="false" {COMPUTED}/>',
    "THINNER": f'<cone_section th_parameter="0" th_override="true" {COMPUTED}/>',
    "CONE_YARD_PIPE": f'<pipe_section od="0.5" th="0.01" {COMPUTED}/>',
}


def _section(name: str, xml: str, part: ada.Part) -> ada.Section:
    return interpret_section_props(name, ET.fromstring(xml), part)


def _part() -> ada.Part:
    part = ada.Part("p")
    for name, xml in SECTIONS.items():
        part.add_section(_section(name, xml, part))
    part.add_material(ada.Material("S355"))
    return part


def _read(part: ada.Part, *segments: tuple[str, float]) -> list[ada.Beam]:
    """A beam along x of ``(section, length)`` segments."""
    x, segs = 0.0, ""
    for i, (section, length) in enumerate(segments, 1):
        segs += (
            f'<straight_segment index="{i}" section_ref="{section}" material_ref="S355"><geometry><wire><guide>'
            f'<position x="{x}" y="0" z="0" end="1"/><position x="{x + length}" y="0" z="0" end="2"/>'
            f"</guide></wire></geometry></straight_segment>"
        )
        x += length
    axes = '<vector x="1" y="0" z="0" dir="x"/><vector x="0" y="1" z="0" dir="y"/><vector x="0" y="0" z="1" dir="z"/>'
    xml = f'<straight_beam name="bm"><local_system>{axes}</local_system><segments>{segs}</segments></straight_beam>'
    return el_to_beam(ET.fromstring(xml), part)


def _size(sec: ada.Section) -> tuple[float, float]:
    assert sec.type == ada.Section.TYPES.TUBULAR
    return pytest.approx((sec.r, sec.wt))


def test_the_fillet_radius_of_an_i_section_is_read_and_written():
    xml = f'<i_section h="0.3" b="0.15" tw="0.0071" tf="0.0107" fillet_radius="0.015" {COMPUTED}/>'
    sec = _section("IPE", xml, ada.Part("p"))

    assert sec.r == 0.015
    assert get_section_props(sec).attrib["fillet_radius"] == "0.015"


def test_an_i_section_without_a_fillet_has_none():
    sec = _section("I", SECTIONS["I"], ada.Part("p"))

    assert sec.r is None
    assert float(get_section_props(sec).attrib["fillet_radius"]) == 0.0


# the wall: th_parameter 1 the thicker of the two, 0 the thinner, between them in proportion
@pytest.mark.parametrize(
    "before, cone, after, start, end",
    [
        ("BIG", "TRANSITION", "SMALL", (0.3, 0.03), (0.2, 0.03)),
        ("SMALL", "TRANSITION", "BIG", (0.2, 0.03), (0.3, 0.03)),
        ("BIG", "TRANSITION", "THICK", (0.3, 0.05), (0.2, 0.05)),
        ("BIG", "HALFWAY", "SMALL", (0.3, 0.025), (0.2, 0.025)),
        ("BIG", "THINNER", "SMALL", (0.3, 0.02), (0.2, 0.02)),
    ],
)
def test_a_cone_runs_from_the_pipe_before_it_to_the_pipe_after_it(before, cone, after, start, end):
    first, bm, last = _read(_part(), (before, 2.0), (cone, 1.0), (after, 2.0))

    assert type(bm) is ada.BeamTapered
    assert (start, end) == (_size(bm.section), _size(bm.taper))
    assert (first.section.name, last.section.name) == (before, after)


def test_cones_in_a_row_share_the_change_by_their_lengths():
    _, one, two, _ = _read(_part(), ("BIG", 1.0), ("TRANSITION", 1.0), ("TRANSITION", 3.0), ("SMALL", 1.0))

    assert ((0.3, 0.03), (0.275, 0.03)) == (_size(one.section), _size(one.taper))
    assert ((0.275, 0.03), (0.2, 0.03)) == (_size(two.section), _size(two.taper))
    assert one.taper is two.section


def test_a_cone_between_two_pipes_of_one_diameter_is_a_pipe():
    _, bm, _ = _read(_part(), ("SMALL", 1.0), ("TRANSITION", 1.0), ("THICK", 1.0))

    assert type(bm) is ada.Beam
    assert (0.2, 0.05) == _size(bm.section)


def test_a_pipe_with_cone_in_its_name_keeps_its_own_section():
    _, bm = _read(_part(), ("BIG", 1.0), ("CONE_YARD_PIPE", 1.0))

    assert bm.section.name == "CONE_YARD_PIPE"


@pytest.mark.parametrize("sections", [("TRANSITION", "BIG"), ("BIG", "TRANSITION"), ("BIG", "TRANSITION", "I")])
def test_a_cone_without_a_pipe_on_both_sides_is_named(sections, monkeypatch):
    from ada.cadit.gxml.read import read_beams

    said = []
    monkeypatch.setattr(read_beams.logger, "warning", said.append)
    segs = _read(_part(), *((s, 1.0) for s in sections))

    assert len(segs) == len(sections)
    assert any("cone" in line and "'bm'" in line for line in said)


@pytest.mark.parametrize("streaming", [False, True])
def test_a_cone_is_written_as_a_tapered_section_of_its_two_pipes(tmp_path, streaming):
    part = _part()
    for bm in _read(part, ("BIG", 2.0), ("TRANSITION", 1.0), ("SMALL", 2.0)):
        part.add_beam(bm)
    a = ada.Assembly("a") / part
    a.to_genie_xml(tmp_path / "cone.xml", streaming=streaming)
    root = ET.parse(tmp_path / "cone.xml").getroot()

    sections = {el.attrib["name"]: el[0] for el in root.iterfind(".//properties/sections/section")}
    refs = [seg.attrib["section_ref"] for seg in root.iterfind(".//straight_segment")]
    (tapered,) = [sections[ref] for ref in refs if sections[ref].tag == "tapered_section"]
    ends = [(float(p.attrib["od"]), float(p.attrib["th"])) for p in tapered.iter("pipe_section")]
    assert ends == [pytest.approx((0.6, 0.03)), pytest.approx((0.4, 0.03))]
    assert len(refs) == 3
    # no general section with made-up values stands in for the cone
    assert not list(root.iterfind(".//properties/sections/section/general_section"))
    cone = root.find(".//properties/sections/section[@name='HALFWAY']/cone_section")
    assert (cone.attrib["th_parameter"], cone.attrib["th_override"]) == ("0.5", "false")


def test_a_cone_has_a_hollow_solid():
    from ada.cad import active_backend

    _, bm, _ = _read(_part(), ("BIG", 1.0), ("TRANSITION", 1.5), ("SMALL", 1.0))
    solid = active_backend().build(bm.solid_geom())

    frustum = lambda r1, r2: math.pi * 1.5 / 3 * (r1 * r1 + r1 * r2 + r2 * r2)  # noqa: E731
    assert active_backend().volume(solid) == pytest.approx(frustum(0.3, 0.2) - frustum(0.27, 0.17), rel=1e-6)


def test_a_cone_has_an_open_shell():
    from ada.cad import active_backend

    _, bm, _ = _read(_part(), ("BIG", 1.0), ("TRANSITION", 1.5), ("SMALL", 1.0))
    shell = active_backend().build(bm.shell_geom())

    assert active_backend().area(shell) == pytest.approx(math.pi * (0.3 + 0.2) * math.hypot(1.5, 0.1), rel=1e-6)
