"""``from_gnx`` reads the two members of a workspace as they are, without embedding the ACIS body in the XML first.

``genie_xml_from_gnx`` followed by the XML reader is the reference throughout: whatever a workspace holds -- a text
body, a binary one, an empty one, none, or an XML with a body of its own -- both ways must give the reader the same
SAT text and the same model.
"""

from __future__ import annotations

import base64
import logging
import xml.etree.ElementTree as ET
import zipfile

import pytest

import ada
from ada.cadit.gxml import xml_parse
from ada.cadit.gxml.sat_helpers import get_sat_text_from_xml
from ada.cadit.gxml.store import GxmlStore
from ada.cadit.gxml.write import write_gnx
from ada.cadit.gxml.write.write_gnx import genie_xml_from_gnx, unpack_gnx_for_reader
from ada.cadit.sat.exceptions import ACISBinaryBodyError
from ada.cadit.sat.sab import GNX_BINARY_BODY, GNX_TEXT_BODY
from ada.fem.formats import conversion_report

from .gnx_fingerprint import model_fingerprint


def _model(plates: bool = True, faces_at: float = 0.0) -> ada.Assembly:
    p = ada.Part("P")
    p.add_beam(ada.Beam("bm1", (0, 0, 0), (4, 0, 0), "IPE300"))
    p.add_beam(ada.Beam("bm2", (4, 0, 0), (4, 0, 3), "HP200x10"))
    p.add_mass(ada.MassPoint("m1", (4, 0, 3), 1000.0))
    if plates:
        x, y = faces_at, faces_at + 4
        p.add_plate(ada.Plate("pl1", [(x, 0), (y, 0), (y, 3), (x, 3)], 0.02))
        p.add_plate(ada.Plate("pl2", [(y, 0), (y + 4, 0), (y + 4, 3), (y, 3)], 0.01))
    return ada.Assembly("a") / p


def _change(path, out, **members):
    """``path`` again as ``out``, with members replaced (or, for None, left out)."""
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        held = {n: src.read(n) for n in src.namelist()} | members
        for name, data in held.items():
            if data is not None:
                dst.writestr(name, data)
    return out


def _with_surfaces(xml: bytes, sat: bytes, tag: bytes = b"sat_embedded", inner: bytes | None = None) -> bytes:
    """``xml`` with the body ``sat`` embedded twice outside ``<geometry>``."""
    data = b"<![CDATA[" + base64.b64encode(sat.rstrip()) + b"]]>"
    if inner is not None:
        data = b"<%b>%b</%b>" % (inner, data, inner)
    surface = b'<surface><%b encoding="base64">%b</%b></surface>' % (tag, data, tag)
    return xml.replace(b"</structure_domain>", b"<extra>" + surface * 2 + b"</extra></structure_domain>")


def _store(unpacked) -> GxmlStore:
    """The reader's store of an unpacked workspace, as ``from_gnx`` makes it."""
    sat = unpacked.with_suffix(".sat")
    return GxmlStore(unpacked, sat_file=sat if sat.exists() else None)


def _sat_bytes(unpacked) -> bytes:
    store = _store(unpacked)  # its file may go with it
    return store.sat_file.read_bytes()


def _member(path, name) -> bytes:
    with zipfile.ZipFile(path) as z:
        return z.read(name)


