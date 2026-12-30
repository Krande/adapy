"""The solids of a STEP file are held against those of the IFC file it was made from.

Right files pass, from every STEP writer; each fault is found and named; a check that compared nothing is not passed."""

from __future__ import annotations

import math
import pathlib
import re
import sys
from types import SimpleNamespace

import pytest

import ada
from ada.cadit.step import read_back
from ada.cadit.step.read_back import (
    FAILED,
    NOT_CHECKED,
    PASSED,
    check,
    read_back_ifc_to_step,
)

from ..ifc.read.test_read_openings import (
    OUTLINES,
    PLACES,
    STOREYS,
    THROUGH,
    _drawn_circle,
    _Model,
    _two_boxes,
)
from ..ifc.read.test_read_wall import BESIDE, HOLE, MITRED, _File
from .step_by_hand import StepByHand

pytestmark = pytest.mark.adacpp


def _box(name="box", at=0.0, size=(1.0, 2.0, 3.0)):
    return ada.PrimBox(name, (at, 0, 0), (at + size[0], size[1], size[2]))


def _tube(name="tube", at=5.0):
    return ada.Beam(name, (at, 0, 0), (at, 0, 2), "TUB300x20")


def _ring(sides, radius):
    turns = (2 * math.pi * i / sides for i in range(sides))
    return [(radius * math.cos(a), radius * math.sin(a)) for a in turns]


def _rod(name, sides, at=5.0, radius=0.3, bore=0.28):
    rod = ada.PrimExtrude(name, _ring(sides, radius), 2.0, normal=(0, 0, 1), origin=(at, 0, 0), xdir=(1, 0, 0))
    if bore:
        rod.add_boolean(
            ada.PrimExtrude("bore", _ring(sides, bore), 4.0, normal=(0, 0, 1), origin=(at, 0, -1), xdir=(1, 0, 0))
        )
    return rod


def _model(*objects, units="m"):
    return ada.Assembly("a", units=units) / (ada.Part("p", units=units) / list(objects))


def _files(folder, source, result, change=None):
    """The paths of ``source`` as IFC and of ``result`` as STEP, its text changed by ``change``."""
    ifc, step = folder / "source.ifc", folder / "result.step"
    _model(*source).to_ifc(ifc)
    _model(*result).to_stp(step, writer="stream")
    if change is not None:
        text = step.read_text()
        assert (changed := change(text)) != text
        step.write_text(changed)
    return ifc, step


# -- right files --------------------------------------------------------------------------------------- #
def _members():
    plate = ada.Plate("plate", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(0, 6, 0))
    # Its corners are given, enough to be read as a circle: how many a cylinder is written with depends on what was
    # tessellated before in the process.
    plate.add_boolean(
        ada.PrimExtrude("hole", _ring(24, 0.2), 2.0, normal=(0, 0, 1), origin=(1, 6.5, -1), xdir=(1, 0, 0))
    )
    notched = _box("notched", 8.0)
    notched.add_boolean(ada.PrimBox("notch", (8.2, 0.2, 2.5), (8.8, 0.8, 4)))
    pipe = ada.Pipe("pipe", [(0, 10, 0), (2, 10, 0), (2, 12, 0)], "PIPE100x10")
    beam = ada.Beam("beam", (0, 0, 0), (4, 0, 0), "IPE300")
    return [beam, _tube(), plate, notched, ada.PrimSphere("ball", (12, 0, 0), 0.5), pipe]


@pytest.mark.parametrize("writer", ["stream", "occ", "native"])
def test_a_right_file_passes_from_every_writer(tmp_path, writer):
    from ada.cadit.ngeom.export import NativeExportUnsupported

    ifc, step = tmp_path / "source.ifc", tmp_path / "result.step"
    _model(*_members()).to_ifc(ifc)
    try:
        ada.from_ifc(ifc).to_stp(step, writer=writer)
    except NativeExportUnsupported as why:
        pytest.skip(f"the native writer of this ada-cpp is not usable: {why}")
    result = check(ifc, step)
    assert (result.verdict, result.compared, result.total) == (PASSED, 8, 8), str(result)


def test_a_right_file_of_the_native_ifc_to_step_passes(tmp_path):
    from ada.cadit.step._native_audit import native_ifc_to_step_fault
    from ada.cadit.step.native_ifc_to_step import native_ifc_to_step
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    if fault := native_ifc_to_step_fault():
        pytest.skip(f"not used with this ada-cpp: {fault}")
    _, first = _files(tmp_path, [_box()], [_box()])
    stream_step_to_ifc(first, tmp_path / "exact.ifc")
    native_ifc_to_step(tmp_path / "exact.ifc", tmp_path / "again.step")
    assert check(tmp_path / "exact.ifc", tmp_path / "again.step").verdict == PASSED


