"""The external-models plugin registers through its ``ada.plugins`` entry point, with nothing
preloaded, and registering it twice (preload + entry point) is harmless."""

from __future__ import annotations

import importlib.metadata
import pathlib
import tomllib

import pytest

import ada.plugins as plugins
from ada.plugins import (
    PLUGIN_ENTRY_POINT_GROUP,
    discover_plugins,
    plugin_backend_spec,
    reset_registry,
)
from ada.plugins.external_models import (
    OBJECT_STORE_PROVIDER_ID,
    PLUGIN_ID,
    external_model_providers,
    get_external_model_provider,
    register,
    register_external_model_provider,
    reset_providers,
)

PYPROJECT = pathlib.Path(__file__).resolve().parents[2] / "pyproject.toml"

#: The distribution names the package may be installed under.
DIST_NAMES = ("ada-py", "ada-py-core")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("ADA_EXTERNAL_MODELS_CATALOG", "ADA_EXTERNAL_MODELS_S3_BUCKET"):
        monkeypatch.delenv(name, raising=False)
    reset_registry()
    reset_providers()
    yield
    reset_registry()
    reset_providers()


def _declared_entry_points() -> list[importlib.metadata.EntryPoint]:
    """The ``ada.plugins`` entry points the package declares, as importlib.metadata lists them.

    In a checkout they are read from pyproject.toml (the checkout is on PYTHONPATH, not
    installed). Where the suite runs against the installed package, with no pyproject.toml beside
    the tests, they are read from the installed distribution's metadata."""
    if PYPROJECT.is_file():
        group = tomllib.loads(PYPROJECT.read_text())["project"]["entry-points"][PLUGIN_ENTRY_POINT_GROUP]
        return [importlib.metadata.EntryPoint(name, value, PLUGIN_ENTRY_POINT_GROUP) for name, value in group.items()]
    for dist_name in DIST_NAMES:
        try:
            dist = importlib.metadata.distribution(dist_name)
        except importlib.metadata.PackageNotFoundError:
            continue
        return [ep for ep in dist.entry_points if ep.group == PLUGIN_ENTRY_POINT_GROUP]
    pytest.skip(f"no pyproject.toml at {PYPROJECT} and no installed distribution named any of {DIST_NAMES}")


def _patch_entry_points(monkeypatch):
    eps = _declared_entry_points()
    assert [(e.name, e.value) for e in eps] == [("external-models", "ada.plugins.external_models:register")]

    def entry_points(*, group=None, **_):
        return eps if group == PLUGIN_ENTRY_POINT_GROUP else []

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)


def test_discovery_without_the_catalog_variable_registers_the_spec_only(monkeypatch):
    _patch_entry_points(monkeypatch)
    assert plugin_backend_spec(PLUGIN_ID) is None  # nothing preloaded
    assert discover_plugins() == ["external-models"]
    assert plugin_backend_spec(PLUGIN_ID)["worker_capability"] == "external-models"
    assert external_model_providers() == []  # a plain install offers no stub catalogue


def test_discovery_with_the_catalog_variable_registers_the_object_store(monkeypatch):
    monkeypatch.setenv("ADA_EXTERNAL_MODELS_CATALOG", "stub")
    _patch_entry_points(monkeypatch)
    assert discover_plugins() == ["external-models"]
    assert plugin_backend_spec(PLUGIN_ID) is not None
    assert [p["id"] for p in external_model_providers()] == [OBJECT_STORE_PROVIDER_ID]


@pytest.mark.parametrize("catalog", ["", "stub"])
def test_registering_twice_is_harmless(monkeypatch, catalog):
    monkeypatch.setenv("ADA_EXTERNAL_MODELS_CATALOG", catalog)
    register()
    spec = plugin_backend_spec(PLUGIN_ID)
    register()  # the entry point after a preload that already called it
    assert plugin_backend_spec(PLUGIN_ID) == spec
    assert len(plugins.plugin_backend_specs()) == 1
    assert [p["id"] for p in external_model_providers()] == ([OBJECT_STORE_PROVIDER_ID] if catalog else [])


def test_registering_twice_keeps_the_built_client(monkeypatch):
    monkeypatch.setenv("ADA_EXTERNAL_MODELS_CATALOG", "stub")
    register()
    client = get_external_model_provider(OBJECT_STORE_PROVIDER_ID)
    spec = plugin_backend_spec(PLUGIN_ID)
    register()  # the entry point after a preload that already called it
    assert plugin_backend_spec(PLUGIN_ID) == spec
    assert len(plugins.plugin_backend_specs()) == 1
    assert [p["id"] for p in external_model_providers()] == [OBJECT_STORE_PROVIDER_ID]
    assert get_external_model_provider(OBJECT_STORE_PROVIDER_ID) is client  # the built client is kept


def test_register_does_not_replace_a_deployment_object_store_provider(monkeypatch):
    monkeypatch.setenv("ADA_EXTERNAL_MODELS_CATALOG", "stub")
    sentinel = object()
    register_external_model_provider(OBJECT_STORE_PROVIDER_ID, lambda: sentinel, label="deployment's own")
    register()
    assert external_model_providers() == [{"id": OBJECT_STORE_PROVIDER_ID, "label": "deployment's own"}]
    assert get_external_model_provider(OBJECT_STORE_PROVIDER_ID) is sentinel
