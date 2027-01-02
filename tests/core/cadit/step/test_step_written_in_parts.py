"""The B-rep writer writes a large model a part at a time: the file has to hold what one written at once does."""

from __future__ import annotations

import re

import pytest

import ada
import ada.cadit.step.write.adacpp_writer as adacpp_writer
from ada.cad import active_backend

pytestmark = pytest.mark.adacpp

N = 23


def _model():
    # Names with the characters the joining has to leave alone: a reference, a quote, the end of a statement.
    boxes = [
        ada.PrimBox(f"b#{i};'x", (3 * i, 0, 0), (3 * i + 1, 1, 1 + i / 100), color="red" if i % 2 else "blue")
        for i in range(N - 1)
    ]
    beam = ada.Beam("turned", (0, 5, 0), (0, 7, 1), "IPE300")
    return ada.Assembly("a") / (ada.Part("p", placement=ada.Placement(origin=(1, 2, 3))) / [*boxes, beam])


def _solids(path):
    backend = active_backend()
    found = []
    for item in backend.read_step_shapes(path.read_bytes(), "M"):
        for solid in backend.solids(item.shape):
            assert backend.is_valid(solid)
            numbers = [backend.volume(solid), *item.color, *backend.bbox(solid)]
            found.append((item.name, [round(float(x), 6) for x in numbers]))
    return sorted(found)


@pytest.fixture
def parts_of(monkeypatch):
    """Sets how many shapes go into a part, and tells how many the backend got in each of its writes."""
    sizes = []
    real = type(active_backend()).write_step
    monkeypatch.setattr(
        type(active_backend()),
        "write_step",
        lambda self, shapes, *a, **k: sizes.append(len(shapes)) or real(self, shapes, *a, **k),
    )

    def set_size(n):
        monkeypatch.setattr(adacpp_writer, "SHAPES_IN_A_PART", n)
        sizes.clear()
        return sizes

    return set_size


@pytest.mark.parametrize("schema", ["AP214", "AP242"])
@pytest.mark.parametrize(("size", "written"), [(7, [7, 7, 7, 2]), (22, [22, 1]), (23, [23])])
def test_a_model_in_parts_is_the_same_model(tmp_path, parts_of, schema, size, written):
    parts_of(1000)
    _model().to_stp(tmp_path / "whole.stp", schema=schema, writer="occ")
    sizes = parts_of(size)

    stats = _model().to_stp(tmp_path / "out" / "parts.stp", schema=schema, writer="occ")

    assert sizes == written
    assert stats["emitted"] == N
    solids = _solids(tmp_path / "out" / "parts.stp")
    assert len(solids) == N
    assert solids == _solids(tmp_path / "whole.stp")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["parts.stp"]


def test_the_parts_are_one_assembly(tmp_path, parts_of):
    parts_of(7)
    _model().to_stp(tmp_path / "parts.stp", writer="occ")

    text = (tmp_path / "parts.stp").read_text()
    ids = re.findall(r"^#(\d+) = ", text, re.MULTILINE)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r"#(\d+)", re.sub(r"'[^']*'", "", text))) <= set(ids)
    assert text.count("PRODUCT('Assembly'") == 1
    placed = re.findall(r"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('(\d+)','','',#5,", text)
    assert len(set(placed)) == N


def test_a_small_piece_of_text_at_a_time(tmp_path, parts_of, monkeypatch):
    """However the text is cut up on its way, also in the middle of a name."""
    from ada.cadit.step.write import joined_parts

    parts_of(7)
    _model().to_stp(tmp_path / "a.stp", writer="occ")
    monkeypatch.setattr(joined_parts, "_CHUNK", 501)
    _model().to_stp(tmp_path / "b.stp", writer="occ")
    assert _solids(tmp_path / "a.stp") == _solids(tmp_path / "b.stp")


