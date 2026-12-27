"""How ``select_backend`` reads its argument and ``ADAPY_CAD_BACKEND``, and what it says of a wrong name.

Both backend classes are replaced by stand-ins, so every case runs whichever kernel is installed.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

import ada.cad
import ada.cad.adacpp_backend
import ada.cad.doc
import ada.occ.backend
import ada.occ.doc_backend
from ada.cad.tess_settings import TessSettings, tess_settings_scope

VARIABLE = "ADAPY_CAD_BACKEND"
ADACPP_NAMES = ("adacpp",)
OCC_NAMES = ("occ", "pythonocc-core", "pyocc")
EMPTY = ("", " ", " \t\n")


class FakeAdacpp:
    name = "adacpp"


class FakeOcc:
    name = "pythonocc-core"


@pytest.fixture
def env(monkeypatch):
    """Stand-in backends, with neither variable set."""
    monkeypatch.setattr(ada.cad.adacpp_backend, "AdacppBackend", FakeAdacpp)
    monkeypatch.setattr(ada.occ.backend, "OccBackend", FakeOcc)
    monkeypatch.setattr(ada.cad.doc, "AdacppDocBackend", FakeAdacpp)
    monkeypatch.setattr(ada.occ.doc_backend, "OccDocBackend", FakeOcc)
    monkeypatch.setattr(ada.cad, "_SCOPED_BACKENDS", {})
    monkeypatch.setattr(ada.cad, "_ACTIVE_BACKEND", None)
    monkeypatch.delenv(VARIABLE, raising=False)
    monkeypatch.delenv("ADAPY_DOC_BACKEND", raising=False)
    return monkeypatch


def _error(prefer=None) -> str:
    with pytest.raises(ValueError) as err:
        ada.cad.select_backend(prefer)
    return str(err.value)


def _assert_lists_the_names(message: str) -> None:
    listed = message.split("valid names: ")[1].split(", ")
    assert listed == [*ADACPP_NAMES, *OCC_NAMES]


@pytest.mark.parametrize("value", EMPTY)
def test_an_empty_variable_is_the_same_as_none(env, value):
    env.setenv(VARIABLE, value)
    assert isinstance(ada.cad.select_backend(), FakeAdacpp)
    assert isinstance(ada.cad.doc.select_doc_backend(), FakeAdacpp)


@pytest.mark.parametrize("pad", ["{}", " {}", "{} \n"])
@pytest.mark.parametrize(
    "name, expected", [*((n, FakeAdacpp) for n in ADACPP_NAMES), *((n, FakeOcc) for n in OCC_NAMES)]
)
def test_the_variable_selects_both_backends_with_or_without_white_space(env, name, expected, pad):
    env.setenv(VARIABLE, pad.format(name))
    assert isinstance(ada.cad.select_backend(), expected)
    assert isinstance(ada.cad.doc.select_doc_backend(), expected)


@pytest.mark.parametrize("prefer", [None, ""])
def test_an_empty_argument_goes_on_to_the_variable(env, prefer):
    env.setenv(VARIABLE, "occ")
    assert isinstance(ada.cad.select_backend(prefer), FakeOcc)


@pytest.mark.parametrize("prefer", [None, ""])
def test_a_wrong_variable_is_named_with_the_valid_names(env, prefer):
    env.setenv(VARIABLE, "oc")
    message = _error(prefer)
    assert VARIABLE in message and "'oc'" in message
    assert "prefer" not in message
    _assert_lists_the_names(message)


@pytest.mark.parametrize("variable", [None, "", "adacpp", "wrong"])
def test_a_wrong_argument_is_named_and_not_the_variable(env, variable):
    if variable is not None:
        env.setenv(VARIABLE, variable)
    message = _error("oc")
    assert "prefer" in message and "'oc'" in message
    assert VARIABLE not in message
    _assert_lists_the_names(message)


@pytest.mark.parametrize("prefer, expected", [("adacpp", FakeAdacpp), ("occ", FakeOcc)])
def test_a_valid_argument_wins_over_a_wrong_variable(env, prefer, expected):
    env.setenv(VARIABLE, "wrong")
    assert isinstance(ada.cad.select_backend(prefer), expected)


def test_both_functions_say_the_same_of_a_wrong_variable(env):
    env.setenv(VARIABLE, "oc")
    with pytest.raises(ValueError) as err:
        ada.cad.doc.select_doc_backend()
    assert str(err.value) == _error()


@pytest.mark.parametrize("name, expected", [("adacpp", FakeAdacpp), ("occ", FakeOcc)])
def test_a_wrong_variable_does_not_matter_when_the_document_backend_is_chosen(env, name, expected):
    env.setenv(VARIABLE, "wrong")
    assert isinstance(ada.cad.doc.select_doc_backend(name), expected)
    env.setenv("ADAPY_DOC_BACKEND", name)
    assert isinstance(ada.cad.doc.select_doc_backend(), expected)


def _in_scope(settings):
    with tess_settings_scope(settings):
        return ada.cad.active_backend()


# The two ways from settings to a backend: the active one inside their scope, and asking them directly.
SETTINGS_PATHS = pytest.mark.parametrize("select", [_in_scope, TessSettings.cad_backend], ids=["scope", "direct"])


@SETTINGS_PATHS
@pytest.mark.parametrize("later", [None, "oc", "adacpp"], ids=["cleared", "same", "changed"])
@pytest.mark.parametrize("from_env", [True, False], ids=["from_env", "by_hand"])
def test_a_wrong_name_in_the_settings_is_put_on_the_settings(env, select, later, from_env):
    """Whatever the variable holds by then, and wherever the settings had the name from."""
    env.setenv(VARIABLE, "oc")
    settings = TessSettings.from_env() if from_env else TessSettings(backend="oc")
    if later is None:
        env.delenv(VARIABLE)
    else:
        env.setenv(VARIABLE, later)

    with pytest.raises(ValueError) as err:
        select(settings)
    message = str(err.value)
    assert "TessSettings.backend" in message and "'oc'" in message
    assert f"from_env() takes from {VARIABLE}" in message
    assert "prefer" not in message
    _assert_lists_the_names(message)
    assert ada.cad._SCOPED_BACKENDS == {}


@SETTINGS_PATHS
def test_a_valid_name_in_the_settings_is_selected_once(env, select):
    env.setenv(VARIABLE, "adacpp")
    first = select(TessSettings(backend="occ"))
    assert isinstance(first, FakeOcc)
    assert select(TessSettings(backend="occ")) is first


def test_importing_ada_cad_loads_no_kernel():
    code = (
        "import sys; import ada.cad, ada.cad.doc; "
        "print('LOADED:' + ','.join(sorted(m for m in sys.modules if m.split('.')[0] in ('OCC', 'adacpp'))))"
    )
    # The child process does not get pytest's own import path, so it is told where ada is.
    src_dir = str(pathlib.Path(ada.cad.__file__).resolve().parents[2])
    path = os.pathsep.join(p for p in (src_dir, os.environ.get("PYTHONPATH", "")) if p)
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": path}
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split("LOADED:")[1].strip() == ""
