"""The Python writers and ``from_step`` name the solids of a STEP file that no reader takes."""

import logging

import pytest

import ada
from ada.cadit.step.write import _solid_source
from ada.config import logger
from ada.fem.formats import conversion_report

from .box_with_more import EXTRUDED, box_file, findings_of, reads_every_solid


@pytest.fixture
def warnings():
    """WARNING messages of adapy's logger (it does not propagate, so caplog cannot see them), without the lines the
    conversion report logs for its findings."""
    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING and not record.getMessage().startswith("["):
                messages.append(record.getMessage())

    handler = _Collect()
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)


# --------------------------------------------------------------------------- the census of the Python route


def test_the_census_counts_the_solids_nobody_reads(tmp_path):
    path = tmp_path / "a.stp"
    path.write_text(
        "#1=EXTRUDED_FACE_SOLID('',#90,#91,1.);\n#2=REVOLVED_FACE_SOLID_WITH_TRIM_CONDITIONS('',#90,#91);\n"
        "#3=SOLID_WITH_STEPPED_ROUND_HOLE('',#1);\n#4=RIGHT_ANGULAR_WEDGE('',#9,1.,1.,1.,1.);\n"
        "#5=CSG_SOLID('',#4);\n#6=ELLIPSOID('',#9,1.,1.,1.);\n#7=SPHERE('',1.,#9);\n"
        "#8=BOOLEAN_RESULT('',.UNION.,#6,#7);\n#10=MAPPED_ITEM('',#11,#12);\n#13=BLOCK('',#9,1.,1.,1.);\n"
        "#14=SOLID_WITH_WRONG_NUMBER_OF_VOIDS('',#1);\n"
    )
    census = _solid_source.step_root_census(path)
    assert census == {
        "EXTRUDED_FACE_SOLID": 1,
        "REVOLVED_FACE_SOLID_WITH_TRIM_CONDITIONS": 1,
        "SOLID_WITH_STEPPED_ROUND_HOLE": 1,
        "CSG_SOLID": 1,
        "BOOLEAN_RESULT": 1,
        "BLOCK": 1,
    }
    assert census.mapped_items == 1 and census.in_csg == {"RIGHT_ANGULAR_WEDGE": 1}
    assert _solid_source.roots_nobody_reads(census).keys() == census.keys() - {"CSG_SOLID", "BOOLEAN_RESULT", "BLOCK"}


def test_what_nobody_reads_is_no_reason_to_read_the_file_again():
    from ada.cadit.step.read.native_reader import NativeReadStats

    census = {"MANIFOLD_SOLID_BREP": 1, "EXTRUDED_FACE_SOLID": 1}
    losses = _solid_source.native_losses(NativeReadStats(buffers=1), census)
    assert (losses.total, losses.unread) == (1, {"EXTRUDED_FACE_SOLID": 1})
    assert not losses.python_reader_may_recover()
    # A build that yields a buffer for it reads it
    assert _solid_source.native_losses(NativeReadStats(buffers=2), census).total == 0


@pytest.mark.parametrize(
    ("more", "not_indexed", "unread"),
    [
        (0, {"BLOCK": 1, "SPHERE": 2}, {"RIGHT_ANGULAR_WEDGE": 1}),
        (1, {"BLOCK": 1, "SPHERE": 1}, {"RIGHT_ANGULAR_WEDGE": 1}),
        (2, {"BLOCK": 1}, {"RIGHT_ANGULAR_WEDGE": 1}),
        (3, {"BLOCK or RIGHT_ANGULAR_WEDGE": 1}, {}),
        (4, {}, {}),
    ],
)
def test_the_spheres_a_later_build_yields_hide_no_other_solid(more, not_indexed, unread):
    from ada.cadit.step.read.native_reader import NativeReadStats

    census = _solid_source.RootCensus({"MANIFOLD_SOLID_BREP": 1, "SPHERE": 2, "BLOCK": 1, "RIGHT_ANGULAR_WEDGE": 1})
    losses = _solid_source.native_losses(NativeReadStats(buffers=1 + more), census)
    assert (losses.skipped, losses.not_indexed, losses.unread) == (0, not_indexed, unread)


# --------------------------------------------------------------------------- the readers and the conversion


@pytest.mark.parametrize("native", [True, False])
def test_the_python_writer_names_the_solids_it_does_not_read(tmp_path, monkeypatch, warnings, native):
    """With either reader below it."""
    if native and not _solid_source.native_available():
        pytest.skip("adacpp has no STEP reader")
    monkeypatch.setattr(_solid_source, "native_available", lambda: native)
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    reads = native and reads_every_solid()
    source = box_file(tmp_path / "a.stp", EXTRUDED)
    with conversion_report.collect() as report:
        assert stream_step_to_step(source, tmp_path / "out.stp")["emitted"] == 1 + reads
    if reads:
        assert not findings_of(report) and not warnings
        return
    assert findings_of(report) == {("omitted", "EXTRUDED_FACE_SOLID"): 1}
    assert len(warnings) == 1 and "1 EXTRUDED_FACE_SOLID" in warnings[0]


def test_from_step_names_the_solids_it_does_not_read(tmp_path, warnings):
    model = ada.from_step(box_file(tmp_path / "a.stp", EXTRUDED))
    reads = reads_every_solid()
    assert len(list(model.get_all_physical_objects())) == 1 + reads
    assert len([w for w in warnings if "1 EXTRUDED_FACE_SOLID" in w]) == (not reads)


@pytest.mark.parametrize("native", [True, False])
def test_the_python_writer_and_an_open_shell(tmp_path, monkeypatch, warnings, native):
    if native and not _solid_source.native_available():
        pytest.skip("adacpp has no STEP reader")
    monkeypatch.setattr(_solid_source, "native_available", lambda: native)
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    source, out = box_file(tmp_path / "a.stp", open_=True), tmp_path / "out.stp"
    assert "OPEN_SHELL(" in source.read_text()
    stream_step_to_step(source, out)
    became_a_solid = "MANIFOLD_SOLID_BREP(" in out.read_text()
    assert len([w for w in warnings if "written as a closed solid" in w]) == became_a_solid
    assert became_a_solid or not warnings


def test_what_a_csg_solid_wraps_is_lost_or_not():
    lost = _solid_source.left_out_by_native
    around_a_boolean = _solid_source.RootCensus({"BOOLEAN_RESULT": 1, "CSG_SOLID": 1}, in_csg={"BOOLEAN_RESULT": 1})
    assert lost(around_a_boolean) == {}
    around_a_block = _solid_source.RootCensus({"BLOCK": 1, "CSG_SOLID": 1}, in_csg={"BLOCK": 1})
    assert lost(around_a_block) == {"BLOCK": 1}
    around_a_wedge = _solid_source.RootCensus({"CSG_SOLID": 1}, in_csg={"RIGHT_ANGULAR_WEDGE": 1})
    assert lost(around_a_wedge) == {"RIGHT_ANGULAR_WEDGE": 1}
    assert lost(_solid_source.RootCensus({"CSG_SOLID": 1}, in_csg={"": 1})) == {"CSG_SOLID": 1}


def test_the_python_ifc_writer_counts_a_csg_solid_of_a_primitive_nobody_reads(tmp_path):
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    more = "#9101=RIGHT_ANGULAR_WEDGE('',#9004,1.,1.,1.,0.5);\n#9102=CSG_SOLID('',#9101);\n"
    stats = stream_step_to_ifc(box_file(tmp_path / "a.stp", more), tmp_path / "a.ifc")
    assert (stats["emitted"], stats["skipped"]) == (1, 1)
