"""The root census counts roots, not statements, so a complete native read is never taken for a partial one.

The operands of a ``BOOLEAN_RESULT`` are solids written as statements of their own; the native
reader yields the boolean tree and not its operands. Counting every statement made each file with
CSG booleans look as if roots had been skipped. A solid inside a ``BREP_WITH_VOIDS`` file, or one
used by several representations and mapped items, is one statement and one root either way.

The census tests need no adacpp; the ones marked ``adacpp`` set it against the real native stream."""

import logging
import re

import pytest

import ada
from ada import Beam, Plate, Section
from ada.cadit.step.read import native_reader
from ada.cadit.step.read.native_reader import (
    NativeReadStats,
    native_adacpp_step_available,
)
from ada.cadit.step.write import _solid_source
from ada.config import logger as ada_logger

needs_native = pytest.mark.skipif(not native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable")

_HEAD = (
    "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('x','',(''),(''),'','','');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
)
_TAIL = "ENDSEC;\nEND-ISO-10303-21;\n"


def _profile(base: int, x0: float, y0: float, w: float, h: float) -> str:
    pts = [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]
    lines = [f"#{base + i}=CARTESIAN_POINT('',({x},{y}));\n" for i, (x, y) in enumerate(pts)]
    refs = ",".join(f"#{base + i}" for i in (0, 1, 2, 3, 0))
    lines.append(f"#{base + 4}=POLYLINE('',({refs}));\n")
    lines.append(f"#{base + 5}=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#{base + 4});\n")
    return "".join(lines)


_COMMON = (
    "#1=CARTESIAN_POINT('',(0.,0.,0.));\n#2=DIRECTION('',(0.,0.,1.));\n#3=DIRECTION('',(1.,0.,0.));\n"
    "#4=AXIS2_PLACEMENT_3D('',#1,#2,#3);\n"
    + _profile(10, 0.0, 0.0, 4.0, 4.0)
    + _profile(20, 1.0, 1.0, 1.0, 1.0)
    + _profile(30, 3.0, 3.0, 2.0, 2.0)
    + _profile(40, 10.0, 10.0, 1.0, 1.0)
)


def _extrusion(sid: int, name: str, profile: int) -> str:
    return f"#{sid}=EXTRUDED_AREA_SOLID('{name}',#{profile},#4,#2,1.);\n"


_THREE = _extrusion(100, "e1", 15) + _extrusion(101, "e2", 25) + _extrusion(102, "e3", 35)
# (e1 - e2) + e3: a boolean whose first operand is a boolean
_NESTED = (
    "#110=BOOLEAN_RESULT('inner',.DIFFERENCE.,#100,#101);\n#111 = BOOLEAN_RESULT ( 'outer', .UNION., #110 , #102 ) ;\n"
)
_FREE = _extrusion(103, "free", 45)


@pytest.fixture
def warnings():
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


def _write(tmp_path, name: str, data: str):
    path = tmp_path / name
    path.write_text(_HEAD + _COMMON + data + _TAIL)
    return path


@pytest.fixture
def two_solids_text(tmp_path) -> str:
    out = tmp_path / "two.stp"
    pl = Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    box = Beam("box", (0, 0, 0), (0, 0, 3), Section("box", from_str="BG300x200x10x20"))
    (ada.Assembly("m") / (ada.Part("pp") / [pl, box])).to_stp(out, writer="stream")
    return out.read_text()


def _with_voids(text: str) -> str:
    """``box`` as a BREP_WITH_VOIDS whose one void is an oriented shell over ``pl``'s shell."""
    pl_shell = re.search(r"MANIFOLD_SOLID_BREP\('pl',(#\d+)\)", text).group(1)
    text, n = re.subn(r"MANIFOLD_SOLID_BREP\(('box'),(#\d+)\)", r"BREP_WITH_VOIDS(\1,\2,(#999001))", text)
    assert n == 1
    return text.replace("ENDSEC;\nEND-ISO", f"#999001=ORIENTED_CLOSED_SHELL('',*,{pl_shell},.F.);\nENDSEC;\nEND-ISO")


def _shared_solid(text: str) -> str:
    """``box`` in a second shape representation, itself placed twice through mapped items."""
    box = re.search(r"#(\d+)\s*=\s*MANIFOLD_SOLID_BREP\('box'", text).group(1)
    ctx = re.search(r"ADVANCED_BREP_SHAPE_REPRESENTATION\('[^']*',\([^)]*\),(#\d+)\)", text).group(1)
    extra = (
        f"#999010=ADVANCED_BREP_SHAPE_REPRESENTATION('again',(#{box}),{ctx});\n"
        "#999011=REPRESENTATION_MAP(#999012,#999010);\n#999012=AXIS2_PLACEMENT_3D('',#999013,$,$);\n"
        "#999013=CARTESIAN_POINT('',(0.,0.,0.));\n"
        "#999014=MAPPED_ITEM('m1',#999011,#999012);\n#999015=MAPPED_ITEM('m2',#999011,#999012);\n"
        f"#999016=SHAPE_REPRESENTATION('inst',(#999014,#999015),{ctx});\n"
    )
    return text.replace("ENDSEC;\nEND-ISO", extra + "ENDSEC;\nEND-ISO")


# --------------------------------------------------------------------------- the census alone


def test_boolean_operands_are_not_roots(tmp_path):
    census = _solid_source.step_root_census(_write(tmp_path, "nested.stp", _THREE + _NESTED))
    assert census == {"BOOLEAN_RESULT": 1}
    assert census.statements == {"EXTRUDED_AREA_SOLID": 3, "BOOLEAN_RESULT": 2}
    assert census.operands == 4 and census.exact


def test_a_solid_beside_the_boolean_is_still_a_root(tmp_path):
    census = _solid_source.step_root_census(_write(tmp_path, "free.stp", _THREE + _NESTED + _FREE))
    assert census == {"BOOLEAN_RESULT": 1, "EXTRUDED_AREA_SOLID": 1}


def test_operands_defined_after_the_boolean_and_shared_by_two(tmp_path):
    data = (
        "#110=BOOLEAN_RESULT('b1',.DIFFERENCE.,#100,#101);\n#111=BOOLEAN_RESULT('b2',.DIFFERENCE.,#102,#101);\n"
        + _THREE
    )
    census = _solid_source.step_root_census(_write(tmp_path, "shared.stp", data))
    assert census == {"BOOLEAN_RESULT": 2} and census.operands == 3


def test_a_name_with_commas_quotes_and_parentheses_does_not_hide_the_operands(tmp_path):
    data = _THREE + "#110=BOOLEAN_RESULT('it''s (a, b), #999',.DIFFERENCE.,#100,#101);\n"
    census = _solid_source.step_root_census(_write(tmp_path, "name.stp", data))
    assert census == {"BOOLEAN_RESULT": 1, "EXTRUDED_AREA_SOLID": 1}


def test_operands_are_subtracted_across_chunk_boundaries(tmp_path, monkeypatch):
    filler = "".join(f"#{i}=CARTESIAN_POINT('',(0.,0.,{i}.));\n" for i in range(1000, 1400))
    data = _extrusion(100, "e1", 15) + filler + _extrusion(101, "e2", 25) + filler.replace("#1", "#2") + _NESTED
    data += _extrusion(102, "e3", 35) + _FREE
    path = _write(tmp_path, "chunks.stp", data)
    whole = _solid_source.step_root_census(path)
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 8192)
    assert _solid_source.step_root_census(path) == whole == {"BOOLEAN_RESULT": 1, "EXTRUDED_AREA_SOLID": 1}


