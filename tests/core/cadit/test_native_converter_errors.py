"""The native converters give one adapy error whether the installed ada-cpp reports a failed conversion
by returning -1 (older builds) or by raising RuntimeError with its own reason (newer ones).

The native module is replaced by a stand-in, so these run without it.
"""

import sys
import types

import pytest

from ada.cadit.ifc.native_ifc_to_glb import native_ifc_to_glb
from ada.cadit.step.native_step_to_glb import native_step_to_glb
from ada.cadit.step.native_step_to_mesh import native_step_to_mesh

NATIVE_REASON = "no product matched, the reason only the native side knows"


def _fail_by(how):
    def fail(*args, **kwargs):
        if how == "raises":
            raise RuntimeError(NATIVE_REASON)
        return -1

    return fail


@pytest.fixture(params=["returns -1", "raises"])
def native(request, monkeypatch, tmp_path):
    """A stand-in adacpp whose converters fail the way the parametrised build does."""
    fail = _fail_by(request.param)
    ifc = _fail_by(request.param)
    ifc.__doc__ = "stream_ifc_to_glb(ifc, glb, include_guids=...)"
    cad = types.SimpleNamespace(stream_ifc_to_glb=ifc, stream_step_to_glb=fail, stream_step_to_mesh=fail)
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))
    monkeypatch.setattr("ada.cadit.step.native_step_to_glb._refuse_conversion_based_length_unit", lambda p: None)
    monkeypatch.setattr("ada.cadit.step.model_scale.estimate_step_model_scale", lambda p: 1.0)
    return request.param, tmp_path


def _check(excinfo, how, expected):
    assert expected in str(excinfo.value)
    if how == "raises":
        assert NATIVE_REASON in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, RuntimeError)
    else:
        assert excinfo.value.__cause__ is None


def test_ifc_subset_matching_nothing_names_the_guids(native):
    how, tmp = native
    out = tmp / "none.glb"
    with pytest.raises(RuntimeError) as e:
        native_ifc_to_glb(tmp / "m.ifc", out, include_guids=["a", "b"])
    _check(e, how, "none of the 2 requested GlobalId(s) matched a product with geometry")
    assert not out.exists()


def test_ifc_failure_without_a_filter(native):
    how, tmp = native
    with pytest.raises(RuntimeError) as e:
        native_ifc_to_glb(tmp / "m.ifc", tmp / "m.glb")
    _check(e, how, "adacpp native stream_ifc_to_glb failed for")


def test_step_to_glb_failure(native):
    how, tmp = native
    with pytest.raises(RuntimeError) as e:
        native_step_to_glb(tmp / "m.stp", tmp / "m.glb")
    _check(e, how, "adacpp native stream_step_to_glb failed for")


def test_step_to_mesh_failure(native):
    how, tmp = native
    with pytest.raises(RuntimeError) as e:
        native_step_to_mesh(tmp / "m.stp", tmp / "m.stl", "stl")
    _check(e, how, "adacpp native stream_step_to_mesh failed for")