def test_a_converted_file_in_millimetres_passes(tmp_path):
    from ada.comms.rest.converters.mesh_step import _write_ifc_model_as_step

    ifc, step = tmp_path / "mm.ifc", tmp_path / "mm.step"
    model = _model(ada.Beam("beam", (0, 0, 0), (4000, 0, 0), "IPE300", units="mm"), units="mm")
    model.to_ifc(ifc)
    assert "MILLI" in ifc.read_text().upper()
    _write_ifc_model_as_step(ifc, lambda *a: None, step)
    result = check(ifc, step)
    assert result.verdict == PASSED, str(result)


def test_what_ifcopenshell_makes_no_solid_of_is_counted_and_does_not_fail(tmp_path):
    def objects():
        taper = ada.BeamTapered("taper", (0, 4, 0), (4, 4, 0), "IPE300", "IPE200")
        return [_box(), taper, ada.PrimCone("cone", (6, 0, 0), (6, 0, 2), 0.5)]

    result = check(*_files(tmp_path, objects(), objects()))
    assert (result.verdict, result.compared, result.total) == (PASSED, 1, 3), str(result)
    assert "1 not compared: ifcopenshell cannot build it" in result.notes
    assert "1 not compared: no closed solid in ifcopenshell" in result.notes


def test_solids_of_one_name_pass_in_any_order(tmp_path):
    def same():
        return [_box("same", 0.0), _box("same", 5.0), _box("same", 9.0, (1, 1, 1)), _tube("other", 20.0)]

    result = check(*_files(tmp_path, same(), same()[::-1]))
    assert (result.verdict, result.compared) == (PASSED, 4), str(result)


# -- faults -------------------------------------------------------------------------------------------- #
def _first_shell(text):
    """The faces of the first solid in the file: the beams are written before the shapes."""
    return re.search(r"CLOSED_SHELL\('[^']*',\(([^)]*)\)\)", text)


def _without_faces(text):
    return text.replace(f"({_first_shell(text)[1]})", "()", 1)


def _without_one_face(text):
    faces = _first_shell(text)[1]
    return text.replace(f"({faces})", f"({faces.split(',', 1)[1]})", 1)


def _in_millimetres(text):
    return re.sub(r"SI_UNIT\(\$,\s*\.METRE\.\)", "SI_UNIT(.MILLI.,.METRE.)", text)