def test_voids_and_shared_solids_count_once(two_solids_text, tmp_path):
    voids = tmp_path / "voids.stp"
    voids.write_text(_with_voids(two_solids_text))
    assert _solid_source.step_root_census(voids) == {"MANIFOLD_SOLID_BREP": 1, "BREP_WITH_VOIDS": 1}
    shared = tmp_path / "shared.stp"
    shared.write_text(_shared_solid(two_solids_text))
    assert _solid_source.step_root_census(shared) == {"MANIFOLD_SOLID_BREP": 2}


def test_a_boolean_too_long_to_read_makes_the_census_inexact_and_nothing_is_inferred(tmp_path, warnings):
    long_name = "n" * (_solid_source._CENSUS_OVERLAP + _solid_source._CENSUS_CHUNK)
    data = _THREE + f"#110=BOOLEAN_RESULT('{long_name}',.DIFFERENCE.,#100,#101);\n"
    path = _write(tmp_path, "long.stp", data)
    census = _solid_source.step_root_census(path)
    assert census.exact is False

    stats = NativeReadStats(buffers=2)  # the boolean and e3; the census could not tell e1 and e2 are operands
    losses = _solid_source.report_native_losses(path, stats, census)

    assert losses.skipped == 0 and losses.skipped_unknown and losses.total == 0
    assert not losses.python_reader_may_recover()
    assert _losses(warnings) == []


