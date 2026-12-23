"""Sections no reader looks at are skipped while a GeniE XML is parsed. A whole parse that empties them afterwards is
the reference: the same tree, or the same error."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

import ada
from ada.cadit.gxml import xml_parse
from ada.cadit.gxml.sat_helpers import write_xml_sat_text_to_file
from ada.cadit.gxml.store import (
    GUIDE_POINTS_PATH,
    MESH_MAP_PATH,
    UNUSED_SECTION_PATHS,
    GxmlStore,
)
from ada.cadit.gxml.xml_parse import read_genie_xml_root

ASCII = '<?xml version="1.0" encoding="ASCII"?>\n'
MESH_MAP = '<mesh_map>\n\t<nodes ref="b1">\n\t\t<node id="1"/> &amp; text\n\t</nodes>\n\t<nodes/>\n</mesh_map>'
POINTS = '<guide_points>\n <guide_point name="g"><point x="0"/></guide_point>\n</guide_points>'


def _doc(mesh_map=MESH_MAP, points=POINTS, extra="", head=ASCII, name="m", root="<protocol>"):
    return (
        f'{head}{root}<model name="{name}"><utilities><guide_geometry>{points}\n</guide_geometry></utilities>{extra}'
        f"<analysis_domain><analyses><analysis><activities><create_mesh><a/>{mesh_map}\n<b/></create_mesh>"
        "</activities></analysis><analysis><activities><create_mesh><mesh_map><n/></mesh_map></create_mesh>"
        "</activities></analysis></analyses></analysis_domain><after>x</after></model></protocol>"
    )


def _empty(root):
    for path in UNUSED_SECTION_PATHS:
        for section in root.findall(path):
            del section[:]
    return root


def _same_result(path, monkeypatch):
    """What reading with the sections skipped gives: a tree or an error, equal to that of the whole parse."""
    results = []
    for skip in ((), UNUSED_SECTION_PATHS):
        messages = []
        monkeypatch.setattr(xml_parse.logger, "warning", lambda msg, *args: messages.append(msg % args))
        try:
            outcome = ET.tostring(_empty(read_genie_xml_root(path, skip_sections=skip)))
        except ET.ParseError as e:
            outcome = (str(e), e.code, e.position)
        results.append((outcome, messages))
    assert results[1] == results[0]
    return results[1]


def _count_whole_parses(monkeypatch) -> list:
    parses = []
    whole = ET.parse
    monkeypatch.setattr(xml_parse.ET, "parse", lambda *a, **k: parses.append(1) or whole(*a, **k))
    return parses


@pytest.mark.parametrize("chunk", [1, 7, 64, 8 << 20])
def test_the_sections_are_not_built(tmp_path, monkeypatch, chunk):
    monkeypatch.setattr(xml_parse, "_CHUNK", chunk)
    path = tmp_path / "m.xml"
    path.write_text(_doc())
    parses = _count_whole_parses(monkeypatch)
    root = read_genie_xml_root(path, skip_sections=UNUSED_SECTION_PATHS)
    assert not parses
    assert [len(s) for p in (MESH_MAP_PATH, GUIDE_POINTS_PATH) for s in root.findall(p)] == [0, 0, 0]
    assert ET.tostring(root) == ET.tostring(_empty(read_genie_xml_root(path)))
    assert len(read_genie_xml_root(path).findall(MESH_MAP_PATH)[0]) == 2


SAME_TREE = {
    "no sections": _doc(mesh_map="", points=""),
    "empty": _doc(mesh_map="<mesh_map/>", points="<guide_points></guide_points>"),
    "text only": _doc(mesh_map="<mesh_map> text </mesh_map>"),
    "attributes": _doc(mesh_map='<mesh_map a="1"><n/></mesh_map>'),
    "space in the closing tag": _doc(mesh_map="<mesh_map><n/></mesh_map >"),
    "comment first": _doc(mesh_map="<mesh_map>a<!-- c -->b<n/></mesh_map>"),
    "closing tag in a comment": _doc(mesh_map="<mesh_map><n/><!-- </mesh_map> --><n/></mesh_map>"),
    "closing tag in character data": _doc(mesh_map="<mesh_map><n><![CDATA[</mesh_map>]]></n></mesh_map>"),
    "nested": _doc(mesh_map="<mesh_map><mesh_map><n/></mesh_map><n/></mesh_map>"),
    "in a comment": _doc(extra="<!-- <mesh_map><n/></mesh_map> -->"),
    "in character data": _doc(extra="<t><![CDATA[<mesh_map><n/></mesh_map>]]></t>"),
    "elsewhere": _doc(extra="<other><mesh_map><kept/></mesh_map></other>"),
    "default namespace": _doc(root='<protocol xmlns="urn:x">'),
    "prefix from outside": _doc(mesh_map="<mesh_map><p:n/></mesh_map>", root='<protocol xmlns:p="urn:x">'),
    "entity of the document": _doc(
        mesh_map="<mesh_map><n>&e;</n></mesh_map>", head=ASCII + '<!DOCTYPE protocol [<!ENTITY e "v">]>'
    ),
    "windows line ends": _doc().replace("\n", "\r\n"),
}


@pytest.mark.parametrize("case", SAME_TREE)
def test_the_tree_is_that_of_a_whole_parse(tmp_path, monkeypatch, case):
    path = tmp_path / "m.xml"
    path.write_bytes(SAME_TREE[case].encode("ascii"))
    outcome, messages = _same_result(path, monkeypatch)
    assert isinstance(outcome, bytes) and not messages


BROKEN = {
    "tag not closed": "<mesh_map><n></mesh_map>",
    "wrong closing tag": "<mesh_map><n></m></mesh_map>",
    "bare ampersand": "<mesh_map><n>a & b</n></mesh_map>",
    "unknown entity": "<mesh_map><n>&nope;</n></mesh_map>",
    "attribute twice": '<mesh_map><n a="1" a="2"/></mesh_map>',
    "unknown prefix": "<mesh_map><p:n/></mesh_map>",
    "character not allowed": "<mesh_map><n>\x01</n></mesh_map>",
    "reference to a character not allowed": "<mesh_map><n>&#0;</n></mesh_map>",
    "section not closed": "<mesh_map><n/>",
}


@pytest.mark.parametrize("case", BROKEN)
def test_an_error_in_a_section_is_an_error_of_the_file(tmp_path, monkeypatch, case):
    path = tmp_path / "m.xml"
    path.write_text(_doc(mesh_map=BROKEN[case]))
    outcome, _ = _same_result(path, monkeypatch)
    assert isinstance(outcome, tuple)


def test_an_error_after_a_section_is_reported_where_it_is(tmp_path, monkeypatch):
    path = tmp_path / "m.xml"
    path.write_text(_doc().replace("<after>", "<after>\n<x>"))
    outcome, _ = _same_result(path, monkeypatch)
    assert outcome[2][0] > MESH_MAP.count("\n")
    path.write_text(_doc()[:-40])
    assert isinstance(_same_result(path, monkeypatch)[0], tuple)


@pytest.mark.parametrize(
    "encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "iso-8859-1", "windows-1252", "iso-8859-15"]
)
def test_a_declared_encoding(tmp_path, monkeypatch, encoding):
    declared = {"utf-8-sig": "utf-8", "utf-16-le": "utf-16"}.get(encoding, encoding)
    text = _doc(name="\xc5", mesh_map="<mesh_map><n>\xd8</n></mesh_map>").replace('"ASCII"', f'"{declared}"')
    path = tmp_path / "m.xml"
    path.write_bytes((b"\xff\xfe" if encoding == "utf-16-le" else b"") + text.encode(encoding))
    outcome, messages = _same_result(path, monkeypatch)
    assert b"&#197;" in outcome and not messages


@pytest.mark.parametrize("where", ["name", "mesh_map", "both"])
@pytest.mark.parametrize("encoding", ["utf-8", "cp1252", "latin-1"])
def test_a_mis_declared_encoding(tmp_path, monkeypatch, where, encoding):
    """Recovered from, with the same message, also when the only odd byte is in a skipped section."""
    odd = "\x81" if encoding == "latin-1" else "\xd8"  # a byte cp1252 does not have
    kwargs = {}
    if where != "mesh_map":
        kwargs["name"] = odd
    if where != "name":
        kwargs["mesh_map"] = f"<mesh_map><n>{odd}</n></mesh_map>"
    path = tmp_path / "m.xml"
    path.write_bytes(_doc(**kwargs).encode(encoding))
    outcome, messages = _same_result(path, monkeypatch)
    assert isinstance(outcome, bytes)
    (message,) = messages
    assert f"decoding it as {encoding}" in message


def _plate_xml(tmp_path):
    part = ada.Part("P") / ada.Plate("pl1", [(0, 0), (4, 0), (4, 3), (0, 3)], 0.02)
    path = tmp_path / "plate.xml"
    (ada.Assembly("a") / part).to_genie_xml(path, embed_sat=True)
    return path


def test_an_xml_is_parsed_once(tmp_path, monkeypatch):
    """For the tree and for the ACIS body written beside it, which is the one a parse of its own gives."""
    path = _plate_xml(tmp_path)
    write_xml_sat_text_to_file(path, tmp_path / "expected.sat")
    parses = []
    skipping = xml_parse._parse_skipping
    monkeypatch.setattr(xml_parse, "_parse_skipping", lambda *a: parses.append(1) or skipping(*a))
    whole_parses = _count_whole_parses(monkeypatch)
    store = GxmlStore(path)
    assert (len(parses), len(whole_parses)) == (1, 0)
    assert store.sat_file.read_bytes() == (tmp_path / "expected.sat").read_bytes()
    assert len(list(store.to_part().plates)) == 1


@pytest.mark.parametrize("chunk", [5, 8 << 20])
def test_a_body_embedded_in_an_unused_section_is_read(tmp_path, monkeypatch, chunk):
    path = _plate_xml(tmp_path)
    text = path.read_text()
    body = text[text.index("<sat_embedded_sequence") : text.index("</geometry>", text.index("<sat_embedded_sequence"))]
    points = f"<utilities><guide_geometry><guide_points><p>{body}</p></guide_points></guide_geometry></utilities>"
    path.write_text(text.replace("</model>", points + "</model>"))
    write_xml_sat_text_to_file(path, tmp_path / "expected.sat")
    monkeypatch.setattr(xml_parse, "_CHUNK", chunk)
    store = GxmlStore(path)
    assert store.sat_file.read_bytes() == (tmp_path / "expected.sat").read_bytes()
    assert store.sat_file.read_text().count("End-of-ACIS-data") == 2
    assert [len(s) for s in store.xml_root.findall(GUIDE_POINTS_PATH)] == [0]
