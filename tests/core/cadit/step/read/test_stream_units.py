"""Per-representation length-unit resolution in the streaming STEP reader.

Mixed-unit files (some CAD systems author sub-assemblies in metres inside an
mm file) must be scaled per representation, else parts in a non-global unit are
mis-sized — e.g. metre-context fasteners in an mm file shrink 1000x and
tessellate to near-zero-area slivers.
"""

import pytest

from ada.cadit.step.read import stream_reader as sr
from ada.cadit.step.read.stream_reader import (
    _COMPLEX,
    _Enum,
    _Rec,
    _Ref,
    _representation_length_scale,
    _si_unit_length_scale,
    _unit_length_scale,
    detect_step_length_unit_scale,
)


def test_si_unit_length_scale_from_enums():
    assert _si_unit_length_scale([_Enum("MILLI"), _Enum("METRE")]) == 0.001
    assert _si_unit_length_scale([_Enum("CENTI"), _Enum("METRE")]) == 0.01
    assert _si_unit_length_scale([None, _Enum("METRE")]) == 1.0  # $ prefix -> base metre
    assert _si_unit_length_scale([_Enum("MILLI"), _Enum("RADIAN")]) is None  # not a length unit


def test_unit_length_scale_complex_and_plain():
    pool = {
        1: _Rec(_COMPLEX, {"LENGTH_UNIT": [], "SI_UNIT": [_Enum("MILLI"), _Enum("METRE")]}),
        2: _Rec("SI_UNIT", [None, _Enum("METRE")]),
        3: _Rec(_COMPLEX, {"LENGTH_UNIT": [], "CONVERSION_BASED_UNIT": ["INCH"]}),
    }
    assert _unit_length_scale(pool.get, 1) == 0.001
    assert _unit_length_scale(pool.get, 2) == 1.0
    assert _unit_length_scale(pool.get, 3) == 0.0254


def test_representation_length_scale_uses_own_context():
    # rep -> GEOMETRIC_REPRESENTATION_CONTEXT(+GLOBAL_UNIT_ASSIGNED_CONTEXT) -> metre unit
    pool = {
        10: _Rec(_COMPLEX, {"LENGTH_UNIT": [], "SI_UNIT": [None, _Enum("METRE")]}),
        20: _Rec(
            _COMPLEX,
            {
                "GEOMETRIC_REPRESENTATION_CONTEXT": [3],
                "GLOBAL_UNIT_ASSIGNED_CONTEXT": [[_Ref(10)]],
            },
        ),
        # ADVANCED_BREP_SHAPE_REPRESENTATION('', (items), context)
        30: _Rec("ADVANCED_BREP_SHAPE_REPRESENTATION", ["", [_Ref(99)], _Ref(20)]),
    }
    assert _representation_length_scale(pool.get, 30) == 1.0


def test_representation_length_scale_none_when_no_unit():
    pool = {30: _Rec("ADVANCED_BREP_SHAPE_REPRESENTATION", ["", [_Ref(99)]])}
    assert _representation_length_scale(pool.get, 30) is None


