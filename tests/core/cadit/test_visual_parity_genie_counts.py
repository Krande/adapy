"""The count check of a Genie model's produced files counts the same beams and plates in each format."""

import xml.etree.ElementTree as ET

import pytest

import ada
from ada.cadit.gxml.write.write_gnx import gnx_from_genie_xml
from ada.cadit.visual_parity import _count_gxml_objects, parity_gxml_from_produced_files

SQUARE = [(0, 0), (4, 0), (4, 4), (0, 4)]


def _beam(i: int, name: str = None) -> ada.Beam:
    return ada.Beam(name or f"bm{i}", (0, i, 5), (4, i, 5), "IPE200")


def _model(*objects, masses=()) -> ada.Assembly:
    part = ada.Part("p")
    a = ada.Assembly("a") / (part / list(objects))
    for i, name in enumerate(masses):
        part.add_mass(ada.MassPoint(name, (10 + i, 0, 0), 100.0))
    return a


def _write(a: ada.Assembly, folder, *formats) -> dict:
    folder.mkdir(exist_ok=True)
    files = {fmt: folder / f"m.{fmt}" for fmt in formats}
    if "xml" in files:
        a.to_genie_xml(files["xml"], embed_sat=True)
    if "ifc" in files:
        a.to_ifc(files["ifc"])
    if "step" in files:
        a.to_stp(files["step"], writer="stream")
    return files


def _check(files: dict):
    res = parity_gxml_from_produced_files("m.xml", files)
    assert res.errors == {}
    return res


def _plates_read(xml) -> int:
    return len(list(ada.from_genie_xml(xml).get_all_physical_objects(by_type=(ada.Plate, ada.PlateCurved))))


def _edit(xml, change) -> None:
    tree = ET.parse(xml)
    change(tree.getroot())
    tree.write(xml)


def _remove_a_plate(root) -> None:
    structures = root.find("./model/structure_domain/structures")
    structures.remove(next(s for s in structures if s.find("flat_plate") is not None))


def _divided_plate_objects() -> list:
    plate = ada.Plate("pl", SQUARE, 0.01)
    other = ada.Plate("pl_other", [(6, 0), (8, 0), (8, 2), (6, 2)], 0.01)
    across = [ada.Beam(f"bm{i}", (0, i, 0), (4, i, 0), "IPE200") for i in (1, 2, 3)]
    return [plate, other, *across]


@pytest.mark.adacpp
def test_point_masses_do_not_count_in_step(tmp_path):
    pytest.importorskip("adacpp")
    files = _write(_model(*map(_beam, range(6)), masses=["m1", "m'ø"]), tmp_path / "all", "xml", "ifc", "step")
    res = _check(files)
    assert res.consistent, res.summary()
    assert res.counts == {"xml": 6, "ifc": 6, "step": 6}


@pytest.mark.adacpp
@pytest.mark.parametrize("suffix", ["xml", "gnx"])
def test_the_source_names_the_point_masses_without_a_produced_xml(tmp_path, suffix):
    pytest.importorskip("adacpp")
    a = _model(*map(_beam, range(6)), masses=["m1", "m'ø"])
    files = _write(a, tmp_path / "all", "ifc", "step")
    source = _write(a, tmp_path / "source", "xml")["xml"]
    if suffix == "gnx":
        source = gnx_from_genie_xml(source, tmp_path / "source.gnx")
    res = parity_gxml_from_produced_files("m", {**files, "xml": None}, source_path=source)
    assert res.consistent, res.summary()
    assert res.counts == {"ifc": 6, "step": 6}


@pytest.mark.adacpp
def test_a_mass_named_as_a_beam_hides_no_beam(tmp_path):
    pytest.importorskip("adacpp")
    same, others = _beam(0, "same"), [_beam(1), _beam(2)]
    files = _write(_model(same, *others, masses=["same"]), tmp_path / "all", "xml", "ifc", "step")
    res = _check(files)
    assert res.consistent and res.counts["step"] == 3, res.summary()

    # the beam is lost, the mass is there
    lost = _write(_model(*map(_beam, (1, 2)), masses=["same"]), tmp_path / "lost", "step")
    res = _check({**files, **lost})
    assert res.mismatches == {"step": 2}

    # the beam is there twice, the mass is lost
    twice = _write(_model(_beam(0, "same"), _beam(3, "same2"), _beam(1), _beam(2)), tmp_path / "twice", "step")
    twice["step"].write_text(twice["step"].read_text().replace("'same2'", "'same'"))
    res = _check({**files, **twice})
    assert res.mismatches == {"step": 4}


def test_a_plate_divided_by_beams_is_one_plate(tmp_path):
    files = _write(_model(*_divided_plate_objects()), tmp_path / "all", "xml", "ifc", "step")
    faces = [len(p.findall(".//face")) for p in ET.parse(files["xml"]).getroot().iter("flat_plate")]
    assert sorted(faces) == [1, 4]
    assert _plates_read(files["xml"]) == 2

    res = _check(files)
    assert res.consistent, res.summary()
    assert set(res.counts.values()) == {5}


