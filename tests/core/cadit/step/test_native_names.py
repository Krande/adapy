"""Names whose text looks like a directive, or whose spelling adacpp's reader does not decode, through every route that
hands it the file: STEP to STEP, to IFC and to GLB, and the readers themselves."""

from __future__ import annotations

import io
import json
import pathlib
import struct

import pytest

import ada
from ada.cad import step_members
from ada.cad.step_members import (
    StepText,
    restate_strings,
    rewrite_names,
    step_string,
    step_text,
    with_written_names,
)
from ada.cadit.step.read import native_names
from ada.cadit.step.read.native_reader import native_adacpp_step_available
from ada.cadit.step.write import _solid_source
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter

pytestmark = [
    pytest.mark.adacpp,
    pytest.mark.skipif(not native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable"),
]

#: As the file codes it -> the text it stands for.
CODED = {
    "looks like S": (r"a\\S\\d", r"a\S\d"),
    "looks like X2": (r"\\X2\\00E5\\X0\\", r"\X2\00E5\X0" + "\\"),
    "looks like a page": (r"\\PB\\\\S\\1", r"\PB\\S\1"),
    "looks like a line break": (r"a\\N\\b", r"a\N\b"),
    "a page": (r"\PB\\S\1x", "\u0105x"),
    "a line break": (r"two\X2\000A\X0\lines", "two\nlines"),
    "a line break of OCCT": (r"two\N\lines\T\tab", "two\nlines\ttab"),
    "broken over two lines": ("one\n name", "one name"),
    "broken in a directive": ("pl\\X2\\00\r\nE5\\X0\\te", "pl\u00e5te"),
    "two quotes": ("it''''s", "it''s"),
    "latin": (r"pl\X2\00E5\X0\te", "pl\u00e5te"),
}
names = pytest.mark.parametrize("coded, text", CODED.values(), ids=CODED)


def _step_file(tmp_path, coded) -> pathlib.Path:
    """A box called ``coded``, away from the origin, in an assembly of that name with an ``in `` before it."""
    path = tmp_path / "in.stp"
    box = ada.PrimBox("box", (0, 0, 0), (1, 1, 1)).solid_geom().geometry
    moved = (1.0, 0.0, 0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    with open(path, "w") as fh, Ap242StreamWriter(fh) as writer:
        assert writer.add_solid_instances(box, name="THE_BOX", instances=[(moved, [(1, "THE_PART")])]) == 1
    data = path.read_text().replace("THE_BOX", coded).replace("THE_PART", "in " + coded)
    path.write_bytes(data.encode("ascii"))
    return path


def _glb_names(path) -> set[str]:
    data = pathlib.Path(path).read_bytes()
    (n,) = struct.unpack_from("<I", data, 12)
    return {entry[0] for entry in json.loads(data[20 : 20 + n])["scenes"][0]["extras"]["id_hierarchy"].values()}


@names
def test_the_coded_names_stand_for_their_texts(coded, text):
    assert step_text(coded) == text


@names
@pytest.mark.parametrize("reader", ["native", "stream"])
def test_read(tmp_path, coded, text, reader):
    from ada.factories import iter_from_step

    (solid,) = iter_from_step(_step_file(tmp_path, coded), reader=reader)
    assert solid.id == text
    (path,) = solid.instance_paths
    assert [name for _, name in path][-2:] == ["in " + text, text]


@names
def test_step_to_step(tmp_path, coded, text):
    from ada.comms.rest.converters.step_stream import _via_step_stream_to_step

    out = _via_step_stream_to_step(_step_file(tmp_path, coded), lambda *a, **k: None)
    try:
        assert [o.name for o in ada.from_step(out, reader="stream").get_all_physical_objects()] == [text]
        step = StepText(out.read_text())
        assert {text, "in " + text} <= {step.string(i, 1) for i in step.of("PRODUCT")}
    finally:
        out.unlink()


@names
@pytest.mark.parametrize("writer", ["native", "python"])
def test_step_to_ifc(tmp_path, coded, text, writer):
    import ifcopenshell

    from ada.cadit.step.native_step_to_ifc import native_step_to_ifc
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    write = native_step_to_ifc if writer == "native" else stream_step_to_ifc
    write(_step_file(tmp_path, coded), tmp_path / "out.ifc")
    ifc = ifcopenshell.open(str(tmp_path / "out.ifc"))
    assert [p.Name for p in ifc.by_type("IfcBuildingElementProxy")] == [text]


@names
def test_step_to_glb(tmp_path, coded, text):
    from ada.cadit.step.native_step_to_glb import native_step_to_glb

    native_step_to_glb(_step_file(tmp_path, coded), tmp_path / "out.glb", meshopt=False)
    assert {text, "in " + text} <= _glb_names(tmp_path / "out.glb")


@pytest.mark.parametrize("text", [text for _, text in CODED.values()], ids=CODED)
def test_ifc_read_natively(tmp_path, text):
    from ada.cadit.ifc.read.native_reader import native_stream_read_ifc_blobs

    model = ada.Assembly("top") / (ada.Part("in " + text) / ada.PrimBox(text, (0, 0, 0), (1, 1, 1)))
    model.to_ifc(tmp_path / "in.ifc")
    ((_, _, _, _, paths),) = native_stream_read_ifc_blobs(tmp_path / "in.ifc")
    assert not paths or paths[0][-1][1] == text
    assert [o.name for o in ada.from_ifc(tmp_path / "in.ifc", reader="native").get_all_physical_objects()] == [text]


# -- the copy -------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("coded, copied", [("plain it''s", False), (r"pl\X2\00E5\X0\te", False), ("a\nb", True)])
def test_a_copy_is_made_only_where_it_is_needed(tmp_path, coded, copied):
    path = _step_file(tmp_path, coded)
    with native_names.with_plain_strings(path) as given:
        assert (given != path) is copied
        assert given.exists()
    assert given.exists() is not copied


@pytest.mark.parametrize("chunk", [64, 997, 4 * 1024 * 1024])
@pytest.mark.parametrize("coded, odd", [("one\n name", True), (r"a\N\b", True), ("one name", False)])
def test_the_census_finds_them_wherever_a_chunk_ends(tmp_path, monkeypatch, chunk, coded, odd):
    path = _step_file(tmp_path, coded)
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", chunk)
    monkeypatch.setattr(_solid_source, "_CENSUS_OVERLAP", 512)
    # an overlap is never more than half a chunk, and a name has to fit into it
    assert _solid_source.step_root_census(path).odd_strings is odd or chunk < 997


@pytest.mark.parametrize("size", [1, 50, 1 << 20])
def test_only_the_strings_that_need_it_are_restated(tmp_path, size):
    text = "HEADER;\r\nDATA;\r\n#1=PRODUCT('a;\r\nb','{}',\r\n'caf\u00e9; it''s');\n#2=X('','\\X\\E5',#1);\nEND;\n"
    (tmp_path / "in.stp").write_bytes(text.format(r"\N\;").encode())
    restate_strings(tmp_path / "in.stp", tmp_path / "out.stp", size=size)
    want = text.format("\\X2\\000A\\X0\\;").replace("a;\r\nb", "a;b").replace("'\\X\\E5'", step_string("\u00e5"))
    assert (tmp_path / "out.stp").read_bytes().decode() == want


#: Comments whose quotes are no string's.
COMMENTS = [
    "/* Author's model */",
    "/*'*/",
    "/* 'a' 'b */",
    "/***'***/",
    "/*/ it's DATA; #1=X('\\N\\'); /**/",
    "/* " + "it's " * 99 + "*/",
]
comments = pytest.mark.parametrize("comment", COMMENTS, ids=range(len(COMMENTS)))
_COMMENTED = "HEADER;{0}\r\nFILE_NAME('x');\r\nDATA;\n#1=PRODUCT('a /* b','{1}',{0}\n'it''s');{0}\n#2=X('c */',\n'd',/ #1);\nEND;\n"


@comments
@pytest.mark.parametrize("size", [1, 7, 50, 1 << 20])
def test_a_quote_in_a_comment_is_no_string(tmp_path, comment, size):
    source, copy = tmp_path / "in.stp", tmp_path / "out.stp"
    source.write_bytes(_COMMENTED.format(comment, r"NA\N\ME").encode())
    restate_strings(source, copy, size=size)
    assert copy.read_bytes().decode() == _COMMENTED.format(comment, r"NA\X2\000A\X0\ME")


@comments
@pytest.mark.parametrize("size", [1, 7, 50, 1 << 20])
def test_names_are_put_right_beside_a_quote_in_a_comment(tmp_path, comment, size):
    name = "pl\u00e5te"
    text = _COMMENTED.format(comment + "/* pl\u00c3\u00a5te */", name.encode().decode("latin-1"))
    want = _COMMENTED.format(comment + "/* pl\u00c3\u00a5te */", step_string(name)[1:-1])
    path = tmp_path / "names.stp"
    path.write_bytes(text.encode())
    rewrite_names(path, [name], size=size)
    assert path.read_bytes().decode() == want == with_written_names(text, [name])


@pytest.mark.parametrize(
    "start",
    [
        "/* Author's model */",
        "/* " + "it's; " * 20_000 + "*/",
        "#9=PRODUCT('no end,$);",
        "#9=PRODUCT('" + "long; " * 20_000 + "');",
    ],
    ids=["comment", "long comment", "broken quote", "long string"],
)
def test_the_parts_of_a_file_stay_small(monkeypatch, start):
    monkeypatch.setattr(step_members, "_LONGEST", 500)
    text = start + "#1=PRODUCT('a;','b');\n" * 5_000 + "/* the end"
    parts = [part for part, _ in step_members._parts(io.StringIO(text, newline=""), 1000)]
    assert "".join(parts) == text
    assert max(map(len, parts)) < 2_000


@pytest.mark.parametrize("comment", ["/* Author's model */", "/* 'x */"])
@pytest.mark.parametrize("before", ["DATA;", "#165=PRODUCT(", "'NA"])
def test_an_odd_name_is_read_beside_a_comment_with_a_quote(tmp_path, comment, before):
    path = _step_file(tmp_path, r"NA\N\ME")
    text = path.read_text()
    assert before in text
    path.write_text(text.replace(before, comment + "\n" + before))
    from ada.factories import iter_from_step

    (solid,) = iter_from_step(path, reader="native")
    assert solid.id == "NA\nME"


_ARGUMENTS = [
    "$,",
    "*,",
    "$ , ",
    "\n$,\r\n",
    "/* it's */",
    "$/* a; */,",
    "'it''s',/**/$,",
    "#5,(#6,'b'),",
    "1.5,.T.,/ ",
]


@pytest.mark.parametrize("name, odd", [("one\n name", True), ("one\r\n name", True), ("one name", False)])
@pytest.mark.parametrize("arguments", _ARGUMENTS)
@pytest.mark.parametrize("entity", ["PRODUCT", "NEXT_ASSEMBLY_USAGE_OCCURRENCE", "MANIFOLD_SOLID_BREP"])
def test_the_census_finds_a_broken_name_after_any_argument(tmp_path, entity, arguments, name, odd):
    path = tmp_path / "in.stp"
    path.write_bytes(f"DATA;\n#1={entity}({arguments}'{name}',$);\n#2=X('a\nb');\nENDSEC;\n".encode())
    assert _solid_source.step_root_census(path).odd_strings is odd


@pytest.mark.parametrize("name, odd", [("one\n name", True), ("one name", False)])
def test_a_broken_name_after_an_omitted_argument_is_read(tmp_path, name, odd):
    from ada.factories import iter_from_step

    path = _step_file(tmp_path, name)
    text = path.read_bytes().decode()
    assert text.count("PRODUCT('" + name) == 1
    path.write_bytes(text.replace(f"PRODUCT('{name}',", "PRODUCT($,").encode())
    (solid,) = iter_from_step(path, reader="native")
    assert (solid.id, _solid_source.step_root_census(path).odd_strings) == ("one name", odd)


@pytest.mark.parametrize("before", ["(", " "])
def test_the_census_takes_a_statement_it_cannot_see_the_end_of_as_odd(tmp_path, monkeypatch, before):
    """A comment longer than what two chunks share, and the broken name after it."""
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 1000)
    monkeypatch.setattr(_solid_source, "_CENSUS_OVERLAP", 100)
    comment = "/*" + "x" * 3000 + "*/"
    path = tmp_path / "in.stp"
    path.write_text("#1=PRODUCT" + (f"({comment}" if before == "(" else f"{comment}(") + "'a\nb','');\n")
    assert _solid_source.step_root_census(path).odd_strings is True


def test_a_long_list_of_faces_is_no_odd_name(tmp_path, monkeypatch):
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 1000)
    monkeypatch.setattr(_solid_source, "_CENSUS_OVERLAP", 100)
    path = tmp_path / "in.stp"
    path.write_text("#1=SHELL_BASED_SURFACE_MODEL('a name',(" + ",".join(f"#{i}" for i in range(2, 900)) + "));\n")
    assert _solid_source.step_root_census(path).odd_strings is False


# -- which build ----------------------------------------------------------------------------------- #
@pytest.mark.parametrize("decodes", [False, True])
def test_the_build_is_asked_whether_it_decodes(monkeypatch, decodes):
    """An older one gives a name as the file codes it, but for its quotes."""
    import adacpp

    class Meta:
        id = "a\\b" if decodes else "a\\\\b"

    monkeypatch.setattr(adacpp.cad, "StepNgeomStream", lambda path: [(b"", Meta())])
    native_names.reader_decodes_names.cache_clear()
    try:
        assert native_names.reader_decodes_names() is decodes
        assert native_names.native_text("it's a\\\\S\\\\d") == ("it's a\\\\S\\\\d" if decodes else r"it's a\S\d")
    finally:
        native_names.reader_decodes_names.cache_clear()
