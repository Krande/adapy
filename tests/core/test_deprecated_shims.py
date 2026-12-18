"""The old import paths still work, and say where the names live now: one DeprecationWarning per name."""

from __future__ import annotations

import importlib
import sys
import warnings

import pytest

# (old module, a name in it, the module that owns the name now)
SHIMS = [
    ("ada.occ.occ_clash_check", "plates_min_distance", "ada.core.clash_distance"),
    ("ada.occ.visit_utils", "occ_geom_to_poly_mesh", "ada.visit.mesh_utils"),
    ("ada.occ.geom.cache", "get_solid_occ", "ada.cad.shape_cache"),
    ("ada.occ.exceptions", "UnableToCreateSolidOCCGeom", "ada.cad.exceptions"),
]


@pytest.fixture
def fresh(request):
    """The shim imported anew, so a name cached by an earlier test does not hide the warning."""

    def load(name):
        sys.modules.pop(name, None)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            return importlib.import_module(name)  # importing the shim itself must not warn

    return load


@pytest.mark.parametrize(("old", "name", "new"), SHIMS)
def test_the_old_path_warns_once_per_name_and_names_the_new_path(fresh, old, name, new):
    module = fresh(old)
    with pytest.warns(DeprecationWarning, match=new) as first:
        value = getattr(module, name)
    assert first[0].filename == __file__  # attributed to the caller, not the shim
    assert value is getattr(importlib.import_module(new), name)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert getattr(module, name) is value  # cached: no second warning


@pytest.mark.parametrize(("old", "name", "new"), SHIMS)
def test_the_new_path_does_not_warn(old, name, new):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        getattr(importlib.import_module(new), name)


def test_the_cadit_step_shims_use_the_warning_reexport(monkeypatch):
    """Their targets need pythonocc, so check the mechanism on a stand-in module."""
    import types

    from ada.cadit.step._lazy_reexport import lazy_reexport

    target = types.ModuleType("fake_target")
    target.Thing = object()
    shim = types.ModuleType("fake_shim")
    monkeypatch.setitem(sys.modules, "fake_target", target)
    monkeypatch.setitem(sys.modules, "fake_shim", shim)
    shim.__getattr__, shim.__dir__ = lazy_reexport("fake_shim", "fake_target", ["Thing"])
    with pytest.warns(DeprecationWarning, match="fake_target"):
        assert shim.Thing is target.Thing
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert shim.Thing is target.Thing


def test_unknown_names_are_still_attribute_errors():
    import ada.occ.exceptions as old

    with pytest.raises(AttributeError):
        old.not_a_name
