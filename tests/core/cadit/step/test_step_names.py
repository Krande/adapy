"""Names in STEP files: written as ASCII with the standard's directives, and read as the text they stand for."""

from __future__ import annotations

import pytest

import ada
from ada.cad import active_backend
from ada.cad.step_members import rewrite_names, step_string, step_text

NAMES = {
    "latin": "pl\u00e5te",
    "outside latin-1": "\u03a9-\u6885",
    "quote": "it's",
    "backslash": "a\\b",
    "like a directive": "a\\S\\d \\X2\\00E5\\X0\\",
    "all, over a line of the writer": "\u00e5\u03a9'\\; " * 12 + "end",
    "looks encoded twice": "\u00c3\u00a5",
}


def _box(name, part="p"):
    return ada.Assembly("a") / (ada.Part(part) / ada.PrimBox(name, (0, 0, 0), (1, 1, 1)))


def _names(model) -> list[str]:
    return [o.name for o in model.get_all_physical_objects()]


@pytest.mark.parametrize("writer", ["occ", "stream"])
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_a_name_comes_back_the_same(tmp_path, writer, name):
    step, ifc = tmp_path / "box.stp", tmp_path / "box.ifc"
    _box(name, part="d\u00e9ck's").to_stp(step, writer=writer)
    data = step.read_bytes()
    assert data.isascii()
    assert name in [s.name for s in active_backend().read_step_shapes(data, "M")]
    assert _names(ada.from_step(step, reader="native")) == [name]
    model = ada.from_step(step)
    assert _names(model) == [name]
    model.to_ifc(ifc)
    assert _names(ada.from_ifc(ifc)) == [name]


@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_a_name_goes_through_the_streamed_conversions(tmp_path, name):
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    _box(name).to_stp(tmp_path / "in.stp")
    stream_step_to_ifc(tmp_path / "in.stp", tmp_path / "out.ifc")
    stream_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")
    assert _names(ada.from_ifc(tmp_path / "out.ifc")) == [name]
    assert _names(ada.from_step(tmp_path / "out.stp")) == [name]


@pytest.mark.parametrize(
    "coded, name",
    [
        ("pl\\X2\\00E5\\X0\\te", "pl\u00e5te"),
        ("\\X4\\0001F600\\X0\\x", "\U0001f600x"),
        ("pl\\X\\E5te", "pl\u00e5te"),
        ("pl\\S\\ete", "pl\u00e5te"),
        ("\\PB\\\\S\\1", "\u0105"),
        ("\\S\\''", "\u00a7"),
        ("a\\\\X\\\\E5", "a\\X\\E5"),
        ("pl\u00e5te", "pl\u00e5te"),
        ("a\\X2\\00G5\\X0\\", "a\\X2\\00G5\\X0\\"),
    ],
)
def test_the_reader_gives_the_text_a_string_stands_for(tmp_path, coded, name):
    path = tmp_path / "box.stp"
    _box("THE_BOX").to_stp(path, writer="stream")
    path.write_text(path.read_text().replace("THE_BOX", coded), encoding="utf-8")
    assert step_text(coded) == name
    assert _names(ada.from_step(path)) == [name]


def test_a_file_whose_names_are_right_is_not_written_again(tmp_path):
    path = tmp_path / "box.stp"
    path.write_bytes(b"not even STEP \xff")
    before = path.stat()
    rewrite_names(path, ["plain", "it's", "a\\b"])
    after = path.stat()
    assert (before.st_mtime_ns, before.st_ino) == (after.st_mtime_ns, after.st_ino)


@pytest.mark.parametrize("size", [1, 7, 64, 1 << 20])
def test_names_are_put_right_wherever_a_part_of_the_file_ends(tmp_path, size):
    """Only the asked names, also with a semicolon, and a DATA of their own; the rest to the byte, line ends too."""
    names = ["pl\u00e5te; DATA;'x'", "b\\S\\d"]
    wrong = [n.encode().decode("latin-1").replace("'", "''") for n in names]
    text = (
        "HEADER;\r\nFILE_NAME('{0}');\r\nDATA;\r\n#1=PRODUCT('{0}','caf\u00e9');\n#2=PRODUCT('{1}','it''s;');\nEND;\n"
    )
    path = tmp_path / "names.stp"
    path.write_bytes(text.format(*wrong).encode())
    rewrite_names(path, names, size=size)
    head, data = path.read_bytes().decode().split("DATA;\r\n", 1)[0], path.read_bytes().decode()
    right = text.format(*(step_string(n)[1:-1] for n in names))
    assert data[data.index("#1=") :] == right[right.index("#1=") :]
    assert head.startswith("HEADER;\r\nFILE_NAME(")
    assert [p.name for p in tmp_path.iterdir()] == ["names.stp"]
