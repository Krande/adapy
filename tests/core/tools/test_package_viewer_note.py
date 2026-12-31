"""A package built from sources whose viewer is older than their src/frontend has a note about it (setup.py)."""

from __future__ import annotations

import importlib.util
import pathlib
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest

_REPO = pathlib.Path(__file__).parents[3]
_FILES = ("setup.py", "scripts/packaging/bundle_inputs.py")

pytestmark = [
    pytest.mark.skipif(
        not all((_REPO / name).is_file() for name in _FILES), reason="no repo tree (sdist/wheel test env)"
    ),
    pytest.mark.skipif(importlib.util.find_spec("setuptools") is None, reason="needs setuptools"),
]

RESOURCES = "ada/visit/rendering/resources"
NOTE = f"{RESOURCES}/index.zip.outdated"
APP = "src/frontend/src/App.tsx"
PYPROJECT = """
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"
[project]
name = "ada-py"
version = "1.0.0"
[tool.setuptools.packages.find]
where = ["src"]
include = ["ada*"]
[tool.setuptools.package-data]
ada = ["visit/rendering/resources/index.zip"]
"""


def _put(root: pathlib.Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(text.encode())


@pytest.fixture
def tree(tmp_path):
    """Sources whose viewer fits, without git, as in a source archive."""
    root = tmp_path / "tree"
    for name in _FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_REPO / name, root / name)
    _put(root, "pyproject.toml", PYPROJECT)
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    for package in ("ada", "ada/visit", "ada/visit/rendering"):
        _put(root, f"src/{package}/__init__.py", "")
    _put(root, APP, "export const A = 1;\n")
    _put(root, f"src/{RESOURCES}/index.zip", "viewer 1")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run([sys.executable, str(root / _FILES[1]), "write"], check=True, capture_output=True)
    (root / ".git").rename(tmp_path / "git")
    return root


def _build(root: pathlib.Path, kind: str) -> tuple[pathlib.Path, str]:
    """What pip runs for a source folder; the file it made and the output."""
    out = root.parent / f"dist-{len(list(root.parent.glob('dist-*')))}"
    code = f"import sys, setuptools.build_meta as b; b.build_{kind}(sys.argv[1])"
    done = subprocess.run([sys.executable, "-c", code, str(out)], cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return next(out.iterdir()), done.stdout


def _note(wheel: pathlib.Path) -> str | None:
    with zipfile.ZipFile(wheel) as z:
        assert f"{RESOURCES}/index.zip" in z.namelist()
        return z.read(NOTE).decode() if NOTE in z.namelist() else None


def test_a_wheel_says_when_its_viewer_is_old_and_only_then(tree):
    assert _note(_build(tree, "wheel")[0]) is None

    _put(tree, APP, "export const A = 2;\n")
    wheel, output = _build(tree, "wheel")
    assert _note(wheel) == "1 of the files it is built from changed since"
    assert "older than src/frontend" in output

    # build/lib of the last build is still there.
    _put(tree, APP, "export const A = 1;\n")
    assert _note(_build(tree, "wheel")[0]) is None
    # The sources themselves get no note.
    assert not (tree / "src" / NOTE).exists()


@pytest.mark.parametrize("stale", [True, False])
def test_an_sdist_hands_the_note_on_to_its_wheel(tree, tmp_path, stale):
    if stale:
        _put(tree, APP, "export const A = 2;\n")
    sdist, _ = _build(tree, "sdist")
    with tarfile.open(sdist) as tar:
        tar.extractall(tmp_path / "unpacked", filter="data")
    source = tmp_path / "unpacked/ada_py-1.0.0"
    assert not (source / "src/frontend").exists()
    note = _note(_build(source, "wheel")[0])
    assert note == ("1 of the files it is built from changed since" if stale else None)


@pytest.mark.parametrize("fault", ["no pins", "stamp", "no viewer"])
def test_a_comparison_that_fails_does_not_fail_the_build(tree, fault):
    if fault == "no pins":
        (tree / "deploy/Dockerfile.viewer").unlink()
    elif fault == "stamp":
        (tree / f"src/{RESOURCES}/index.zip.inputs").write_bytes(b"\xff\xfe")
    else:
        (tree / f"src/{RESOURCES}/index.zip").unlink()
    wheel, output = _build(tree, "wheel")
    with zipfile.ZipFile(wheel) as z:
        assert NOTE not in z.namelist()
    assert ("can't tell" in output) == (fault != "no viewer")