@pytest.mark.parametrize("why", ["schema", "layout"])
def test_what_cannot_be_joined_is_written_in_one_piece(tmp_path, parts_of, monkeypatch, why):
    """AP203 has one set of approvals a product, and another OCCT may lay its files out in another way."""
    from ada.cadit.step.write import joined_parts

    if why == "layout":
        monkeypatch.setattr(joined_parts, "_ROOT_REPRESENTATION", re.compile(rb"no such text"))
    sizes = parts_of(7)
    _model().to_stp(tmp_path / "out" / "a.stp", schema="AP203" if why == "schema" else None, writer="occ")
    assert sizes[-1] == N
    assert len(_solids(tmp_path / "out" / "a.stp")) == N
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["a.stp"]


def test_the_shapes_of_a_written_part_are_let_go(tmp_path, parts_of):
    parts_of(7)
    writer = adacpp_writer.AdacppStepWriter()
    writer.work_dir = tmp_path
    held = []
    for box in _model().get_all_physical_objects():
        writer.add_shape(box.solid_occ(), box.name)
        held.append(len(writer._shapes))
    assert max(held) == 7
    writer.export(tmp_path / "a.stp")
    assert len(_solids(tmp_path / "a.stp")) == N


def test_a_failed_part_leaves_nothing_behind(tmp_path, parts_of, monkeypatch):
    parts_of(7)
    real = adacpp_writer.AdacppStepWriter._write

    def fails_the_second_time(self, path, calls=[]):  # noqa: B006
        calls.append(path)
        if len(calls) == 2:
            raise RuntimeError("no room")
        real(self, path)

    monkeypatch.setattr(adacpp_writer.AdacppStepWriter, "_write", fails_the_second_time)
    with pytest.raises(RuntimeError, match="no room"):
        _model().to_stp(tmp_path / "a.stp", writer="occ")
    assert list(tmp_path.iterdir()) == []


# -- where OCCT breaks its lines ------------------------------------------------------------------ #
#: OCCT's root ends in a line break between the placements and their context for these numbers of shapes.
WRAPPED = [8, 9, 24, 25, 38, 51, 64, 77, 90, 103, 116, 129, 142, 155, 168, 181, 194, 207, 220, 233, 246]


@pytest.fixture(scope="module")
def shapes():
    """The shapes of 250 boxes, 250 different volumes."""
    return [ada.PrimBox(f"b{i}", (2 * i, 0, 0), (2 * i + 1, 1, 1 + i / 1000)).solid_occ() for i in range(250)]


def _write(shapes, path, name="b{}"):
    active_backend().write_step(
        shapes, [name.format(i) for i in range(len(shapes))], [(1, 0, 0)] * len(shapes), str(path)
    )


@pytest.mark.parametrize("sizes", [range(1, 30), WRAPPED[4:12], WRAPPED[12:17], [*WRAPPED[17:], 249, 250]], ids=str)
def test_the_root_is_found_whatever_the_number_of_shapes(tmp_path, shapes, sizes):
    from ada.cadit.step.write.joined_parts import _read_root

    for n in sizes:
        _write(shapes[:n], tmp_path / "part.stp")
        with open(tmp_path / "part.stp", "rb") as source:
            _, statements, placements, context, _ = _read_root(source)
        assert (len(statements), len(placements)) == (9, n + 1), n
        assert re.fullmatch(rb"#\d+", context), n


def test_a_last_part_whose_root_wraps(tmp_path, parts_of):
    """OCCT breaks the line after the placements in a root of 51 shapes, and not in one of 69."""
    sizes = parts_of(69)
    n = 69 + 51
    boxes = [ada.PrimBox(f"b{i}", (2 * i, 0, 0), (2 * i + 1, 1, 1 + i / 1000)) for i in range(n)]
    (ada.Assembly("a") / (ada.Part("p") / boxes)).to_stp(tmp_path / "a.stp", writer="occ")

    assert sizes == [69, 51]
    found = _solids(tmp_path / "a.stp")
    assert sorted(v[0] for _, v in found) == pytest.approx([1 + i / 1000 for i in range(n)], abs=1e-6)


