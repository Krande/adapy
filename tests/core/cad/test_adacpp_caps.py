"""Unit tests for the centralized adacpp capability snapshot (``ada.cad.adacpp_caps``)."""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import pathlib
import subprocess
import sys
import types

import pytest

import ada
from ada.cad import adacpp_caps as caps_mod
from ada.cad.adacpp_caps import (
    ADACPP_FLOOR,
    AdacppCaps,
    adacpp_caps,
    member_records_version,
    native_writes_typed,
    override_adacpp_caps,
    parse_version,
    reset_adacpp_caps,
    tess_tracks,
    writer_records_version,
)


@pytest.fixture(autouse=True)
def _clean_caps_cache():
    reset_adacpp_caps()
    yield
    reset_adacpp_caps()


def test_importing_ada_and_adacpp_caps_does_not_import_adacpp():
    src_dir = str(pathlib.Path(ada.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [src_dir, os.environ.get("PYTHONPATH", "")] if p)}
    code = (
        "import sys, ada, ada.cad, ada.cad.adacpp_caps; "
        "assert 'adacpp' not in sys.modules, 'adacpp was eagerly imported'; "
        "print('OK')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "OK"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.44.0", (0, 44, 0)),
        ("0.63.1", (0, 63, 1)),
        ("1.0.0rc1", (1, 0, 0)),
        ("0.58.5.dev0", (0, 58, 5)),
        ("2.3", (2, 3, 0)),
        ("unknown", None),
        ("", None),
    ],
)
def test_parse_version(raw, expected):
    assert parse_version(raw) == expected


def test_caps_snapshot_is_cached_and_resettable():
    first = adacpp_caps()
    second = adacpp_caps()
    assert first is second
    assert isinstance(first, AdacppCaps)
    reset_adacpp_caps()
    rebuilt = adacpp_caps()
    assert rebuilt == first
    assert rebuilt is not first


def test_floor_constant_and_installed_version():
    assert ADACPP_FLOOR == (0, 44, 0)
    pytest.importorskip("adacpp")
    from ada.clash import contacts

    snap = adacpp_caps()
    expected_ver = importlib.metadata.version("ada-cpp")
    assert snap.installed is True
    assert snap.version == expected_ver
    assert snap.version != "unknown"
    assert snap.version_tuple is not None
    assert snap.version_tuple >= ADACPP_FLOOR
    assert snap.meets_floor is True
    assert contacts._adacpp_version() == expected_ver


def test_absent_adacpp_returns_clean_unavailable_snapshot(monkeypatch):
    monkeypatch.setitem(sys.modules, "adacpp", None)
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert snap.installed is False
    assert snap.meets_floor is False
    assert snap.version == "unknown"
    assert snap.version_tuple is None
    assert snap.step_ngeom_stream is False
    assert snap.stream_step_to_glb is False
    assert snap.glb_diff is False
    assert snap.offscreen_render is False
    assert snap.conversion_based_step_length_units is False
    assert tess_tracks() == ()
    assert member_records_version() == 0
    assert writer_records_version() == 0
    assert native_writes_typed() is False


def test_version_below_floor_gates_off_capabilities(monkeypatch):
    fake_cad = types.SimpleNamespace(tess_tracks=lambda: [{"name": "libtess2"}])
    fake_adacpp = types.SimpleNamespace(cad=fake_cad)
    monkeypatch.setitem(sys.modules, "adacpp", fake_adacpp)
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.43.9")
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert snap.installed is True
    assert snap.version == "0.43.9"
    assert snap.version_tuple == (0, 43, 9)
    assert snap.meets_floor is False
    assert snap.step_ngeom_stream is False
    assert snap.stream_step_to_glb is False
    assert snap.stream_step_to_glb_pipeline is False
    assert snap.stream_ifc_to_glb_include_guids is False
    assert snap.glb_diff is False
    assert snap.conversion_based_step_length_units is False
    assert snap.tess_tracks == ()


@pytest.mark.parametrize(
    ("installed_ver", "expected_units"),
    [
        ("0.44.0", False),
        ("0.58.4", False),
        ("0.58.5", True),
        ("0.63.1", True),
    ],
)
def test_version_thresholds_at_and_above_floor(monkeypatch, installed_ver, expected_units):
    fake_cad = types.SimpleNamespace(tess_tracks=lambda: [])
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=fake_cad))
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: installed_ver)
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert snap.meets_floor is True
    assert snap.step_ngeom_stream is True
    assert snap.stream_step_to_glb_pipeline is True
    assert snap.stream_ifc_to_glb_include_guids is True
    assert snap.conversion_based_step_length_units is expected_units


