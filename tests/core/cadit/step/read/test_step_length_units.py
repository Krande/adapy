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
    assert np.allclose(got, EXPECTED_BOUNDS, rtol=1e-6, atol=1e-9)


@pytest.mark.parametrize("reader", READERS)
def test_metre_file_unchanged(unit_files, reader):
    _skip_unavailable(reader)
    a = ada.from_step(unit_files["m"], reader=reader)
    assert all(o.units == Units.M for o in a.get_all_physical_objects())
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
    """The worker's and the browser's STEP->GLB stay in metres for every declared unit -- with
    adacpp >= 0.58.5 the native writer resolves a CONVERSION_BASED_UNIT itself (adacpp#113), so
    its own GLB is in metres and nothing falls back."""
    pytest.importorskip("adacpp")
    import pathlib

    from ada.cadit import wasm_convert
    from ada.cadit.step.native_step_to_glb import (
        _native_resolves_conversion_based_units,
        native_adacpp_available,
        native_step_to_glb,
    )
    from ada.comms.rest.converters.ada_export import _via_ada

    src = unit_files[unit]
    glbs = []
    if native_adacpp_available():
        assert _native_resolves_conversion_based_units(), "adapy pins ada-cpp >= 0.58.5"
        native = tmp_path / "native.glb"
        native_step_to_glb(src, native)
        glbs.append(("native", native.read_bytes()))

    res = _via_ada(src, ".stp", "glb", lambda *_a, **_k: None)
    glbs.append(("worker", bytes(res) if isinstance(res, (bytes, bytearray)) else pathlib.Path(res).read_bytes()))
    glbs.append(("browser", bytes(wasm_convert.run("step", "stp", "glb", str(src)))))
    for label, glb in glbs:
        got = _glb_bounds(glb, tmp_path)
        assert np.allclose(got, EXPECTED_BOUNDS, rtol=1e-5, atol=1e-6), f"{label}/{unit}: {got.tolist()}"


def test_native_glb_conversion_based_millimetre(example_files, tmp_path):
    """A millimetre declared as ``CONVERSION_BASED_UNIT('MILLIMETRE', 1.0 mm)`` comes out of the
    native writer in metres: the plate is a few centimetres across, not tens of metres."""
    pytest.importorskip("adacpp")
    from ada.cadit.step.native_step_to_glb import (
        native_adacpp_available,
        native_step_to_glb,
    )

    if not native_adacpp_available():
        pytest.skip("adacpp native STEP->GLB not available")
    out = tmp_path / "plate.glb"
    native_step_to_glb(example_files / "step_files" / "plate_3_curved.stp", out)
    lo, hi = _glb_bounds(out.read_bytes(), tmp_path)
    assert 0.0 < float(np.max(hi - lo)) < 1.0, (lo.tolist(), hi.tolist())


@pytest.mark.parametrize(
    ("installed", "resolves"),
    [("0.58.5", True), ("0.59.0", True), ("1.0.0rc1", True), ("0.58.4", False), ("0.44.0", False)],
)
def test_native_unit_gate_by_kernel_version(monkeypatch, installed, resolves):
    """Only a kernel older than 0.58.5 has the inch file refused (and converted by the fallback);
    from 0.58.5 the kernel is the one source of truth and nothing is pre-scanned."""
    import importlib.metadata

    from ada.cadit.step import native_step_to_glb as n

    monkeypatch.setattr(importlib.metadata, "version", lambda _name: installed)
    n._native_resolves_conversion_based_units.cache_clear()
    try:
        assert n._native_resolves_conversion_based_units() is resolves
    finally:
        n._native_resolves_conversion_based_units.cache_clear()


def test_older_kernel_refuses_conversion_based_unit(unit_files, monkeypatch):
    from ada.cadit.step import native_step_to_glb as n

    monkeypatch.setattr(n, "_native_resolves_conversion_based_units", lambda: False)
    with pytest.raises(n.NativeStepUnitUnsupported):
        n._refuse_conversion_based_length_unit(unit_files["inch"])
    n._refuse_conversion_based_length_unit(unit_files["mm"])  # an SI unit is never refused