FAULTS = {
    "missing": ([_box, _tube], [_box], None, "'tube': missing"),
    "empty": ([_box, _tube], [_box, _tube], _without_faces, "'tube': empty"),
    "open shell": ([_box, _tube], [_box, _tube], _without_one_face, "'tube': loose faces, not a solid"),
    "flat sides": ([_tube], [lambda: _rod("tube", 24)], None, r"'tube': volume off by -1\.1\d+%"),
    "bore lost": ([_tube], [lambda: _rod("tube", 400, bore=None)], None, r"'tube': volume off by \+67\d\."),
    "moved": ([_box, _tube], [lambda: _box(at=0.5), _tube], None, r"'box': centre off by 0\.5 m"),
    "unit": ([_box], [_box], _in_millimetres, "length unit were wrong by a factor of 1000"),
    "twice": ([_box, _tube], [_box, _box, _tube], None, "'box': written twice"),
    "twice, renamed": ([_box, _tube], [_box, lambda: _box("copy"), _tube], None, "written twice"),
    "moved, renamed": ([_box], [lambda: _box("other", 0.5)], None, r"'box' \(read back as 'other'\): centre off by"),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_fault_is_found_and_named(tmp_path, fault):
    source, result, change, reason = FAULTS[fault]
    found = check(*_files(tmp_path, [make() for make in source], [make() for make in result], change=change))
    assert found.verdict == FAILED, str(found)
    assert len(found.reasons) == 1 and re.search(reason, found.reasons[0]), str(found)


def _same(*places):
    return [_box("same", at) for at in places]


def test_solids_of_one_name_that_cannot_be_told_apart_are_said_to_be_a_group(tmp_path):
    result = check(*_files(tmp_path, _same(0.0, 5.0, 9.0), _same(0.0, 5.5, 9.5)))
    assert result.verdict == FAILED
    assert result.reasons == ["'same': 2 instead of 2 solids, compared as a group: centre off by 0.5 m"]


def test_solids_of_one_name_moved_apart_are_found_though_they_agree_together(tmp_path):
    result = check(*_files(tmp_path, _same(0.0, 9.0), _same(-1.0, 10.0)))
    assert result.verdict == FAILED, str(result)
    assert "the same together, but not one by one" in result.reasons[0]


def test_one_wrong_solid_among_several_of_one_name_is_told_apart():
    solids = [read_back.Solid("same", 6.0, (x, 0.0, 0.0), 22.0) for x in (0.0, 9.0, 18.0)]
    faults, _ = read_back.compare(solids, [read_back.Solid("same", 5.0, (0.0, 0.0, 0.0)), solids[1]])
    assert faults == ["'same': volume off by -16.667% (5 instead of 6 m3)", "'same': missing"]


def test_a_solid_that_lost_its_name_is_compared_by_place_and_size():
    def solids(name, volume):
        return [read_back.Solid(f"{name}{i}", volume, (5.0 * i, 0.0, 0.0), 22.0) for i in range(3)]

    lost = [
        read_back.Solid(name, s.volume, s.centre) for name, s in zip(("COMPOUND", "", "COMPOUND"), solids("s", 6.0))
    ]
    assert read_back.compare(solids("s", 6.0), lost) == ([], [])
    lost[1].volume = 5.0
    assert read_back.compare(solids("s", 6.0), lost)[0] == [
        "'s1' (read back as ''): volume off by -16.667% (5 instead of 6 m3)"
    ]


def test_touching_solids_of_one_name_written_as_one_are_compared_together():
    halves = [read_back.Solid("wall", 1.0, (x, 0.0, 0.0), 6.0) for x in (0.5, 1.5)]
    faults, notes = read_back.compare(halves, [read_back.Solid("wall", 2.0, (1.0, 0.0, 0.0))])
    assert faults == [] and notes == ["2 solids 'wall' compared as a group, read back as 1"]


def test_a_solid_that_is_not_in_the_source_fails_when_all_of_the_source_is_known(tmp_path):
    added = check(*_files(tmp_path, [_box()], [_box(), _tube()]))
    assert added.verdict == FAILED, str(added)
    assert added.reasons == ["'tube': not in the source (0.0728849 m3)"]


def test_a_solid_that_something_not_compared_can_explain_is_a_note(tmp_path):
    def cone():
        return ada.PrimCone("cone", (6, 0, 0), (6, 0, 2), 0.5)

    result = check(*_files(tmp_path, [_box(), cone()], [_box(), cone()]))
    assert result.verdict == PASSED and "1 more in the STEP file, not compared" in result.notes, str(result)

    halves = [read_back.Solid("wall", 1.0, (x, 0.0, 0.0), 6.0) for x in (0.5, 1.5)]
    found = [read_back.Solid("wall", 2.0, (1.0, 0.0, 0.0)), read_back.Solid("other", 9.0, (7.0, 0.0, 0.0))]
    faults, notes = read_back.compare(halves, found, all_known=True)
    assert faults == [] and "1 more in the STEP file, not compared" in notes


# -- never passed without a comparison ----------------------------------------------------------------- #
def test_a_source_without_a_solid_to_compare_is_not_checked(tmp_path):
    def cone():
        return [ada.PrimCone("cone", (6, 0, 0), (6, 0, 2), 0.5)]

    result = check(*_files(tmp_path, cone(), cone()))
    assert (result.verdict, result.compared, result.total) == (NOT_CHECKED, 0, 1)


def test_a_file_of_many_solids_is_not_checked(tmp_path, monkeypatch):
    files = _files(tmp_path, [_box(), _tube()], [_box()])
    monkeypatch.setattr(read_back, "MAX_SOLIDS", 1)
    result = check(*files)
    assert result.verdict == NOT_CHECKED and "2 solids; files of more than 1 are not read" in str(result)


def test_the_check_runs_in_a_process_of_its_own(tmp_path):
    ifc, step = _files(tmp_path, [_box(), _tube()], [_box()])
    assert read_back_ifc_to_step(ifc, step).reasons == ["'tube': missing"]
    late = read_back_ifc_to_step(ifc, step, time_limit_s=0.01)
    assert (late.verdict, late.reasons) == (NOT_CHECKED, ["not finished in 0.01 s, while starting"])
    gone = read_back_ifc_to_step(ifc, tmp_path / "no.step")
    assert gone.verdict == NOT_CHECKED and "reading the STEP file: FileNotFoundError" in gone.reasons[0]


def _runs(pid_file) -> bool:
    try:
        return b"sleep" in pathlib.Path(f"/proc/{pid_file.read_text()}/cmdline").read_bytes()
    except OSError:
        return False


@pytest.mark.skipif(not pathlib.Path("/proc/self/status").exists(), reason="the memory is read from /proc")
@pytest.mark.parametrize("limits, why", [((60, 1), "needs more than 0 MB"), ((2, 1 << 40), "not finished in 2 s")])
def test_a_process_over_a_limit_is_ended(tmp_path, monkeypatch, limits, why):
    pid_file, started = tmp_path / "pid", []
    memory_of = read_back._memory_of

    def once_it_runs(pid):  # so that there is a process to end
        started.append(pid_file.exists() and bool(pid_file.read_text()) and _runs(pid_file))
        return memory_of(pid) if started[-1] else 0

    monkeypatch.setattr(read_back, "_memory_of", once_it_runs)
    code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)  # sleep"
    said = read_back._run_watched([sys.executable, "-c", code, str(pid_file)], None, *limits)[0]
    assert said == why and started[-1]
    assert not _runs(pid_file)