@pytest.fixture
def workspaces(tmp_path):
    """One workspace of each kind, by name."""
    text = _model().to_gnx(tmp_path / "text.gnx")
    beams = _model(plates=False).to_gnx(tmp_path / "beams.gnx")
    own_body_xml = genie_xml_from_gnx(text, tmp_path / "own.xml").read_bytes()
    xml = _member(text, "modelData.xml")
    other = _member(_model(faces_at=20.0).to_gnx(tmp_path / "other.gnx"), GNX_TEXT_BODY)
    return {
        "text": text,
        "binary": _model().to_gnx(tmp_path / "binary.gnx", binary_acis=True),
        "empty body": beams,
        "no body": _change(beams, tmp_path / "none.gnx", **{GNX_TEXT_BODY: None}),
        "own body, empty member": _change(beams, tmp_path / "own1.gnx", **{"modelData.xml": own_body_xml}),
        "own body and member": _change(text, tmp_path / "own2.gnx", **{"modelData.xml": own_body_xml}),
        # surfaces of their own outside <geometry>, as a surface load has, are read before the model's body
        "surfaces in the xml": _change(
            text, tmp_path / "surfaces.gnx", **{"modelData.xml": _with_surfaces(xml, other)}
        ),
        "surfaces, empty member": _change(
            beams, tmp_path / "surfaces2.gnx", **{"modelData.xml": _with_surfaces(xml, other)}
        ),
        "a sequence outside geometry": _change(
            text,
            tmp_path / "sequence.gnx",
            **{"modelData.xml": _with_surfaces(xml, other, b"sat_embedded_sequence", b"cdata_segment")},
        ),
        # the element's name without the element: the member still counts
        "tag in a comment": _change(
            text,
            tmp_path / "comment.gnx",
            **{"modelData.xml": xml.replace(b"<model ", b"<!-- <sat_embedded> --><model ")},
        ),
        "utf-16 xml": _change(
            text,
            tmp_path / "utf16.gnx",
            **{"modelData.xml": xml.decode("ascii").replace('"ASCII"', '"UTF-16"').encode("utf-16")},
        ),
        "not utf-8 in the body": _change(
            text, tmp_path / "bytes.gnx", **{GNX_TEXT_BODY: _member(text, GNX_TEXT_BODY).replace(b"SESAM", b"SES\xc5M")}
        ),
    }


#: kind -> plates read, so that no comparison passes on two empty reads. Not said for an XML with a body of its own:
#: which of the two bodies counts is ``genie_xml_from_gnx``'s to decide, and here only that both ways agree.
KINDS = {
    "text": 2,
    "binary": 2,
    "empty body": 0,
    "no body": 0,
    "own body, empty member": None,
    "own body and member": None,
    "surfaces in the xml": 2,
    "surfaces, empty member": 2,  # their faces have the plates' names
    "a sequence outside geometry": 2,
    "tag in a comment": 2,
    "utf-16 xml": 2,
    "not utf-8 in the body": 2,
}


@pytest.mark.parametrize("kind", KINDS)
def test_the_reader_gets_what_the_embedded_xml_gives_it(workspaces, tmp_path, kind):
    gnx = workspaces[kind]
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    embedded = genie_xml_from_gnx(gnx, tmp_path / "old" / f"{gnx.stem}.xml")
    unpacked = unpack_gnx_for_reader(gnx, tmp_path / "new")
    assert unpacked == tmp_path / "new" / embedded.name

    store = _store(unpacked)
    written = store.sat_file.read_bytes()
    assert b"\r" not in written
    assert written.decode("utf-8") == get_sat_text_from_xml(embedded)

    with conversion_report.collect() as old_report:
        old = ada.from_genie_xml(embedded, build_topology_store=True)
    with conversion_report.collect() as new_report:
        new = ada.from_gnx(gnx, build_topology_store=True)
    if KINDS[kind] is not None:
        assert sum(len(p.plates) for p in new.get_all_subparts()) == KINDS[kind]
    assert model_fingerprint(new) == model_fingerprint(old)
    assert new_report.findings == old_report.findings


def test_the_body_is_not_embedded_on_the_way(workspaces, tmp_path, monkeypatch):
    """The XML is parsed once, by the reader: no round trip through a self-contained XML."""

    def refuse(*args, **kwargs):
        raise AssertionError("the workspace went through a self-contained XML")

    monkeypatch.setattr(write_gnx, "genie_xml_from_gnx", refuse)
    monkeypatch.setattr("ada.cadit.gxml.store.write_sat_text_of_root", refuse)
    for kind in (
        "text",
        "binary",
        "empty body",
        "no body",
        "surfaces in the xml",
        "surfaces, empty member",
        "utf-16 xml",
    ):
        ada.from_gnx(workspaces[kind])


@pytest.mark.parametrize("size", [1, 7, 64])
def test_the_pieces_a_member_is_copied_in_do_not_show(workspaces, tmp_path, monkeypatch, size):
    """A line end, a character or the tag that names an embedded body may fall across two pieces."""
    whole = {}
    for kind in ("text", "own body and member", "surfaces in the xml", "not utf-8 in the body"):
        xml = unpack_gnx_for_reader(workspaces[kind], tmp_path)
        whole[kind] = _sat_bytes(xml)
    monkeypatch.setattr(write_gnx, "_COPY_CHARS", size)
    for kind, expected in whole.items():
        (tmp_path / kind).mkdir()
        assert _sat_bytes(unpack_gnx_for_reader(workspaces[kind], tmp_path / kind)) == expected


