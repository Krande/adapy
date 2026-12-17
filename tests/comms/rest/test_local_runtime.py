"""Local-mode runtime facts (``/api/config``'s ``localRuntime``, ``ada.comms.rest.local_runtime``):
the python running a queue-less server, its viewer bundle, and its installed plugin packages."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-local-runtime-"))

import sys  # noqa: E402

import pytest  # noqa: E402

from ada.comms.rest import local_runtime  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_plugin_package_cache():
    """``installed_plugin_packages`` is cached for the process (one real scan, not one per
    ``/api/config`` request -- see its docstring). Each test fakes its own set of installed
    distributions, so the cache from a previous test (or a previous call in this one) must not
    leak into the next."""
    local_runtime.installed_plugin_packages.cache_clear()
    yield
    local_runtime.installed_plugin_packages.cache_clear()


class _EntryPoints:
    """A distribution's ``entry_points``: just enough of ``importlib.metadata``'s
    ``EntryPoints.select(group=...)`` for :func:`local_runtime.installed_plugin_packages`."""

    def __init__(self, groups: tuple[str, ...]):
        self._groups = groups

    def select(self, *, group):
        return [g for g in self._groups if g == group]


class _FakeDist:
    def __init__(self, name: str, version: str, groups: tuple[str, ...], *, direct_url: str | None = None):
        self.metadata = {"Name": name}
        self.version = version
        self.entry_points = _EntryPoints(groups)
        self._direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return self._direct_url
        return None


def test_installed_plugin_packages_lists_only_ada_plugins_distributions(monkeypatch):
    dists = [
        _FakeDist("example-plugin-a", "1.2.3", ("ada.plugins",), direct_url='{"dir_info": {"editable": true}}'),
        _FakeDist("example-plugin-b", "4.5.6", ("ada.plugins",)),
        _FakeDist("numpy", "1.0.0", ("console_scripts",)),
    ]
    monkeypatch.setattr(local_runtime, "distributions", lambda: dists)
    packages = local_runtime.installed_plugin_packages()
    assert packages == [
        {"name": "example-plugin-a", "version": "1.2.3", "editable": True},
        {"name": "example-plugin-b", "version": "4.5.6", "editable": False},
    ]


def test_installed_plugin_packages_ignores_malformed_direct_url(monkeypatch):
    dists = [_FakeDist("broken-plugin", "0.1", ("ada.plugins",), direct_url="not json")]
    monkeypatch.setattr(local_runtime, "distributions", lambda: dists)
    assert local_runtime.installed_plugin_packages() == [{"name": "broken-plugin", "version": "0.1", "editable": False}]


def test_installed_plugin_packages_is_never_raising(monkeypatch):
    def _boom():
        raise RuntimeError("metadata backend is unavailable")

    monkeypatch.setattr(local_runtime, "distributions", _boom)
    assert local_runtime.installed_plugin_packages() == []


def test_local_runtime_info_shape(monkeypatch):
    monkeypatch.setattr(local_runtime, "distributions", lambda: [])
    monkeypatch.setattr(local_runtime, "_resolved_bundle_quiet", lambda: None)
    info = local_runtime.local_runtime_info("/srv/viewer/dist")
    assert info == {
        "python": {"executable": sys.executable, "prefix": sys.prefix},
        "bundle": {"name": "builtin", "folder": "/srv/viewer/dist"},
        "plugins": [],
    }


def test_local_runtime_info_reports_a_named_bundle(monkeypatch):
    class _Bundle:
        name = "custom"
        dist = None

    monkeypatch.setattr(local_runtime, "distributions", lambda: [])
    monkeypatch.setattr(local_runtime, "_resolved_bundle_quiet", lambda: _Bundle())
    info = local_runtime.local_runtime_info("/srv/viewer/dist")
    assert info["bundle"] == {"name": "custom", "folder": "/srv/viewer/dist"}


def test_local_runtime_info_never_raises_on_a_bad_bundle_env(monkeypatch):
    """An ``ADA_VIEWER_BUNDLE`` naming an uninstalled bundle makes
    ``resolve_viewer_bundle`` raise; the report still answers."""

    def _boom():
        raise ValueError('no viewer bundle "ghost"')

    monkeypatch.setattr(local_runtime, "resolve_viewer_bundle", _boom)
    monkeypatch.setattr(local_runtime, "distributions", lambda: [])
    info = local_runtime.local_runtime_info("")
    assert info["bundle"]["name"] == "builtin"