def test_dev_build_without_metadata_falls_back_to_dunder_version_or_unknown(monkeypatch):
    def _missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", _missing)

    fake_with_ver = types.SimpleNamespace(__version__="0.60.0", cad=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "adacpp", fake_with_ver)
    reset_adacpp_caps()
    snap = adacpp_caps()
    assert snap.version == "0.60.0"
    assert snap.version_tuple == (0, 60, 0)
    assert snap.meets_floor is True

    fake_no_ver = types.SimpleNamespace(cad=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "adacpp", fake_no_ver)
    reset_adacpp_caps()
    snap2 = adacpp_caps()
    assert snap2.version == "unknown"
    assert snap2.version_tuple is None
    assert snap2.meets_floor is True
    assert snap2.conversion_based_step_length_units is True


def test_emscripten_target_gates_off_wasm_stubs_and_native_renderer(monkeypatch):
    fake_cad = types.SimpleNamespace(
        glb_diff=lambda *_a, **_k: (_ for _ in ()).throw(NotImplementedError("stub")),
        tess_tracks=lambda: [],
    )
    fake_adacpp = types.SimpleNamespace(cad=fake_cad, fea=types.SimpleNamespace(), _render=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "adacpp", fake_adacpp)
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.63.1")
    monkeypatch.setattr(sys, "platform", "emscripten")
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert snap.target == "emscripten"
    assert snap.meets_floor is True
    # Portable capabilities stay enabled on wasm
    assert snap.step_ngeom_stream is True
    assert snap.stream_step_to_glb is True
    assert snap.find_glb_contacts is True
    assert snap.fea_sin is True
    # Wasm-stubbed and native-only capabilities are gated off even though attributes exist
    assert snap.glb_diff is False
    assert snap.offscreen_render is False

    from ada.comms.rest.utilities import diff as diff_mod
    from ada.visit.rendering import adacpp_offscreen

    assert diff_mod._native_glb_diff() is None
    assert adacpp_offscreen.is_available() is False


def test_override_adacpp_caps_toggles_single_capability_and_restores():
    base = adacpp_caps()
    with override_adacpp_caps(step_ngeom_stream=False) as overridden:
        assert overridden.step_ngeom_stream is False
        assert adacpp_caps().step_ngeom_stream is False
        with override_adacpp_caps(find_beam_joints=False) as nested:
            assert nested.step_ngeom_stream is False
            assert nested.find_beam_joints is False
        assert adacpp_caps().find_beam_joints == base.find_beam_joints
    assert adacpp_caps() == base

    with pytest.raises(TypeError):
        with override_adacpp_caps(not_a_real_capability=False):
            pass


def test_override_exercises_real_fallbacks(tmp_path):
    from ada.cadit.ifc import backend as ifc_backend
    from ada.cadit.step.read.native_reader import native_adacpp_step_available
    from ada.clash import contacts, mesh_contacts, native_joints
    from ada.comms.rest.utilities import diff as diff_mod
    from ada.fem.results import sin_native
    from ada.fem.results.artefacts import beam_extrude

    with override_adacpp_caps(step_ngeom_stream=False):
        assert native_adacpp_step_available() is False

    with override_adacpp_caps(find_glb_contacts=False):
        assert contacts.available() is False

    with override_adacpp_caps(find_convex_contacts=False):
        assert mesh_contacts.available() is False

    with override_adacpp_caps(find_beam_joints=False):
        assert native_joints.available() is False

    with override_adacpp_caps(glb_diff=False):
        assert diff_mod._native_glb_diff() is None

    with override_adacpp_caps(fea_sin=False):
        assert sin_native.available() is False
        assert sin_native.kernels() is None

    beam = ada.Beam("b1", (0, 0, 0), (1, 0, 0), "IPE300")
    with override_adacpp_caps(build_extruded_section=False):
        assert beam_extrude.adacpp_available() is False
        assert beam_extrude.unsupported_reason(beam) == "adacpp-unavailable"

    with override_adacpp_caps(writer_records_version=0):
        assert native_writes_typed() is False
        assert ifc_backend.CAP_WRITE_TYPED not in ifc_backend.NativeIfcBackend().capabilities()