@pytest.mark.skipif(not pathlib.Path("/proc/self/status").exists(), reason="the memory is read from /proc")
def test_a_check_that_needs_more_memory_is_not_checked(tmp_path):
    result = read_back_ifc_to_step(*_files(tmp_path, [_box()], [_box()]), memory_limit=1)
    assert (result.verdict, result.reasons) == (NOT_CHECKED, ["needs more than 0 MB, while starting"])


def test_the_check_runs_where_there_is_no_proc(tmp_path, monkeypatch):
    monkeypatch.setattr(read_back, "_memory_of", lambda pid: 0)
    assert read_back_ifc_to_step(*_files(tmp_path, [_box()], [_box()]), memory_limit=1).verdict == PASSED


# -- files that cannot be read -------------------------------------------------------------------------- #
HEADER = (
    "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\n"
)
UNREADABLE = {
    "empty": lambda text: "",
    "cut in half": lambda text: text[: len(text) // 2],
    "without its end": lambda text: text[:-20],
    "no STEP": lambda text: "plain text",
    "no data": lambda text: HEADER + "DATA;\nENDSEC;\nEND-ISO-10303-21;\n",
    "a broken number": lambda text: text[: len(text) // 2] + "\n#1=COLOUR_RGB('',-,-,-);",
}


@pytest.mark.parametrize("fault", UNREADABLE)
def test_a_file_the_kernel_cannot_read_fails(tmp_path, fault):
    result = check(*_files(tmp_path, [_box()], [_box()], change=UNREADABLE[fault]))
    assert result.verdict == FAILED, str(result)
    assert result.reasons[0].startswith("the CAD kernel cannot read the file: ")


@pytest.mark.parametrize("source", ["nothing to compare", "unreadable", "too many"])
def test_an_unreadable_file_fails_whatever_the_source_is(tmp_path, monkeypatch, source):
    ifc, step = _files(tmp_path, [ada.PrimCone("cone", (6, 0, 0), (6, 0, 2), 0.5), _box()], [_box()])
    if source == "unreadable":
        ifc.write_text("plain text")
    elif source == "too many":
        monkeypatch.setattr(read_back, "MAX_SOLIDS", 1)
    else:
        _model(ada.PrimCone("cone", (6, 0, 0), (6, 0, 2), 0.5)).to_ifc(ifc)
    assert check(ifc, step).verdict == NOT_CHECKED
    step.write_text("")
    assert check(ifc, step).verdict == FAILED
    if source != "too many":  # that limit is one of this process only
        assert read_back_ifc_to_step(ifc, step).verdict == FAILED


ERRORS = [
    MemoryError(),
    ImportError("no kernel"),
    OSError("disk"),
    NotImplementedError("this build has none"),
    RuntimeError("filesystem error: no space left"),
    RuntimeError("std::bad_alloc"),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_an_error_that_says_nothing_of_the_file_is_not_checked(tmp_path, monkeypatch, error):
    def raises(path):
        raise error

    files = _files(tmp_path, [_box()], [_box()])
    monkeypatch.setattr(read_back, "solids_of_step", raises)
    result = check(*files)
    assert result.verdict == NOT_CHECKED and "reading the STEP file: " in result.reasons[0]


def test_a_full_disk_is_not_an_unreadable_file(tmp_path, monkeypatch):
    files = _files(tmp_path, [_box()], [_box()], change=lambda text: text[:-20])
    monkeypatch.setattr(read_back.shutil, "disk_usage", lambda path: SimpleNamespace(free=100))
    assert check(*files).verdict == NOT_CHECKED


def test_an_error_in_the_source_is_not_checked(tmp_path, monkeypatch):
    def raises(ifc_file):
        raise RuntimeError("cannot measure")

    files = _files(tmp_path, [_box()], [_box()])
    monkeypatch.setattr(read_back, "solids_of_ifc", raises)
    stages = []
    result = check(*files, on_stage=stages.append)
    assert (result.verdict, result.reasons) == (NOT_CHECKED, ["reading the IFC file: RuntimeError: cannot measure"])
    assert stages == ["reading the STEP file", "reading the IFC file"]


def test_the_end_of_the_process_is_said_with_its_stage(tmp_path, monkeypatch, capsys):
    files = _files(tmp_path, [_box()], [_box()])
    read_back._main(*map(str, files))
    out = capsys.readouterr().out
    out = out[: out.index(f"{read_back._STAGE}comparing them")]  # it ends while it reads the source
    for why, code, said in (
        ("", -11, "the check ended with signal 11, while reading the IFC file: no message"),
        ("needs more than 9 MB", -9, "needs more than 9 MB, while reading the IFC file"),
    ):
        monkeypatch.setattr(read_back, "_run_watched", lambda *args, why=why, code=code: (why, code, out, ""))
        result = read_back_ifc_to_step(*files)
        assert (result.verdict, result.reasons) == (NOT_CHECKED, [said])


# -- what the reader lists beside the products ------------------------------------------------------------ #
def _by_hand(path, *products, coloured=(), placed=False, at=None):
    """A STEP file of ``(name, places of its unit cubes)``, the cubes of the products in ``coloured`` with a colour
    each, and one face as well. ``placed``: each product twice in an assembly; ``at``: once, those named, at that place.
    """
    step = StepByHand()
    context = step.context()
    top = step.part("top", [], context, "SHAPE_REPRESENTATION") if placed else None
    styles = []
    for name, places in products:
        solids = []
        for x in places:
            faces = step.box_faces((x, 0, 0))
            solids.append(step.solid(faces))
            if name in coloured:
                styles += [step.colour(solids[-1], (1, 0, 0)), step.colour(faces[0], (0, 1, 0))]
        part = step.part(name, solids, context)
        if placed:
            step.place(top, part)
            step.place(top, part, at=(0, 5, 0))
        elif at and name in at:  # in an assembly after it: the reader lists the products in this order
            step.place(step.part("top", [], context, "SHAPE_REPRESENTATION"), part, at=at[name])
    if styles:
        step.add(f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({','.join(styles)}),{context})")
    return step.write(path)


def _cubes(name, *places, y=0):
    return [ada.PrimBox(name, (x, y, 0), (x + 1, y + 1, 1)) for x in places]


def _against_cubes(folder, step, *cubes):
    _model(*cubes).to_ifc(folder / "source.ifc")
    return check(folder / "source.ifc", step)


def test_coloured_parts_of_a_product_are_no_copies(tmp_path):
    step = _by_hand(tmp_path / "a.step", ("n", (0, 3, 6)), coloured="n")
    result = _against_cubes(tmp_path, step, *_cubes("n", 0, 3, 6))
    assert (result.verdict, result.compared, result.notes) == (PASSED, 3, []), str(result)


@pytest.mark.parametrize("coloured", ["", "n"])
def test_a_copy_right_after_a_product_of_several_solids_is_found(tmp_path, coloured):
    step = _by_hand(tmp_path / "a.step", ("n", (0, 3)), ("copy", (0,)), coloured=coloured)
    result = _against_cubes(tmp_path, step, *_cubes("n", 0, 3))
    assert (result.verdict, result.reasons) == (FAILED, ["'copy': written twice"])


def test_a_nameless_copy_is_noted(tmp_path):
    step = _by_hand(tmp_path / "a.step", ("n", (0, 3)), ("", (0,)))
    result = _against_cubes(tmp_path, step, *_cubes("n", 0, 3))
    assert "the STEP file states 3 solids, 2 were read" in result.notes, str(result)


def test_a_nameless_product_placed_elsewhere_is_no_coloured_part(tmp_path):
    step = _by_hand(tmp_path / "a.step", ("n", (0, 3)), ("", (0,)), coloured=("n",), at={"": (0, 20, 0)})
    result = _against_cubes(tmp_path, step, *_cubes("n", 0, 3))
    assert (result.verdict, result.reasons) == (FAILED, ["'': not in the source (1 m3)"]), str(result)
    assert result.notes == []  # the coloured parts are told by their identity


def test_coloured_parts_of_a_placed_product_are_no_copies_but_noted(tmp_path):
    step = _by_hand(tmp_path / "a.step", ("n", (0, 3)), coloured="n", placed=True)
    result = _against_cubes(tmp_path, step, *_cubes("n", 0, 3), *_cubes("n", 0, 3, y=5))
    assert (result.verdict, result.compared) == (PASSED, 4), str(result)
    assert result.notes == ["4 without a name taken for parts of the product before them, not for copies"]


@pytest.mark.parametrize("label", ["", "same"])
@pytest.mark.parametrize("placed", [False, True])
def test_a_coloured_face_does_not_stand_for_a_solid(tmp_path, monkeypatch, label, placed):
    """Whether the reader gives the face the name of its solid or none."""
    from ada.cad import StepShapeData, active_backend

    backend = active_backend()
    read = backend.read_step_shapes

    def named(data, unit):
        return [StepShapeData(d.shape, d.name or label) for d in read(data, unit)]

    monkeypatch.setattr(type(backend), "read_step_shapes", lambda self, data, unit: named(data, unit))
    step = _by_hand(tmp_path / "a.step", ("same", (0,)), coloured=("same",), placed=placed)
    solids, others, _ = read_back.solids_of_step(step)
    assert len(solids) == (2 if placed else 1) and others == {}
    there = [read_back.Solid("same", 1.0, s.centre, 6.0) for s in solids]
    missing = read_back.Solid("same", 1.0, (30.0, 0.0, 0.0), 6.0)
    assert read_back.compare([*there, missing], solids, others)[0] == ["'same': missing"]


def test_what_is_there_instead_explains_as_many_solids_as_it_is():
    want = [read_back.Solid("same", 1.0 + x, (x, 0.0, 0.0), 6.0) for x in (0.0, 5.0)]
    others = {"same": ["loose faces, not a solid"]}
    assert read_back.compare(want, [], others)[0] == ["'same': loose faces, not a solid", "'same': missing"]
    moved = read_back.Solid("", 6.0, (7.0, 0.0, 0.0))
    assert read_back.compare(want, [moved], others)[0] == [
        "'same': loose faces, not a solid",
        "'same' (read back as ''): centre off by 2 m",
    ]


# -- several body representations -------------------------------------------------------------------------- #
@pytest.mark.parametrize("sub", [False, True])
@pytest.mark.parametrize("fault", [False, True])
def test_a_drawn_body_before_the_solid_one_is_passed_over(tmp_path, sub, fault):
    import ifcopenshell

    ifc, step = _files(tmp_path, [_box(), _tube()], [_box(at=0.5) if fault else _box(), _tube()])
    f = ifcopenshell.open(ifc)
    origin = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0.0, 0.0)))
    context = f.createIfcGeometricRepresentationContext(None, "Plan", 2, 1e-6, origin)
    if sub:
        context = f.createIfcGeometricRepresentationSubContext(
            "Body", None, None, None, None, None, context, None, "PLAN_VIEW", None
        )
    line = f.createIfcPolyline([f.createIfcCartesianPoint(p) for p in ((0.0, 0.0), (1.0, 0.0))])
    drawn = f.createIfcShapeRepresentation(context, "Body", None, [f.createIfcGeometricCurveSet([line])])
    shape = next(p for p in f.by_type("IfcBuildingElementProxy") if p.Name == "box").Representation
    shape.Representations = [drawn, *shape.Representations]
    f.write(ifc)
    result = check(ifc, step)
    assert (result.verdict, result.compared, result.total) == (FAILED if fault else PASSED, 2, 2), str(result)


