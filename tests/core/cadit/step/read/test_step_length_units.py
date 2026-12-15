"""``from_step`` honours the STEP file's declared length unit on every reader path.

The fixtures under ``files/step_files/length_units`` hold one model -- a box, an extruded
pentagon profile, and a box placed twice through non-identity assembly transforms
(ITEM_DEFINED_TRANSFORMATION, 90 degrees about z plus a translation) -- written in metres
(``SI_UNIT($,.METRE.)``), in millimetres (``SI_UNIT(.MILLI.,.METRE.)``) and in inches (a
``CONVERSION_BASED_UNIT``). The streaming readers yield coordinates as written, so before
the fix a millimetre file read 1000x too large through the default reader; the OCC/OCAF
readers already converted to metres.
"""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.base.units import Units
from ada.config import Config

UNIT_FILES = {"m": "step_units_m.stp", "mm": "step_units_mm.stp", "inch": "step_units_inch.stp"}
# World bounds (metres) of the placed model, as authored in the metre file.
EXPECTED_BOUNDS = np.array([[-2.1, 0.0, 0.0], [3.0, 4.3, 2.9]])
READERS = ("auto", "stream", "tolerant", "native", "kernel_free", "occ")


def _skip_unavailable(reader: str) -> None:
    if reader == "native":
        from ada.cadit.step.read.native_reader import native_adacpp_step_available

        if not native_adacpp_step_available():
            pytest.skip("adacpp native STEP reader not available")
    if reader == "occ":
        try:
            from ada.cad.doc import active_doc_backend

            active_doc_backend()
        except Exception as exc:  # noqa: BLE001 - no OCAF document backend installed
            pytest.skip(f"no OCAF document backend: {exc}")


def _bounds(a: ada.Assembly) -> np.ndarray:
    return np.asarray(a.to_trimesh_scene().bounds)


@pytest.fixture
def unit_files(example_files):
    root = example_files / "step_files" / "length_units"
    return {u: root / f for u, f in UNIT_FILES.items()}


@pytest.fixture(params=[True, False], ids=["lazy", "eager"])
def shape_store_mode(request, monkeypatch):
    monkeypatch.setenv("ADA_CAD_LAZY_SHAPE_STORE", "true" if request.param else "false")
    Config().reload_config()
    yield request.param
    monkeypatch.delenv("ADA_CAD_LAZY_SHAPE_STORE")
    Config().reload_config()


@pytest.mark.parametrize("unit", ["mm", "inch"])
@pytest.mark.parametrize("reader", READERS)
def test_file_unit_read_to_metres(unit_files, reader, unit, shape_store_mode):
    _skip_unavailable(reader)
    ref = _bounds(ada.from_step(unit_files["m"], reader=reader))
    got = _bounds(ada.from_step(unit_files[unit], reader=reader))
    assert np.allclose(got, ref, rtol=1e-6, atol=1e-9), f"{reader}/{unit}: {got.tolist()} != {ref.tolist()}"
    if reader != "stream":  # the bottom-up "stream" reader does not resolve assembly transforms
        assert np.allclose(got, EXPECTED_BOUNDS, rtol=1e-6, atol=1e-9)


@pytest.mark.parametrize("reader", READERS)
def test_metre_file_unchanged(unit_files, reader):
    _skip_unavailable(reader)
    a = ada.from_step(unit_files["m"], reader=reader)
    assert all(o.units == Units.M for o in a.get_all_physical_objects())
    if reader != "stream":
        assert np.allclose(_bounds(a), EXPECTED_BOUNDS, rtol=1e-6, atol=1e-9)


@pytest.mark.parametrize("reader", READERS)
def test_explicit_source_units_overrides_file(unit_files, reader):
    """An explicit ``source_units`` is the unit of the file's coordinates, whatever the file
    declares -- the escape hatch for files with a wrong or missing unit record."""
    _skip_unavailable(reader)
    ref = _bounds(ada.from_step(unit_files["m"], reader=reader))
    # mm file declared as metres: its millimetre numbers are read as metres (1000x).
    as_m = _bounds(ada.from_step(unit_files["mm"], reader=reader, source_units=Units.M))
    assert np.allclose(as_m, ref * 1000.0, rtol=1e-6, atol=1e-9)
    # metre file declared as millimetres (string form accepted too).
    as_mm = _bounds(ada.from_step(unit_files["m"], reader=reader, source_units="mm"))
    assert np.allclose(as_mm, ref * 0.001, rtol=1e-6, atol=1e-12)
    # an explicit value equal to the declared unit is a no-op.
    same = _bounds(ada.from_step(unit_files["mm"], reader=reader, source_units=Units.MM))
    assert np.allclose(same, ref, rtol=1e-6, atol=1e-9)


@pytest.mark.parametrize("reader", ["auto", "tolerant", "occ"])
def test_millimetre_model_reads_millimetres(unit_files, reader):
    """Into a millimetre Part the same files land in millimetres (no metre round trip)."""
    _skip_unavailable(reader)
    for unit in UNIT_FILES:
        p = ada.Part("p", units=Units.MM)
        p.read_step_file(unit_files[unit], reader=reader)
        assert all(o.units == Units.MM for o in p.get_all_physical_objects())
        got = _bounds(ada.Assembly("a", units=Units.MM) / p)
        assert np.allclose(got, EXPECTED_BOUNDS * 1000.0, rtol=1e-6, atol=1e-6), unit