def test_what_was_refused_still_is(workspaces, tmp_path):
    both = _change(
        workspaces["text"], tmp_path / "both.gnx", **{GNX_BINARY_BODY: _member(workspaces["binary"], GNX_BINARY_BODY)}
    )
    with pytest.raises(ACISBinaryBodyError, match="both"):
        ada.from_gnx(both)
    with pytest.raises(ValueError, match="no modelData.xml member"):
        ada.from_gnx(_change(both, tmp_path / "no_xml.gnx", **{"modelData.xml": None}))


def test_a_mis_declared_encoding_is_reported_for_the_workspace(workspaces, tmp_path):
    """Not for the temporary file it is unpacked to, which is gone when the message is read."""
    xml = _member(workspaces["text"], "modelData.xml").replace(b'name="text"', b'name="caf\xe9"', 1)
    assert b"\xe9" in xml and b'encoding="ASCII"' in xml
    gnx = _change(workspaces["text"], tmp_path / "latin.gnx", **{"modelData.xml": xml})
    messages: list[str] = []
    handler = logging.Handler(level=logging.WARNING)
    handler.emit = lambda record: messages.append(record.getMessage())
    logger = logging.getLogger("ada")  # does not propagate: caplog cannot see it
    logger.addHandler(handler)
    try:
        a = ada.from_gnx(gnx)
    finally:
        logger.removeHandler(handler)
    assert a.name == "caf\xe9"
    (message,) = [m for m in messages if "declared encoding" in m]
    assert message.startswith("latin.gnx::modelData.xml does not parse")


def test_no_file_is_open_when_the_parse_fails(workspaces, tmp_path, monkeypatch):
    """Windows does not delete an open file: cleaning up the temporary directory would fail in place of the parse."""
    xml = _member(workspaces["text"], "modelData.xml").replace(b"<model ", b"<model <", 1)
    monkeypatch.setattr(xml_parse, "_CHUNK", 64)  # so that there is more to read when the error is found
    gnx = _change(workspaces["text"], tmp_path / "broken.gnx", **{"modelData.xml": xml})
    opened = []
    real_open = open

    def watched(*args, **kwargs):
        opened.append(real_open(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr("builtins.open", watched)
    with pytest.raises(ET.ParseError) as error:
        ada.from_gnx(gnx)
    assert opened and all(f.closed for f in opened), error


@pytest.mark.parametrize("ends_with_line_feed", [False, True])
@pytest.mark.parametrize("size", [1, 64, 1 << 20])
def test_a_body_without_faces_is_cut_off_at_the_right_byte(
    workspaces, tmp_path, monkeypatch, size, ends_with_line_feed
):
    """It is written before it is known to have no faces, and then the file is cut back to where it began: a place in
    bytes, after text with characters of several bytes and with line ends that were two."""
    monkeypatch.setattr(write_gnx, "_COPY_CHARS", size)
    wide = "\u0416\u20ac\ufffd".encode()
    surface = _member(workspaces["text"], GNX_TEXT_BODY).rstrip().replace(b"SESAM", wide * 50)
    surface += b"\r\n" if ends_with_line_feed else b""
    empty = _member(workspaces["empty body"], GNX_TEXT_BODY).replace(b"SESAM", wide * 500)
    assert b"\r\n" in surface and b"\r\n" in empty
    data = base64.b64encode(surface)
    xml = _member(workspaces["empty body"], "modelData.xml").replace(
        b"</structure_domain>", b"<surface><sat_embedded>" + data + b"</sat_embedded></surface></structure_domain>"
    )
    gnx = _change(workspaces["empty body"], tmp_path / "cut.gnx", **{"modelData.xml": xml, GNX_TEXT_BODY: empty})
    (tmp_path / "out").mkdir()
    sat = unpack_gnx_for_reader(gnx, tmp_path / "out").with_suffix(".sat")
    assert sat.read_bytes() == surface.replace(b"\r\n", b"\n")