def test_a_solid_in_two_body_representations_is_one_and_two_solids_are_two(tmp_path):
    import ifcopenshell

    ifc, step = _files(tmp_path, [_box(), _tube()], [_box(), _tube()])
    f = ifcopenshell.open(ifc)
    named = {p.Name: p.Representation for p in f.by_type("IfcProduct")}
    body = next(r for r in named["box"].Representations if r.RepresentationIdentifier == "Body")

    def again(items):
        return f.createIfcShapeRepresentation(body.ContextOfItems, "Body", body.RepresentationType, items)

    named["box"].Representations = [*named["box"].Representations, again(body.Items)]
    f.write(ifc)
    assert (result := check(ifc, step)).verdict == PASSED and result.total == 2, str(result)

    at = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 9.0, 0.0)))
    named["box"].Representations = [body, again([f.createIfcBlock(at, 1.0, 1.0, 1.0)])]
    f.write(ifc)
    assert check(ifc, step).reasons == ["'box': missing"]


def test_the_items_of_a_body_count_towards_the_limit(tmp_path, monkeypatch):
    import ifcopenshell

    ifc, step = _files(tmp_path, [_box()], [_box()])
    f = ifcopenshell.open(ifc)
    body = next(r for r in f.by_type("IfcShapeRepresentation") if r.RepresentationIdentifier == "Body")
    at = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 9.0, 0.0)))
    body.Items = [*body.Items, f.createIfcBlock(at, 1.0, 1.0, 1.0)]
    f.write(ifc)
    monkeypatch.setattr(read_back, "MAX_SOLIDS", 1)
    assert check(ifc, step).reasons == ["2 solids; files of more than 1 are not read"]


