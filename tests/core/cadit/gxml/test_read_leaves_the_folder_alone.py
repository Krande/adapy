"""Reading a Genie XML writes nothing beside it, and takes the ACIS body the XML embeds, whatever lies beside it."""

from __future__ import annotations

import base64
import gc
import logging
import os
import pathlib
import shutil
import tempfile

import pytest

import ada
from ada.cadit.gxml import store as gxml_store
from ada.cadit.gxml.sat_helpers import write_xml_sat_text_to_file
from ada.cadit.gxml.store import GxmlStore
from ada.cadit.gxml.write.write_gnx import unpack_gnx_for_reader
from ada.cadit.sat import store as sat_store
from ada.cadit.sat.read.to_brep import genie_xml_to_brep


def _model(width: float = 4.0) -> ada.Assembly:
    part = ada.Part("P")
    part.add_beam(ada.Beam("bm1", (0, 0, 0), (width, 0, 0), "IPE300"))
    part.add_plate(ada.Plate("pl1", [(0, 0), (width, 0), (width, 3), (0, 3)], 0.02))
    return ada.Assembly("a") / part


def _width(model) -> float | None:
    """The extent along x of the model's one plate, None without one."""
    plates = [pl for part in model.get_all_subparts() for pl in part.plates]
    if not plates:
        return None
    (plate,) = plates
    xs = [float(p[0]) for p in plate.poly.points3d]
    return round(max(xs) - min(xs), 6)


def _snapshot(folder: pathlib.Path) -> dict:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}


def _set_age(sat: pathlib.Path, xml: pathlib.Path, age: str) -> None:
    """Make ``sat`` older or newer than ``xml``, by the time of the last change too: that one cannot be set, but
    whichever file is replaced last has the later one."""
    last, first = (xml, sat) if age == "older" else (sat, xml)
    os.utime(first, (1_000_000_000, 1_000_000_000))
    for _ in range(1000):
        copy = shutil.copy(last, last.with_name("copy.tmp"))
        os.replace(copy, last)
        if last.stat().st_ctime_ns > first.stat().st_ctime_ns:
            return
    raise AssertionError("the file times do not advance")


@pytest.fixture
def temp_folder(tmp_path_factory, monkeypatch) -> pathlib.Path:
    """Where temporary files go in the test, and nothing else does."""
    folder = tmp_path_factory.mktemp("temporary")
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def folder(tmp_path) -> pathlib.Path:
    folder = tmp_path / "source"
    folder.mkdir()
    return folder


@pytest.fixture
def xml(folder) -> pathlib.Path:
    path = folder / "m.xml"
    _model().to_genie_xml(path, embed_sat=True)
    return path


@pytest.fixture
def other_sat(tmp_path) -> bytes:
    """The body of a model whose plate has the same face name but is 9 m wide."""
    _model(width=9.0).to_genie_xml(tmp_path / "other.xml", embed_sat=True)
    write_xml_sat_text_to_file(tmp_path / "other.xml", tmp_path / "other_body.sat")
    return (tmp_path / "other_body.sat").read_bytes()


@pytest.fixture
def warnings():
    """The messages of the ada logger, which does not propagate to caplog."""
    messages: list[str] = []
    handler = logging.Handler(level=logging.WARNING)
    handler.emit = lambda record: messages.append(record.getMessage())
    logger = logging.getLogger("ada")
    logger.addHandler(handler)
    yield messages
    logger.removeHandler(handler)


def _without_body(xml: pathlib.Path) -> None:
    """Take the embedded body out of ``xml``; the faces and edges keep their references into it."""
    text = xml.read_text()
    start = text.index("<sat_embedded_sequence")
    end = text.index("</sat_embedded_sequence>") + len("</sat_embedded_sequence>")
    xml.write_text(text[:start] + text[end:])


def _read_xml(path):
    return ada.from_genie_xml(path)


def _read_xml_with_topology(path):
    return ada.from_genie_xml(path, build_topology_store=True)


def _read_store(path):
    return ada.Assembly("a") / GxmlStore(path).to_part()


READERS = [_read_xml, _read_xml_with_topology, _read_store]


@pytest.mark.parametrize("read", READERS)
@pytest.mark.parametrize("age", ["older", "newer"])
def test_a_sat_beside_the_xml_is_neither_changed_nor_read(folder, xml, other_sat, temp_folder, read, age):
    sat = xml.with_suffix(".sat")
    sat.write_bytes(other_sat)
    _set_age(sat, xml, age)
    before = _snapshot(folder)
    assert _width(read(xml)) == 4.0
    assert _snapshot(folder) == before
    gc.collect()
    assert list(temp_folder.iterdir()) == []


@pytest.mark.parametrize("read", READERS)
def test_no_file_is_made_beside_the_xml(folder, xml, read):
    before = _snapshot(folder)
    assert _width(read(xml)) == 4.0
    assert _snapshot(folder) == before


def test_a_workspace_is_read_without_touching_its_folder(folder, other_sat, temp_folder):
    gnx = folder / "m.gnx"
    _model().to_gnx(gnx)
    (folder / "m.sat").write_bytes(other_sat)
    (folder / "m.xml").write_text("not a model")
    before = _snapshot(folder)
    assert _width(ada.from_gnx(gnx)) == _width(ada.from_genie_xml(gnx)) == 4.0
    assert _snapshot(folder) == before
    assert list(temp_folder.iterdir()) == []


