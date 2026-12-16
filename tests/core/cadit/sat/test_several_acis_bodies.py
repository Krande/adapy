"""A GeniE XML whose geometry is several ACIS bodies -- each with its own header, records numbered from -0 and
End-of-ACIS-data marker -- reads the plates of every body, each face named and shaped by its own body's records."""

import base64
import re

import numpy as np
import pytest

import ada
from ada.cadit.sat.write.writer import part_to_sat_writer

PLATES = {
    # name: (outline, thickness)
    "pl1": ([(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
    "pl2": ([(5, 0), (6, 0), (6, 2), (5, 2)], 0.02),
}


def _plate(name: str) -> ada.Plate:
    outline, t = PLATES[name]
    return ada.Plate(name, outline, t)


def _body_text(name: str, face_name: str) -> str:
    """One ACIS body holding one plate's face, named ``face_name``: written on its own, so its records are numbered
    from -0, as every other body's are. Ends with its marker and no line break, as GeniE writes it."""
    text = part_to_sat_writer(ada.Part(f"p_{name}") / _plate(name)).to_str()
    text = re.sub(r"@12 FACE\d{8}", f"@12 {face_name}", text)
    return text.rstrip()


def _two_body_xml(tmp_path) -> "pathlib.Path":  # noqa: F821
    """The GeniE XML of a model with both plates, with its geometry replaced by one ACIS body per plate."""
    xml = tmp_path / "two.xml"
    (ada.Assembly("a") / (ada.Part("p") / [_plate("pl1"), _plate("pl2")])).to_genie_xml(xml)
    text = xml.read_text()
    refs = re.findall(r'face_ref="(FACE\d+)"', text)
    assert refs == ["FACE00000001", "FACE00000002"]
    bodies = "".join(
        f'<sat_embedded encoding="base64">{base64.b64encode(_body_text(n, ref).encode()).decode()}</sat_embedded>'
        for n, ref in zip(PLATES, refs)
    )
    text, n = re.subn(r"<sat_embedded_sequence.*?</sat_embedded_sequence>", bodies, text, flags=re.S)
    assert n == 1
    xml.write_text(text)
    return xml


def test_the_two_bodies_number_their_records_alike():
    a, b = _body_text("pl1", "FACE00000001"), _body_text("pl2", "FACE00000002")
    ids = [re.findall(r"^-(\d+) (\S+)", t, flags=re.M) for t in (a, b)]
    assert ids[0] == ids[1]
    assert a.endswith("End-of-ACIS-data")


def test_a_genie_xml_of_two_acis_bodies_reads_the_plates_of_both(tmp_path):
    a = ada.from_genie_xml(_two_body_xml(tmp_path))
    plates = {p.name: p for p in a.get_all_physical_objects(by_type=ada.Plate)}
    assert sorted(plates) == ["pl1", "pl2"]
    for name, (outline, t) in PLATES.items():
        pl = plates[name]
        # each plate has its own body's face: its own outline, at its own place
        pts = np.array(pl.poly.points3d, dtype=float)
        np.testing.assert_allclose(pts.min(axis=0)[:2], np.min(outline, axis=0), atol=1e-9)
        np.testing.assert_allclose(pts.max(axis=0)[:2], np.max(outline, axis=0), atol=1e-9)
        assert pl.t == pytest.approx(t)


def test_the_sat_reader_keeps_one_store_per_body(tmp_path):
    from ada.cadit.sat.store import SatReaderFactory

    sat = tmp_path / "two.sat"
    sat.write_text(_body_text("pl1", "FACE00000001") + _body_text("pl2", "FACE00000002"))
    f = SatReaderFactory(sat)
    plates = {name: pts for name, pts, _ in f.iter_flat_plates()}
    assert len(f.sat_stores) == 2
    assert sorted(plates) == ["FACE00000001", "FACE00000002"]
    assert max(p[0] for p in plates["FACE00000002"]) == pytest.approx(6.0)
    assert max(p[0] for p in plates["FACE00000001"]) == pytest.approx(1.0)
    # names resolve in their own body
    assert f.get_named_face_normal("FACE00000002") is not None


def test_the_acis_parser_converts_every_body(tmp_path):
    from ada.cadit.sat.parser import AcisSatParser, AcisToAdaConverter

    sat = tmp_path / "two.sat"
    sat.write_text(_body_text("pl1", "FACE00000001") + _body_text("pl2", "FACE00000002"))
    parser = AcisSatParser(sat)
    parser.parse()
    assert len(parser.body_parsers) == 2
    faces = AcisToAdaConverter(parser).convert_all_faces()
    assert len(faces) == 2
    # each face is bounded by its own body's edges (body 2's records used to replace body 1's)
    xs = sorted(max(e.end[0] for e in face.bounds[0].bound.edge_list) for _, face in faces)
    assert xs == pytest.approx([1.0, 6.0])


def test_the_topology_store_of_several_bodies_says_it_holds_the_first(tmp_path, monkeypatch):
    from ada.cadit.sat.read import to_brep

    warned = []
    monkeypatch.setattr(to_brep.logger, "warning", lambda msg, *a: warned.append(msg % a if a else msg))
    store = to_brep.genie_xml_to_brep(_two_body_xml(tmp_path))
    assert len(store.faces) == 1
    assert any("holds 2 ACIS bodies" in w for w in warned)