@pytest.mark.parametrize(
    "second_origin, n_plates",
    [
        ((4, 0, 0), 1),  # beside the first, with a common edge
        ((6, 0, 0), 2),  # apart from it
        ((0, 0, 3), 2),  # in another plane
    ],
)
def test_faces_of_one_flat_plate_count_as_the_reader_reads_them(tmp_path, second_origin, n_plates):
    first = ada.Plate("pl1", SQUARE, 0.01)
    second = ada.Plate("pl2", SQUARE, 0.01, origin=second_origin, normal=(0, 0, 1), xdir=(1, 0, 0))
    xml = _write(_model(first, second), tmp_path / "all", "xml")["xml"]

    def into_one_element(root):
        one, other = root.iter("flat_plate")
        one.find(".//sat_reference").extend(other.findall(".//face"))
        structures = root.find("./model/structure_domain/structures")
        structures.remove(next(s for s in structures if s.find("flat_plate") is other))

    _edit(xml, into_one_element)
    assert len(ET.parse(xml).getroot().findall(".//flat_plate//face")) == 2
    assert _count_gxml_objects(xml)[0] == n_plates
    assert _plates_read(xml) == n_plates


def test_plates_without_an_acis_body_are_counted(tmp_path):
    xml = tmp_path / "m.xml"
    _model(*_divided_plate_objects()).to_genie_xml(xml, embed_sat=False)
    assert _count_gxml_objects(xml)[0] == 5


def test_a_face_the_body_does_not_have_is_no_plate(tmp_path):
    xml = _write(_model(ada.Plate("pl", SQUARE, 0.01)), tmp_path / "all", "xml")["xml"]
    _edit(xml, lambda root: next(root.iter("face")).set("face_ref", "FACE99999999"))
    assert _plates_read(xml) == 0
    assert _count_gxml_objects(xml)[0] == 0


def test_each_segment_of_a_beam_is_a_beam(tmp_path):
    xml = _write(_model(_beam(0)), tmp_path / "all", "xml")["xml"]

    def add_segments(root):
        parent = next(el for el in root.iter() if el.find("straight_segment") is not None)
        first = parent.find("straight_segment")
        text = ET.tostring(first)
        # the second goes on where the first ends, the third has no length and is not read
        for index, x1, x2 in ((2, 4, 7), (3, 7, 7)):
            seg = ET.fromstring(text)
            seg.set("index", str(index))
            for pos in seg.iter("position"):
                pos.set("x", str(float(x1 if pos.get("end") == "1" else x2)))
            parent.append(seg)

    _edit(xml, add_segments)
    n_read = len(list(ada.from_genie_xml(xml).get_all_physical_objects(by_type=ada.Beam)))
    assert n_read == 2
    assert _count_gxml_objects(xml)[0] == n_read


@pytest.mark.adacpp
def test_a_beam_lost_in_step_is_a_mismatch(tmp_path):
    pytest.importorskip("adacpp")
    files = _write(_model(*map(_beam, range(6)), masses=["m1", "m2"]), tmp_path / "all", "xml", "ifc")
    files |= _write(_model(*map(_beam, range(5)), masses=["m1", "m2"]), tmp_path / "lost", "step")
    res = _check(files)
    assert not res.consistent and res.mismatches == {"step": 5}


def test_a_plate_lost_in_ifc_is_a_mismatch(tmp_path):
    files = _write(_model(*_divided_plate_objects()), tmp_path / "all", "xml")
    files |= _write(_model(*_divided_plate_objects()[1:]), tmp_path / "lost", "ifc")
    res = _check(files)
    assert not res.consistent and res.mismatches == {"ifc": 4}


def test_a_plate_lost_in_xml_is_a_mismatch(tmp_path):
    files = _write(_model(*_divided_plate_objects()), tmp_path / "all", "xml", "ifc")
    _edit(files["xml"], _remove_a_plate)
    res = _check(files)
    assert not res.consistent and res.counts == {"xml": 4, "ifc": 5}


@pytest.mark.adacpp
@pytest.mark.parametrize("coded, name", [("mass\n 1", "mass 1"), (r"mass\N\1", "mass\n1"), ("mass 1", "mass 1")])
def test_a_point_mass_is_known_however_the_file_spells_its_name(tmp_path, coded, name):
    from ada.cadit.visual_parity import _count_step_product_instances

    pytest.importorskip("adacpp")
    path = _write(_model(_beam(0), masses=["THE_MASS"]), tmp_path / "all", "step")["step"]
    text = path.read_text()
    assert "'THE_MASS'" in text
    path.write_bytes(text.replace("THE_MASS", coded).encode())
    assert _count_step_product_instances(path, frozenset([name])) == 1
    assert _count_step_product_instances(path) == 2
