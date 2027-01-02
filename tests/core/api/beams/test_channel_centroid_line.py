"""A channel has its centroid on its line, as every other section.

Its outline starts at the back of the web, and its centroid is beside that (22.0 mm for a UNP200x10). The line of a beam
that states no offset goes through the centroid, and with an offset the solid, the centre of gravity and the line
elements of the FE mesh are in one place. The place of the solid is taken from its volume by the CAD kernel, so that no
formula of the code is compared with itself."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

import ada
from ada.api.beams.justification import Justification, section_centroid_offset_local
from ada.config import Config
from ada.fem.formats.sesam.read import cards

ENV = "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE"

OFFSETS = {
    "none": {},
    "flush top": dict(justification=Justification.FLUSH_TOP),
    "flush bottom": dict(justification=Justification.FLUSH_BOTTOM),
    "zero": dict(e1=(0, 0, 0), e2=(0, 0, 0)),
    "constant": dict(e1=(0, 0.03, 0.05), e2=(0, 0.03, 0.05)),
    "varying": dict(e1=(0.01, 0.03, 0.05), e2=(0, 0, 0.1)),
}
AT = (1, 2, 3)
PLACEMENTS = {
    "global": lambda: ada.Placement(),
    "turned": lambda: ada.Placement(AT, xdir=(1, 1, 0), zdir=(0, 0, 1)),
    "upright": lambda: ada.Placement(AT, xdir=(0, 0, 1), zdir=(1, 0, 0)),
    "mirrored": lambda: ada.Placement(AT, xdir=(1, 0, 0), ydir=(0, -1, 0), zdir=(0, 0, 1)),
}
LINES = {"level": ((2, 0, 0), (0, 0, 1)), "inclined": ((1, 1, 1), (0, 0, 1)), "vertical": ((0, 0, 2), (0, 1, 0))}


def unequal() -> ada.Section:
    return ada.Section("C300", "UNP", h=0.3, w_top=0.08, w_btn=0.14, t_w=0.01, t_ftop=0.012, t_fbtn=0.02)


SECTIONS = {"UNP200x10": lambda: "UNP200x10", "unequal flanges": unequal}


@pytest.fixture(params=["centroid", "origin"])
def reference(request):
    before = os.environ.get(ENV)
    Config().update_config_globally("geom_beam_no_offset_reference", request.param)
    yield request.param
    if before is None:
        os.environ.pop(ENV, None)
        Config().reload_config()
    else:
        Config().update_config_globally("geom_beam_no_offset_reference", before)


def _in_world(bm: ada.Beam, point) -> np.ndarray:
    m = bm.world_matrix()
    return np.asarray(point, dtype=float) if m is None else (np.asarray(m) @ [*point, 1.0])[:3]


def solid_centroid(bm: ada.Beam, backend) -> np.ndarray:
    props = backend.mass_props([bm.solid_occ()])
    return _in_world(bm, np.asarray(props.centroids, dtype=float).reshape(-1, 3)[0])


def mesh_centroid(bm: ada.Beam) -> np.ndarray:
    """The middle of the axis of the one line element of ``bm``: its nodes plus their eccentricities."""
    (el,) = bm.parent.to_fem_obj(50.0 * bm.length, bm_repr="line").elements.lines
    ends = np.array([el.nodes[0].p, el.nodes[-1].p], dtype=float)
    if el.eccentricity is not None:
        ends += [end.ecc_vector for end in (el.eccentricity.end1, el.eccentricity.end2)]
    return ends.mean(axis=0)


def _beam(section="UNP200x10", line="level", placement="global", **offset) -> ada.Beam:
    p2, up = LINES[line]
    bm = ada.Beam("bm", (0, 0, 0), p2, section, up=up, **offset)
    ada.Assembly("a") / (ada.Part("p", placement=PLACEMENTS[placement]()) / bm)
    return bm


@pytest.mark.parametrize("line", LINES)
@pytest.mark.parametrize("placement", PLACEMENTS)
@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize("section", SECTIONS)
def test_solid_cog_and_mesh_are_in_one_place(section, offset, placement, line, pinned_backend):
    bm = _beam(SECTIONS[section](), line, placement, **OFFSETS[offset])
    solid = solid_centroid(bm, pinned_backend)
    np.testing.assert_allclose(bm.get_cog(), solid, atol=1e-6)
    np.testing.assert_allclose(mesh_centroid(bm), solid, atol=1e-6)


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize("section", SECTIONS)
def test_solid_cog_and_mesh_are_in_one_place_under_each_reference(section, offset, reference, pinned_backend):
    bm = _beam(SECTIONS[section](), **OFFSETS[offset])
    solid = solid_centroid(bm, pinned_backend)
    np.testing.assert_allclose(bm.get_cog(), solid, atol=1e-6)
    np.testing.assert_allclose(mesh_centroid(bm), solid, atol=1e-6)


# Centroid of the solid of a beam along +X with its web up, whose flanges point to +Y. The centroid of a UNP200x10 is
# 22.0101 mm from the back of its web and at mid-height.
BACK = 0.0220101
PLACES = {
    "none": (1.0, 0.0, 0.0),
    "flush top": (1.0, 0.0, -0.1),
    "flush bottom": (1.0, 0.0, 0.1),
    "zero": (1.0, BACK, 0.0),  # an eccentricity runs from the back of the web
    "constant": (1.0, BACK - 0.03, -0.05),
}


@pytest.mark.parametrize("offset", PLACES)
def test_where_a_channel_is(offset, pinned_backend):
    bm = _beam(**OFFSETS[offset])
    np.testing.assert_allclose(solid_centroid(bm, pinned_backend), PLACES[offset], atol=1e-7)


def test_the_back_of_the_web_is_on_the_line_under_origin(reference, pinned_backend):
    """It is for a beam without an offset only: flush does not depend on the setting."""
    y = BACK if reference == "origin" else 0.0
    np.testing.assert_allclose(solid_centroid(_beam(), pinned_backend), (1.0, y, 0.0), atol=1e-7)
    flush = _beam(**OFFSETS["flush top"])
    np.testing.assert_allclose(solid_centroid(flush, pinned_backend), (1.0, 0.0, -0.1), atol=1e-7)


@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_a_model_in_millimetres_is_the_same(offset, pinned_backend):
    given = {k: tuple(1000 * x for x in v) if k in ("e1", "e2") else v for k, v in OFFSETS[offset].items()}
    bm = ada.Beam("bm", (0, 0, 0), (2000, 0, 0), "UNP200x10", up=(0, 0, 1), units="mm", **given)
    ada.Assembly("a", units="mm") / (ada.Part("p", units="mm") / bm)
    want = 1000 * np.array(PLACES[offset])
    np.testing.assert_allclose(solid_centroid(bm, pinned_backend), want, atol=1e-4)
    np.testing.assert_allclose(bm.get_cog(), want, atol=1e-4)
    np.testing.assert_allclose(mesh_centroid(bm), want, atol=1e-4)


@pytest.mark.parametrize("offset", OFFSETS)
def test_a_tapered_channel_has_its_centroids_on_the_line(offset, pinned_backend):
    """Cut in two halves its solid has a centroid in each, which the line of the two ends goes through."""
    bm = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "UNP200x10", "UNP300x10", up=(0, 0, 1), **OFFSETS[offset])
    ada.Assembly("a") / (ada.Part("p") / bm)
    mesh = mesh_centroid(bm)
    np.testing.assert_allclose(bm.get_cog(), mesh, atol=1e-9)
    o1, o2 = (np.asarray(v, dtype=float) for v in bm.offset_helper.curve_offset_global())
    solid = solid_centroid(bm, pinned_backend)
    along = (solid[0] - o1[0]) / (2.0 + o2[0] - o1[0])
    on_line = (1 - along) * o1 + along * (np.array((2.0, 0, 0)) + o2)
    np.testing.assert_allclose(solid, on_line, atol=2e-4)


@pytest.mark.parametrize("name", ["IPE300", "HP220x10", "L200x100x10", "TG300x200x10x20", "SHS200x10"])
@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_other_sections_stay_where_they_were(name, offset):
    """Their frame is at the line less the shift of their centroid along up, and not moved sideways."""
    from ada.api.beams.geom_beams import straight_beam_frame

    bm = _beam(name, **OFFSETS[offset])
    top = bm.section.h / 2 if bm.section.type not in (bm.section.TYPES.ANGULAR,) else 0.0
    want = {
        "none": (0.0, -float(section_centroid_offset_local(bm.section)[2])),
        "flush top": (0.0, -top),
        "constant": (-0.03, -0.05),
    }[offset]
    np.testing.assert_allclose(straight_beam_frame(bm).origin[1:], want, atol=1e-9)


# --- files -------------------------------------------------------------------------------------------------------------


def _extents(offset: str) -> list[tuple[float, float]]:
    y, z = PLACES[offset][1:]
    return [(0.0, 2.0), (y - BACK, y - BACK + 0.075), (z - 0.1, z + 0.1)]


@pytest.mark.parametrize("offset", PLACES)
def test_step_and_glb_have_the_body_where_the_solid_is(offset, tmp_path, pinned_backend):
    trimesh = pytest.importorskip("trimesh")
    bm = _beam(**OFFSETS[offset])
    a = bm.parent.parent
    a.to_gltf(tmp_path / "m.glb")
    low, high = trimesh.load(tmp_path / "m.glb", force="mesh").bounds
    np.testing.assert_allclose(np.transpose([low, high]), _extents(offset), atol=1e-4)

    a.to_stp(tmp_path / "m.stp")
    (shape,) = ada.from_step(tmp_path / "m.stp").get_all_physical_objects()
    box = np.ravel(pinned_backend.bbox(shape.solid_occ()))
    np.testing.assert_allclose(np.transpose([box[:3], box[3:]]), _extents(offset), atol=1e-4)


@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_genie_xml_states_the_place_of_the_centroid(offset, tmp_path, pinned_backend):
    """An offset in numbers runs to the centroid there. It was 22 mm off for a channel."""
    bm = _beam(**OFFSETS[offset])
    bm.parent.parent.to_genie_xml(tmp_path / "m.xml")
    stated = [n.attrib for n in ET.parse(tmp_path / "m.xml").iter("constant_offset")]
    numbers = [[float(n[k]) for k in "xyz"] for n in stated]
    np.testing.assert_allclose(numbers, [(0.0, *PLACES[offset][1:])] if offset == "constant" else [], atol=1e-7)

    (again,) = ada.from_genie_xml(tmp_path / "m.xml").get_all_physical_objects(by_type=ada.Beam)
    np.testing.assert_allclose(solid_centroid(again, pinned_backend), PLACES[offset], atol=1e-6)
    np.testing.assert_allclose(again.get_cog(), PLACES[offset], atol=1e-6)


def _deck(bm: ada.Beam, fem_format: str, folder) -> ada.Part:
    part = bm.parent
    part.fem = part.to_fem_obj(5.0, "line")
    part.parent.to_fem("m", fem_format=fem_format, scratch_dir=folder, overwrite=True, write_input_files_only=True)
    return part


@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_the_sesam_deck_has_the_place_of_the_centroid(offset, tmp_path):
    _deck(_beam(**OFFSETS[offset]), "sesam", tmp_path)
    text = (tmp_path / "m" / "mT1.FEM").read_text()
    vectors = [[float(m.groupdict()[k]) for k in ("ex", "ey", "ez")] for m in cards.re_geccen.finditer(text)]
    want = [] if offset == "none" else [(0.0, *PLACES[offset][1:])]
    np.testing.assert_allclose(vectors, want, atol=1e-6)


@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_a_sesam_deck_read_back_has_the_body_in_its_place(offset, tmp_path, pinned_backend):
    _deck(_beam(**OFFSETS[offset]), "sesam", tmp_path)
    back = ada.from_fem(tmp_path / "m" / "mT1.FEM", create_concept_objects=True)
    (again,) = back.get_all_physical_objects(by_type=ada.Beam)
    np.testing.assert_allclose(solid_centroid(again, pinned_backend), PLACES[offset], atol=1e-6)
    np.testing.assert_allclose(again.get_cog(), PLACES[offset], atol=1e-6)


@pytest.mark.parametrize("offset", ["none", "flush top", "constant"])
def test_the_code_aster_mesh_runs_through_the_centroid(offset, tmp_path):
    _deck(_beam(**OFFSETS[offset]), "code_aster", tmp_path)
    with h5py.File(tmp_path / "m" / "m.med", "r") as f:
        step = next(iter(f["ENS_MAA"]["m"].values()))
        nodes = np.asarray(step["NOE"]["COO"]).reshape(3, -1).T
        lines = np.asarray(step["MAI"]["SE2"]["NOD"]).reshape(2, -1).T
    ends = sorted(nodes[np.unique(lines) - 1].tolist())
    y, z = PLACES[offset][1:]
    np.testing.assert_allclose(ends, [(0.0, y, z), (2.0, y, z)], atol=1e-6)


def _off_the_node(text: str) -> float:
    """How far the centroid of the one ``SECTION=ARBITRARY`` of a deck, three thin walls, is from the node"""
    rows = text.split("section=ARBITRARY\n")[1].splitlines()[:3]
    first, *rest = [[float(v) for v in row.split(",")] for row in rows]
    points = np.array([first[1:3], first[3:5], *(r[:2] for r in rest)])
    thick = np.array([first[5], *(r[2] for r in rest)])
    areas = np.linalg.norm(np.diff(points, axis=0), axis=1) * thick
    middles = (points[1:] + points[:-1]) / 2
    return float(np.linalg.norm(areas @ middles / areas.sum()))


ROUNDED = dict(h=0.2, w_top=0.075, w_btn=0.075, t_w=0.0085, t_ftop=0.0115, t_fbtn=0.0115, r=0.0115)


@pytest.mark.parametrize("section", [*SECTIONS, "with fillets"])
def test_the_abaqus_deck_has_the_node_on_the_centroid_of_what_it_says(section, tmp_path):
    """The origin of the coordinates of an arbitrary section is the node. Its walls have no root fillets. Placed about the
    centroid of the outline that has them, a UNP200 was 0.19 mm off, and its own deck was reported when it was read."""
    from ada.fem.formats import conversion_report

    made = SECTIONS.get(section, lambda: ada.Section("rounded", "UNP", **ROUNDED))()
    _deck(_beam(made), "abaqus", tmp_path)
    (deck,) = (tmp_path / "m").rglob("*.inp")
    assert _off_the_node(deck.read_text()) < 1e-9
    with conversion_report.collect() as report:
        ada.from_fem(deck)
    assert not [f for f in report.findings if f.keyword == "Beam Section"]


@pytest.mark.parametrize("section", SECTIONS)
def test_an_abaqus_deck_reads_back_to_the_same_section(section, tmp_path):
    bm = _beam(SECTIONS[section]())
    _deck(bm, "abaqus", tmp_path)
    (deck,) = (tmp_path / "m").rglob("*.inp")
    (part,) = [p for p in ada.from_fem(deck).get_all_subparts() if len(p.fem.elements)]
    (fem_sec,) = part.fem.sections.lines
    for key in ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn"):
        assert getattr(fem_sec.section, key) == pytest.approx(getattr(bm.section, key), abs=1e-9), key


def _deck_with_the_node_on_the_web(folder):
    """As older decks have a UNP200x10: on the centreline of its web. The centroid of the three walls is beside that, by
    2 * 70.75 * 11.5 * 35.375 / (2 * 70.75 * 11.5 + 188.5 * 8.5) = 17.8244 mm."""
    _deck(_beam(), "abaqus", folder)
    (deck,) = (folder / "m").rglob("*.inp")
    head, tail = deck.read_text().split("section=ARBITRARY\n")
    old = "3, 0.07075, -0.09425, 0.0, -0.09425, 0.0115\n 0.0, 0.09425, 0.0085\n 0.07075, 0.09425, 0.0115\n"
    deck.write_text(head + "section=ARBITRARY\n" + old + "\n".join(tail.splitlines()[3:]) + "\n")
    return deck


def test_an_abaqus_deck_with_the_node_on_the_web_says_how_far_off_it_is(tmp_path):
    from ada.fem.formats import conversion_report

    deck = _deck_with_the_node_on_the_web(tmp_path)
    with conversion_report.collect() as report:
        ada.from_fem(deck)
    (finding,) = [f for f in report.findings if f.keyword == "Beam Section"]
    assert finding.kind == "approximated"
    assert "0.0178244" in finding.reason


def test_an_abaqus_deck_with_the_node_on_the_web_is_written_again_about_the_centroid(tmp_path):
    """It is read as a channel about its centroid. The lines of the deck are not repeated: they have the node elsewhere."""
    deck = _deck_with_the_node_on_the_web(tmp_path)
    assert _off_the_node(deck.read_text()) == pytest.approx(0.0178244, abs=1e-7)
    model = ada.from_fem(deck)
    model.to_fem("again", "abaqus", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    (again,) = [p for p in (tmp_path / "again").rglob("*.inp") if "section=ARBITRARY" in p.read_text()]
    assert _off_the_node(again.read_text()) < 1e-9


@pytest.mark.parametrize("offset", ["flush top", "constant"])
@pytest.mark.parametrize("method", ["procedural", "occ"])
def test_the_solid_beams_of_a_result_are_where_the_model_has_them(method, offset):
    from ada.fem.results.artefacts.stream_adapter import FEAResultStreamAdapter

    bm = _beam(**OFFSETS[offset])
    fem = bm.parent.to_fem_obj(5.0, bm_repr="line")
    (el,) = fem.elements.lines
    ecc = {el.id: (el.eccentricity.end1.ecc_vector, el.eccentricity.end2.ecc_vector)}
    mesh = SimpleNamespace(get_line_elems=lambda: [el], eccentricities=ecc, sections=[el.fem_sec], elem_data=True)
    adapter = FEAResultStreamAdapter.__new__(FEAResultStreamAdapter)
    adapter._result = SimpleNamespace(mesh=mesh, name="r")
    adapter._nmap = {n.id: i for i, n in enumerate(fem.nodes)}
    adapter._shown_elem = lambda label: label
    points = np.asarray(adapter.try_solid_beams(method=method).points).reshape(-1, 3)
    np.testing.assert_allclose(np.transpose([points.min(axis=0), points.max(axis=0)]), _extents(offset), atol=1e-4)


@pytest.mark.parametrize("ends", [(1, 1), (1, 0), (0, 1)], ids=["both ends", "the first end", "the last end"])
@pytest.mark.parametrize("method", ["procedural", "occ"])
@pytest.mark.parametrize("name", ["UNP200x10", "TG300x200x10x20", "L200x100x10", "HP220x10", "IPE300"])
def test_a_solid_beam_of_a_result_has_its_centroid_on_the_ends_of_the_element(name, method, ends, reference):
    """An end that states no offset has its centroid on its node. The body of a straight beam has its centroid in the
    middle between those of its ends. A UNP200 was 11 mm off it sideways with an offset at one end. A T, an angle and a
    bulb flat were 78, 129 and 135 mm off with one at both, where a beam without an offset has its centroid on the line.
    """
    from ada.fem.results.artefacts.stream_adapter import FEAResultStreamAdapter
    from ada.fem.results.beam_placement import _volume_centroid

    ecc = np.array([0.0, 0.03, 0.1])
    bm = _beam(name)
    fem = bm.parent.to_fem_obj(5.0, bm_repr="line")
    (el,) = fem.elements.lines
    eccentricities = {el.id: tuple(ecc if on else None for on in ends)}
    mesh = SimpleNamespace(
        get_line_elems=lambda: [el], eccentricities=eccentricities, sections=[el.fem_sec], elem_data=True
    )
    adapter = FEAResultStreamAdapter.__new__(FEAResultStreamAdapter)
    adapter._result = SimpleNamespace(mesh=mesh, name="r")
    adapter._nmap = {n.id: i for i, n in enumerate(fem.nodes)}
    adapter._shown_elem = lambda label: label
    solid = adapter.try_solid_beams(method=method)
    points, triangles = np.asarray(solid.points).reshape(-1, 3), np.asarray(solid.triangles).reshape(-1, 3)
    np.testing.assert_allclose(_volume_centroid(points, triangles), [1.0, 0, 0] + sum(ends) / 2 * ecc, atol=1e-5)