def test_a_folder_that_cannot_be_written_to(folder, xml):
    folder.chmod(0o555)
    try:
        try:
            (folder / "probe").touch()
        except OSError:
            pass
        else:
            pytest.skip("the system lets this user write to a read-only folder")
        assert _width(ada.from_genie_xml(xml)) == 4.0
    finally:
        folder.chmod(0o755)


@pytest.mark.parametrize("age", ["older", "newer"])
def test_the_pair_of_an_xml_without_a_body_and_its_sat(folder, xml, other_sat, warnings, temp_folder, age):
    """The XML names faces of a body it does not embed: the file beside it has them, whichever of the two is older."""
    _without_body(xml)
    sat = xml.with_suffix(".sat")
    sat.write_bytes(other_sat)
    _set_age(sat, xml, age)
    before = _snapshot(folder)
    assert _width(ada.from_genie_xml(xml)) == 9.0
    assert GxmlStore(xml).sat_file == sat
    assert _snapshot(folder) == before
    assert any("embeds no ACIS body" in m and str(sat) in m for m in warnings)
    assert list(temp_folder.iterdir()) == []


def test_an_unpacked_workspace_is_such_a_pair(folder, tmp_path):
    gnx = tmp_path / "m.gnx"
    _model().to_gnx(gnx)
    unpacked = unpack_gnx_for_reader(gnx, folder)
    before = _snapshot(folder)
    assert sorted(before) == ["m.sat", "m.xml"]
    assert _width(ada.from_genie_xml(unpacked)) == 4.0
    assert _snapshot(folder) == before


def test_an_xml_that_names_no_face_does_not_take_the_sat_beside_it(folder, other_sat, warnings):
    """Its plates are polygons: nothing in it belongs to the file, whose body would come along as the topology."""
    xml = folder / "polygons.xml"
    _model().to_genie_xml(xml, embed_sat=False)
    xml.with_suffix(".sat").write_bytes(other_sat)
    before = _snapshot(folder)
    model = ada.from_genie_xml(xml, build_topology_store=True)
    assert _width(model) == 4.0
    assert not model._topology_store.faces
    assert _snapshot(folder) == before
    assert not [m for m in warnings if ".sat" in m]


def test_a_sat_that_may_be_missed_is_named(xml, other_sat, warnings):
    """The XML embeds the surface of a load, which is read, but not the body of the model."""
    _without_body(xml)
    surface = f"<surface><sat_embedded>{base64.b64encode(other_sat).decode()}</sat_embedded></surface>"
    xml.write_text(xml.read_text().replace("</structure_domain>", surface + "</structure_domain>"))
    sat = xml.with_suffix(".sat")
    sat.write_bytes(b"not a body")
    store = GxmlStore(xml)
    assert store.sat_file.read_bytes() == other_sat
    assert any(f"{sat} is not read" in m for m in warnings)


def test_the_sat_file_given_is_the_one_read(xml, other_sat, tmp_path):
    given = tmp_path / "given.sat"
    given.write_bytes(other_sat)
    store = GxmlStore(xml, sat_file=given)
    assert store.sat_file == given
    assert _width(ada.Assembly("a") / store.to_part()) == 9.0
    store.close()
    assert given.read_bytes() == other_sat


def test_sat_file_is_there_as_long_as_the_store(xml, tmp_path, temp_folder):
    write_xml_sat_text_to_file(xml, tmp_path / "expected.sat")
    store = GxmlStore(xml)
    path = store.sat_file
    store.to_part()
    gc.collect()
    assert path.name == "m.sat" and path.read_bytes() == (tmp_path / "expected.sat").read_bytes()
    del store
    gc.collect()
    assert list(temp_folder.iterdir()) == []


def test_the_factory_reads_after_its_store_is_gone(xml, temp_folder):
    factory = GxmlStore(xml).sat_factory
    gc.collect()
    assert len(list(factory.iter_faces())) == 1
    assert len(genie_xml_to_brep(xml).faces) == 1
    del factory
    gc.collect()
    assert list(temp_folder.iterdir()) == []


def test_a_with_block_removes_the_temporary_file(xml, temp_folder):
    with GxmlStore(xml) as store:
        assert store.sat_file.is_file()
    assert list(temp_folder.iterdir()) == []


def _fail(*args, **kwargs):
    raise RuntimeError("made to fail")


@pytest.mark.parametrize(
    "where",
    [
        (gxml_store, "write_sat_text_of_root"),
        (gxml_store, "get_sections"),
        (sat_store.SatStore, "add"),
        (gxml_store, "get_loads"),
    ],
    ids=lambda where: where[1],
)
def test_a_read_that_fails_leaves_nothing_behind(folder, xml, temp_folder, monkeypatch, where):
    """Nor an open file while the error is held, which Windows would not delete."""
    opened = []
    real_open = sat_store.open_sat_text

    def watched(*args, **kwargs):
        opened.append(real_open(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(sat_store, "open_sat_text", watched)
    monkeypatch.setattr(*where, _fail)
    before = _snapshot(folder)
    with pytest.raises(RuntimeError, match="made to fail") as error:
        ada.from_genie_xml(xml)
    assert all(f.closed for f in opened), error
    assert _snapshot(folder) == before
    assert list(temp_folder.iterdir()) == []


def test_a_body_that_cannot_be_decoded_leaves_nothing_behind(folder, xml, temp_folder):
    _without_body(xml)
    xml.write_text(xml.read_text().replace("</structure_domain>", "<sat_embedded>x</sat_embedded></structure_domain>"))
    before = _snapshot(folder)
    with pytest.raises(ValueError):
        ada.from_genie_xml(xml)
    assert _snapshot(folder) == before
    assert list(temp_folder.iterdir()) == []
