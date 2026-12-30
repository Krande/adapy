"""The native STEP reader never loses a root without a record, and ``auto`` hands the file to the
pure-Python reader when the native one cannot read all of it.

The native stream reports nothing about the roots it passes over, so the file's root statements
are counted and set against what the stream yielded. The fallback decisions are tested with a fake
stream (no adacpp needed); the last tests run the real native reader where adacpp is installed."""

import logging
import pathlib
import re

import pytest

import ada
from ada import Beam, Plate, Section
from ada.cadit.ngeom.serialize import serialize_geometries
from ada.cadit.step.read import native_reader
from ada.cadit.step.read.native_reader import (
    NativeReadStats,
    native_adacpp_step_available,
)
from ada.cadit.step.read.stream_reader import StepStreamUnsupported, stream_read_step
from ada.cadit.step.write import _solid_source
from ada.config import logger as ada_logger
from ada.fem.formats import conversion_report

needs_native = pytest.mark.skipif(not native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable")


@pytest.fixture
def warnings():
    """WARNING records of adapy's logger (it does not propagate, so caplog cannot see them)."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                records.append(record)

    handler = _Collect()
    ada_logger.addHandler(handler)
    try:
        yield records
    finally:
        ada_logger.removeHandler(handler)


def _losses(records) -> list[str]:
    return [r.getMessage() for r in records if "native STEP reader left out" in r.getMessage()]


@pytest.fixture
def two_solids(tmp_path):
    """A STEP file of two B-rep solids, ``pl`` and ``box``."""
    out = tmp_path / "two.stp"
    pl = Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    box = Beam("box", (0, 0, 0), (0, 0, 3), Section("box", from_str="BG300x200x10x20"))
    (ada.Assembly("m") / (ada.Part("pp") / [pl, box])).to_stp(out, writer="stream")
    assert _solid_source.step_root_census(out) == {"MANIFOLD_SOLID_BREP": 2}
    return out


def _fake_native(monkeypatch, src, keep):
    """A native stream over ``src`` that yields only the solids named in ``keep``; the names it was asked for."""
    blobs = [
        (serialize_geometries([(str(g.id), g.geometry)]), str(g.id), g.color, [], [])
        for g in stream_read_step(src, local_pool=False)
        if g.id in keep
    ]
    calls = []

    def _stream(path):
        calls.append(path)
        yield from blobs

    monkeypatch.setattr(_solid_source, "native_available", lambda: True)
    monkeypatch.setattr(native_reader, "native_adacpp_step_available", lambda: True)
    monkeypatch.setattr(native_reader, "native_stream_read_step_blobs", _stream)
    return calls


# --------------------------------------------------------------------------- the root census


def test_census_counts_root_statements_only(tmp_path):
    src = tmp_path / "c.stp"
    src.write_text(
        "DATA;\n"
        "#1=MANIFOLD_SOLID_BREP('a',#9);\n"
        "#2 = MANIFOLD_SOLID_BREP ('b',#9);\n"
        "#3=BREP_WITH_VOIDS('c',#9,(#8));\n"
        "#4=GEOMETRIC_CURVE_SET('w',(#7));\n"
        "#5=BLOCK('blk',#6,1.,1.,1.);\n"
        "#6=PRODUCT('not a root: MANIFOLD_SOLID_BREP(x) = text','',$,(#1));\n"
        "#7=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#1),#2);\n"
        "ENDSEC;\n"
    )
    census = _solid_source.step_root_census(src)
    assert census == {"MANIFOLD_SOLID_BREP": 2, "BREP_WITH_VOIDS": 1, "GEOMETRIC_CURVE_SET": 1, "BLOCK": 1}
    assert _solid_source.roots_native_cannot_read(census) == {"BLOCK": 1, "GEOMETRIC_CURVE_SET": 1}


def test_census_is_the_same_whatever_the_chunk_size(tmp_path, monkeypatch):
    src = tmp_path / "big.stp"
    src.write_text(
        "".join(
            f"#{i} = MANIFOLD_SOLID_BREP('s{i}',#{i + 1});\n#{i + 1}=CLOSED_SHELL('',());\n" for i in range(1, 801, 2)
        )
    )
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 1024)
    assert _solid_source.step_root_census(src) == {"MANIFOLD_SOLID_BREP": 400}
    assert _solid_source.step_root_census(tmp_path / "missing.stp") is None


def test_curve_set_roots_are_found_in_a_file_of_any_size(tmp_path, monkeypatch):
    """The wireframe roots of a large file send it to the Python reader too: the census has no size limit."""
    src = tmp_path / "wire.stp"
    src.write_text("#1=MANIFOLD_SOLID_BREP('a',#9);\n" + " " * 4096 + "\n#4=GEOMETRIC_CURVE_SET('w',(#7));\n")
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 512)
    assert _solid_source.step_has_curve_set_roots(src, size_limit=100) is False  # the bounded check gives up
    assert _solid_source.roots_native_cannot_read(_solid_source.step_root_census(src)) == {"GEOMETRIC_CURVE_SET": 1}


# --------------------------------------------------------------------------- iter_from_step(auto)


def test_auto_gives_the_python_reader_a_try_when_native_yields_nothing(two_solids, monkeypatch, warnings):
    calls = _fake_native(monkeypatch, two_solids, keep=())

    assert sorted(g.id for g in ada.iter_from_step(two_solids)) == ["box", "pl"]

    assert calls == [two_solids]
    (message,) = _losses(warnings)
    assert "2 root(s) it could not resolve" in message and "2 MANIFOLD_SOLID_BREP" in message
    assert "pure-Python reader" in message


@pytest.mark.parametrize("undecodable", [False, True])
def test_a_native_read_that_was_given_up_is_not_in_the_report(two_solids, monkeypatch, tmp_path, undecodable):
    """The pure-Python reader reads the file whole, so the result lacks nothing."""
    import ada.cadit.ngeom.deserialize as deserialize
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    calls = _fake_native(monkeypatch, two_solids, keep=("pl", "box") if undecodable else ())
    if undecodable:
        monkeypatch.setattr(deserialize, "deserialize_geometries", lambda blob: [])

    with conversion_report.collect() as report:
        stats = stream_step_to_step(two_solids, tmp_path / "out.stp")

    assert calls and (stats["emitted"], stats["skipped"], stats["not_read"]) == (2, 0, {})
    assert report.findings == []


@pytest.mark.parametrize("keep", [(), ("pl",)])
def test_an_import_that_the_python_reader_completes_reports_nothing(two_solids, monkeypatch, keep):
    _fake_native(monkeypatch, two_solids, keep=keep)
    with conversion_report.collect() as report:
        assert _shape_names(ada.from_step(two_solids, reader="kernel_free")) == ["box", "pl"]
    assert report.findings == []


@pytest.mark.parametrize("by", ["writer", "import"])
def test_a_root_that_neither_reader_takes_is_reported_once(two_solids, monkeypatch, tmp_path, by):
    """The pure-Python reader passes over a statement with a blank in its number, and says nothing."""
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    text, n = re.subn(r"#(\d+)(\s*=\s*MANIFOLD_SOLID_BREP\('box')", r"# \1\2", two_solids.read_text())
    assert n == 1
    two_solids.write_text(text)
    _fake_native(monkeypatch, two_solids, keep=())

    with conversion_report.collect() as report:
        if by == "writer":
            stats = stream_step_to_step(two_solids, tmp_path / "out.stp")
            assert (stats["emitted"], stats["not_read"]) == (1, {"STEP root": 1})
        else:
            assert _shape_names(ada.from_step(two_solids, reader="kernel_free")) == ["pl"]
    (finding,) = report.findings
    assert (finding.kind, finding.stage, finding.count) == ("omitted", "python step reader", 1)


def test_auto_uses_the_python_reader_for_roots_native_does_not_read(two_solids, monkeypatch, warnings):
    calls = _fake_native(monkeypatch, two_solids, keep=("pl", "box"))
    monkeypatch.setattr(_solid_source, "step_root_census", lambda path: {"MANIFOLD_SOLID_BREP": 2, "BLOCK": 1})

    assert sorted(g.id for g in ada.iter_from_step(two_solids)) == ["box", "pl"]

    assert calls == []  # the native reader was never started
    assert _losses(warnings) == []


def test_auto_counts_and_reports_what_native_passed_over_mid_stream(two_solids, monkeypatch, warnings):
    _fake_native(monkeypatch, two_solids, keep=("pl",))

    with conversion_report.collect() as report:
        assert [g.id for g in ada.iter_from_step(two_solids)] == ["pl"]

    (message,) = _losses(warnings)
    assert "left out 1 of the roots" in message and str(two_solids) in message
    (finding,) = report.of_kind("omitted")
    assert finding.count == 1 and finding.stage == "native step reader"


def test_a_complete_native_read_reports_nothing(two_solids, monkeypatch, warnings):
    _fake_native(monkeypatch, two_solids, keep=("pl", "box"))

    with conversion_report.collect() as report:
        assert sorted(g.id for g in ada.iter_from_step(two_solids)) == ["box", "pl"]

    assert _losses(warnings) == [] and report.findings == []


def test_forced_native_reports_the_kinds_it_does_not_read(two_solids, monkeypatch, warnings):
    _fake_native(monkeypatch, two_solids, keep=("pl", "box"))
    monkeypatch.setattr(_solid_source, "step_root_census", lambda path: {"MANIFOLD_SOLID_BREP": 2, "SPHERE": 3})

    with conversion_report.collect() as report:
        assert len(list(ada.iter_from_step(two_solids, reader="native"))) == 2

    (message,) = _losses(warnings)
    assert "3 root(s) of kinds it does not read (3 SPHERE)" in message
    assert [(f.keyword, f.count) for f in report.of_kind("omitted")] == [("SPHERE", 3)]


def test_buffers_that_decode_to_nothing_are_counted(two_solids, monkeypatch, warnings):
    _fake_native(monkeypatch, two_solids, keep=("pl", "box"))
    import ada.cadit.ngeom.deserialize as deserialize

    real = deserialize.deserialize_geometries
    seen = []

    def _second_is_empty(blob):
        seen.append(blob)
        return [] if len(seen) == 2 else real(blob)

    monkeypatch.setattr(deserialize, "deserialize_geometries", _second_is_empty)
    stats = NativeReadStats()

    assert len(list(native_reader.native_stream_read_step(two_solids, stats))) == 1

    assert (stats.buffers, stats.undecodable) == (2, 1)
    (message,) = _losses(warnings)
    assert "1 buffer(s) that decoded to no geometry" in message


# --------------------------------------------------------------------------- Part.read_step_file


def _shape_names(a) -> list[str]:
    return sorted(s.name for s in a.get_all_physical_objects())


@pytest.mark.parametrize("reader", ["auto", "kernel_free"])
def test_a_partial_native_read_is_redone_by_the_python_reader(two_solids, monkeypatch, warnings, reader):
    calls = _fake_native(monkeypatch, two_solids, keep=("pl",))

    a = ada.from_step(two_solids, reader=reader)

    assert calls and _shape_names(a) == ["box", "pl"]
    (message,) = _losses(warnings)
    assert "left out 1 of the roots" in message and "pure-Python reader" in message


def test_forced_native_keeps_its_partial_read_and_says_so(two_solids, monkeypatch, warnings):
    _fake_native(monkeypatch, two_solids, keep=("pl",))

    a = ada.from_step(two_solids, reader="native")

    assert _shape_names(a) == ["pl"]
    (message,) = _losses(warnings)
    assert "missing from the model" in message


def test_a_file_with_roots_only_native_reads_keeps_the_native_result(two_solids, monkeypatch, warnings):
    """The Python reader would lose the swept-disk roots in turn, so it is not a way back to a whole model."""
    _fake_native(monkeypatch, two_solids, keep=("pl",))
    monkeypatch.setattr(
        _solid_source, "step_root_census", lambda path: {"MANIFOLD_SOLID_BREP": 1, "SWEPT_DISK_SOLID": 1}
    )

    a = ada.from_step(two_solids, reader="auto")

    assert _shape_names(a) == ["pl"]
    assert len(_losses(warnings)) == 1


# --------------------------------------------------------------------------- the real native reader


@needs_native
@pytest.mark.adacpp
def test_native_reads_every_root_of_a_supported_file(two_solids, warnings):
    stats = NativeReadStats()
    assert sorted(g.id for g in native_reader.native_stream_read_step(two_solids, stats)) == ["box", "pl"]
    assert (stats.buffers, stats.undecodable, stats.empty) == (2, 0, 0)
    assert sorted(g.id for g in ada.iter_from_step(two_solids)) == ["box", "pl"]
    assert _shape_names(ada.from_step(two_solids)) == ["box", "pl"]
    assert _losses(warnings) == []


@needs_native
@pytest.mark.adacpp
def test_native_yields_one_buffer_per_root_statement_of_the_sample_files():
    """The census counts what the native stream indexes: on whole files the two agree."""
    samples = pathlib.Path(__file__).resolve().parents[4] / "files" / "step_files"
    for name in ("as1-oc-214.stp", "flat_plate_abaqus_10x10_m_wColors.stp"):
        src = samples / name
        stats = NativeReadStats()
        n = sum(1 for _ in native_reader.native_stream_read_step(src, stats, report=False))
        losses = _solid_source.native_losses(stats, _solid_source.step_root_census(src))
        assert losses.total == 0 and n == sum(losses.native_roots.values()) > 0


@needs_native
@pytest.mark.adacpp
def test_native_solid_without_a_shell_is_counted(two_solids, warnings):
    text = two_solids.read_text()
    broken, n = re.subn(r"(MANIFOLD_SOLID_BREP\('box',)#\d+", r"\1$", text)
    assert n == 1
    two_solids.write_text(broken)
    stats = NativeReadStats()

    list(native_reader.native_stream_read_step(two_solids, stats))

    assert stats.buffers == 2 and stats.undecodable + stats.empty == 1
    (message,) = _losses(warnings)
    assert "left out 1 of the roots" in message


@needs_native
@pytest.mark.adacpp
def test_auto_reads_wireframe_roots_with_the_python_reader(tmp_path, two_solids, monkeypatch):
    """With adacpp installed, a file with a curve-set root never reaches the native stream."""
    src = tmp_path / "wire.stp"
    src.write_text(
        two_solids.read_text().replace("ENDSEC;\nEND-ISO", "#999990=GEOMETRIC_CURVE_SET('w',());\nENDSEC;\nEND-ISO")
    )
    assert _solid_source.roots_native_cannot_read(_solid_source.step_root_census(src)) == {"GEOMETRIC_CURVE_SET": 1}

    def _never(path, *a, **kw):
        raise AssertionError("the native reader was started on a file with roots it does not read")

    monkeypatch.setattr(native_reader, "native_stream_read_step", _never)
    try:
        ids = [g.id for g in ada.iter_from_step(src)]
    except StepStreamUnsupported:
        return  # the strict Python reader refused the empty curve set: raised, not dropped
    assert {"box", "pl"} <= set(ids)