def test_openings_do_not_count_towards_the_limit(tmp_path, monkeypatch):
    def plates():
        made = [ada.Plate(f"plate{y}", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(0, y, 0)) for y in (0, 5)]
        for plate, y in zip(made, (0, 5)):
            # Flat: the corners a round hole is written with depend on what was tessellated before in the process.
            plate.add_boolean(ada.PrimBox("hole", (0.8, y + 0.3, -1), (1.2, y + 0.7, 1)))
        return made

    files = _files(tmp_path, plates(), plates())
    assert files[0].read_text().upper().count("IFCOPENINGELEMENT(") == 2
    monkeypatch.setattr(read_back, "MAX_SOLIDS", 3)
    result = check(*files)
    assert (result.verdict, result.compared, result.total) == (PASSED, 2, 2), str(result)


# -- openings ---------------------------------------------------------------------------------------------- #
#: name -> the profile of an opening
OPENINGS = {
    "a polygon of 16 points": lambda m: _drawn_circle(m, 16),
    "a polygon of 12 points": lambda m: _drawn_circle(m, 12),
    "a half turn": lambda m: m.indexed([(-0.25, 0), (0.25, 0), (0, 0.25)], (1, 2), (-2, 3, 1)),
    "a rounded rectangle": lambda m: m.profile("IfcRoundedRectangleProfileDef", XDim=0.6, YDim=0.4, RoundingRadius=0.1),
    **{name: OUTLINES[name][0] for name in ("circle of two arcs", "circle as a composite curve")},
    "slot as a composite curve": OUTLINES["slot as a composite curve"][0],
}