def _step_with_unit_at_end(tmp_path, unit_stmt: str, pad_bytes: int) -> str:
    # A STEP file whose LENGTH_UNIT record sits at the very END of the DATA section,
    # past a large body — the real-world layout (e.g. ~99.7% into a 778 MB reference file)
    # that made the old whole-file mmap.find fault the entire file into RSS.
    head = "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
    body = "".join(f"#{i}=CARTESIAN_POINT('p',(0.,0.,0.));\n" for i in range(1, pad_bytes // 40 + 2))
    tail = unit_stmt + "\nENDSEC;\nEND-ISO-10303-21;\n"
    p = tmp_path / "unit_at_end.step"
    p.write_text(head + body + tail)
    return str(p)


def test_detect_unit_scale_pread_finds_unit_at_end(tmp_path):
    # mm (0.001), inch conversion (0.0254), metre ($ prefix -> 1.0), and absent -> 1.0.
    # pad past several pread chunks so the chunk-boundary stitching is exercised.
    pad = 5 << 20  # ~5 MiB body, several 1 MiB pread chunks before the unit
    mm = _step_with_unit_at_end(tmp_path, "#9=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );", pad)
    assert detect_step_length_unit_scale(mm) == 0.001

    inch = _step_with_unit_at_end(
        tmp_path,
        "#9=( CONVERSION_BASED_UNIT('INCH',#10) LENGTH_UNIT() NAMED_UNIT(#11) );",
        pad,
    )
    assert detect_step_length_unit_scale(inch) == 0.0254

    metre = _step_with_unit_at_end(tmp_path, "#9=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );", pad)
    assert detect_step_length_unit_scale(metre) == 1.0


def test_detect_unit_scale_pretty_printed_spaced_record(tmp_path):
    # Some exporters pretty-print the unit record with a space between the keyword and its
    # arg list: ``SI_UNIT ( .MILLI., .METRE. )`` / ``CONVERSION_BASED_UNIT ( 'INCH', ... )``.
    # The fast pread regex scan must tolerate that whitespace, else an mm file falls through
    # to the ``assuming metres`` default and the whole model is read 1000x too large.
    pad = 5 << 20
    mm = _step_with_unit_at_end(
        tmp_path, "#9 = ( LENGTH_UNIT ( ) NAMED_UNIT ( * ) SI_UNIT ( .MILLI., .METRE. ) );", pad
    )
    assert detect_step_length_unit_scale(mm) == 0.001

    inch = _step_with_unit_at_end(
        tmp_path, "#9 = ( CONVERSION_BASED_UNIT ( 'INCH', #10 ) LENGTH_UNIT ( ) NAMED_UNIT ( #11 ) );", pad
    )
    assert detect_step_length_unit_scale(inch) == 0.0254


def test_detect_unit_scale_absent_returns_one(tmp_path):
    p = tmp_path / "no_unit.step"
    p.write_text("ISO-10303-21;\nDATA;\n#1=CARTESIAN_POINT('p',(0.,0.,0.));\nENDSEC;\n")
    assert detect_step_length_unit_scale(str(p)) == 1.0


def test_detect_unit_scale_needle_across_chunk_boundary(tmp_path, monkeypatch):
    # Force a tiny scan chunk so "LENGTH_UNIT" straddles a chunk boundary, exercising the
    # tail-stitch path; and a tiny statement-read window for good measure.
    monkeypatch.setattr(sr, "_UNIT_SCAN_CHUNK", 13, raising=True)
    monkeypatch.setattr(sr, "_PREAD_CHUNK", 8, raising=True)
    p = _step_with_unit_at_end(tmp_path, "#9=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) );", 1 << 10)
    assert detect_step_length_unit_scale(p) == 0.01


# --------------------------------------------------------------------------- #
# Global length-unit selection + conversion-based units resolved from their measure.
# Mirrors adacpp's tests/step/test_step_reader.cpp ``test_length_units``.
# --------------------------------------------------------------------------- #
_TRI_SOLID = (
    "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
    "#1=CARTESIAN_POINT('',(0.,0.,0.));\n#2=CARTESIAN_POINT('',(1.,0.,0.));\n#3=CARTESIAN_POINT('',(0.,1.,0.));\n"
    "#11=VERTEX_POINT('',#1);\n#12=VERTEX_POINT('',#2);\n#13=VERTEX_POINT('',#3);\n"
    "#20=DIRECTION('',(1.,0.,0.));\n#21=DIRECTION('',(0.,0.,1.));\n#30=VECTOR('',#20,1.);\n#31=LINE('',#1,#30);\n"
    "#41=EDGE_CURVE('',#11,#12,#31,.T.);\n#42=EDGE_CURVE('',#12,#13,#31,.T.);\n#43=EDGE_CURVE('',#13,#11,#31,.T.);\n"
    "#51=ORIENTED_EDGE('',*,*,#41,.T.);\n#52=ORIENTED_EDGE('',*,*,#42,.T.);\n#53=ORIENTED_EDGE('',*,*,#43,.T.);\n"
    "#60=EDGE_LOOP('',(#51,#52,#53));\n#61=FACE_OUTER_BOUND('',#60,.T.);\n#70=AXIS2_PLACEMENT_3D('',#1,#21,#20);\n"
    "#71=PLANE('',#70);\n#80=ADVANCED_FACE('tri',(#61),#71,.T.);\n#90=CLOSED_SHELL('',(#80));\n"
    "#100=MANIFOLD_SOLID_BREP('solid',#90);\n"
)
_TAIL = "ENDSEC;\nEND-ISO-10303-21;\n"


def _unit_fixture(tmp_path, units: str, *, context: bool = True) -> str:
    s = _TRI_SOLID + units
    if context:
        s += (
            "#506=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.));\n"
            "#509=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#505,#506))"
            "REPRESENTATION_CONTEXT('Context','3D'));\n"
            "#300=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#100),#509);\n"
        )
    p = tmp_path / "units.stp"
    p.write_text(s + _TAIL)
    return str(p)


_UNIT_CASES = {
    "si_mm": ("#505=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n", 1e-3, False),
    "si_mm_named_first_spaced": ("#505= ( NAMED_UNIT(*) LENGTH_UNIT() SI_UNIT ( .MILLI. , .METRE. ) );\n", 1e-3, False),
    "si_dollar_metre": ("#505=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n", 1.0, False),
    "si_cm": ("#505=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.CENTI.,.METRE.));\n", 1e-2, False),
    "simple_si_mm": ("#505=SI_UNIT(*,.MILLI.,.METRE.);\n", 1e-3, False),
    "conversion_based_mm": (
        "#505= (CONVERSION_BASED_UNIT('MILLIMETRE',#528)LENGTH_UNIT()NAMED_UNIT(#531));\n"
        "#528=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.0),#545);\n"
        "#531=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
        "#545= (NAMED_UNIT(#531)LENGTH_UNIT()SI_UNIT(.MILLI.,.METRE.));\n",
        1e-3,
        True,
    ),
    "inch_base_mm_lower_id": (
        "#504=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
        "#503=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#504);\n"
        "#505=(CONVERSION_BASED_UNIT('INCH',#503)LENGTH_UNIT()NAMED_UNIT(#531));\n"
        "#531=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n",
        0.0254,
        True,
    ),
    "inch_length_unit_first_metre_base": (
        "#505=(LENGTH_UNIT()NAMED_UNIT(*)CONVERSION_BASED_UNIT('INCH',#900));\n"
        "#900=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.0254),#901);\n"
        "#901=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n",
        0.0254,
        True,
    ),
    "foot_inch_mm_recursive": (
        "#505=(CONVERSION_BASED_UNIT('FOOT',#900)LENGTH_UNIT()NAMED_UNIT(*));\n"
        "#900=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(12.),#901);\n"
        "#901=(CONVERSION_BASED_UNIT('INCH',#902)LENGTH_UNIT()NAMED_UNIT(*));\n"
        "#902=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#903);\n"
        "#903=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n",
        0.3048,
        True,
    ),
    "custom_named_unit": (
        "#505=(CONVERSION_BASED_UNIT('decimetre-ish',#900)LENGTH_UNIT()NAMED_UNIT(*));\n"
        "#900=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(100.),#901);\n"
        "#901=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n",
        0.1,
        True,
    ),
    "inch_dangling_measure_name_fallback": (
        "#505=(CONVERSION_BASED_UNIT('INCH',#900)LENGTH_UNIT()NAMED_UNIT(*));\n",
        0.0254,
        True,
    ),
    "two_contexts_geometry_context_wins": (
        "#502=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n"
        "#507=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#502,#506))"
        "REPRESENTATION_CONTEXT('Other','3D'));\n"
        "#505=(CONVERSION_BASED_UNIT('INCH',#900)LENGTH_UNIT()NAMED_UNIT(*));\n"
        "#900=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#901);\n"
        "#901=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n",
        0.0254,
        True,
    ),
}


@pytest.mark.parametrize("case", list(_UNIT_CASES))
def test_global_length_unit(tmp_path, case):
    units, want, conversion_based = _UNIT_CASES[case]
    p = _unit_fixture(tmp_path, units)
    assert detect_step_length_unit_scale(p) == pytest.approx(want, rel=1e-12)
    assert sr.step_length_unit_is_conversion_based(p) is conversion_based


def test_global_length_unit_without_context_skips_conversion_base(tmp_path):
    """No representation context: the bare unit records decide, and the SI base of a
    conversion-based unit (lower id here) is not mistaken for the model unit."""
    p = _unit_fixture(
        tmp_path,
        "#504=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
        "#503=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#504);\n"
        "#505=(CONVERSION_BASED_UNIT('INCH',#503)LENGTH_UNIT()NAMED_UNIT(*));\n",
        context=False,
    )
    assert detect_step_length_unit_scale(p) == pytest.approx(0.0254, rel=1e-12)
    assert sr.step_length_unit_is_conversion_based(p)


def test_global_length_unit_records_across_chunk_boundaries(tmp_path, monkeypatch):
    """The inch case with a tiny scan chunk, so heads straddle chunk boundaries."""
    monkeypatch.setattr(sr, "_UNIT_SCAN_CHUNK", 7, raising=True)
    monkeypatch.setattr(sr, "_PREAD_CHUNK", 8, raising=True)
    units, want, _ = _UNIT_CASES["foot_inch_mm_recursive"]
    assert detect_step_length_unit_scale(_unit_fixture(tmp_path, units)) == pytest.approx(want, rel=1e-12)


def test_unit_length_scale_resolves_conversion_measure():
    """The per-representation path follows the measure too (custom name, recursion)."""
    pool = {
        1: _Rec(_COMPLEX, {"LENGTH_UNIT": [], "NAMED_UNIT": [], "SI_UNIT": [_Enum("MILLI"), _Enum("METRE")]}),
        2: _Rec("LENGTH_MEASURE_WITH_UNIT", [25.4, _Ref(1)]),
        3: _Rec(_COMPLEX, {"CONVERSION_BASED_UNIT": ["my inch", _Ref(2)], "LENGTH_UNIT": [], "NAMED_UNIT": []}),
        4: _Rec("LENGTH_MEASURE_WITH_UNIT", [12.0, _Ref(3)]),
        5: _Rec(_COMPLEX, {"LENGTH_UNIT": [], "CONVERSION_BASED_UNIT": ["custom foot", _Ref(4)]}),
    }
    assert _unit_length_scale(pool.get, 3) == pytest.approx(0.0254)
    assert _unit_length_scale(pool.get, 5) == pytest.approx(0.3048)
