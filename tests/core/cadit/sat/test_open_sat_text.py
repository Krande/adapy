"""A SAT text is written and read the same whatever the system's character set and line end are."""

from __future__ import annotations

import base64

import pytest

import ada
from ada.cadit.gxml.sat_helpers import write_xml_sat_text_to_file
from ada.cadit.gxml.store import GxmlStore
from ada.cadit.sat.bodies import open_sat_text
from ada.cadit.sat.store import SatReaderFactory

#: Not in cp1252, the character set of a western Windows.
OUTSIDE = "\u0416\ufffd"


@pytest.fixture
def sat_bytes(tmp_path) -> bytes:
    """The body of one plate, with a character outside cp1252 in its header."""
    xml = tmp_path / "plate.xml"
    part = ada.Part("P") / ada.Plate("pl1", [(0, 0), (4, 0), (4, 3), (0, 3)], 0.02)
    (ada.Assembly("a") / part).to_genie_xml(xml, embed_sat=True)
    write_xml_sat_text_to_file(xml, tmp_path / "made.sat")
    lines = (tmp_path / "made.sat").read_bytes().decode("utf-8").split("\n")
    lines[1] += " " + OUTSIDE
    return "\n".join(lines).encode("utf-8")


def _faces(path):
    return [(name, [tuple(p) for p in points]) for name, points, _ in SatReaderFactory(path).iter_flat_plates()]


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n", b"\r"])
def test_a_body_embedded_as_plain_text_is_written_with_line_feeds(tmp_path, sat_bytes, line_end):
    """Embedded without a zip around it, a body keeps the line ends it was saved with. Two of them in one file: that is
    where a line end read as two had the end marker of the first taken for a record."""
    data = base64.b64encode(sat_bytes.replace(b"\n", line_end)).decode()
    xml = tmp_path / "two.xml"
    surface = f"<surface><sat_embedded>{data}</sat_embedded></surface>"
    xml.write_text(f'<protocol><model name="m"><structure_domain>{surface * 2}</structure_domain></model></protocol>')
    store = GxmlStore(xml)
    written = store.sat_file.read_bytes()
    assert b"\r" not in written
    assert written == sat_bytes.rstrip(b"\n") + b"\n" + sat_bytes
    assert len(list(store.sat_factory.iter_faces())) == 2
    assert all(OUTSIDE in header for header in store.sat_factory.headers)


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("encoding", ["utf-8", "cp1252", "latin-1"])
def test_a_file_from_elsewhere_is_read(tmp_path, sat_bytes, encoding, line_end):
    """In UTF-8 or in Windows' own character set, with any line end; \\x81 is a byte cp1252 does not have."""
    mark = {"utf-8": OUTSIDE, "cp1252": "\u20ac\xd8", "latin-1": "\x81\xd8"}[encoding]
    data = sat_bytes.decode("utf-8").replace(OUTSIDE, mark).encode(encoding).replace(b"\n", line_end)
    path = tmp_path / "given.sat"
    path.write_bytes(data)
    (tmp_path / "plain.sat").write_bytes(sat_bytes)
    assert _faces(path) == _faces(tmp_path / "plain.sat") != []
    factory = SatReaderFactory(path)
    factory.load_sat_data_from_file()
    assert mark in factory.header


def test_only_reading_and_writing(tmp_path):
    with pytest.raises(ValueError, match="mode"):
        open_sat_text(tmp_path / "a.sat", "a")
