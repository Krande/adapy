import warnings

import pytest

from ada.fem import cases


def test_eigen_test_warns_that_it_is_deprecated(monkeypatch):
    monkeypatch.setattr(cases, "is_eig_skip", lambda **kw: True)  # stop right after the warning
    with pytest.warns(DeprecationWarning, match="design_cantilever"):
        cases.eigen_test(None, "abaqus", "line", 1, False, None, False, execute=False)


def test_importing_the_module_does_not_warn():
    import importlib

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        importlib.reload(cases)