def test_iter_from_step_units(unit_files):
    """``iter_from_step`` yields file units by default (the streaming exporters scale
    themselves); ``to_metres=True`` scales each solid to metres."""

    def bounds(geoms) -> np.ndarray:
        p = ada.Part("p")
        for i, g in enumerate(geoms):
            p.add_shape(ada.Shape(f"s{i}", geom=g))
        return _bounds(ada.Assembly("a") / p)

    ref = bounds(ada.iter_from_step(unit_files["m"], reader="tolerant"))
    raw_mm = bounds(ada.iter_from_step(unit_files["mm"], reader="tolerant"))
    in_m = bounds(ada.iter_from_step(unit_files["mm"], reader="tolerant", to_metres=True))
    assert np.allclose(ref, EXPECTED_BOUNDS, rtol=1e-6, atol=1e-9)
    assert np.allclose(raw_mm, ref * 1000.0, rtol=1e-6, atol=1e-9)
    assert np.allclose(in_m, ref, rtol=1e-6, atol=1e-9)


def test_shape_store_scales_lazily(unit_files, shape_store_mode):
    """A millimetre file read by the native reader into a metre model keeps each solid's
    NGEOM buffer (no decode at import); the unit scale applies at hydration, and the scaled
    record hands out no raw buffer so the blob fast paths can't emit millimetres."""
    if not shape_store_mode:
        pytest.skip("lazy store only")
    _skip_unavailable("native")
    from ada.api.shapes import ShapeProxy

    shapes = list(ada.from_step(unit_files["mm"], reader="native").get_all_physical_objects())
    assert shapes and all(isinstance(s, ShapeProxy) for s in shapes)
    for s in shapes:
        rec = s._shape_store.record(s._store_index)
        assert rec.kind == "ngeom" and rec.scale == pytest.approx(0.001)
        assert s.ngeom_blob() is None
    placed = [s for s in shapes if s.geom.transforms]
    assert placed, "fixture has placed instances"
    for m in placed[0].geom.transforms:
        # translations in metres (the fixture places box2 at (3, 1, 0.25) and (-1.5, 4, 2))
        assert np.abs(np.asarray(m)[:3, 3]).max() < 10.0


def test_detected_scales(unit_files):
    from ada.cadit.step.read.stream_reader import detect_step_length_unit_scale

    assert detect_step_length_unit_scale(unit_files["m"]) == 1.0
    assert detect_step_length_unit_scale(unit_files["mm"]) == pytest.approx(0.001)
    assert detect_step_length_unit_scale(unit_files["inch"]) == pytest.approx(0.0254)


def test_conversion_based_unit_detected(unit_files, example_files):
    from ada.cadit.step.read.stream_reader import step_length_unit_is_conversion_based

    assert step_length_unit_is_conversion_based(unit_files["inch"])
    assert not step_length_unit_is_conversion_based(unit_files["mm"])
    assert not step_length_unit_is_conversion_based(unit_files["m"])
    # a millimetre declared as CONVERSION_BASED_UNIT('MILLIMETRE', 1.0 mm)
    assert step_length_unit_is_conversion_based(example_files / "step_files" / "plate_3_curved.stp")


def _glb_bounds(glb: bytes, tmp_path) -> np.ndarray:
    from ada.geom_compare import glb as g
    from ada.visit.gltf.meshopt import meshopt_decompress_glb

    n = int.from_bytes(glb[12:16], "little")
    if b"EXT_meshopt_compression" in glb[20 : 20 + n]:
        src, dst = tmp_path / "in.glb", tmp_path / "plain.glb"
        src.write_bytes(glb)
        meshopt_decompress_glb(src, dst)
        glb = dst.read_bytes()
    js, binary = g.parse_glb(glb)
    hierarchy = g.merged_hierarchy(js)
    assert hierarchy is not None, "the GLB carries no id_hierarchy"
    names = sorted({el.name for el in g.elements(js, binary, hierarchy).values()})
    pos = np.vstack(
        [
            np.asarray(m.positions, dtype=float).reshape(-1, 3)
            for m in g.element_meshes(js, binary, hierarchy, names).values()
        ]
    )
    return np.array([pos.min(0), pos.max(0)])


@pytest.mark.parametrize("unit", ["m", "mm", "inch"])
def test_glb_conversions_in_metres(unit_files, unit, tmp_path):
    """The worker's and the browser's STEP->GLB stay in metres for every declared unit -- the
    adacpp native writer refuses a CONVERSION_BASED_UNIT length (it would not scale it) and
    the conversion falls back to the streaming pipeline."""
    pytest.importorskip("adacpp")
    import pathlib

    from ada.cadit import wasm_convert
    from ada.cadit.step.native_step_to_glb import (
        NativeStepUnitUnsupported,
        native_adacpp_available,
        native_step_to_glb,
    )
    from ada.comms.rest.converters.ada_export import _via_ada

    src = unit_files[unit]
    if unit == "inch" and native_adacpp_available():
        with pytest.raises(NativeStepUnitUnsupported):
            native_step_to_glb(src, tmp_path / "native.glb")

    res = _via_ada(src, ".stp", "glb", lambda *_a, **_k: None)
    worker = bytes(res) if isinstance(res, (bytes, bytearray)) else pathlib.Path(res).read_bytes()
    browser = bytes(wasm_convert.run("step", "stp", "glb", str(src)))
    for label, glb in (("worker", worker), ("browser", browser)):
        got = _glb_bounds(glb, tmp_path)
        assert np.allclose(got, EXPECTED_BOUNDS, rtol=1e-5, atol=1e-6), f"{label}/{unit}: {got.tolist()}"