# --------------------------------------------------------------------------- #
# reader="stream" (the bottom-up, constant-memory local_pool reader) places each
# solid through the assembly structure, like the two-pass and native readers.
# --------------------------------------------------------------------------- #
NESTED_FILE = "step_nested_asm_mm.stp"
# The nested fixture is the millimetre model with its sub-assembly rotated (local z onto
# world x, local x onto world z) and translated by (0.5, -0.25, 1.0) m: two levels of
# non-identity ITEM_DEFINED_TRANSFORMATIONs above each placed box2 instance.
NESTED_BOUNDS = np.array([[0.0, -4.55, -1.1], [3.4, 2.0, 4.0]])


def _solid_bounds(a: ada.Assembly) -> list[np.ndarray]:
    """World bounds (metres) of every solid (all its placed instances), sorted."""
    bounds = [np.asarray(a.to_trimesh_scene(filter_by_guids=[o.guid]).bounds) for o in a.get_all_physical_objects()]
    return sorted(bounds, key=lambda b: tuple(np.round(b.ravel(), 6)))


@pytest.mark.parametrize("fname", [*UNIT_FILES.values(), NESTED_FILE])
@pytest.mark.parametrize("other", ["auto", "native", "occ"])
def test_stream_reader_applies_assembly_transforms(example_files, fname, other):
    _skip_unavailable(other)
    path = example_files / "step_files" / "length_units" / fname
    stream, ref_asm = ada.from_step(path, reader="stream"), ada.from_step(path, reader=other)
    assert np.allclose(_bounds(stream), _bounds(ref_asm), rtol=1e-6, atol=1e-6)
    if other == "occ":
        return  # OCAF yields one shape per placed instance; the whole-model bounds above suffice
    got, ref = _solid_bounds(stream), _solid_bounds(ref_asm)
    assert len(got) == len(ref) == 3  # box, extrusion, box2 (placed twice)
    for g, r in zip(got, ref):
        assert np.allclose(g, r, rtol=1e-6, atol=1e-6), f"{fname}: {g.tolist()} != {r.tolist()} ({other})"


def test_stream_reader_nested_assembly_bounds(example_files):
    path = example_files / "step_files" / "length_units" / NESTED_FILE
    assert np.allclose(_bounds(ada.from_step(path, reader="stream")), NESTED_BOUNDS, rtol=1e-6, atol=1e-9)


@pytest.mark.parametrize("fname", [*UNIT_FILES.values(), NESTED_FILE])
def test_iter_from_step_stream_transforms(example_files, fname):
    """``iter_from_step(reader="stream")`` yields the same per-solid names, instance transforms
    and assembly paths as the two-pass pure-Python reader."""
    path = example_files / "step_files" / "length_units" / fname
    stream = list(ada.iter_from_step(path, reader="stream"))
    two_pass = list(ada.iter_from_step(path, reader="tolerant"))
    assert [g.id for g in stream] == [g.id for g in two_pass]
    assert any(g.transforms for g in stream)
    for s, t in zip(stream, two_pass):
        assert (s.transforms is None) == (t.transforms is None), s.id
        if s.transforms is not None:
            assert len(s.transforms) == len(t.transforms), s.id
            assert all(np.allclose(a, b, atol=1e-12) for a, b in zip(s.transforms, t.transforms)), s.id
        assert s.instance_paths == t.instance_paths, s.id
    box2 = [g for g in stream if g.id == "box2"]
    assert len(box2) == 1 and len(box2[0].transforms) == 2  # one solid, two placed instances


def test_stream_structure_scan_never_descends_into_geometry(example_files):
    """The pre-scan holds only the assembly-structure records, never B-rep entities."""
    from ada.cadit.step.read import stream_reader

    taken = []
    real = stream_reader._parse_statement

    def spy(stmt):
        parsed = real(stmt)
        if parsed is not None:
            taken.append(parsed[1])
        return parsed

    path = example_files / "step_files" / "length_units" / NESTED_FILE
    stream_reader._parse_statement = spy
    try:
        tmap, names = stream_reader._scan_assembly_structure(path)
    finally:
        stream_reader._parse_statement = real
    ((mats, _paths),) = tmap.values()  # only box2 is placed off-identity: twice
    assert len(mats) == 2 and names
    geometry = {"ADVANCED_FACE", "CLOSED_SHELL", "EDGE_CURVE", "VERTEX_POINT", "MANIFOLD_SOLID_BREP", "PLANE"}
    assert taken and not geometry.intersection(taken)