def _converted(folder, profile, host=None, opened=True):
    """A moved and turned slab, on a moved and turned storey, with an opening, and the STEP file a worker makes of it;
    without ``opened`` it is made of the slab without the opening."""
    from ada.comms.rest.converters.step_stream import _via_ifc_to_step

    def write(name, cut):
        model = _Model(STOREYS["moved and turned"])
        slab = (host or _Model.slab)(model, PLACES["turned"])
        if cut:
            model.opening(slab, model.extruded(profile(model), *THROUGH, at=(1.2, 1.2)))
        return model.write(folder / name)

    ifc, step = write("source.ifc", True), folder / "result.step"
    made = _via_ifc_to_step(ifc if opened else write("closed.ifc", False), lambda *a, **k: None)
    step.write_bytes(made.read_bytes())
    made.unlink()
    return ifc, step


@pytest.mark.parametrize("name", OPENINGS)
def test_an_opening_that_is_cut_passes_and_one_that_is_lost_fails(tmp_path, name):
    result = check(*_converted(tmp_path, OPENINGS[name]))
    assert (result.verdict, result.compared, result.total) == (PASSED, 1, 1), str(result)

    lost = check(*_converted(tmp_path, OPENINGS[name], opened=False))
    assert lost.verdict == FAILED and "volume off by +" in lost.reasons[0], str(lost)


def test_an_opening_the_reader_leaves_out_fails(tmp_path):
    def ellipse(model):
        return model.profile("IfcEllipseProfileDef", SemiAxis1=0.3, SemiAxis2=0.2)

    result = check(*_converted(tmp_path, ellipse))
    assert result.verdict == FAILED and "volume off by +" in result.reasons[0], str(result)


def test_a_polygon_is_no_circle_where_the_body_is_read_with_its_openings_cut_out(tmp_path):
    def boxes(model, place):
        return _two_boxes(model, place, gap=1)

    result = check(*_converted(tmp_path, OPENINGS["a polygon of 16 points"], boxes))
    assert (result.verdict, result.compared) == (PASSED, 2), str(result)


# -- bodies with operations of their own, and walls -------------------------------------------------------- #
def _block(file, start, end, width=0.3):
    return file.extruded([(start, 0), (end, 0), (end, width), (start, width)])


def _clipped(file, first):
    plane = file.f.createIfcPlane(file.axes((0, 0, 2)))
    half = file.f.createIfcHalfSpaceSolid(plane, False)
    return file.f.createIfcBooleanClippingResult("DIFFERENCE", first, half)


def _with_hole(file, first):
    return file.f.createIfcBooleanResult("DIFFERENCE", first, file.extruded(HOLE, 1, file.axes((0, 0, 1))))


def _joined(file, first, second):
    return file.f.createIfcBooleanResult("UNION", first, second)