def test_native_step_reader_missing_error_names_step_ngeom_stream(tmp_path):
    from ada.cadit.step.read.stream_reader import StepStreamUnsupported

    dummy = tmp_path / "missing.stp"
    with override_adacpp_caps(step_ngeom_stream=False):
        with pytest.raises(RuntimeError, match="StepNgeomStream") as factory_err:
            ada.iter_from_step(dummy, reader="native")
        assert "stream_step_to_ngeom" not in str(factory_err.value)

        part = ada.Part("p")
        with pytest.raises(StepStreamUnsupported, match="StepNgeomStream") as part_err:
            part.read_step_file(dummy, reader="native")
        assert "stream_step_to_ngeom" not in str(part_err.value)


def test_native_caps_shim_warns_and_delegates():
    sys.modules.pop("ada.cadit.ifc.native_caps", None)
    with pytest.warns(DeprecationWarning, match="ada.cad.adacpp_caps"):
        shim = importlib.import_module("ada.cadit.ifc.native_caps")

    assert shim.WRITE_TYPED_MIN_WRITER_RECORDS == caps_mod.WRITE_TYPED_MIN_WRITER_RECORDS
    with override_adacpp_caps(member_records_version=2, writer_records_version=4):
        assert shim.member_records_version() == 2
        assert shim.writer_records_version() == 4
        assert shim.native_writes_typed() is True


def test_partial_adacpp_missing_cad_or_fea_gates_those_capabilities(monkeypatch):
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.63.1")

    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=None, fea=None))
    reset_adacpp_caps()
    snap = adacpp_caps()
    assert snap.installed is True
    assert snap.meets_floor is True
    assert snap.step_ngeom_stream is False
    assert snap.stream_step_to_glb is False
    assert snap.find_glb_contacts is False
    assert snap.glb_diff is False
    assert snap.conversion_based_step_length_units is False
    assert snap.fea_sin is False

    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=types.SimpleNamespace(), fea=None))
    reset_adacpp_caps()
    snap_cad_only = adacpp_caps()
    assert snap_cad_only.step_ngeom_stream is True
    assert snap_cad_only.find_glb_contacts is True
    assert snap_cad_only.conversion_based_step_length_units is True
    assert snap_cad_only.fea_sin is False


def test_tess_tracks_returns_copies_and_cached_snapshot_is_immutable(monkeypatch):
    fake_cad = types.SimpleNamespace(tess_tracks=lambda: [{"name": "libtess2", "label": "libtess2", "neutral": True}])
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=fake_cad, fea=types.SimpleNamespace()))
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.63.1")
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert len(snap.tess_tracks) == 1
    with pytest.raises(TypeError):
        snap.tess_tracks[0]["name"] = "corrupted"  # type: ignore[index]

    tracks = tess_tracks()
    tracks[0]["name"] = "mutated"
    tracks[0]["extra"] = 123
    assert adacpp_caps().tess_tracks[0]["name"] == "libtess2"
    assert "extra" not in adacpp_caps().tess_tracks[0]
    assert tess_tracks()[0]["name"] == "libtess2"


def test_absent_adacpp_short_circuits_and_allows_overrides(monkeypatch):
    from ada.cad import registry
    from ada.cadit.ifc import backend as ifc_backend

    for mod_name in [m for m in sys.modules if m == "adacpp" or m.startswith("adacpp.")]:
        monkeypatch.delitem(sys.modules, mod_name)
    monkeypatch.setattr(caps_mod, "adacpp_spec_available", lambda: False)
    reset_adacpp_caps()

    snap = adacpp_caps()
    assert snap.installed is False
    assert "adacpp" not in sys.modules

    with override_adacpp_caps(
        tess_tracks=({"name": "custom", "label": "Custom", "description": "", "watertight": False, "neutral": True},)
    ):
        names = [t.name for t in registry.available_tess_tracks()]
        assert "adacpp:custom" in names

    with override_adacpp_caps(ifc_ngeom_stream=True, stream_ngeom_to_ifc=True, writer_records_version=4):
        caps = ifc_backend.NativeIfcBackend().capabilities()
        assert ifc_backend.CAP_READ_SHAPES in caps
        assert ifc_backend.CAP_WRITE_SHAPES in caps
        assert ifc_backend.CAP_WRITE_TYPED in caps


def test_adacpp_interface_module_is_retired():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("ada.base.adacpp_interface")
