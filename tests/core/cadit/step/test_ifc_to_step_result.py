"""IFC to STEP leaves a file whose solids and colours a CAD kernel reads, or says what it lost.

Three sources: a body with exact faces as adacpp's own STEP to IFC writes it, the same as the Python IFC writer has it,
and a box with a beam (swept solids)."""

from __future__ import annotations

import gzip
import re

import pytest

import ada
from ada.cad import active_backend
from ada.cadit.step import _native_audit
from ada.cadit.step.ifc_to_step_check import (
    NoSolidsWritten,
    check_ifc_to_step,
    same_colour,
    step_content,
)
from ada.comms.rest.converters import engine_record
from ada.fem.formats import conversion_report

pytestmark = pytest.mark.adacpp

RUST, BLUE, RED = (0.8, 0.2, 0.1), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
BEAM = 4.0 * (2 * 0.15 * 0.0107 + (0.3 - 2 * 0.0107) * 0.0071)
WANT = {"native": [(6.0, RUST)], "python": [(6.0, RUST)], "swept": [(BEAM, BLUE), (6.0, RED)]}


def _exact_step(path):
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
    from ada.geom.sweep_brep import extrusion_to_shell

    prim = ada.PrimExtrude("body", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0)
    shell = extrusion_to_shell(prim.solid_geom().geometry).outer
    moved = (1.0, 0.0, 0.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    with open(path, "w") as fh, Ap242StreamWriter(fh, assembly=True) as writer:
        writer.add_solid_instances(
            shell, name="body", color=RUST, instances=[(moved, [(1, "level_top"), (2, "level_mid")])]
        )


def _ifc(folder, kind):
    path = folder / f"{kind}.ifc"
    if kind == "swept":
        box = ada.PrimBox("box", (0, 0, 0), (1, 2, 3), color="red")
        beam = ada.Beam("beam", (5, 0, 0), (9, 0, 0), "IPE300", color="blue")
        (ada.Assembly("a") / (ada.Part("p") / [box, beam])).to_ifc(path)
        return path
    _exact_step(folder / "source.stp")
    if kind == "native":
        from ada.cadit.step.native_step_to_ifc import native_step_to_ifc

        native_step_to_ifc(folder / "source.stp", path)
    else:
        from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

        stream_step_to_ifc(folder / "source.stp", path)
    return path


def _solids(data: bytes):
    """``[(volume, colour)]`` of what the CAD kernel finds, the smallest first."""
    backend = active_backend()
    read = backend.read_step_shapes(data, "M")
    return sorted(((backend.volume(s), tuple(d.color)[:3]) for d in read for s in backend.solids(d.shape)))


def _assert_holds(data: bytes, want):
    got = _solids(data)
    assert [v for v, _ in got] == pytest.approx([v for v, _ in want], rel=1e-6)
    assert all(same_colour(a, b) for (_, a), (_, b) in zip(got, want)), got


# -- the three files, by each route ----------------------------------------------------------------- #
@pytest.mark.parametrize("serializer", [None, "cpp", "python"])
@pytest.mark.parametrize("kind", list(WANT))
def test_the_server_writes_readable_solids_with_their_colours(tmp_path, capsys, kind, serializer):
    from ada.comms.rest.converter import convert

    source = _ifc(tmp_path, kind)
    out = convert(source, source.name, "step", options={"serializer": serializer} if serializer else None)
    try:
        _assert_holds(out.read_bytes(), WANT[kind])
    finally:
        out.unlink()
    assert engine_record.warnings_in(capsys.readouterr().err) == []


@pytest.mark.parametrize("kind", list(WANT))
def test_the_python_the_browser_runs_does_too(tmp_path, kind):
    from ada.cadit import wasm_convert

    out = bytes(wasm_convert.run("ifc", "ifc", "step", str(_ifc(tmp_path, kind))))

    _assert_holds(out, WANT[kind])
    assert wasm_convert.last_warnings() == []


def test_the_command_line_does_too(tmp_path):
    main = pytest.importorskip("ada_cli.main").main  # not in the package

    assert main(["convert", str(_ifc(tmp_path, "native")), str(tmp_path / "out.stp")]) in (0, None)

    _assert_holds((tmp_path / "out.stp").read_bytes(), WANT["native"])


@pytest.fixture
def packed(tmp_path):
    """A file compressed with gzip under a plain name, as some servers send it."""
    source = _ifc(tmp_path, "swept")
    source.write_bytes(gzip.compress(source.read_bytes()))
    return source


def test_a_compressed_file_is_converted_and_checked_on_the_server_and_in_the_browser(packed, capsys):
    from ada.cadit import wasm_convert
    from ada.comms.rest.converter import convert

    out = convert(packed, packed.name, "step")
    _assert_holds(out.read_bytes(), WANT["swept"])
    out.unlink()
    assert engine_record.warnings_in(capsys.readouterr().err) == []

    _assert_holds(bytes(wasm_convert.run("ifc", "ifc", "step", str(packed))), WANT["swept"])
    assert wasm_convert.last_warnings() == []


def test_the_source_is_read_again_where_the_model_has_no_file(packed, monkeypatch):
    """Compressed as it is, and on each route."""
    from ada.cadit import wasm_convert
    from ada.cadit.ifc import store
    from ada.comms.rest.converters.mesh_step import _via_ada_to_step

    real, asked = store.source_ifc_file, []

    def without_its_file(model, path):
        model._ifc_store.f = None
        asked.append(path)
        return real(model, path)

    monkeypatch.setattr(store, "source_ifc_file", without_its_file)
    _via_ada_to_step(packed, ".ifc", lambda *a: None).unlink()
    wasm_convert.run("ifc", "ifc", "step", str(packed))
    assert len(asked) == 2


def test_the_command_line_converts_and_checks_a_compressed_file(tmp_path, packed):
    main = pytest.importorskip("ada_cli.main").main

    assert main(["convert", "--strict", str(packed), str(tmp_path / "out.stp")]) in (0, None)
    _assert_holds((tmp_path / "out.stp").read_bytes(), WANT["swept"])


def test_the_command_line_leaves_no_file_whose_check_failed(tmp_path, monkeypatch):
    main = pytest.importorskip("ada_cli.main").main

    def fails(*_):
        raise ValueError("odd file")

    monkeypatch.setattr("ada.cadit.step.ifc_to_step_check.check_ifc_to_step", fails)
    try:
        code = main(["convert", str(_ifc(tmp_path, "swept")), str(tmp_path / "out.stp")])
    except ValueError:
        code = 1
    assert code not in (0, None)
    assert not (tmp_path / "out.stp").exists()


def test_a_coloured_opening_is_no_loss_for_the_command_line(tmp_path):
    import ifcopenshell

    main = pytest.importorskip("ada_cli.main").main
    plate = ada.Plate("plate", [(0, 0), (4, 0), (4, 4), (0, 4)], 0.02, color="red")
    plate.add_boolean(ada.PrimBox("hole", (1, 1, -1), (2, 2, 1)))
    (ada.Assembly("a") / (ada.Part("p") / plate)).to_ifc(tmp_path / "in.ifc")
    f = ifcopenshell.open(str(tmp_path / "in.ifc"))
    (opening,) = f.by_type("IfcOpeningElement")
    shading = f.create_entity("IfcSurfaceStyleShading", f.create_entity("IfcColourRgb", None, 0.2, 0.9, 0.7), 0.0)
    style = f.create_entity("IfcSurfaceStyle", None, "BOTH", [shading])
    f.create_entity("IfcStyledItem", opening.Representation.Representations[0].Items[0], [style], None)
    f.write(str(tmp_path / "in.ifc"))

    assert main(["convert", "--strict", str(tmp_path / "in.ifc"), str(tmp_path / "out.stp")]) in (0, None)


# -- the build is asked ----------------------------------------------------------------------------- #
@pytest.fixture
def ifc_writer(monkeypatch):
    """Puts a writer in the place of adacpp's; the answer about it is asked anew before and after."""
    import adacpp

    _native_audit.native_ifc_to_step_fault.cache_clear()
    yield lambda f: monkeypatch.setattr(adacpp.cad, "stream_ifc_to_step", f, raising=False)
    _native_audit.native_ifc_to_step_fault.cache_clear()


def _writer(edit=lambda text: text, leave_out=(), **stats):
    """A writer that gives a right file, changed by ``edit``, or without the objects named in ``leave_out``.
    ``stats``: what else it says of the file."""

    def write(source, target, *_, **__):
        model = ada.from_ifc(source)
        for obj in [o for o in model.get_all_physical_objects() if o.name in leave_out]:
            obj.remove()
        model.to_stp(target)
        text = open(target).read()
        with open(target, "w") as fh:
            fh.write(edit(text))
        n = text.count("MANIFOLD_SOLID_BREP")
        return {"solids_in": n, "solids_out": n, "products_skipped": 0, **stats}

    return write


def _other_colours(text):
    text = re.sub(r"DRAUGHTING_PRE_DEFINED_COLOUR\('\w+'\)", "COLOUR_RGB('',0.,0.,0.)", text)
    return re.sub(r"(COLOUR_RGB\('',)[^)]*\)", r"\g<1>0.5,0.5,0.5)", text)


@pytest.mark.parametrize(
    ("writer", "fault"),
    [
        (_writer(), None),
        (_writer(leave_out=["block"]), "2 of 3 solids read back"),
        (_writer(leave_out=["box"]), "2 of 3 solids read back"),
        (_writer(leave_out=["beam"]), "2 of 3 solids read back"),
        (_writer(_other_colours), "3 of 3 solids read back without their colour"),
    ],
    ids=["good", "no exact body", "no box", "no beam", "no colours"],
)
def test_a_writer_is_used_only_when_its_file_reads_back(ifc_writer, writer, fault):
    ifc_writer(writer)
    assert _native_audit.native_ifc_to_step_fault() == fault


def test_a_writer_that_says_it_wrote_a_definition_is_not_used(ifc_writer):
    """Although the CAD kernel here reads every solid back: other readers do not."""
    ifc_writer(_writer(not_brep={"EXTRUDED_AREA_SOLID": 1}))
    assert "not_brep={'EXTRUDED_AREA_SOLID': 1}" in _native_audit.native_ifc_to_step_fault()


def test_a_good_writer_is_taken_and_a_bad_one_says_why(tmp_path, ifc_writer, capsys):
    from ada.cadit.step.native_ifc_to_step import native_ifc_to_step
    from ada.comms.rest.converters.step_stream import _via_ifc_to_step

    source = _ifc(tmp_path, "swept")
    ifc_writer(_writer())
    _via_ifc_to_step(source, lambda *a: None).unlink()
    assert engine_record.parse(capsys.readouterr().err)["engine"] == "adacpp:native IFC->STEP"

    _native_audit.native_ifc_to_step_fault.cache_clear()
    ifc_writer(_writer(leave_out=["box"]))
    with pytest.raises(RuntimeError, match="cannot be used: 2 of 3 solids read back"):
        native_ifc_to_step(source, tmp_path / "out.stp")
    assert not (tmp_path / "out.stp").exists()


def test_a_native_file_without_the_colours_of_a_compressed_source_is_refused(tmp_path, packed, ifc_writer):
    from ada.cadit.step.native_ifc_to_step import native_ifc_to_step

    ifc_writer(_writer())
    assert _native_audit.native_ifc_to_step_fault() is None
    native_ifc_to_step(packed, tmp_path / "good.stp")
    ifc_writer(_writer(lambda text: re.sub("COLOUR_RGB|DRAUGHTING_PRE_DEFINED_COLOUR", "NO_COLOUR", text)))
    with pytest.raises(RuntimeError, match="lost the colours"):
        native_ifc_to_step(packed, tmp_path / "out.stp")


def test_the_installed_build_is_judged_by_what_it_wrote():
    """Not by an error of the question itself, which would keep a good build out for ever."""
    fault = _native_audit.native_ifc_to_step_fault()
    assert fault is None or re.fullmatch(r"\d of 3 solids read back( without their colour)?", fault)


# -- what is lost is told --------------------------------------------------------------------------- #
def _no_solids(text):
    return text.replace("MANIFOLD_SOLID_BREP", "GEOMETRIC_ITEM")


@pytest.fixture
def b_rep_writer(monkeypatch):
    """The route through the B-rep writer, whichever adacpp is installed."""
    from ada.cadit.step import native_ifc_to_step

    monkeypatch.setattr(native_ifc_to_step, "native_ifc_to_step_fault", lambda: "not asked for here")


def _to_stp_that(monkeypatch, edit, **stats):
    from ada.api.spatial.part import Part

    real = Part.to_stp

    def to_stp(self, destination_file, *args, **kwargs):
        out = real(self, destination_file, *args, **kwargs)
        text = open(destination_file).read()
        with open(destination_file, "w") as fh:
            fh.write(edit(text))
        return {**out, **stats}

    monkeypatch.setattr(Part, "to_stp", to_stp)


def test_a_file_that_lost_every_solid_is_an_error_on_the_server_and_in_the_browser(tmp_path, monkeypatch, b_rep_writer):
    from ada.cadit import wasm_convert
    from ada.comms.rest.converter import convert

    source = _ifc(tmp_path, "swept")
    _to_stp_that(monkeypatch, _no_solids)

    with pytest.raises(NoSolidsWritten, match="none of them could be written"):
        convert(source, source.name, "step")
    with pytest.raises(NoSolidsWritten):
        wasm_convert.run("ifc", "ifc", "step", str(source))


def test_the_command_line_leaves_no_file_that_lost_every_solid(tmp_path, monkeypatch, b_rep_writer):
    main = pytest.importorskip("ada_cli.main").main

    source = _ifc(tmp_path, "swept")
    _to_stp_that(monkeypatch, _no_solids)
    try:
        code = main(["convert", str(source), str(tmp_path / "out.stp")])
    except NoSolidsWritten:
        code = 1
    assert code not in (0, None)
    assert not (tmp_path / "out.stp").exists()


def test_losses_reach_the_user_of_the_server_and_of_the_browser(tmp_path, monkeypatch, capsys, b_rep_writer):
    from ada.cadit import wasm_convert
    from ada.comms.rest.converter import convert

    source = _ifc(tmp_path, "swept")
    _to_stp_that(
        monkeypatch,
        _other_colours,
        skipped=1,
        skipped_names=["cover"],
        reasons={"no form": 1},
        faceted=2,
        faceted_names=["cone", "pipe"],
    )

    convert(source, source.name, "step").unlink()
    server = engine_record.warnings_in(capsys.readouterr().err)
    wasm_convert.run("ifc", "ifc", "step", str(source))

    assert server == wasm_convert.last_warnings()
    text = "\n".join(server)
    assert "left out (1 x no form): cover" in text
    assert "2 shapes: written as flat triangles, not with exact surfaces: cone, pipe" in text
    assert "colour(s) of the IFC file that no shape in the STEP file has" in text


def test_a_product_the_reader_cannot_read_is_told(tmp_path, monkeypatch, capsys, b_rep_writer):
    from ada.cadit.ifc.read import read_ifc
    from ada.comms.rest.converter import convert

    real = read_ifc.import_physical_ifc_elem

    def import_all_but_the_box(product, name, store):
        if name == "box":
            raise ValueError("odd body")
        return real(product, name, store)

    monkeypatch.setattr(read_ifc, "import_physical_ifc_elem", import_all_but_the_box)
    source = _ifc(tmp_path, "swept")

    convert(source, source.name, "step").unlink()

    (unread, colour) = engine_record.warnings_in(capsys.readouterr().err)
    assert "could not be read (odd body): box" in unread
    assert "#ff0000" in colour


def test_a_file_without_a_shape_is_an_error(tmp_path):
    from ada.comms.rest.converter import convert

    (ada.Assembly("a") / ada.Part("p")).to_ifc(tmp_path / "empty.ifc")
    with pytest.raises(NoSolidsWritten, match="no shape"):
        convert(tmp_path / "empty.ifc", "empty.ifc", "step")


@pytest.mark.parametrize("chunk", [600, 700, 1 << 20])
def test_what_a_file_states_is_counted_across_chunks(tmp_path, monkeypatch, chunk):
    import ada.cadit.step.ifc_to_step_check as check

    filler = "#9=DIRECTION('',(0.,0.,1.));\n" * 31
    path = tmp_path / "a.stp"
    path.write_text(
        filler
        + "#1=MANIFOLD_SOLID_BREP('',#2);\n"
        + filler
        + "#3 = COLOUR_RGB('',0.8,0.2,\n  1.E-1);\n#4=BREP_WITH_VOIDS('',#2,(#5));\n"
        + filler
        + "#5=SHELL_BASED_SURFACE_MODEL('',(#6));#6=DRAUGHTING_PRE_DEFINED_COLOUR('red');\n"
    )
    monkeypatch.setattr(check, "_CHUNK", chunk)
    found = step_content(path)
    assert (found.solids, found.shells, found.colours) == (2, 1, {RUST, RED})


# -- the fallback keeps exact faces ----------------------------------------------------------------- #
def _spline_plate():
    from ada.api.curves import CurvePoly2d, SplineEdge
    from ada.geom.curves import BSplineCurveFormEnum, BSplineCurveWithKnots, KnotType

    a, b = (1, 0, 0), (1, 1, 0)
    curve = BSplineCurveWithKnots(
        2,
        [a, (1.3, 0.5, 0), b],
        BSplineCurveFormEnum.UNSPECIFIED,
        False,
        False,
        [3, 3],
        [0.0, 1.0],
        KnotType.UNSPECIFIED,
    )
    corners = [(0, 0, 0), a, b, (0, 1, 0)]
    segments = CurvePoly2d.build_edge_segments(corners, [SplineEdge(a=a, b=b, curve=curve)])
    return ada.Plate.from_segments("spline", segments, 0.05)


def _curved():
    from ada.api.curves import CurveRevolve

    arc = CurveRevolve((0, 0, 0), (1, 1, 0), radius=1.0, rot_axis=(0, 0, 1))
    return {
        "cylinder": (ada.PrimCyl("cylinder", (0, 0, 0), (0, 0, 2), 0.5), "CYLINDRICAL_SURFACE"),
        "elbow": (ada.Pipe("elbow", [(0, 0, 0), (1, 0, 0), (1, 1, 0)], "PIPE100x5"), "SURFACE_OF_REVOLUTION|TOROIDAL"),
        "revolved": (ada.BeamRevolve("revolved", arc, "IPE300"), "CYLINDRICAL_SURFACE"),
        "spline": (_spline_plate(), "B_SPLINE_(CURVE|SURFACE)"),
    }


@pytest.mark.parametrize("name", ["cylinder", "elbow", "revolved", "spline"])
def test_a_curved_shape_is_not_written_as_triangles(tmp_path, capsys, name):
    from ada.comms.rest.converter import convert

    obj, surface = _curved()[name]
    (ada.Assembly("a") / (ada.Part("p") / obj)).to_ifc(tmp_path / "in.ifc")
    out = convert(tmp_path / "in.ifc", "in.ifc", "step")
    text = out.read_text()
    out.unlink()

    assert re.search(surface, text)
    assert text.count("ADVANCED_FACE") < 40
    assert engine_record.warnings_in(capsys.readouterr().err) == []


# -- the colour of a member ------------------------------------------------------------------------- #
def test_a_member_read_from_ifc_keeps_its_colour(tmp_path):
    objects = [
        ada.Beam("beam", (0, 0, 0), (1, 0, 0), "IPE300", color="blue"),
        ada.Plate("plate", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.02, color="green"),
        ada.Pipe("pipe", [(0, 0, 3), (1, 0, 3), (1, 1, 3)], "PIPE100x5", color="red"),
    ]
    for segment in objects[2].segments:
        segment.color = objects[2].color  # what the IFC file states: the writer does not take it from the pipe
    want = {o.name: tuple(o.color.rgb) for o in objects}
    (ada.Assembly("a") / (ada.Part("p") / objects)).to_ifc(tmp_path / "in.ifc")

    read = {o.name: tuple(o.color.rgb) for o in ada.from_ifc(tmp_path / "in.ifc").get_all_physical_objects()}

    assert {n: read[n] for n in want} == want


def test_check_needs_no_writer_stats(tmp_path):
    import ifcopenshell

    source = _ifc(tmp_path, "swept")
    ada.from_ifc(source).to_stp(tmp_path / "out.stp")
    with conversion_report.collect() as report:
        assert check_ifc_to_step(ifcopenshell.open(str(source)), tmp_path / "out.stp").solids == 2
    assert report.findings == []


def test_a_spline_outline_with_no_exact_form_is_reported_as_flat_faces(tmp_path, monkeypatch):
    from ada.cadit.step.write import cut_solids

    model = ada.Assembly("a") / (ada.Part("p") / _spline_plate())
    exact = model.to_stp(tmp_path / "exact.stp", writer="occ")
    monkeypatch.setattr(cut_solids, "shell_solid", lambda *a, **k: None)
    flat = model.to_stp(tmp_path / "flat.stp", writer="occ")

    assert "faceted" not in exact
    assert flat["faceted_names"] == ["spline"]
    # The unit square, and the area under a parabola of height 0.15 on its side
    assert _solids((tmp_path / "exact.stp").read_bytes())[0][0] == pytest.approx(1.1 * 0.05, rel=1e-6)