def test_a_root_that_really_is_skipped_is_still_caught(tmp_path, warnings):
    path = _write(tmp_path, "free.stp", _THREE + _NESTED + _FREE)
    census = _solid_source.step_root_census(path)

    losses = _solid_source.report_native_losses(path, NativeReadStats(buffers=1), census)

    assert losses.skipped == 1
    (message,) = _losses(warnings)
    assert "1 root(s) it could not resolve" in message


# --------------------------------------------------------------------------- against the native stream


def _native_read(path):
    stats = NativeReadStats()
    ids = sorted(str(g.id) for g in native_reader.native_stream_read_step(path, stats))
    return ids, stats


@needs_native
@pytest.mark.adacpp
@pytest.mark.parametrize(
    "data, roots",
    [
        (_THREE + _NESTED, ["outer"]),
        (_THREE + _NESTED + _FREE, ["free", "outer"]),
        (_extrusion(100, "e1", 15) + _FREE, ["e1", "free"]),
    ],
    ids=["nested-boolean", "boolean-and-free-solid", "extrusions-only"],
)
def test_native_yields_one_buffer_per_counted_root_of_a_boolean_file(tmp_path, warnings, data, roots):
    path = _write(tmp_path, "b.stp", data)

    ids, stats = _native_read(path)

    assert ids == roots
    census = _solid_source.step_root_census(path)
    assert sum(census.values()) == stats.buffers == len(roots)
    assert _solid_source.native_losses(stats, census).total == 0
    assert _losses(warnings) == []


@needs_native
@pytest.mark.adacpp
def test_auto_reads_a_boolean_file_natively_without_a_fallback(tmp_path, monkeypatch, warnings):
    path = _write(tmp_path, "b.stp", _THREE + _NESTED + _FREE)

    def _never(*a, **kw):
        raise AssertionError("the pure-Python reader was given a file the native reader read whole")

    monkeypatch.setattr(_solid_source, "_python_solids", _never)
    assert sorted(str(g.id) for g in ada.iter_from_step(path)) == ["free", "outer"]
    assert _losses(warnings) == []


@needs_native
@pytest.mark.adacpp
@pytest.mark.parametrize("variant", [_with_voids, _shared_solid], ids=["brep-with-voids", "solid-used-twice"])
def test_voids_and_shared_solids_read_natively_without_a_fallback(
    two_solids_text, tmp_path, monkeypatch, warnings, variant
):
    path = tmp_path / "v.stp"
    path.write_text(variant(two_solids_text))
    from ada.cadit.step.read import stream_reader

    ids, stats = _native_read(path)
    assert ids == ["box", "pl"] and stats.buffers == sum(_solid_source.step_root_census(path).values()) == 2

    python_calls = []
    real = stream_reader.stream_read_step
    monkeypatch.setattr(stream_reader, "stream_read_step", lambda *a, **kw: python_calls.append(a) or real(*a, **kw))
    if variant is _shared_solid:  # adacpp's reader does not place what a mapped item places
        path.write_text(re.sub(r"#\d+=MAPPED_ITEM\([^;]*;\n", "", path.read_text()).replace("(#999014,#999015)", "()"))
    a = ada.from_step(path, reader="kernel_free")
    assert sorted(s.name for s in a.get_all_physical_objects()) == ["box", "pl"]
    assert python_calls == [] and _losses(warnings) == []


@needs_native
@pytest.mark.adacpp
def test_native_solid_lost_beside_a_boolean_is_caught(tmp_path, warnings):
    """A free extrusion whose profile the native reader cannot build, in a file with a boolean."""
    data = _THREE + _NESTED + _FREE.replace("#45,", "#1,")  # a point is not a profile
    path = _write(tmp_path, "lost.stp", data)

    ids, stats = _native_read(path)

    losses = _solid_source.native_losses(stats, _solid_source.step_root_census(path))
    assert losses.total == 1, (ids, stats)
    assert len(_losses(warnings)) == 1
