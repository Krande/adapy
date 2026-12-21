"""The browser (pyodide) wheel carries the version in pyproject.toml, not a constant.

``ada.__version__`` in the browser is read from this wheel's METADATA, and the .gnx
journal header writes it, so a stale constant there names the wrong release in every
workspace written in the browser.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import tomllib
import zipfile

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "packaging" / "build_pyodide_adapy_wheel.py"

# A repo-checkout test: the conda package's test files carry tests/ and files/, not scripts/ or
# pyproject.toml. The script is loaded in a fixture, not at import, so a module mark is enough.
pytestmark = pytest.mark.skipif(
    not (SCRIPT.is_file() and (REPO / "pyproject.toml").is_file()),
    reason="scripts/ and pyproject.toml are only in a repo checkout",
)


@pytest.fixture
def builder():
    spec = importlib.util.spec_from_file_location("build_pyodide_adapy_wheel", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pyproject_version() -> str:
    with open(REPO / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["project"]["version"]


def test_the_version_is_pyprojects(builder, monkeypatch):
    monkeypatch.delenv("ADAPY_VERSION", raising=False)
    assert builder.project_version() == _pyproject_version()


def test_adapy_version_in_the_environment_wins(builder, monkeypatch):
    monkeypatch.setenv("ADAPY_VERSION", "9.8.7")
    assert builder.project_version() == "9.8.7"


def test_the_version_is_read_from_the_given_pyproject(builder, monkeypatch, tmp_path):
    monkeypatch.delenv("ADAPY_VERSION", raising=False)
    pp = tmp_path / "pyproject.toml"
    pp.write_text('[project]\nname = "ada-py"\nversion = "1.2.3"\n')
    assert builder.project_version(pp) == "1.2.3"


def test_the_source_hash_is_short_and_follows_the_content(builder):
    a = builder.source_hash([("ada/a.py", b"x = 1\n"), ("ada/b.py", b"")])
    assert len(a) == 12 and int(a, 16) >= 0
    assert a == builder.source_hash([("ada/a.py", b"x = 1\n"), ("ada/b.py", b"")])
    assert a != builder.source_hash([("ada/a.py", b"x = 2\n"), ("ada/b.py", b"")])
    assert a != builder.source_hash([("ada/c.py", b"x = 1\n"), ("ada/b.py", b"")])


def test_the_built_wheel_and_manifest_name_the_version(builder, monkeypatch, tmp_path):
    monkeypatch.delenv("ADAPY_VERSION", raising=False)
    version = _pyproject_version()
    wheel = builder.build(tmp_path)

    assert wheel.name == f"ada_py-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as z:
        metadata = z.read(f"ada_py-{version}.dist-info/METADATA").decode()
    assert f"Version: {version}\n" in metadata

    manifest = json.loads((tmp_path / "adapy-manifest.json").read_text())
    assert manifest["adapy"] == wheel.name
    assert manifest["version"] == version
    assert len(manifest["source_hash"]) == 12