def test_line_breaks_between_any_two_tokens(tmp_path, shapes):
    """Three parts joined as OCCT wrote them, and with a line break round each bracket, comma and semicolon."""
    from ada.cadit.step.write.joined_parts import JoinedStepParts

    texts = []
    for spread in (False, True):
        joined = JoinedStepParts(tmp_path / f"joined_{spread}.stp")
        for k in range(3):
            part = tmp_path / f"part_{k}.stp"
            if not spread:
                _write(shapes[5 * k : 5 * k + 5], part)
            else:
                head, data = part.read_text().split("DATA;", 1)
                data, end = data.rsplit("ENDSEC;", 1)
                data = re.sub(r"('[^']*')|([(),;])", lambda m: m[1] or f"\n {m[2]}\n ", data)
                part.write_text(f"{head}DATA;{data}ENDSEC;{end}")
            assert joined.add(part)
        joined.close()
        assert len(_solids(joined.path)) == 15
        texts.append(re.sub(r"('[^']*')|\s+", lambda m: m[1] or "", joined.path.read_text()))
    assert texts[0] == texts[1]


@pytest.mark.parametrize(
    "name",
    [
        "n" * 300 + "{}",
        "n" * 60 + ";#12 = PRODUCT('x');" * 9 + "{}",
        "a;\n#12 = B();\nENDSEC;\nEND-ISO-10303-21;\n{}",
        "'" * 3 + ";{}",
    ],
    ids=["long", "long_like_a_statement", "like_the_end", "quotes"],
)
def test_names_are_left_alone(tmp_path, monkeypatch, name):
    """Wrapped inside the string by OCCT, and looking like the text round them."""
    from ada.cadit.step.write import joined_parts

    boxes = [ada.PrimBox(f"b{i}", (2 * i, 0, 0), (2 * i + 1, 1, 1 + i / 100)).solid_occ() for i in range(9)]
    _write(boxes, tmp_path / "whole.stp", name)
    monkeypatch.setattr(joined_parts, "_CHUNK", 777)
    monkeypatch.setattr(adacpp_writer, "SHAPES_IN_A_PART", 4)
    writer = adacpp_writer.AdacppStepWriter()
    writer.work_dir = tmp_path
    for i, box in enumerate(boxes):
        writer.add_shape(box, name.format(i), rgb_color=(1, 0, 0))
    writer.export(tmp_path / "parts.stp")
    solids = _solids(tmp_path / "parts.stp")
    assert len(solids) == 9
    assert solids == _solids(tmp_path / "whole.stp")


def test_ids_that_get_longer(tmp_path, shapes):
    """The ids of the later parts have more digits than OCCT gave them, and all of them are defined, once."""
    from ada.cadit.step.write.joined_parts import JoinedStepParts

    joined = JoinedStepParts(tmp_path / "joined.stp")
    for k in range(4):
        _write(shapes[k : k + 1], tmp_path / "part.stp")
        assert joined.add(tmp_path / "part.stp")
        joined._last_id = 10 ** (4 + 2 * k)
    joined.close()
    assert len(_solids(joined.path)) == 4
    text = re.sub(r"'[^']*'", "", joined.path.read_text())
    ids = re.findall(r"#(\d+)\s*=", text)
    assert len(ids) == len(set(ids)) and set(re.findall(r"#(\d+)", text)) == set(ids)
    assert max(map(len, ids)) == 9


def test_a_later_part_with_another_root_is_still_written(tmp_path, parts_of, monkeypatch, caplog):
    """The parts before it are written and their shapes let go: it goes in beside them, and nothing is lost."""
    from ada.cadit.step.write import joined_parts
    from ada.config import logger

    parts_of(7)
    _model().to_stp(tmp_path / "whole.stp", writer="occ")
    real, seen = joined_parts._read_root, []

    def another_layout_from_the_third_on(source):
        seen.append(1)
        start, statements, placements, context, text = real(source)
        if len(seen) < 3:
            return start, statements, placements, context, text
        root = b"\n#10=SHAPE_REPRESENTATION('',(" + b",".join(placements) + b")," + context + b");"
        return start, [*statements, root], [], b"", text

    monkeypatch.setattr(joined_parts, "_read_root", another_layout_from_the_third_on)
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level("WARNING", logger=logger.name):
        _model().to_stp(tmp_path / "parts.stp", writer="occ")
    assert "a root of its own" in caplog.text
    assert _solids(tmp_path / "parts.stp") == _solids(tmp_path / "whole.stp")