#: name -> the items of a body, and those of the body with an operation of it lost, and how many
#: solids it is
OWN_OPERATIONS = {
    "a clip": (lambda f: [_clipped(f, _block(f, 0, 4))], lambda f: [_block(f, 0, 4)], 1),
    "a hole": (lambda f: [_with_hole(f, _block(f, 0, 4))], lambda f: [_block(f, 0, 4)], 1),
    "a union": (lambda f: [_joined(f, _block(f, 0, 2), _block(f, 1, 4))], lambda f: [_block(f, 0, 2)], 1),
    "a clip of what is united": (
        lambda f: [_joined(f, _block(f, 0, 2), _clipped(f, _block(f, 2, 4)))],
        lambda f: [_joined(f, _block(f, 0, 2), _block(f, 2, 4))],
        1,
    ),
    "a hole in what is taken off": (
        lambda f: [f.f.createIfcBooleanResult("DIFFERENCE", _block(f, 0, 4), _with_hole(f, _block(f, 0.5, 3)))],
        lambda f: [f.f.createIfcBooleanResult("DIFFERENCE", _block(f, 0, 4), _block(f, 0.5, 3))],
        3,  # both ends, and what the hole leaves
    ),
}
#: name -> the items of a wall, those of the wall with a part of it lost, and how many solids it is read as
WALLS = {
    "a Wall": (lambda f: [f.extruded(BESIDE)], lambda f: [f.extruded(MITRED)], 1),
    "mitred": (lambda f: [f.extruded(MITRED)], lambda f: [f.extruded(BESIDE)], 1),
    "clipped": OWN_OPERATIONS["a clip"],
    "two solids apart": (lambda f: [_block(f, 0, 1), _block(f, 2.5, 4)], lambda f: [_block(f, 0, 1)], 2),
    "two solids that touch": (lambda f: [_block(f, 0, 2), _block(f, 2, 4)], lambda f: [_block(f, 0, 2)], 1),
    "two solids that overlap": (lambda f: [_block(f, 0, 2.5), _block(f, 2, 4)], lambda f: [_block(f, 0, 2.5)], 1),
    "one solid in another": (lambda f: [_block(f, 0, 4), _block(f, 1, 2, 0.2)], lambda f: [_block(f, 1, 2, 0.2)], 1),
}


def _by_the_reader(folder, name, items, kind, profile=None):
    """An IFC file of one product, with an opening of ``profile`` through it, and the STEP file the reader and the
    B-rep writer make of it."""
    file = _File()
    if kind == "IfcWall":
        made = file.wall(*items(file))
    else:
        made = file.product(kind, items(file), file.placed())
        file.rooted("IfcRelContainedInSpatialStructure", RelatedElements=[made], RelatingStructure=file.storey)
    if profile is not None:
        across = file.axes((0.6, 1, 0.8), (0, -1, 0))
        file.opening(made, file.extruded(profile, 2, across))
    folder = folder / name
    folder.mkdir()
    ifc = file.write(folder)
    ada.from_ifc(ifc).to_stp(folder / "result.step")
    return ifc, folder / "result.step"


def _passes_and_fails_with_a_part_lost(folder, whole, less, kind, solids, profile=None):
    source, right = _by_the_reader(folder, "whole", whole, kind, profile)
    result = check(source, right)
    assert (result.verdict, result.compared, result.total) == (PASSED, solids, solids), str(result)
    lost = check(source, _by_the_reader(folder, "less", less, kind, profile)[1])
    assert lost.verdict == FAILED, str(lost)
    assert "volume off by" in lost.reasons[0] or "missing" in lost.reasons[0], str(lost)


@pytest.mark.parametrize("name", OWN_OPERATIONS)
def test_a_body_with_its_own_operations_passes_and_one_that_lost_one_fails(tmp_path, name):
    whole, less, solids = OWN_OPERATIONS[name]
    _passes_and_fails_with_a_part_lost(tmp_path, whole, less, "IfcBuildingElementProxy", solids)


@pytest.mark.parametrize("profile", [None, _ring(16, 0.25)], ids=["whole", "with a polygon read as a circle"])
@pytest.mark.parametrize("name", WALLS)
def test_a_wall_passes_and_one_that_lost_a_part_fails(tmp_path, name, profile):
    whole, less, solids = WALLS[name]
    _passes_and_fails_with_a_part_lost(tmp_path, whole, less, "IfcWall", solids, profile)


def test_a_wall_with_a_solid_that_cannot_be_built_is_not_compared(tmp_path, monkeypatch, pinned_backend):
    def raises(self, op, a, b):
        raise RuntimeError("no result")

    ifc, step = _by_the_reader(tmp_path, "whole", WALLS["two solids that overlap"][0], "IfcWall")
    monkeypatch.setattr(type(pinned_backend), "boolean", raises)
    result = check(ifc, step)
    assert (result.verdict, result.compared, result.total) == (NOT_CHECKED, 0, 2), str(result)
    assert "2 not compared: part of a union that cannot be built here" in result.notes
